from __future__ import annotations

import asyncio
import copy
import json
import os
import time
from collections import Counter
from pathlib import Path
from typing import Literal

import httpx
import aiohttp
from pydantic import Field

from assistant_app.config import ROOT
from assistant_app.evaluation import score, validate_expected
from assistant_app.models import StrictModel, digest, now, uid
from assistant_app.store import Conflict
from .client import HAClient

DATASET = ROOT / "eval" / "ha_assist" / "cases.json"
LIGHTS = ("light.scenepilot_study", "light.scenepilot_bedroom")
HELPERS = ("input_boolean.scenepilot_device_offline", "input_boolean.scenepilot_ignore_command")
SCORER_VERSION = "ha-observer-v1"


class HAEvaluationRequest(StrictModel):
    suite: Literal["ha_assist", "ha_assist_bad_cases"] = "ha_assist"
    mode: Literal["rule", "model", "tools", "offline"] = "rule"
    case_ids: list[str] = Field(default_factory=list, max_length=100)
    approve: bool = False
    # Existing UI fields are accepted but cannot alter the target identity.
    agent: str = "general"
    split: Literal["all", "development", "heldout"] = "all"
    llm_judge: bool = False


def settings_from_env():
    return {"url": os.getenv("HA_ASSIST_URL", "http://127.0.0.1:8123"),
            "token": os.getenv("HA_ASSIST_TOKEN", ""),
            "rule_agent": os.getenv("HA_ASSIST_RULE_AGENT", "conversation.home_assistant"),
            "model_agent": os.getenv("HA_ASSIST_MODEL_AGENT", "scenepilot_qwen"),
            "language": os.getenv("HA_ASSIST_LANGUAGE", "zh-CN")}


def validate_case(case):
    validate_expected(case["expected"])
    data = case["input"]
    if set(data) - {"turns", "initial", "fault", "timeout", "settle_seconds"}:
        raise ValueError("未知 HA 测试输入")
    turns = data.get("turns")
    if not isinstance(turns, list) or not 1 <= len(turns) <= 5 or any(not isinstance(t, str) or not 1 <= len(t) <= 1000 for t in turns):
        raise ValueError("HA 用例需要 1–5 轮文本输入")
    for entity, state in data.get("initial", {}).items():
        if entity not in LIGHTS or set(state) - {"state", "brightness"} or state.get("state") not in ("on", "off"):
            raise ValueError("测试初态只允许登记的灯光实体")
        brightness = state.get("brightness", 128)
        if isinstance(brightness, bool) or not isinstance(brightness, int) or not 0 <= brightness <= 255:
            raise ValueError("无效亮度")
    if data.get("fault", "normal") not in ("normal", "ignore_command", "device_offline"):
        raise ValueError("未知故障控制")
    if not 1 <= data.get("timeout", 90) <= 180 or not 0 <= data.get("settle_seconds", 0.25) <= 3:
        raise ValueError("无效用例等待时间")


def load_cases(store, workspace, suite):
    if suite == "ha_assist_bad_cases":
        return [{"id": c["id"], "category": "ha_bad_case", "targets": [c["target_kind"]],
                 "input": c["input"], "expected": c["expected"], "target_snapshot": c["target_snapshot"]}
                for c in store.list("bad_case", workspace)
                if c.get("origin") == "ha_assist" and c["status"] == "approved"]
    return json.loads(DATASET.read_text(encoding="utf-8"))["cases"]


async def reset_environment(client, initial=None, fault="normal"):
    for entity in HELPERS:
        await client.action("input_boolean", "turn_off", {"entity_id": entity})
    for entity in LIGHTS:
        target = (initial or {}).get(entity, {"state": "off", "brightness": 128})
        # Set a known brightness even for an off light, through its actual action.
        await client.action("light", "turn_on", {"entity_id": entity, "brightness": target.get("brightness", 128)})
        if target["state"] == "off":
            await client.action("light", "turn_off", {"entity_id": entity})
    if fault != "normal":
        await client.action("input_boolean", "turn_on", {"entity_id": HELPERS[1 if fault == "ignore_command" else 0]})
    states = await client.states(LIGHTS)
    for entity in LIGHTS:
        expected = (initial or {}).get(entity, {"state": "off"})["state"]
        if fault == "device_offline":
            expected = "unavailable"
        if states[entity]["state"] != expected:
            raise ValueError("环境复位状态不符合前置条件")
    return states


