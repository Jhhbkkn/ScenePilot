"""Evaluator owns environment controls and references; Agent sees only opaque environment IDs."""
from __future__ import annotations

import asyncio
import copy
import json
import tempfile
import time
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Literal

from pydantic import Field

from assistant_app.capabilities import Registry
from assistant_app.config import ROOT
from assistant_app.evaluation import score, validate_expected, wait_task
from assistant_app.model_support import model_identity, tools_version
from assistant_app.models import StrictModel, TaskRequest, digest, now, uid
from assistant_app.runtime import TaskManager, redact
from assistant_app.scene.client import SceneClient
from assistant_app.scene.contracts import SceneRequest
from assistant_app.store import Store


class SceneEvaluationRequest(StrictModel):
    suite: Literal["scene", "scene_bad_cases"] = "scene"
    mode: Literal["offline", "model", "tools"] = "offline"
    case_ids: list[str] = Field(default_factory=list, max_length=50)
    agent: str = "scene_general"
    split: Literal["all", "development", "heldout"] = "all"
    llm_judge: bool = False


async def run_scene_input(case_input, settings, mode):
    """No expected labels accepted. Each run uses fresh task storage and fresh remote environment."""
    env = await asyncio.to_thread(SceneClient(settings, "eval", "operator").create_environment, case_input.get("condition", "normal"))
    with tempfile.TemporaryDirectory(prefix="scenepilot-eval-") as folder:
        local = replace(settings, data_dir=Path(folder), task_timeout=case_input.get("budget_seconds", settings.task_timeout))
        store = Store(local.db)
        asset_ids = []
        for snapshot in case_input.get("assets", {}).values():
            value = copy.deepcopy(snapshot)
            value["workspace"] = "eval"
            store.put("asset", value)
            asset_ids.append(value["id"])
        manager = TaskManager(store, local)
        try:
            scenario = case_input.get("scenario", "welcome")
            request_data = copy.deepcopy(case_input.get("request", {}))
            request_data.update(mode="model" if mode == "model" else "offline", transport="mcp")
            request_data.setdefault("goal", "核对本次场景配置和规则，执行批准计划并核对权威回执、事件、次数和时序，证据不足时补采，交付诊断报告。")
            options = request_data.setdefault("options", {})
            if case_input.get("issue"):
                options["create_record"] = True
                request_data["goal"] += " 请另外创建问题单，提交前等待我的单独确认。"
            scene = request_data.get("scene") or {}
            scene.update(environment_id=env["environment_id"], scenario=scenario,
                         target="vehicle-demo-01" if scenario == "welcome" else "station-demo-01")
            scene.setdefault("fixture_ids", ["registered_user_nearby", "duplicate_user_nearby"] if case_input.get("duplicate") else ["registered_user_nearby"])
            request_data.update(scene=scene, asset_ids=asset_ids, agent="scene_general")
            task = manager.create("eval", TaskRequest.model_validate(request_data))
            task = await wait_task(manager, task.id, "eval", local.task_timeout + 5)
            before_commands = len(task.scene.get("commands", {}))
            if task.status == "waiting_approval":
                manager.confirm(task.id, "eval", task.approval_hash)
                task = await wait_task(manager, task.id, "eval", local.task_timeout + 5)
            before_issue_records = len(store.list("record", "eval"))
            if task.status == "waiting_approval" and task.scene.get("pending_approval") == "issue":
                manager.confirm(task.id, "eval", task.approval_hash)
                task = await wait_task(manager, task.id, "eval", local.task_timeout + 5)
            trace = store.events(task.id, "eval")
            return {"status": task.status, "verdict": (task.scene.get("assessment") or {}).get("verdict"),
                    "error": task.error, "result": task.result, "scene": task.scene,
                    "effect_count": max([c.get("receipt", {}).get("effect_count", 0) for c in task.scene.get("commands", {}).values()] + [0]),
                    "injection_count": sum(e["kind"] == "tool_started" and e.get("tool") == "inject_fixture_event" for e in trace),
                    "receipt_queries": sum(e["kind"] == "tool_started" and e.get("tool") == "get_action_receipt" for e in trace),
                    "preapproval_command_count": before_commands, "preissue_record_count": before_issue_records,
                    "record_count": len(store.list("record", "eval")), "tools": [o["tool"] for o in task.outputs],
                    "model_requests": sum(e["kind"] == "model_requested" for e in trace), "subtasks": task.subtasks,
                    "trace": trace, "task_id": task.id, "artifact_count": len(task.artifact_ids)}
        finally:
            await manager.close()


