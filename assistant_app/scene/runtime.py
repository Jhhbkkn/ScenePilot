from __future__ import annotations

import asyncio
import copy
import json
import time

from assistant_app.gateway import Gateway
from assistant_app.models import Task, digest, now, uid
from assistant_app.scene.plans import build_plan, plan_hash
from assistant_app.store import Conflict
from assistant_app.tools import TOOL_INPUTS, ToolService


def initial_state():
    return {"plan": None, "pending_approval": None, "approved_plan_hash": None, "commands": {}, "events": {},
            "event_cursor": 0, "events_scanned": False, "assessment": None, "decision_count": 0, "active_subtask": None}


def confirm(manager, id, workspace, action_hash):
    approval_kind = manager.get(id, workspace).scene["pending_approval"]
    def update(task):
        scene = task["scene"]
        if task["status"] != "waiting_approval" or task.get("approval_hash") != action_hash:
            raise Conflict("计划或草稿已改变，当前确认无效")
        if scene["pending_approval"] == "execution_plan":
            if plan_hash(task, scene["plan"]) != action_hash:
                raise Conflict("场景计划确认已失效")
            scene.update(approved_plan_hash=action_hash, pending_approval=None, deadline_epoch=time.time() + scene["plan"]["budget_seconds"])
        elif scene["pending_approval"] == "issue":
            scene["issue_deadline_epoch"] = time.time() + 30
        else:
            raise Conflict("当前没有等待确认的场景操作")
        task.update(approved_hash=action_hash, status="queued", error=None)
    task = Task.model_validate(manager.store.mutate("task", id, workspace, update))
    manager.event(task, "user_approved", approval_kind=approval_kind, approval_hash=action_hash)
    manager.schedule(id, workspace)
    return task


def edit_plan(manager, id, workspace, body):
    def change(task):
        scene = task["scene"]
        if not scene or not scene.get("plan") or task["status"] not in ("waiting_approval", "failed", "interrupted"):
            raise Conflict("当前不能修改场景执行计划")
        if scene.get("pending_approval") == "issue":
            raise Conflict("请先处理当前问题单草稿")
        if scene.get("commands") and body.fixture_ids != scene["plan"]["fixture_ids"]:
            raise Conflict("已开始的任务不能修改事件范围，请新建任务")
        if body.max_tool_steps <= task["cursor"]:
            raise ValueError("工具预算必须大于已消耗步数")
        plan = build_plan(task, scene["configuration"], scene["plan"]["summary"], body.fixture_ids, body.max_tool_steps)
        plan["budget_seconds"] = body.budget_seconds
        scene.update(plan=plan, approved_plan_hash=None, pending_approval="execution_plan")
        task.update(approval_hash=plan_hash(task, plan), approved_hash=None, status="waiting_approval", error=None)
    task = Task.model_validate(manager.store.mutate("task", id, workspace, change))
    manager.event(task, "scene_plan_changed", approval_hash=task.approval_hash)
    return task