async def run_input(client, case_input, target):
    """No expected/reference labels are accepted by the execution path."""
    before = await reset_environment(client, case_input.get("initial"), case_input.get("fault", "normal"))
    responses, conversation_id, request_error, rejected = [], None, None, None
    async with client.observe(LIGHTS) as observation:
        for text in case_input["turns"]:
            try:
                async with asyncio.timeout(case_input.get("timeout", 90)):
                    response = await client.converse(text, target["agent_id"], conversation_id, target["language"])
                conversation_id = response.get("conversation_id")
                responses.append(response)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (400, 401, 403, 404, 422):
                    rejected = exc.response.status_code
                    request_error = "conversation_rejected_before_execution"
                else:
                    request_error = "conversation_request_uncertain"
                break
            except (httpx.HTTPError, TimeoutError):
                # The effect may have happened. Never retry the conversation POST.
                request_error = "conversation_request_uncertain"
                break
        await asyncio.sleep(case_input.get("settle_seconds", 0.25))
        after = await client.states(LIGHTS)
    normalized = {entity.split(".", 1)[1]: {"state": v["state"],
                  "brightness": v["attributes"].get("brightness"),
                  "brightness_pct": round((v["attributes"].get("brightness") or 0) / 255 * 100)} for entity, v in after.items()}
    return {"before": before, "after": after, "entities": normalized, "responses": responses,
            "reply_received": len(responses) == len(case_input["turns"]) and all(bool(r.get("response", {}).get("speech", {}).get("plain", {}).get("speech", "").strip()) for r in responses),
            "conversation_id": conversation_id, "observation": copy.deepcopy(observation),
            "request_rejected": rejected,
            "request_error": request_error, "tool_calls_observable": target["agent_id"] == "scenepilot_qwen"}


def assess(expected, actual):
    result = score(expected, actual)
    if actual.get("request_rejected"):
        return {**result, "ok": False, "verdict": "INFRA_ERROR"}
    complete = actual["observation"]["complete"] and not actual.get("request_error")
    verdict = ("PASS" if result["ok"] else "FAIL") if complete else "INCONCLUSIVE"
    return {**result, "ok": verdict == "PASS", "verdict": verdict}


async def target_identity(client, config, kind):
    ha = await client.config()
    if ha.get("state") != "RUNNING" or ha.get("recovery_mode") or ha.get("safe_mode"):
        raise ValueError("HA尚未正常运行，停止本次测试")
    fixture = await client.request("GET", "/api/scenepilot_fixture/info")
    if fixture.get("scope") != "software_only" or {e["entity_id"] for e in fixture.get("entities", [])} != set(LIGHTS):
        raise ValueError("目标不是登记的独立HA软件测试实例")
    agent_id = config["model_agent" if kind == "model" else "rule_agent"]
    identity = {"ha_version": ha["version"], "agent_id": agent_id, "kind": kind,
                "language": config["language"], "endpoint_hash": digest(config["url"]),
                "fixture_version": fixture["fixture_hash"], "entities": fixture["entities"],
                "configuration_verified": kind == "rule" and agent_id == "conversation.home_assistant"}
    if kind == "model":
        try:
            details = await client.request("GET", "/api/scenepilot_qwen/info")
            # No credentials or endpoint settings are read into the report.
            identity["model"] = {k: details.get(k) for k in ("model", "prompt_hash", "adapter_version", "tools_hash")}
            identity["configuration_verified"] = agent_id == "scenepilot_qwen" and all(identity["model"].values())
        except httpx.HTTPError:
            identity["model"] = {"identity": "unknown"}
    return identity


