from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


Fixture = Literal["prepare", "registered_user_nearby", "duplicate_user_nearby", "observed_job"]


class SceneRequest(Contract):
    scenario: Literal["welcome", "industrial"] = "welcome"
    target: str = Field(default="vehicle-demo-01", pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    environment_id: str = Field(default="default", pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    fixture_ids: list[Literal["registered_user_nearby", "duplicate_user_nearby"]] = Field(
        default_factory=lambda: ["registered_user_nearby"], min_length=1, max_length=2)
    max_tool_steps: int = Field(default=28, ge=10, le=40)


class ScenePlanEdit(Contract):
    fixture_ids: list[Literal["registered_user_nearby", "duplicate_user_nearby"]] = Field(min_length=1, max_length=2)
    max_tool_steps: int = Field(default=28, ge=10, le=40)
    budget_seconds: int = Field(default=300, ge=30, le=1800)


class PlanArgs(Contract):
    summary: str = Field(min_length=1, max_length=2000)


class FixtureArgs(Contract):
    fixture_id: Literal["registered_user_nearby", "duplicate_user_nearby"]


class ReceiptArgs(Contract):
    fixture_id: Fixture = "registered_user_nearby"


class EventsArgs(Contract):
    after: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=100)


class SceneEvent(Contract):
    event_id: str
    scenario_run_id: str
    command_id: str
    source: str
    sequence: int = Field(ge=1)
    occurred_ms: int = Field(ge=0)
    received_at: str
    kind: str
    payload: dict = Field(default_factory=dict)


class SceneAssessment(Contract):
    verdict: Literal["PASS", "FAIL", "INCONCLUSIVE"]
    criteria: list[dict]
    observations: list[dict]
    hypotheses: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    rule_version: str
    rule_hash: str
    evidence_ids: list[str]
    time_basis: str = "simulated_business_clock_ms"


class EnvironmentInput(Contract):
    """Operator/test control only; never included in Agent context or tool catalog."""
    condition: Literal["normal", "response_lost", "feedback_missing", "permission_denied", "state_unknown",
                       "duplicate_execution", "late_feedback", "reordered_events", "event_conflict", "missing_config"] = "normal"


class ReadyInput(Contract):
    ready: bool


class PrepareInput(Contract):
    environment_id: str
    scenario: Literal["welcome", "industrial"]
    target: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    config_hash: str
    command_id: str = Field(pattern=r"^cmd_[a-zA-Z0-9_-]{1,90}$")


class InjectInput(Contract):
    fixture_id: Literal["registered_user_nearby", "duplicate_user_nearby"]
    command_id: str = Field(pattern=r"^cmd_[a-zA-Z0-9_-]{1,90}$")


def scene_spec(scenario):
    if scenario == "welcome":
        return {"id": "welcome", "name": "迎宾交互", "version": "welcome-v1", "read_only": False,
                "required_events": ["perception.detected", "policy.allowed", "action.completed", "tts.finished"],
                "feedback_event": "tts.finished", "expected_effect_count": 1, "max_feedback_ms": 1000,
                "fixtures": ["registered_user_nearby", "duplicate_user_nearby"],
                "rules": ["登记用户靠近且处于允许交互状态时执行一次迎宾播报。", "同一次感知事件不得重复执行。",
                          "反馈应在触发后1000仿真毫秒内发生；缺少反馈证据时无法判定。",
                          "请求超时先查回执；明确拒绝是失败证据，状态未知不等于未执行。"]}
    return {"id": "industrial", "name": "工业工位任务核验（只读）", "version": "industrial-v1", "read_only": True,
            "required_events": ["job.requested", "controller.accepted", "job.completed", "job.feedback"],
            "feedback_event": "job.feedback", "expected_effect_count": 1, "max_feedback_ms": 1000, "fixtures": [],
            "rules": ["只读核验现有工位任务的请求、执行和反馈事件，不向真实设备下发控制。",
                      "任务完成反馈应在请求后1000仿真毫秒内发生。", "回执、事件与规则分别保存；证据不足不得判通过。"]}


def assess(spec, events, receipt, stream_complete):
    """Deterministic evidence checks. No fault flags or reference labels accepted."""
    from assistant_app.models import digest
    events = [SceneEvent.model_validate(e).model_dump() for e in events]
    events.sort(key=lambda e: (e["occurred_ms"], e["sequence"]))
    criteria, missing, observed = [], [], []
    required = spec["required_events"]
    by_kind = {kind: [e for e in events if e["kind"] == kind] for kind in required}
    for kind in required:
        found = by_kind[kind]
        criteria.append({"name": kind, "status": "met" if found else "unknown", "evidence_ids": [e["event_id"] for e in found]})
        if not found:
            missing.append(kind)
    feedback = by_kind[spec["feedback_event"]]
    rejected = [e for e in events if e["kind"] == "action.rejected"]
    count = len(feedback)
    criteria.append({"name": "effect_count", "status": "violated" if count > spec["expected_effect_count"] else
                     "met" if count == spec["expected_effect_count"] else "unknown", "actual": count,
                     "expected": spec["expected_effect_count"], "evidence_ids": [e["event_id"] for e in feedback]})
    if by_kind[required[0]] and feedback:
        elapsed = feedback[-1]["occurred_ms"] - by_kind[required[0]][0]["occurred_ms"]
        criteria.append({"name": "feedback_deadline", "status": "met" if 0 <= elapsed <= spec["max_feedback_ms"] else "violated",
                         "actual_ms": elapsed, "limit_ms": spec["max_feedback_ms"],
                         "evidence_ids": [by_kind[required[0]][0]["event_id"], feedback[-1]["event_id"]]})
    if all(by_kind[kind] for kind in required):
        times = [by_kind[kind][0]["occurred_ms"] for kind in required]
        criteria.append({"name": "stage_order", "status": "met" if times == sorted(times) else "violated",
                         "evidence_ids": [by_kind[kind][0]["event_id"] for kind in required]})
    status = receipt.get("status", "unknown") if receipt else "unknown"
    if receipt and "effect_count" in receipt:
        actual = receipt["effect_count"]
        criteria.append({"name": "authoritative_effect_count", "actual": actual, "expected": spec["expected_effect_count"],
                         "status": "violated" if actual > spec["expected_effect_count"] else "met" if actual == spec["expected_effect_count"] else "unknown",
                         "command_id": receipt.get("command_id")})
    criteria.append({"name": "operation_applied", "status": "met" if status == "applied" else "violated" if status == "rejected" else "unknown",
                     "actual": status, "command_id": receipt.get("command_id") if receipt else None})
    criteria.append({"name": "evidence_window_complete", "status": "met" if stream_complete else "unknown", "evidence_ids": []})
    if not stream_complete:
        missing.append("采集窗口尚未收齐")
    if status not in ("applied", "rejected"):
        missing.append("权威操作状态")
    if rejected:
        criteria.append({"name": "explicit_rejection", "status": "violated", "evidence_ids": [e["event_id"] for e in rejected]})
    for e in events:
        observed.append({"event_id": e["event_id"], "kind": e["kind"], "occurred_ms": e["occurred_ms"], "source": e["source"]})
    verdict = "FAIL" if any(c["status"] == "violated" for c in criteria) else "INCONCLUSIVE" if any(c["status"] == "unknown" for c in criteria) else "PASS"
    hypotheses = []
    if rejected:
        hypotheses.append("已观测到执行拒绝；具体授权原因需凭授权记录进一步核对，不能推断凭据过期。")
    if not feedback and status == "applied":
        hypotheses.append("执行回执显示已应用，但反馈证据不足；需核对反馈链路，不能直接认定动作未执行。")
    return SceneAssessment(verdict=verdict, criteria=criteria, observations=observed, hypotheses=hypotheses,
                           missing_evidence=missing, rule_version=spec["version"], rule_hash=digest(spec),
                           evidence_ids=[e["event_id"] for e in events]).model_dump()