class SceneEngine:
    def __init__(self, manager, id, workspace):
        self.manager, self.id, self.workspace = manager, id, workspace
        self.store = manager.store
        self.service = ToolService(self.store, manager.settings.data_dir, workspace, id, manager.settings)

    def task(self):
        return self.manager.get(self.id, self.workspace)

    def scene(self, **values):
        return self.store.mutate("task", self.id, self.workspace, lambda t: t["scene"].update(values))

    def budget(self, tool=False):
        task = self.task()
        plan = task.scene.get("plan")
        limit = plan["max_tool_steps"] if plan else task.request.scene.max_tool_steps
        if tool and task.cursor >= limit:
            raise RuntimeError("场景工具预算已耗尽，检查点已保存；调整计划并重新确认后继续")
        deadline = task.scene.get("issue_deadline_epoch") if task.scene.get("pending_approval") == "issue" else task.scene.get("deadline_epoch")
        if deadline and time.time() > deadline:
            raise TimeoutError("场景授权时间预算已耗尽")
        return limit

    async def call(self, gateway, tool, args, role, subtask_id=None):
        from assistant_app.runtime import redact
        limit = self.budget(tool=True)
        task = self.task()
        if tool == "prepare_issue" and task.cursor + 2 > limit:
            raise RuntimeError("剩余工具预算不足以准备并提交问题单；请调整计划并重新确认")
        # Reserve the step before network I/O. Failures and resume consume the same persistent budget.
        task = self.manager.update(self.id, self.workspace, cursor=task.cursor + 1)
        span, started = uid("span"), time.monotonic()
        self.manager.event(task, "tool_started", span_id=span, parent_id=subtask_id or self.id, step=task.cursor,
                           specialist=role, tool=tool, arguments=args)
        try:
            result = await gateway.call(tool, args)
        except Exception as exc:
            self.manager.event(task, "tool_failed", span_id=span, parent_id=subtask_id or self.id, tool=tool,
                               error=str(exc), duration_ms=round((time.monotonic()-started)*1000))
            raise
        output = {"step": task.cursor, "tool": tool, "specialist": role, "subtask_id": subtask_id, "output": result}
        def checkpoint(t):
            t["outputs"].append(output)
            if result.get("requires_confirmation"):
                t["status"] = "waiting_approval"
        current = Task.model_validate(self.store.mutate("task", self.id, self.workspace, checkpoint))
        self.manager.event(current, "tool_finished", span_id=span, parent_id=subtask_id or self.id, tool=tool,
                           output=redact(result), duration_ms=round((time.monotonic()-started)*1000), remaining_steps=limit-current.cursor)
        return result

    def readiness(self):
        task = self.task()
        config = task.scene.get("configuration")
        if config and not config["ready"]:
            self.manager.update(self.id, self.workspace, status="waiting_input", result="场景前置配置不足：" + "、".join(config["missing"]) + "。请在仿真环境修正配置并补充说明后继续。")
            return False
        return True

    async def run(self):
        task = self.task()
        self.manager.event(task, "run_started", mode=task.request.mode, transport=task.request.transport, scenario=task.request.scene.scenario)
        async with Gateway(self.service, self.manager.settings, task.request.transport) as gateway:
            task = self.task()
            if task.scene.get("pending_approval") == "issue" and task.approved_hash:
                await self.call(gateway, "create_issue", {}, "execution")
                self.scene(pending_approval=None)
                await self.finish()
                return
            if task.request.mode == "offline":
                await self.offline(gateway)
            else:
                from assistant_app.planner import model_session
                async with model_session(task) as decide:
                    await self.model_loop(gateway, decide)

    async def offline(self, gateway):
        """Explicit deterministic baseline, never described as model collaboration."""
        task = self.task()
        if not task.scene.get("plan"):
            await self.call(gateway, "get_scene_config", {}, "knowledge")
            if not self.readiness():
                return
            await self.call(gateway, "propose_scene_plan", {"summary": "核对规则和配置，准备隔离会话，执行批准事件，查询回执并采集证据，确定性核验后交付报告。"}, "knowledge")
            return
        if not task.scene.get("approved_plan_hash"):
            self.manager.update(self.id, self.workspace, status="waiting_approval")
            return
        scene = self.task().scene
        if not scene.get("run_id"):
            command = scene.get("commands", {}).get("prepare")
            if command and command["status"] in ("unknown", "pending"):
                await self.call(gateway, "get_action_receipt", {"fixture_id": "prepare"}, "execution")
            else:
                await self.call(gateway, "prepare_scene", {}, "execution")
        scene = self.task().scene
        if not scene.get("run_id"):
            self.manager.update(self.id, self.workspace, status="waiting_input", result="会话准备状态未知，已保存操作ID；请核对场景服务后继续。")
            return
        if scene["plan"]["read_only"]:
            await self.call(gateway, "get_action_receipt", {"fixture_id": "observed_job"}, "execution")
        else:
            for fixture in scene["plan"]["fixture_ids"]:
                command = self.task().scene.get("commands", {}).get(fixture)
                if not command:
                    await self.call(gateway, "inject_fixture_event", {"fixture_id": fixture}, "execution")
                await self.call(gateway, "get_action_receipt", {"fixture_id": fixture}, "execution")
                command = self.task().scene["commands"][fixture]
                if command["status"] != "applied":
                    break
        await self.call(gateway, "collect_scene_events", {"after": self.task().scene.get("event_cursor", 0)}, "analysis")
        result = await self.call(gateway, "verify_event_contract", {}, "analysis")
        if result["verdict"] == "INCONCLUSIVE":
            # One bounded supplementary collection; no business action is repeated.
            await self.call(gateway, "collect_scene_events", {"after": self.task().scene.get("event_cursor", 0)}, "analysis")
            await self.call(gateway, "verify_event_contract", {}, "analysis")
        if self.task().request.options.get("create_record") and not self.task().draft:
            assessment = self.task().scene["assessment"]
            await self.call(gateway, "prepare_issue", {"title": "ScenePilot 场景核验：" + assessment["verdict"],
                        "body": json.dumps(assessment, ensure_ascii=False, indent=2)[:12000]}, "execution")
            return
        await self.finish()

    def context(self, subtask=None):
        from assistant_app.runtime import redact
        task = self.task()
        scene = task.scene
        config = task.config if subtask is None else task.config["specialists"][subtask["role"]]
        allowed = set(config["tools"]) & set(task.config["tools"])
        contract = decision_contract(task, subtask)
        allowed &= set(contract["tools"])
        catalog = [{k:t[k] for k in ("name", "description", "input_schema")} for t in self.service.catalog() if t["name"] in allowed]
        for tool in catalog:
            if tool["name"] == "get_action_receipt":
                keys = ["observed_job"] if scene.get("observed_command_id") else [k for k,c in scene.get("commands", {}).items() if not c.get("queried") or c["status"] in ("pending", "unknown")]
                keys = keys or list(scene.get("commands", {}))
                tool["input_schema"]["properties"]["fixture_id"] = {"type":"string", "enum":keys}
                tool["input_schema"]["required"] = ["fixture_id"]
            if tool["name"] == "inject_fixture_event":
                fixtures = [f for f in scene["plan"]["fixture_ids"] if f not in scene.get("commands", {})]
                tool["input_schema"]["properties"]["fixture_id"] = {"type":"string", "enum":fixtures}
        return {"goal": task.request.goal, "options": task.request.options, "scene_request": task.request.scene.model_dump(),
                "decision_contract": contract,
                "selected_assets": [{k:a[k] for k in ("id", "name", "version", "content_hash", "kind")} for a in task.snapshots.values()],
                "configuration": scene.get("configuration"), "plan": scene.get("plan"),
                "approval_state": {"plan_approved": bool(scene.get("approved_plan_hash")), "pending": scene.get("pending_approval")},
                "run_id": scene.get("run_id"), "commands": scene.get("commands", {}), "observed_receipt": scene.get("observed_receipt"),
                "event_cursor": scene.get("event_cursor", 0), "events_scanned": scene.get("events_scanned", False),
                "stream_complete": scene.get("stream_complete", False), "assessment": scene.get("assessment"),
                "tools": catalog,
                "skills": [{"name": s["name"], "description": s["description"]} for s in config["skill_catalog"].values()],
                "recent_steps": redact([o if o["tool"] in ("read_skill", "search_documents", "read_asset") else
                                         {"step":o["step"], "tool":o["tool"], "status":o["output"].get("status"), "verdict":o["output"].get("verdict")}
                                         for o in task.outputs[-3:]]),
                "subtasks": [{k: (s[k][:600] if k=="summary" else s[k]) for k in ("id", "role", "status", "summary", "steps")} for s in task.subtasks],
                "subtask": subtask, "planner_feedback": scene.get("planner_feedback"),
                "remaining_tool_steps": (scene.get("plan") or {}).get("max_tool_steps", task.request.scene.max_tool_steps)-task.cursor}

    async def decide(self, decide, subtask=None):
        task = self.task()
        limit = (task.scene.get("plan") or {}).get("max_tool_steps", task.request.scene.max_tool_steps) * 3
        if task.scene["decision_count"] >= limit:
            raise ValueError("场景模型决策预算已耗尽，检查点已保存")
        self.scene(decision_count=task.scene["decision_count"] + 1)
        self.manager.event(task, "model_requested", parent_id=subtask["id"] if subtask else task.id,
                           specialist=subtask["role"] if subtask else "planner")
        action = await decide(self.context(subtask), specialist=subtask["role"] if subtask else None)
        self.manager.event(self.task(), "model_action", parent_id=subtask["id"] if subtask else task.id, action=action.model_dump())
        return action

    def update_subtask(self, id, **values):
        def change(task):
            for sub in task["subtasks"]:
                if sub["id"] == id:
                    sub.update(values, updated_at=now())
        return self.store.mutate("task", self.id, self.workspace, change)

    async def child(self, gateway, decide, role, goal):
        task = self.task()
        active = task.scene.get("active_subtask")
        sub = next((s for s in task.subtasks if s["id"] == active), None)
        if sub is None:
            spec = task.config["specialists"][role]
            sub = {"id": uid("subtask"), "role": role, "goal": goal, "status": "running", "steps": 0, "decisions": 0,
                   "max_steps": min(spec["max_steps"], 8), "deadline_epoch": task.scene.get("deadline_epoch"),
                   "input_evidence": [o["step"] for o in task.outputs[-6:]], "summary": "", "created_at": now()}
            def add(t):
                t["subtasks"].append(sub)
                t["scene"]["active_subtask"] = sub["id"]
            self.store.mutate("task", self.id, self.workspace, add)
            self.manager.event(task, "specialist_started", parent_id=task.id, subtask_id=sub["id"], specialist=role, subtask=goal)
        while sub["decisions"] < sub["max_steps"] * 2 + 2:
            self.budget()
            sub["decisions"] += 1
            self.update_subtask(sub["id"], decisions=sub["decisions"], status="running")
            action = await self.decide(decide, sub)
            contract = decision_contract(self.task(), sub)
            if action.kind not in contract["kinds"]:
                self.scene(planner_feedback="动作不符合当前阶段契约，请依据 decision_contract 选择下一步，不能跳过实际工具取证。")
                continue
            if action.kind == "delegate":
                self.scene(planner_feedback="专长不允许继续委派。请用允许的工具完成目标，或 finish 把已有结果交还主助手。")
                continue
            if action.kind == "finish":
                self.update_subtask(sub["id"], status="completed", summary=action.answer)
                self.scene(active_subtask=None)
                self.manager.event(self.task(), "specialist_finished", parent_id=task.id, subtask_id=sub["id"], specialist=role, summary=action.answer)
                return
            if action.kind == "ask":
                self.update_subtask(sub["id"], status="waiting_input", summary=action.answer)
                self.manager.update(self.id, self.workspace, status="waiting_input", result=action.answer)
                return
            if sub["steps"] >= sub["max_steps"]:
                break
            allowed = set(task.config["specialists"][role]["tools"]) & set(task.config["tools"]) & set(contract["tools"])
            if action.tool not in allowed:
                self.scene(planner_feedback=f"动作未执行：当前角色 {role} 只能使用 {sorted(allowed)}。请依据工具 Schema 修正；若目标超出能力，finish 把证据交还主助手，不要调用未列出的工具。")
                continue
            if action.tool == "read_skill" and action.arguments.get("name") not in task.config["specialists"][role]["skills"]:
                raise PermissionError("specialist_skill_not_allowed")
            sub["steps"] += 1
            self.update_subtask(sub["id"], steps=sub["steps"])
            try:
                await self.call(gateway, action.tool, action.arguments, role, sub["id"])
                self.scene(planner_feedback=None)
            except (PermissionError, ValueError) as exc:
                self.scene(planner_feedback="工具拒绝或参数错误，动作未获成功回执。依据当前状态与 Schema 修正，不得扩大授权或盲目重发：" + str(exc)[:1200])
                continue
            if self.task().status != "running":
                self.update_subtask(sub["id"], status=self.task().status)
                return
        self.update_subtask(sub["id"], status="budget_exhausted", summary="子任务局部预算已用完，请根据已有证据继续分派；父任务预算不重置。")
        self.scene(active_subtask=None)

    async def model_loop(self, gateway, decide):
        while True:
            self.budget()
            task = self.task()
            active = next((s for s in task.subtasks if s["id"] == task.scene.get("active_subtask")), None)
            if active:
                await self.child(gateway, decide, active["role"], active["goal"])
                if self.task().status != "running":
                    return
                continue
            action = await self.decide(decide)
            contract = decision_contract(self.task())
            if action.kind not in contract["kinds"] or (action.kind == "delegate" and action.specialist not in contract["roles"]):
                self.scene(planner_feedback="动作不符合当前阶段，请依据 decision_contract 提出计划、执行或核验，不能跳过阶段。")
                continue
            if action.kind == "ask":
                self.manager.update(self.id, self.workspace, status="waiting_input", result=action.answer)
                return
            if action.kind == "delegate":
                await self.child(gateway, decide, action.specialist, action.answer)
            elif action.kind == "finish":
                reason = self.finish_blocker()
                if reason:
                    self.scene(planner_feedback=reason)
                    continue
                self.manager.update(self.id, self.workspace, result=action.answer)
                await self.finish()
                return
            else:
                if action.tool not in task.config["tools"] or action.tool not in contract["tools"]:
                    self.scene(planner_feedback="工具未执行：只允许使用上下文 tools 列表。")
                    continue
                try:
                    await self.call(gateway, action.tool, action.arguments, "planner")
                    self.scene(planner_feedback=None)
                except (PermissionError, ValueError) as exc:
                    self.scene(planner_feedback="工具未返回成功回执，请核对 Schema 和当前授权，修正或查询实际状态：" + str(exc)[:1200])
                    continue
            if self.task().status != "running":
                return
            if not self.readiness():
                return

    def finish_blocker(self):
        task, scene = self.task(), self.task().scene
        if not scene.get("approved_plan_hash"):
            return "尚未提出并确认执行计划，请调用propose_scene_plan。"
        if not scene.get("run_id"):
            return "尚未准备实际场景会话。"
        if not scene.get("events_scanned") or not scene.get("assessment"):
            return "请先采集场景事件并调用verify_event_contract。"
        if scene["plan"]["read_only"] and not scene.get("observed_receipt"):
            return "请先查询只读工位任务的权威回执。"
        if not scene["plan"]["read_only"]:
            commands = scene.get("commands", {})
            blocked = any(c["status"] in ("rejected", "pending", "unknown") and c.get("queried") for k,c in commands.items() if k != "prepare")
            if not blocked and any(f not in commands or not commands[f].get("queried") for f in scene["plan"]["fixture_ids"]):
                return "批准的事件尚未完成执行与回执核对。"
        if task.draft and not any(o["tool"] == "create_issue" for o in task.outputs):
            return "问题单尚未取得确认后的实际提交回执。"
        if task.request.options.get("create_record") and not task.draft:
            return "用户要求问题单，请先 prepare_issue 等待单独确认。"
        return None

    async def finish(self):
        reason = self.finish_blocker()
        if reason:
            raise ValueError(reason)
        task = self.task()
        assessment = task.scene["assessment"]
        result = task.result or f"场景核验已完成，业务结论：{assessment['verdict']}。证据事件 {len(assessment['evidence_ids'])} 条；时间依据为仿真业务时钟。"
        self.manager.update(self.id, self.workspace, result=result)
        task = self.task()
        timeline = {"id": uid("artifact"), "workspace": self.workspace, "task_id": self.id, "created_at": now(),
                    "name": "scene-evidence.json", "mime": "application/json", "content": json.dumps({"plan": task.scene["plan"],
                    "assessment": assessment, "events": sorted(task.scene["events"].values(), key=lambda e:e["sequence"]),
                    "commands": task.scene["commands"], "subtasks": task.subtasks}, ensure_ascii=False, indent=2)}
        self.store.put("artifact", timeline)
        self.manager.update(self.id, self.workspace, artifact_ids=task.artifact_ids + [timeline["id"]])
        await self.manager.finish(self.task())


