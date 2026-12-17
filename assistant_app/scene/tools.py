from __future__ import annotations

import copy

from assistant_app.models import digest, now, uid
from assistant_app.scene.client import SceneClient
from assistant_app.scene.contracts import EventsArgs, FixtureArgs, ReceiptArgs, SceneEvent, PlanArgs, assess
from assistant_app.scene.plans import build_plan, plan_hash


SCENE_INPUTS = {"get_scene_config": None, "propose_scene_plan": PlanArgs, "prepare_scene": None, "inject_fixture_event": FixtureArgs,
                "get_action_receipt": ReceiptArgs, "collect_scene_events": EventsArgs, "verify_event_contract": None,
                "prepare_issue": "draft", "create_issue": None}
SCENE_DESCRIPTIONS = {
    "propose_scene_plan": "核对规则后提出本次执行计划；应用绑定目标、事件、版本与预算，暂停等待用户一次确认。",
    "get_scene_config": "读取本次场景的规则、前置状态与配置版本；不会返回故障注入真值。",
    "prepare_scene": "按照已确认计划创建独立仿真会话；超时后先查询prepare回执。",
    "inject_fixture_event": "在已确认范围内注入已登记的合成感知事件；工业适配不允许此操作。",
    "get_action_receipt": "按prepare、fixture_id或observed_job核对权威回执，恢复响应丢失状态，禁止把unknown当未执行。",
    "collect_scene_events": "采集本次会话事件，按ID去重、检查冲突并保存游标。",
    "verify_event_contract": "确定性核验已采集事件、回执、次数和时序，返回PASS/FAIL/INCONCLUSIVE。",
    "prepare_issue": "根据场景证据准备问题记录，需要单独人工确认后才能create_issue。",
    "create_issue": "提交人工已确认的问题记录，幂等返回同一回执。",
}
SCENE_OUTPUT_FIELDS = {
    "propose_scene_plan": {"plan": "object", "approval_hash": "string", "requires_confirmation": "boolean"},
    "get_scene_config": {"config_hash": "string", "spec": "object", "ready": "boolean"},
    "prepare_scene": {"command_id": "string", "status": "string"},
    "inject_fixture_event": {"command_id": "string", "status": "string"},
    "get_action_receipt": {"command_id": "string", "status": "string"},
    "collect_scene_events": {"events": "array", "through": "integer", "stream_complete": "boolean"},
    "verify_event_contract": {"verdict": "string", "criteria": "array", "missing_evidence": "array"},
    "prepare_issue": {"draft": "object", "approval_hash": "string", "requires_confirmation": "boolean"},
    "create_issue": {"id": "string", "title": "string", "body": "string"},
}