def summarize(results):
    counts = Counter(r["verdict"] for r in results)
    judged = counts["PASS"] + counts["FAIL"]
    return {"completed": len(results), "passed": counts["PASS"], "verdict_counts": dict(counts),
            "judged": judged, "accuracy": counts["PASS"] / judged if judged else None,
            "accuracy_denominator": "PASS + FAIL; other outcomes reported separately"}


async def run_evaluation(store, workspace, report_id, request, cases, config):
    # Process-level lock is shared across API/CLI data directories in this checkout.
    from assistant_app.api import InstanceLock
    lease = None
    quarantine = ROOT / "var" / "ha-leases" / (digest(config["url"]) + ".quarantine")
    results, started = [], time.monotonic()
    client = HAClient(config["url"], config["token"])
    try:
        lease = InstanceLock(ROOT / "var" / "ha-leases" / (digest(config["url"]) + ".lock"))
        if quarantine.exists():
            raise RuntimeError("HA环境处于隔离状态，请确认被测请求结束并执行人工复位后再解除隔离")
        kind = "model" if request.mode == "model" else "rule"
        target = await target_identity(client, config, kind)
        store.mutate("evaluation", report_id, workspace, lambda r: r.update(target=target, config_version=digest(target)))
        for case in cases:
            start = time.monotonic()
            uncertain, cleanup_error = False, False
            if kind not in case.get("targets", ["rule", "model"]):
                result = {"id": case["id"], "category": case["category"], "ok": False, "verdict": "NOT_APPLICABLE",
                          "reason": "用例声明的能力范围不包含当前被测对象"}
            else:
                try:
                    actual = await run_input(client, copy.deepcopy(case["input"]), target)
                    uncertain = actual.get("request_error") == "conversation_request_uncertain"
                    result = {"id": case["id"], "category": case["category"], **assess(case["expected"], actual), "actual": actual,
                              "target_revision_changed": bool(case.get("target_snapshot") and case["target_snapshot"] != target)}
                except (httpx.HTTPError, aiohttp.ClientError, ValueError, OSError, TimeoutError) as exc:
                    result = {"id": case["id"], "category": case["category"], "ok": False,
                              "verdict": "INFRA_ERROR", "error": type(exc).__name__}
                except asyncio.CancelledError:
                    uncertain = True
                    raise
                finally:
                    if uncertain:
                        quarantine.write_text(now(), encoding="utf-8")
                    else:
                        try:
                            async with asyncio.timeout(20):
                                await reset_environment(client)
                        except Exception:
                            quarantine.write_text(now(), encoding="utf-8")
                            cleanup_error = True
                            result.update(cleanup_error=True)
            result["duration_ms"] = round((time.monotonic() - start) * 1000)
            results.append(result)
            store.mutate("evaluation", report_id, workspace, lambda r: r.update(results=results, **summarize(results)))
            if cleanup_error:
                raise RuntimeError("HA 环境清理失败，已保存结果并隔离环境")
            if uncertain:
                raise RuntimeError("对话请求结果不确定，已记录证据并隔离环境；未重发指令或继续后续用例")
        store.mutate("evaluation", report_id, workspace, lambda r: r.update(status="completed", duration_ms=round((time.monotonic() - started) * 1000)))
    except asyncio.CancelledError:
        store.mutate("evaluation", report_id, workspace, lambda r: r.update(status="interrupted", error="评测已中断；不自动续发外部指令"))
        raise
    except Exception as exc:
        store.mutate("evaluation", report_id, workspace, lambda r: r.update(status="failed", error=str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__))
    finally:
        if lease:
            lease.close()