def decision_contract(task, subtask=None):
    """Observable execution prerequisites constrain choices; the model still selects actions and arguments."""
    s = task.scene
    config_ready = bool(s.get("configuration", {}).get("ready"))
    commands = s.get("commands", {})
    plan = s.get("plan") or {}
    readonly = plan.get("read_only", task.request.scene.scenario == "industrial")
    blocked = any(c.get("queried") and c["status"] in ("rejected", "pending", "unknown") for k,c in commands.items() if k != "prepare")
    executed = bool(s.get("run_id")) and (bool(s.get("observed_receipt")) if readonly else
               blocked or all(f in commands and commands[f].get("queried") for f in plan.get("fixture_ids", task.request.scene.fixture_ids)))
    if subtask:
        role = subtask["role"]
        if role == "knowledge":
            if config_ready and not task.snapshots:
                return {"phase":"rules", "kinds":["finish"], "tools":[], "roles":[], "requirement":"已有完整配置与规则，现在 finish 把完成标准交还主助手，不重复查询。"}
            return {"phase":"rules", "kinds":["call", "finish", "ask"] if config_ready else ["call", "ask"],
                    "tools":["get_scene_config", "read_skill", "search_documents", "read_asset"], "roles":[],
                    "requirement":"配置就绪后 finish 将规则与完成标准交还主助手；不能提出执行计划。"}
        if role == "execution":
            if executed:
                return {"phase":"execution", "kinds":["finish"], "tools":[], "roles":[], "requirement":"已取得全部所需回执，现在 finish 向主助手交接。pending/unknown 交给诊断核验，不向用户追问，不再重复工具。"}
            if not s.get("run_id"):
                tools = ["get_action_receipt"] if commands.get("prepare", {}).get("status") in ("pending", "unknown") else ["prepare_scene"]
            elif readonly:
                tools = ["get_action_receipt"]
            else:
                tools = ["get_action_receipt"]
                if any(f not in commands for f in plan["fixture_ids"]):
                    tools.append("inject_fixture_event")
            return {"phase":"execution", "kinds":["call"],
                    "tools":tools,
                    "roles":[], "requirement":"按批准范围执行；unknown/pending 先查询；每个动作查回执后 finish。"}
        if s.get("assessment"):
            tools = ["collect_scene_events", "get_action_receipt"] if s["assessment"]["verdict"] == "INCONCLUSIVE" and subtask["steps"] < 4 else []
        else:
            tools = ["verify_event_contract"] if s.get("events_scanned") else ["collect_scene_events"]
        return {"phase":"verification", "kinds":["call", "finish"] if s.get("assessment") and tools else ["finish"] if s.get("assessment") else ["call"],
                "tools":tools, "roles":[],
                "requirement":"先采集实际事件，再调用 verify_event_contract；已有确定性核验结果后 finish。"}
    if not config_ready:
        return {"phase":"rules", "kinds":["delegate", "call", "ask"], "roles":["knowledge"], "tools":["get_scene_config", "read_skill", "search_documents", "read_asset"], "requirement":"先核对前置配置。"}
    if not s.get("approved_plan_hash"):
        return {"phase":"proposal", "kinds":["call"], "roles":[], "tools":["propose_scene_plan"], "requirement":"配置已就绪，现在主助手直接调用 propose_scene_plan(summary=中文字符串)，应用暂停等待确认。"}
    if not executed:
        return {"phase":"execution", "kinds":["delegate", "call"], "roles":["execution"], "tools":["prepare_scene", "get_action_receipt"] + ([] if readonly else ["inject_fixture_event"]), "requirement":"执行已确认范围并查询回执，未知状态不能重复触发。"}
    if not s.get("assessment"):
        return {"phase":"verification", "kinds":["delegate", "call"], "roles":["analysis"], "tools":["collect_scene_events", "verify_event_contract", "get_action_receipt"], "requirement":"执行已有回执，委派 analysis 采集和核验实际证据。"}
    if task.request.options.get("create_record") and not task.draft:
        return {"phase":"issue", "kinds":["call"], "roles":[], "tools":["prepare_issue"], "requirement":"用户要求问题单，依据 assessment 准备草稿，应用另行等待确认。"}
    return {"phase":"delivery", "kinds":["finish"], "roles":[], "tools":[], "requirement":"使用 assessment 的实际判定交付，不再执行或编造事件。"}