class SceneTools:
    def __init__(self, service):
        self.service, self.store = service, service.store
        self.client = SceneClient(service.settings, service.workspace, service.task_id)

    def task(self):
        task = self.service.task()
        if not task.get("scene"):
            raise PermissionError("scene_task_required")
        return task

    def save(self, change):
        return self.store.mutate("task", self.service.task_id, self.service.workspace, lambda t: change(t["scene"]))["scene"]

    def authorized(self, fixture=None):
        task = self.task()
        scene, plan = task["scene"], task["scene"].get("plan")
        if not plan or scene.get("approved_plan_hash") != digest({"task_id": task["id"], "workspace": task["workspace"], "plan": plan}):
            raise PermissionError("scene_plan_approval_required_or_stale")
        if fixture and fixture not in plan["fixture_ids"]:
            raise PermissionError("fixture_outside_approved_plan")
        if scene.get("configuration", {}).get("config_hash") != plan["config_hash"]:
            raise PermissionError("scene_configuration_outside_approved_plan")
        return task

    def get_scene_config(self):
        task = self.task()
        request = task["request"]["scene"]
        result = self.client.request("GET", "/scene/config", params={k: request[k] for k in ("scenario", "environment_id", "target")})
        previous = task["scene"].get("configuration")
        if task["scene"].get("approved_plan_hash") and previous and previous["config_hash"] != result["config_hash"]:
            raise PermissionError("scene_configuration_changed_new_task_required")
        self.save(lambda s: s.update(configuration=result))
        return result

    def propose_scene_plan(self, summary):
        task = self.task()
        configuration = task["scene"].get("configuration")
        if not configuration or not configuration["ready"]:
            raise ValueError("ready_scene_config_required")
        if task["scene"].get("approved_plan_hash"):
            raise PermissionError("approved_scene_plan_is_locked")
        plan = build_plan(task, configuration, summary)
        plan["budget_seconds"] = self.service.settings.task_timeout
        action_hash = plan_hash(task, plan)
        def update(t):
            t["scene"].update(plan=plan, pending_approval="execution_plan", approved_plan_hash=None)
            t.update(approval_hash=action_hash, approved_hash=None)
        self.store.mutate("task", task["id"], task["workspace"], update)
        return {"plan": plan, "approval_hash": action_hash, "requires_confirmation": True}

    def command(self, key):
        self.authorized(None if key == "prepare" else key)
        def reserve(scene):
            scene.setdefault("commands", {}).setdefault(key, {"command_id": uid("cmd"), "status": "not_sent", "queried": False})
        scene = self.save(reserve)
        return scene["commands"][key]

    def save_receipt(self, key, result, queried=False):
        def update(scene):
            command = scene["commands"][key]
            command.update(receipt=result, status=result["status"], queried=queried, updated_at=now())
            scene["assessment"] = None
            if key == "prepare" and result.get("run_id"):
                scene["run_id"] = result["run_id"]
                if result.get("observed_command_id"):
                    scene["observed_command_id"] = result["observed_command_id"]
        self.save(update)

    def prepare_scene(self):
        task = self.authorized()
        command = self.command("prepare")
        if command["status"] == "applied":
            return command["receipt"]
        if command["status"] in ("unknown", "pending"):
            raise PermissionError("operation_status_must_be_reconciled")
        req, plan = task["request"]["scene"], task["scene"]["plan"]
        self.save_receipt("prepare", {"command_id": command["command_id"], "status": "pending"})
        result = self.client.request("POST", "/scene/runs", body={"environment_id": req["environment_id"], "scenario": req["scenario"],
                     "target": req["target"], "config_hash": plan["config_hash"], "command_id": command["command_id"]}, command_id=command["command_id"])
        self.save_receipt("prepare", result)
        return result

    def inject_fixture_event(self, fixture_id):
        task = self.authorized(fixture_id)
        if task["scene"]["configuration"]["spec"]["read_only"]:
            raise PermissionError("industrial_adapter_is_read_only")
        if not task["scene"].get("run_id"):
            raise ValueError("prepare_scene_required")
        command = self.command(fixture_id)
        if command["status"] == "applied":
            return command["receipt"]
        if command["status"] in ("unknown", "pending"):
            # Even after an unknown query, never infer the action was not applied.
            raise PermissionError("operation_status_must_be_reconciled")
        self.save_receipt(fixture_id, {"command_id": command["command_id"], "status": "pending"})
        result = self.client.request("POST", f"/scene/runs/{task['scene']['run_id']}/events",
                    body={"fixture_id": fixture_id, "command_id": command["command_id"]}, command_id=command["command_id"])
        self.save_receipt(fixture_id, result)
        self.save(lambda s: s.update(assessment=None, events_scanned=False))
        return result

    def get_action_receipt(self, fixture_id="registered_user_nearby"):
        task = self.authorized()
        scene = task["scene"]
        if fixture_id == "observed_job":
            command_id = scene.get("observed_command_id")
            if not command_id:
                raise ValueError("observed_job_not_available")
            result = self.client.request("GET", "/scene/operations/" + command_id)
            self.save(lambda s: s.update(observed_receipt=result, assessment=None))
            return result
        command = scene.get("commands", {}).get(fixture_id)
        if not command:
            raise ValueError("command_not_issued")
        result = self.client.request("GET", "/scene/operations/" + command["command_id"])
        self.save_receipt(fixture_id, result, queried=True)
        return result

    def collect_scene_events(self, after=0, limit=100):
        task = self.authorized()
        scene = task["scene"]
        if not scene.get("run_id"):
            raise ValueError("prepare_scene_required")
        # A caller can replay earlier evidence, but cannot skip unseen sequences.
        if after > scene.get("event_cursor", 0):
            raise PermissionError("cannot_skip_unseen_events")
        result = self.client.request("GET", f"/scene/runs/{scene['run_id']}/events", params={"after": after, "limit": limit})
        seen = copy.deepcopy(scene.get("events", {}))
        conflicts = list(scene.get("protocol_conflicts", []))
        for raw in result["events"]:
            event = SceneEvent.model_validate(raw).model_dump()
            if event["scenario_run_id"] != scene["run_id"]:
                raise PermissionError("event_outside_task_run")
            old = seen.get(event["event_id"])
            if old and old != event:
                conflict = {"event_id": event["event_id"], "original": old, "conflicting": event}
                if conflict not in conflicts:
                    conflicts.append(conflict)
                continue
            seen[event["event_id"]] = event
        sequences = sorted({e["sequence"] for e in seen.values()})
        contiguous = sequences == list(range(1, result["watermark"] + 1))
        complete = result["stream_complete"] and contiguous and not conflicts
        self.save(lambda s: s.update(events=seen, event_cursor=max(s.get("event_cursor", 0), result["through"]),
                                    events_scanned=True, stream_complete=complete,
                                    protocol_conflicts=conflicts,
                                    assessment=None))
        return {**result, "stream_complete":complete, "protocol_conflicts": conflicts, "unique_events": len(seen), "duplicates_ignored": len(scene.get("events", {})) + len(result["events"]) - len(seen)}

    def verify_event_contract(self):
        task = self.authorized()
        scene = task["scene"]
        keys = scene["plan"]["fixture_ids"]
        if scene["configuration"]["spec"]["read_only"]:
            receipt = scene.get("observed_receipt")
        else:
            receipt = scene.get("commands", {}).get(keys[-1], {}).get("receipt") if keys else None
        result = assess(scene["configuration"]["spec"], list(scene.get("events", {}).values()), receipt, scene.get("stream_complete", False))
        if not scene.get("events_scanned"):
            result["verdict"] = "INCONCLUSIVE"
            result["missing_evidence"].append("尚未采集事件")
        if scene.get("protocol_conflicts"):
            result["verdict"] = "INCONCLUSIVE"
            result["missing_evidence"].append("同一事件ID存在冲突，须从来源核对原始事件")
            result["protocol_conflicts"] = scene["protocol_conflicts"]
        self.save(lambda s: s.update(assessment=result))
        return result

    def prepare_issue(self, title, body):
        task = self.task()
        if not task["scene"].get("assessment"):
            raise ValueError("assessment_required_before_issue")
        if task.get("draft") and task.get("approved_hash"):
            raise PermissionError("approved_issue_is_locked")
        body = (body[:2000] + "\n\n自动附加的权威核验快照：\n" + __import__("json").dumps(task["scene"]["assessment"], ensure_ascii=False, indent=2))[:12000]
        draft = {"title": title, "body": body}
        action_hash = digest({"task_id": task["id"], "workspace": task["workspace"], "draft": draft})
        def change(t):
            t.update(draft=draft, approval_hash=action_hash, approved_hash=None)
            t["scene"]["pending_approval"] = "issue"
        self.store.mutate("task", task["id"], task["workspace"], change)
        return {"draft": draft, "approval_hash": action_hash, "requires_confirmation": True}

    def create_issue(self):
        if self.task()["scene"].get("pending_approval") != "issue":
            raise PermissionError("issue_approval_required")
        return self.service.submit_record()
