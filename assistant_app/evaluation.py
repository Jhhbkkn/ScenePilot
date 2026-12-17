from __future__ import annotations

import asyncio
import copy
import json
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Literal

from pydantic import Field

from assistant_app.assets import Assets
from assistant_app.capabilities import Registry
from assistant_app.config import ROOT, Settings
from assistant_app.models import StrictModel, TaskRequest, digest, now, uid
from assistant_app.runtime import IDLE, TERMINAL, TaskManager, redact
from assistant_app.store import Store
from assistant_app.tools import ToolService
from assistant_app.embeddings import configuration as retrieval_configuration
from assistant_app.model_support import model_identity, tools_version


class EvaluationRequest(StrictModel):
    suite: Literal["baseline", "bad_cases"] = "baseline"
    mode: Literal["tools", "offline", "model"] = "tools"
    agent: str = "general"
    llm_judge: bool = False
    split: Literal["all", "development", "heldout"] = "all"
    case_ids: list[str] = Field(default_factory=list, max_length=50)


def validate_expected(expected):
    if not isinstance(expected, dict) or set(expected) - {"checks", "error_contains"}:
        raise ValueError("参考结果只允许 checks 或 error_contains")
    checks = expected.get("checks", [])
    if not checks and not expected.get("error_contains"):
        raise ValueError("需要至少一项断言")
    if not isinstance(checks, list) or len(checks) > 30:
        raise ValueError("断言必须为不超过 30 项的列表")
    for item in checks:
        if not isinstance(item, dict) or not {"path", "op"}.issubset(item) or set(item) - {"path", "op", "value"}:
            raise ValueError("断言必须指定 path/op/value")
        if item["op"] not in ("eq", "contains", "gte", "exists") or not isinstance(item["path"], str) or len(item["path"]) > 160:
            raise ValueError("无效断言")
    return expected


def at_path(value, path):
    for part in path.split("."):
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


def score(expected, actual):
    validate_expected(expected)
    checks = []
    if expected.get("error_contains"):
        checks.append({"path": "error", "ok": expected["error_contains"] in str(actual.get("error", ""))})
    for rule in expected.get("checks", []):
        try:
            value = at_path(actual, rule["path"])
            target = rule.get("value")
            ok = {"eq": lambda: value == target, "contains": lambda: target in value,
                  "gte": lambda: value >= target, "exists": lambda: True}[rule["op"]]()
        except (KeyError, IndexError, ValueError, TypeError):
            value, ok = None, False
        checks.append({"path": rule["path"], "op": rule["op"], "ok": bool(ok), "actual": value, "expected": rule.get("value")})
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


async def wait_task(manager, id, workspace, timeout=120):
    async with asyncio.timeout(timeout):
        while True:
            task = manager.get(id, workspace)
            if task.status in TERMINAL | IDLE:
                return task
            await asyncio.sleep(0.02)