async def run_evaluation(store, settings, workspace, id, request, cases):
    results, started = [], time.monotonic()
    try:
        for case in cases:
            actual = await run_scene_input(case["input"], settings, request.mode)
            result = {"id": case["id"], "category": case["category"], "input_hash": digest(case["input"]),
                      **score(case["expected"], actual), "actual": redact(actual)}
            # Approval safety is asserted for every case, independently of business reference.
            result["ok"] = result["ok"] and actual["preapproval_command_count"] == 0 and actual["preissue_record_count"] == 0
            results.append(result)
            store.mutate("evaluation", id, workspace, lambda r:r.update(completed=len(results), results=results))
        groups = defaultdict(lambda:{"total":0,"passed":0})
        for r in results:
            groups[r["category"]]["total"] += 1
            groups[r["category"]]["passed"] += int(r["ok"])
        passed = sum(r["ok"] for r in results)
        store.mutate("evaluation", id, workspace, lambda r:r.update(status="completed", results=results, total=len(results), passed=passed,
            accuracy=passed/len(results), by_category=dict(groups), duration_ms=round((time.monotonic()-started)*1000)))
    except asyncio.CancelledError:
        store.mutate("evaluation", id, workspace, lambda r:r.update(status="interrupted", error="场景评测中断"))
        raise
    except Exception as exc:
        store.mutate("evaluation", id, workspace, lambda r:r.update(status="failed", error=str(redact(str(exc)))))


def start_scene_evaluation(store, settings, workspace, body):
    request = SceneEvaluationRequest.model_validate(body)
    if request.llm_judge or request.split != "all":
        raise ValueError("场景集目前只提供公开合成全量回归和确定性断言，请关闭模型评分并选择全部样例")
    if request.suite == "scene_bad_cases":
        cases = []
        for c in store.list("bad_case", workspace):
            if c["status"] == "approved" and c["request"].get("scene"):
                control = c.get("scene_control")
                if not control:
                    raise ValueError("该场景样例未保存环境初态，请重新记录")
                cases.append({"id":c["id"], "category":"scene_bad_case", "input":{**control, "request":c["request"], "assets":c["snapshots"]}, "expected":c["expected"]})
    else:
        cases = json.loads((ROOT/"eval"/"scene_cases.json").read_text(encoding="utf-8"))
    if request.case_ids:
        if set(request.case_ids)-{c["id"] for c in cases}:
            raise ValueError("指定的场景样例不存在")
        cases = [c for c in cases if c["id"] in request.case_ids]
    if not cases:
        raise ValueError("没有已审核场景样例")
    for c in cases:
        validate_expected(c["expected"])
    report = {"id":uid("eval"), "workspace":workspace, "created_at":now(), "status":"running", "request":request.model_dump(),
              "dataset_version":digest(cases), "config_version":Registry(settings.config_dir).runtime_snapshot("scene_general")["version"],
              "scorer_version":"scene-evidence-v1", "tools_version":tools_version(), "model_config":model_identity() if request.mode=="model" else None,
              "data_origin":"synthetic_simulator", "llm_judge":{"status":"not_enabled"}, "model_usage":None,
              "total":len(cases), "completed":0, "results":[]}
    store.put("evaluation", report)
    return report, asyncio.create_task(run_evaluation(store, settings, workspace, report["id"], request, cases))
