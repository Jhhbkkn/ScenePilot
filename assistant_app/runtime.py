from __future__ import annotations

import asyncio
import html
import json
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path

from assistant_app.capabilities import Registry
from assistant_app.gateway import Gateway
from assistant_app.models import Task, TaskRequest, digest, now, uid
from assistant_app.planner import Step, model_session, offline_plan
from assistant_app.store import Conflict, Store
from assistant_app.tools import ToolService

TERMINAL = {"completed", "failed", "cancelled"}
IDLE = {"waiting_input", "waiting_approval", "interrupted"}


def redact(value):
    if isinstance(value, dict):
        return {k: "[REDACTED]" if re.search(r"api.?key|password|secret|authorization|access.?token", k, re.I) else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return re.sub(r"\bsk-[A-Za-z0-9_-]{10,}", "[REDACTED]", value)[:16000]
    return value


def error_message(exc):
    if isinstance(exc, BaseExceptionGroup):
        return "; ".join(error_message(child) for child in exc.exceptions)
    return str(exc) or type(exc).__name__


class TaskManager:
    def __init__(self, store: Store, settings):
        self.store, self.settings = store, settings
        self.registry = Registry(settings.config_dir)
        self.running = {}
        self.semaphore = asyncio.Semaphore(settings.concurrency)
        self.model_lock = asyncio.Lock()
        self.closing = False

    def get(self, id, workspace):
        return Task.model_validate(self.store.get("task", id, workspace))

    def update(self, id, workspace, **updates):
        return Task.model_validate(self.store.mutate("task", id, workspace, lambda task: task.update(updates)))

    def event(self, task, kind, **data):
        return self.store.event(task.id, task.workspace, kind, **redact(data))

    def create(self, workspace, request: TaskRequest, key=None):
        if len(self.running) >= self.settings.queue_limit:
            raise Conflict("任务队列已满")
        config_id = request.agent
        if request.scene and config_id == "general":
            config_id = "scene_general"
        if request.scene and config_id != "scene_general":
            raise ValueError("完整场景任务请选择 scene_general，三个场景专长由主助手按阶段组织")
        if not request.scene and config_id.startswith("scene_"):
            raise ValueError("场景助手需要 scene 配置；通用资料任务请选择通用助手或资料/分析/执行助手")
        config = self.registry.runtime_snapshot(config_id)
        snapshots = {}
        for id in request.asset_ids:
            asset = self.store.get("asset", id, workspace)
            if asset["status"] != "ready":
                raise ValueError("不能使用解析失败的资料")
            if asset["kind"] not in config["allowed_asset_kinds"]:
                raise PermissionError("asset_kind_not_allowed_by_agent")
            snapshots[id] = asset
        from assistant_app.scene.runtime import initial_state
        task = Task(workspace=workspace, request=request, config=config, snapshots=snapshots,
                    scene=initial_state() if request.scene else None)
        value, created = self.store.create_task(task.model_dump(), key)
        task = Task.model_validate(value)
        if created:
            self.event(task, "task_created", mode=request.mode, transport=request.transport, config_version=config["version"],
                       assets={a: {"version": s["version"], "hash": s["content_hash"]} for a, s in snapshots.items()})
            self.schedule(task.id, workspace)
        return task

    def schedule(self, id, workspace):
        if self.closing or id in self.running:
            return
        future = asyncio.create_task(self._execute(id, workspace), name=id)
        self.running[id] = future
        def done(f):
            self.running.pop(id, None)
            # A user can confirm while the previous stdio connection is still closing.
            if not self.closing and self.get(id, workspace).status == "queued":
                self.schedule(id, workspace)
        future.add_done_callback(done)

    def confirm(self, id, workspace, action_hash):
        if self.get(id, workspace).scene is not None:
            from assistant_app.scene.runtime import confirm
            return confirm(self, id, workspace, action_hash)
        def approve(task):
            if task["status"] != "waiting_approval" or action_hash != task.get("approval_hash"):
                raise Conflict("草稿已改变或当前不等待确认")
            task.update(approved_hash=action_hash, status="queued", error=None)
        task = Task.model_validate(self.store.mutate("task", id, workspace, approve))
        self.event(task, "user_approved", approval_hash=action_hash)
        self.schedule(id, workspace)
        return task

    def edit_draft(self, id, workspace, draft):
        def update(task):
            if task["status"] != "waiting_approval":
                raise Conflict("当前不等待确认")
            if task.get("scene") and task["scene"].get("pending_approval") != "issue":
                raise Conflict("请使用场景计划编辑接口")
            task.update(draft=draft, approval_hash=digest({"task_id": id, "workspace": workspace, "draft": draft}), approved_hash=None)
        task = Task.model_validate(self.store.mutate("task", id, workspace, update))
        self.event(task, "draft_changed", approval_hash=task.approval_hash)
        return task

    def supplement(self, id, workspace, answer, options):
        def update(task):
            if task["status"] != "waiting_input":
                raise Conflict("当前不等待补充")
            task["request"]["goal"] += "\n用户补充：" + answer
            task["request"]["options"].update(options)
            task.update(status="queued", plan=None, error=None)
        task = Task.model_validate(self.store.mutate("task", id, workspace, update))
        self.event(task, "user_supplemented", answer=answer)
        self.schedule(id, workspace)
        return task

    def resume(self, id, workspace):
        task = self.get(id, workspace)
        if task.status not in ("interrupted", "failed"):
            raise Conflict("只能恢复失败或中断的任务")
        task = self.update(id, workspace, status="queued", error=None)
        self.event(task, "task_resumed", cursor=task.cursor)
        self.schedule(id, workspace)
        return task

    async def cancel(self, id, workspace):
        task = self.get(id, workspace)
        if task.status in TERMINAL:
            raise Conflict("任务已结束")
        self.update(id, workspace, status="cancelled")
        if id in self.running:
            future = self.running[id]
            future.cancel()
            await asyncio.gather(future, return_exceptions=True)
        task = self.get(id, workspace)
        self.event(task, "task_cancelled")
        return task

    async def close(self):
        self.closing = True
        futures = list(self.running.values())
        for f in futures:
            f.cancel()
        await asyncio.gather(*futures, return_exceptions=True)

    async def _execute(self, id, workspace):
        task = self.get(id, workspace)
        try:
            async with self.semaphore:
                if self.get(id, workspace).status == "cancelled":
                    return
                self.update(id, workspace, status="running", error=None)
                async with asyncio.timeout(self.settings.task_timeout):
                    await self.run(id, workspace)
        except asyncio.CancelledError:
            task = self.get(id, workspace)
            if task.status in ("queued", "running"):
                self.update(id, workspace, status="interrupted", error="执行中断，可恢复")
            raise
        except Exception as exc:
            message = f"任务超过 {self.settings.task_timeout:g} 秒，已保存检查点，可恢复" if isinstance(exc, TimeoutError) and not str(exc) else error_message(exc)
            task = self.update(id, workspace, status="failed", error=str(redact(message))[:2000])
            self.event(task, "task_failed", error=message, error_type=type(exc).__name__, cursor=task.cursor)

    async def run(self, id, workspace):
        task = self.get(id, workspace)
        if task.scene is not None:
            from assistant_app.scene.runtime import SceneEngine
            await SceneEngine(self, id, workspace).run()
            return
        service = ToolService(self.store, self.settings.data_dir, workspace, id, self.settings)
        self.event(task, "run_started", mode=task.request.mode, transport=task.request.transport)
        if task.request.mode == "offline" and task.plan is None:
            plan = offline_plan(task)
            task = self.update(id, workspace, plan=plan.model_dump())
            self.event(task, "plan_created", plan=plan.model_dump(), planner="deterministic_demo")
            if plan.question:
                self.update(id, workspace, status="waiting_input", result=plan.question)
                return
        async with Gateway(service, self.settings, task.request.transport) as gateway:
            if task.request.mode == "model" and task.approved_hash:
                # Approval is an application action, not a suggestion to the planner.
                # Commit exactly the approved draft and deliver its authoritative receipt.
                if not any(o["tool"] == "submit_record" for o in task.outputs):
                    await self.step(task, Step(tool="submit_record", specialist="execution"), gateway)
                    task = self.get(id, workspace)
                receipt = next(o["output"] for o in task.outputs if o["tool"] == "submit_record")
                task = self.update(id, workspace, result=f"已按确认草稿保存业务记录：{task.draft['title']}。\n回执：{receipt['id']}\n\n{task.draft['body']}")
                await self.finish(task)
                return
            if task.request.mode == "offline":
                while task.cursor < len(task.plan.steps):
                    await self.step(task, task.plan.steps[task.cursor], gateway)
                    task = self.get(id, workspace)
                    if task.status != "running":
                        return
            else:
                async with self.model_lock, model_session(task) as decide:
                    for _ in range(task.config["max_steps"] * 3 + 3):
                        task = self.get(id, workspace)
                        context = {"goal": task.request.goal, "options": task.request.options,
                                   "output_contract": task.config["output_contract"],
                                   "assets": [{k: a[k] for k in ("id", "name", "kind", "version", "columns")} for a in task.snapshots.values()],
                                   "skills": [{"name": s["name"], "description": s["description"]} for s in task.config["skill_catalog"].values()],
                                   "tools": service.catalog(), "completed_steps": task.outputs,
                                   "approval_state": {"draft": task.draft, "approved": task.approved_hash is not None},
                                   "remaining_steps": task.config["max_steps"] - task.cursor}
                        self.event(task, "model_requested", step=task.cursor)
                        action = await decide(context)
                        self.event(task, "model_action", action=action.model_dump())
                        allowed_tools = None
                        if action.kind == "delegate":
                            role = action.specialist
                            spec = task.config["specialists"][role]
                            allowed_tools = set(spec["tools"]) & set(task.config["tools"])
                            child_context = {**context, "subtask": action.answer,
                                             "tools": [t for t in context["tools"] if t["name"] in allowed_tools],
                                             "skills": [{"name": s["name"], "description": s["description"]} for name, s in spec["skill_catalog"].items()
                                                        if name in task.config["skill_catalog"]]}
                            self.event(task, "specialist_started", specialist=role, subtask=action.answer)
                            action = await decide(child_context, specialist=role)
                            action.specialist = role
                            self.event(task, "specialist_decided", specialist=role, action=action.model_dump())
                            if action.kind == "delegate":
                                raise ValueError("专长 Agent 不允许嵌套委派")
                            if action.kind == "finish":
                                self.event(task, "specialist_finished", specialist=role, summary=action.answer)
                                # The orchestration context receives the child answer without counting it as tool execution.
                                self.update(id, workspace, outputs=task.outputs + [{"step": task.cursor, "tool": "specialist_summary", "specialist": role, "output": {"answer": action.answer}}])
                                continue
                        if action.kind == "ask":
                            self.update(id, workspace, status="waiting_input", result=action.answer)
                            return
                        if action.kind == "finish":
                            if not any(o["tool"] not in ("read_skill", "specialist_summary", "tool_error") for o in task.outputs):
                                raise ValueError("模型未使用工具，不能声称任务已完成")
                            self.update(id, workspace, result=action.answer)
                            break
                        if not action.tool:
                            raise ValueError("call 缺少工具名")
                        if allowed_tools is not None and action.tool not in allowed_tools:
                            raise PermissionError("specialist_tool_not_allowed")
                        if allowed_tools is not None and action.tool == "read_skill" and action.arguments.get("name") not in spec["skills"]:
                            raise PermissionError("specialist_skill_not_allowed")
                        try:
                            await self.step(task, Step(tool=action.tool, arguments=action.arguments, specialist=action.specialist), gateway)
                        except (ValueError, PermissionError) as exc:
                            current = self.get(id, workspace)
                            self.update(id, workspace, outputs=current.outputs + [{"step":current.cursor, "tool":"tool_error", "specialist":action.specialist,
                                 "output":{"requested_tool":action.tool, "error":str(redact(str(exc))), "instruction":"本次调用未获得成功回执。依据 Schema 修正参数或说明证据不足，不绕过权限。"}}], cursor=current.cursor+1)
                            continue
                        task = self.get(id, workspace)
                        if task.status != "running":
                            return
                    else:
                        raise ValueError("达到任务步数上限，未完成")
        task = self.get(id, workspace)
        await self.finish(task)

    async def step(self, task, step, gateway):
        if task.cursor >= task.config["max_steps"]:
            raise ValueError("达到工具步数上限")
        if step.tool == "prepare_record" and task.cursor + 1 >= task.config["max_steps"]:
            raise ValueError("剩余步数不足以准备并提交草稿，请缩小任务范围")
        if step.tool == "prepare_record" and task.request.mode == "offline" and not task.request.options.get("body"):
            evidence = []
            for out in task.outputs:
                if out["tool"] == "search_documents":
                    evidence += [f"资料 {c['name']} v{c['version']} {c['location']}：{c['quote']}" for c in out["output"]["citations"][:2]]
                elif out["tool"] == "analyze_table":
                    evidence.append("实际统计结果：" + json.dumps(out["output"], ensure_ascii=False))
            if evidence:
                step = step.model_copy(update={"arguments": {**step.arguments, "body": (step.arguments["body"] + "\n\n" + "\n\n".join(evidence))[:12000]}})
        span = uid("span")
        self.event(task, "tool_started", span_id=span, parent_id=task.id, step=task.cursor, specialist=step.specialist, tool=step.tool, arguments=step.arguments)
        started = time.monotonic()
        try:
            result = await gateway.call(step.tool, step.arguments)
        except Exception as exc:
            self.event(task, "tool_failed", span_id=span, tool=step.tool, error=str(exc), duration_ms=round((time.monotonic() - started) * 1000))
            raise
        self.event(task, "tool_finished", span_id=span, tool=step.tool, output=result, duration_ms=round((time.monotonic() - started) * 1000))
        current = self.get(task.id, task.workspace)
        output = {"step": task.cursor, "tool": step.tool, "specialist": step.specialist, "output": result}
        # Only these checkpoint fields change; draft/approval changes made by MCP remain intact.
        self.update(task.id, task.workspace, outputs=current.outputs + [output], cursor=task.cursor + 1,
                    status="waiting_approval" if step.tool == "prepare_record" else "running")

    async def finish(self, task):
        if task.draft and not any(o["tool"] in ("submit_record", "create_issue") for o in task.outputs):
            raise ValueError("草稿尚未获得实际提交回执，不能标记为完成")
        sections = ["# ScenePilot 任务报告", f"模式：{task.request.mode} / 传输：{task.request.transport}", f"目标：{task.request.goal}",
                    f"业务配置：{task.config['name']} / {task.config['version']}"]
        if task.result:
            sections += ["## 助手答复", task.result]
        for out in task.outputs:
            if out["tool"] == "read_skill":
                continue
            sections += [f"## {out['tool']}", "```json\n" + json.dumps(out["output"], ensure_ascii=False, indent=2) + "\n```"]
        sections += ["## 边界", "离线模式为确定性演示；未命中证据不等于业务通过。模型用量不可用时保持未知。"]
        report = "\n\n".join(sections)
        artifact = {"id": uid("artifact"), "workspace": task.workspace, "task_id": task.id, "name": "report.md", "mime": "text/markdown", "content": report, "created_at": now()}
        self.store.put("artifact", artifact)
        # Data-only SVG, with escaped labels and no scripts or external resources.
        groups = next((o["output"].get("groups", []) for o in task.outputs if o["tool"] == "analyze_table"), [])
        artifact_ids = [artifact["id"]]
        if task.scene:
            artifact_ids.extend(task.artifact_ids)
        if groups:
            bars = []
            scale = max(g["count"] for g in groups) or 1
            for i, group in enumerate(groups[:30]):
                label = html.escape(group["group"][:30])
                bars.append(f'<text x="8" y="{i * 30 + 20}">{label}</text><rect x="200" y="{i * 30 + 5}" width="{group["count"] / scale * 360}" height="20" fill="#6366f1"/><text x="570" y="{i * 30 + 20}">{group["count"]}</text>')
            svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="{len(bars) * 30 + 20}" viewBox="0 0 640 {len(bars) * 30 + 20}" role="img" aria-label="分组行数">' + "".join(bars) + "</svg>"
            chart = {**artifact, "id": uid("artifact"), "name": "groups.svg", "mime": "image/svg+xml", "content": svg}
            self.store.put("artifact", chart)
            artifact_ids.append(chart["id"])
        task = self.update(task.id, task.workspace, status="completed", artifact_ids=artifact_ids, result=task.result or "已完成工具链路，报告包含实际结果、来源与统计口径。")
        self.event(task, "task_completed", artifact_ids=artifact_ids, model_usage=None)