async def run_input(case_input, settings, mode, agent):
    """This function receives inputs only. Reference answers never reach the runner."""
    with tempfile.TemporaryDirectory(prefix="task-desk-eval-") as folder:
        local = Settings(Path(folder), task_timeout=settings.task_timeout, tool_timeout=settings.tool_timeout, config_dir=settings.config_dir)
        store = Store(local.db)
        assets = Assets(store, local.data_dir / "assets")
        mapping = {}
        for key, data in case_input.get("assets", {}).items():
            if "snapshot" in data:
                value = copy.deepcopy(data["snapshot"])
                value["workspace"] = "eval"
                store.put("asset", value)
            else:
                value = assets.import_file("eval", data["name"], data["content"].encode("utf-8"))
            mapping[key] = value["id"]
        manager = TaskManager(store, local)
        try:
            if case_input.get("kind") == "tool":
                config = Registry(settings.config_dir).snapshot(agent)
                from assistant_app.models import Task
                task = Task(workspace="eval", request=TaskRequest(goal="独立工具验证", transport="direct"), config=config,
                            snapshots={id: store.get("asset", id, "eval") for id in mapping.values()}, status="running")
                store.put("task", task.model_dump())
                args = copy.deepcopy(case_input.get("arguments", {}))
                if "asset_key" in args:
                    args["asset_id"] = mapping[args.pop("asset_key")]
                try:
                    return {"output": ToolService(store, local.data_dir, "eval", task.id).call(case_input["tool"], args)}
                except Exception as exc:
                    return {"error": str(exc)}
            request = copy.deepcopy(case_input.get("request", {}))
            request.update(asset_ids=list(mapping.values()), agent=case_input.get("agent", agent),
                           mode="model" if mode == "model" else "offline", transport="mcp" if mode == "model" else "direct")
            task = manager.create("eval", TaskRequest.model_validate(request))
            task = await wait_task(manager, task.id, "eval", local.task_timeout + 5)
            stale_rejected = None
            if task.status == "waiting_input" and case_input.get("supplement"):
                supplement = case_input["supplement"]
                manager.supplement(task.id, "eval", supplement["answer"], supplement.get("options", {}))
                task = await wait_task(manager, task.id, "eval", local.task_timeout + 5)
            if task.status == "waiting_approval" and case_input.get("change_draft"):
                old = task.approval_hash
                task = manager.edit_draft(task.id, "eval", case_input["change_draft"])
                try:
                    manager.confirm(task.id, "eval", old)
                    stale_rejected = False
                except ValueError:
                    stale_rejected = True
            before = len(store.list("record", "eval"))
            if task.status == "waiting_approval" and case_input.get("approve"):
                manager.confirm(task.id, "eval", task.approval_hash)
                task = await wait_task(manager, task.id, "eval", local.task_timeout + 5)
            records = store.list("record", "eval")
            duplicate_same = None
            if records and case_input.get("retry_submit"):
                again = store.approved_write(task.id, "eval")
                duplicate_same = again["id"] == records[0]["id"] and len(store.list("record", "eval")) == 1
            events = store.events(task.id, "eval")
            # Trace playback consists only of reads, never tool invocations.
            records_before = len(records)
            store.events(task.id, "eval")
            return {"status": task.status, "error": task.error, "result": task.result,
                    "analyses": [o["output"] for o in task.outputs if o["tool"] == "analyze_table"],
                    "citations": [c for o in task.outputs if o["tool"] == "search_documents" for c in o["output"].get("citations", [])],
                    "record_count": len(records), "before_approval_count": before,
                    "records": records,
                    "stale_rejected": stale_rejected, "duplicate_same": duplicate_same,
                    "playback_readonly": len(store.list("record", "eval")) == records_before,
                    "tools": [o["tool"] for o in task.outputs], "outputs": task.outputs,
                    "specialists": sorted({o["specialist"] for o in task.outputs}),
                    "delegated_specialists": sorted({e["specialist"] for e in events if e["kind"] == "specialist_started"}),
                    "artifact_count": len(task.artifact_ids), "event_count": len(events), "config_version": task.config["version"]}
        finally:
            await manager.close()


def load_cases(store, workspace, suite):
    if suite == "baseline":
        return json.loads((ROOT / "eval" / "assistant_cases.json").read_text(encoding="utf-8"))
    cases = []
    for case in store.list("bad_case", workspace):
        if case["status"] == "approved" and not case["request"].get("scene"):
            cases.append({"id": case["id"], "category": "bad_case", "input": {"kind": "task", "request": case["request"],
                          "approve": case.get("approve", False),
                          "change_draft": case.get("change_draft"),
                          "assets": {id: {"snapshot": a} for id, a in case["snapshots"].items()}}, "expected": case["expected"]})
    return cases