def start_evaluation(store, settings, workspace, body):
    request = HAEvaluationRequest.model_validate(body)
    if not request.approve:
        raise PermissionError("请确认本次独立 HA 测试环境的执行与复位计划")
    if request.llm_judge or request.split != "all":
        raise ValueError("HA 首版使用独立确定性断言及完整用例集")
    config = settings_from_env()
    HAClient(config["url"], config["token"])
    cases = load_cases(store, workspace, request.suite)
    if request.case_ids:
        if set(request.case_ids) - {c["id"] for c in cases}:
            raise ValueError("指定的 HA 用例不存在")
        cases = [c for c in cases if c["id"] in request.case_ids]
    if not cases:
        raise ValueError("没有可执行的 HA 用例")
    for case in cases:
        validate_case(case)
    report = {"id": uid("eval"), "workspace": workspace, "created_at": now(), "status": "running",
              "origin": "ha_assist", "request": request.model_dump(), "dataset_version": digest(cases),
              "config_version": "pending-target-probe", "scorer_version": SCORER_VERSION,
              "harness_version": digest({"runner": Path(__file__).read_text(encoding="utf-8"),
                                         "client": Path(__file__).with_name("client.py").read_text(encoding="utf-8")}),
              "target": None, "input_cases": cases, "total": len(cases), "completed": 0,
              "results": [], "accuracy": None, "llm_judge": {"status": "not_enabled"},
              "data_origin": "external_home_assistant_software_entities"}
    store.put("evaluation", report)
    return report, asyncio.create_task(run_evaluation(store, workspace, report["id"], request, cases, config))


def compare_reports(left, right):
    old_target, new_target = copy.deepcopy(left.get("target")), copy.deepcopy(right.get("target"))
    old_prompt = (old_target or {}).get("model", {}).pop("prompt_hash", None)
    new_prompt = (new_target or {}).get("model", {}).pop("prompt_hash", None)
    judged_ids = lambda r: {x["id"] for x in r.get("results", []) if x.get("verdict") in ("PASS", "FAIL")}
    comparable = (left.get("origin") == right.get("origin") == "ha_assist" and
                  left.get("status") == right.get("status") == "completed" and
                  old_target == new_target and bool((left.get("target") or {}).get("configuration_verified")) and
                  bool((right.get("target") or {}).get("configuration_verified")) and judged_ids(left) == judged_ids(right) and
                  bool(left.get("harness_version")) and
                  all(left.get(k) == right.get(k) for k in ("dataset_version", "scorer_version", "harness_version")))
    before = {r["id"]: r["verdict"] for r in left.get("results", [])}
    return {"comparable": comparable, "left": left["id"], "right": right["id"],
            "reason": "固定环境与用例集，允许显式Prompt版本变化" if comparable else "目标、用例、有效分母或配置不同/未知，仅展示差异",
            "prompt_versions": [old_prompt, new_prompt],
            "accuracy_delta": round(right["accuracy"] - left["accuracy"], 4) if comparable and left.get("accuracy") is not None and right.get("accuracy") is not None and left.get("judged") == right.get("judged") else None,
            "changes": [{"id": r["id"], "before": before[r["id"]], "after": r["verdict"]} for r in right.get("results", []) if r["id"] in before and before[r["id"]] != r["verdict"]]}


def capture_bad_case(store, workspace, report_id, case_id, note):
    report = store.get("evaluation", report_id, workspace)
    if report.get("origin") != "ha_assist" or not report.get("target"):
        raise ValueError("不是可归档的 HA 评测")
    case = next((c for c in report["input_cases"] if c["id"] == case_id), None)
    result = next((r for r in report["results"] if r["id"] == case_id), None)
    if not case or not result or not note.strip() or len(note) > 4000:
        raise ValueError("无效用例或问题说明")
    value = {"id": uid("case"), "workspace": workspace, "created_at": now(), "origin": "ha_assist",
             "origin_run": report_id, "case_id": case_id, "note": note, "status": "candidate", "revision": 1,
             "target_kind": report["target"]["kind"], "target_snapshot": report["target"],
             "input": case["input"], "expected": copy.deepcopy(case["expected"]), "evidence": result,
             "history": [], "review_note": None}
    return store.put("bad_case", value)