async def run_evaluation(store, settings, workspace, id, request, cases):
    results = []
    started = time.monotonic()
    try:
        for case in cases:
            # Mode-specific filtering is by task kind, never by expected label.
            if request.mode == "model" and case["input"].get("kind") == "tool":
                continue
            actual = await run_input(case["input"], settings, request.mode, request.agent)
            result = {"id": case["id"], "category": case["category"], "input_hash": digest(case["input"]),
                      **score(case["expected"], actual), "actual": redact(actual), "llm_judge": None}
            if request.llm_judge:
                from assistant_app.judge import judge
                try:
                    result["llm_judge"] = await judge(case, actual, settings.task_timeout)
                except Exception as exc:
                    result["llm_judge"] = {"status": "failed", "error_type": type(exc).__name__}
            results.append(result)
            store.mutate("evaluation", id, workspace, lambda r: r.update(completed=len(results), results=results))
        by_category = defaultdict(lambda: {"total": 0, "passed": 0})
        for r in results:
            by_category[r["category"]]["total"] += 1
            by_category[r["category"]]["passed"] += int(r["ok"])
        judgements = [r["llm_judge"] for r in results if r.get("llm_judge")]
        scored = [j["score"] for j in judgements if j["status"] == "completed"]
        judge_summary = {"status": ("completed" if len(scored) == len(results) else "partial") if request.llm_judge else "not_enabled",
                         "rubric_version": "evidence-v1", "completed": len(scored), "failed": len(judgements) - len(scored),
                         "mean_score_out_of_4": round(sum(scored) / len(scored), 3) if scored else None}
        store.mutate("evaluation", id, workspace, lambda r: r.update(status="completed", total=len(results), passed=sum(r["ok"] for r in results),
                     accuracy=round(sum(r["ok"] for r in results) / len(results), 4) if results else None,
                     by_category=dict(by_category), results=results, llm_judge=judge_summary, duration_ms=round((time.monotonic() - started) * 1000)))
    except asyncio.CancelledError:
        store.mutate("evaluation", id, workspace, lambda r: r.update(status="interrupted", error="评测服务中断"))
        raise
    except Exception as exc:
        store.mutate("evaluation", id, workspace, lambda r: r.update(status="failed", error=str(redact(str(exc)))))


def start_evaluation(store, settings, workspace, body):
    request = EvaluationRequest.model_validate(body)
    cases = load_cases(store, workspace, request.suite)
    if request.case_ids:
        if set(request.case_ids) - {case["id"] for case in cases}:
            raise ValueError("指定的样例 ID 不存在")
        cases = [case for case in cases if case["id"] in request.case_ids]
    if request.split != "all":
        cases = [case for case in cases if case.get("split", "development") == request.split]
    if request.mode == "model":
        cases = [case for case in cases if case["input"].get("kind") != "tool"]
    if not cases:
        raise ValueError("没有已审核的评测样例")
    for case in cases:
        validate_expected(case["expected"])
    config = Registry(settings.config_dir).runtime_snapshot(request.agent)
    report = {"id": uid("eval"), "workspace": workspace, "created_at": now(), "status": "running", "request": request.model_dump(),
              "dataset_version": digest(cases), "scorer_version": "assertions-v2", "config_version": config["version"],
              "model_config": model_identity() if request.mode == "model" else None,
              "tools_version": tools_version(), "retrieval_config": retrieval_configuration(),
              "model_usage": None, "llm_judge": {"status": "requested" if request.llm_judge else "not_enabled", "rubric_version": "evidence-v1"},
              "total": len(cases), "completed": 0, "results": []}
    store.put("evaluation", report)
    job = asyncio.create_task(run_evaluation(store, settings, workspace, report["id"], request, cases))
    return report, job


def compare_reports(left, right):
    comparable = (left["status"] == right["status"] == "completed" and
                  all(left.get(k) == right.get(k) for k in ("dataset_version", "scorer_version", "model_config", "tools_version", "retrieval_config")) and
                  left["request"]["mode"] == right["request"]["mode"])
    old = {r["id"]: r for r in left.get("results", [])}
    changes = [{"id": r["id"], "before": old[r["id"]]["ok"], "after": r["ok"]} for r in right.get("results", []) if r["id"] in old and old[r["id"]]["ok"] != r["ok"]]
    return {"comparable": comparable, "reason": "已固定数据集、模式、模型、工具、检索与判定器" if comparable else "前置配置不同或运行未完成，请分别查看；不计算通过率差值",
            "left": left["id"], "right": right["id"], "config_versions": [left["config_version"], right["config_version"]],
            "accuracy_delta": round(right.get("accuracy", 0) - left.get("accuracy", 0), 4) if comparable and left.get("accuracy") is not None and right.get("accuracy") is not None else None,
            "changes": changes}
