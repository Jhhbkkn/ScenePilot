from __future__ import annotations

import asyncio
import hmac
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from assistant_app import __version__
from assistant_app.assets import Assets, MAX_BYTES
from assistant_app.config import ROOT, Settings
from assistant_app.models import Approval, BadCaseInput, Draft, HABadCaseInput, ReviewInput, Supplement, TaskRequest, digest, now, uid
from assistant_app.runtime import TaskManager, redact
from assistant_app.store import Conflict, Store
from assistant_app.scene.contracts import EnvironmentInput, ReadyInput, ScenePlanEdit, scene_spec
from assistant_app.scene.client import SceneClient


class InstanceLock:
    """Prevent a second API worker from interrupting an active instance's tasks."""
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(path, "a+b")
        if self.file.tell() == 0:
            self.file.write(b"0")
            self.file.flush()
        self.file.seek(0)
        try:
            if __import__("os").name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError("同一数据目录只允许一个 API 实例，使用 --workers 1")

    def close(self):
        self.file.close()


def public_task(task):
    value = task.model_dump() if hasattr(task, "model_dump") else dict(task)
    value["snapshots"] = {id: Assets.public(a) for id, a in value["snapshots"].items()}
    config = value["config"]
    value["config"] = {k: config[k] for k in ("id", "name", "version", "skills", "tools", "max_steps")}
    return redact(value)


def create_app(settings: Settings | None = None):
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app):
        lock = InstanceLock(settings.data_dir / "api.lock")
        try:
            app.state.store = Store(settings.db)
            app.state.store.interrupt_running()
            app.state.manager = TaskManager(app.state.store, settings)
            app.state.assets = Assets(app.state.store, settings.data_dir / "assets")
            app.state.jobs = set()
            app.state.evaluation_jobs = {}
            yield
            for job in app.state.jobs:
                job.cancel()
            await asyncio.gather(*app.state.jobs, return_exceptions=True)
            await app.state.manager.close()
        finally:
            lock.close()

    app = FastAPI(title="ScenePilot · 智能交互任务执行与诊断系统", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.get("/api/scenes")
    async def scene_catalog():
        return {"scenarios": [scene_spec("welcome"), scene_spec("industrial")],
                "conditions": EnvironmentInput.model_json_schema()["properties"]["condition"]["enum"],
                "data_origin": "synthetic_simulator"}

    @app.post("/api/scene-environments", status_code=201)
    async def scene_environment(body: EnvironmentInput, request: Request):
        value = await asyncio.to_thread(SceneClient(settings, request.state.workspace, "operator").create_environment, body.condition)
        request.app.state.store.put("scene_environment", {"id": value["environment_id"], "workspace": request.state.workspace,
                                      "created_at": now(), "condition": body.condition})
        return value

    @app.put("/api/scene-environments/{id}/readiness")
    async def scene_ready(id: str, body: ReadyInput, request: Request):
        request.app.state.store.get("scene_environment", id, request.state.workspace)
        client = SceneClient(settings, request.state.workspace, "operator")
        return await asyncio.to_thread(client.request, "PUT", f"/admin/environments/{id}/readiness", body=body.model_dump(), admin=True)

    @app.put("/api/tasks/{id}/scene-plan")
    async def scene_plan(id: str, body: ScenePlanEdit, request: Request):
        from assistant_app.scene.runtime import edit_plan
        return public_task(edit_plan(request.app.state.manager, id, request.state.workspace, body))

    @app.middleware("http")
    async def guard(request, call_next):
        if request.url.path.startswith("/api/"):
            if settings.token and not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {settings.token}"):
                return JSONResponse({"detail": "需要有效的 Bearer Token"}, status_code=401)
            workspace = request.headers.get("x-workspace", "default")
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", workspace):
                return JSONResponse({"detail": "无效工作空间标识"}, status_code=422)
            request.state.workspace = workspace
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                origin = request.headers.get("origin")
                if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
                    return JSONResponse({"detail": "拒绝跨站写入"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'"
        return response

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({"detail": "资源不存在或不属于当前工作空间"}, status_code=404)

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(PermissionError)
    async def denied(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"detail": str(redact(str(exc)))}, status_code=422)

    @app.get("/health")
    async def health():
        return {"status": "ok", "version": __version__, "model_usage": "unknown_until_provider_reports"}

    @app.get("/api/configs")
    async def configs(request: Request):
        from assistant_app.embeddings import configuration
        from assistant_app.model_support import model_identity
        return {"agents": request.app.state.manager.registry.agents(), "shell_enabled": False, "web_browsing_enabled": False,
                "mode_note": "offline 为确定性演示；model 使用 fast-agent 真实模型，MCP 由应用受控执行。",
                "retrieval": configuration(), "model": model_identity()}

    @app.get("/api/assets/{id}/source")
    async def source(id: str, request: Request):
        asset = request.app.state.store.get("asset", id, request.state.workspace)
        # Only the server-generated UUID file name is used as a path.
        path = (settings.data_dir / "assets" / asset["file"]).resolve()
        if path.parent != (settings.data_dir / "assets").resolve():
            raise PermissionError("source_path_invalid")
        return FileResponse(path, filename=asset["name"], media_type="application/octet-stream")

    @app.post("/api/assets", status_code=201)
    async def upload(request: Request, file: UploadFile = File(...)):
        content = await file.read(MAX_BYTES + 1)
        value = await asyncio.to_thread(request.app.state.assets.import_file, request.state.workspace, file.filename or "upload.txt", content)
        return Assets.public(value)

    @app.get("/api/assets")
    async def assets(request: Request):
        return [Assets.public(a) for a in request.app.state.store.list("asset", request.state.workspace)]

    @app.get("/api/assets/{id}")
    async def asset(id: str, request: Request):
        value = request.app.state.store.get("asset", id, request.state.workspace)
        return {**Assets.public(value), "chunks": value["chunks"][:20], "sample_rows": value["rows"][:20]}

    @app.post("/api/tasks", status_code=202)
    async def create(body: TaskRequest, request: Request, idempotency_key: str | None = Header(default=None)):
        if idempotency_key and len(idempotency_key) > 160:
            raise ValueError("Idempotency-Key 过长")
        return public_task(request.app.state.manager.create(request.state.workspace, body, idempotency_key))

    @app.get("/api/tasks")
    async def tasks(request: Request):
        return [public_task(t) for t in request.app.state.store.list("task", request.state.workspace, 100)]

    @app.get("/api/tasks/{id}")
    async def task(id: str, request: Request):
        return public_task(request.app.state.manager.get(id, request.state.workspace))

    @app.get("/api/tasks/{id}/events")
    async def events(id: str, request: Request, after: int = 0):
        request.app.state.manager.get(id, request.state.workspace)
        return request.app.state.store.events(id, request.state.workspace, max(0, after))

    @app.get("/api/tasks/{id}/stream")
    async def stream(id: str, request: Request, after: int = 0):
        manager = request.app.state.manager
        manager.get(id, request.state.workspace)

        async def feed():
            cursor = max(0, after)
            for _ in range(600):
                if await request.is_disconnected():
                    return
                for event in manager.store.events(id, request.state.workspace, cursor):
                    cursor = event["seq"]
                    yield f"id: {cursor}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                status = manager.get(id, request.state.workspace).status
                if status not in ("queued", "running"):
                    yield f"event: status\ndata: {json.dumps({'status': status})}\n\n"
                    return
                yield ": heartbeat\n\n"
                await asyncio.sleep(0.5)
        return StreamingResponse(feed(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.post("/api/tasks/{id}/approve")
    async def approve(id: str, body: Approval, request: Request):
        return public_task(request.app.state.manager.confirm(id, request.state.workspace, body.approval_hash))

    @app.put("/api/tasks/{id}/draft")
    async def draft(id: str, body: Draft, request: Request):
        return public_task(request.app.state.manager.edit_draft(id, request.state.workspace, body.model_dump()))

    @app.post("/api/tasks/{id}/input")
    async def supplement(id: str, body: Supplement, request: Request):
        return public_task(request.app.state.manager.supplement(id, request.state.workspace, body.answer, body.options))

    @app.post("/api/tasks/{id}/resume")
    async def resume(id: str, request: Request):
        return public_task(request.app.state.manager.resume(id, request.state.workspace))

    @app.post("/api/tasks/{id}/cancel")
    async def cancel(id: str, request: Request):
        return public_task(await request.app.state.manager.cancel(id, request.state.workspace))

    @app.get("/api/artifacts/{id}")
    async def artifact(id: str, request: Request):
        value = request.app.state.store.get("artifact", id, request.state.workspace)
        return Response(value["content"], media_type=value["mime"], headers={"Content-Disposition": f'attachment; filename="{value["name"]}"'})

    @app.get("/api/business/records")
    async def records(request: Request):
        return request.app.state.store.list("record", request.state.workspace)

    @app.post("/api/business/tasks/{id}/submit")
    async def business_submit(id: str, request: Request):
        # Same approval-bound service as the MCP tool; cannot bypass the state machine.
        return request.app.state.store.approved_write(id, request.state.workspace)

    @app.post("/api/bad-cases", status_code=201)
    async def bad_case(body: BadCaseInput, request: Request):
        task = request.app.state.manager.get(body.task_id, request.state.workspace)
        edited = any(e["kind"] == "draft_changed" for e in request.app.state.store.events(task.id, request.state.workspace))
        case = {"id": uid("case"), "workspace": request.state.workspace, "created_at": now(), "status": "candidate", "revision": 0,
                "origin_task": task.id, "note": body.note, "request": task.request.model_dump(), "snapshots": task.snapshots,
                "approve": task.approved_hash is not None,
                "change_draft": task.draft if edited else None,
                "config": task.config, "expected": None, "history": []}
        if task.request.scene:
            scene_request = task.request.scene
            plan = task.scene.get("plan") or {}
            if plan:
                case["request"]["scene"]["max_tool_steps"] = plan["max_tool_steps"]
                if not plan["read_only"]:
                    case["request"]["scene"]["fixture_ids"] = plan["fixture_ids"]
            try:
                control = request.app.state.store.get("scene_environment", scene_request.environment_id, request.state.workspace)
                condition = control["condition"]
            except KeyError:
                if scene_request.environment_id != "default":
                    raise ValueError("该任务未保存仿真环境初态，无法生成可复现的场景回归样例")
                condition = "normal"
            case["scene_control"] = {"condition": condition, "scenario": scene_request.scenario,
                                     "duplicate": "duplicate_user_nearby" in case["request"]["scene"]["fixture_ids"],
                                     "budget_seconds": plan.get("budget_seconds", settings.task_timeout), "issue": bool(task.request.options.get("create_record"))}
        request.app.state.store.put("bad_case", case)
        return {k: v for k, v in case.items() if k not in ("snapshots", "config")}

    @app.get("/api/bad-cases")
    async def bad_cases(request: Request):
        return [{k: v for k, v in case.items() if k not in ("snapshots", "config")} for case in request.app.state.store.list("bad_case", request.state.workspace)]

    @app.post("/api/bad-cases/{id}/review")
    async def review(id: str, body: ReviewInput, request: Request):
        from assistant_app.evaluation import validate_expected
        validate_expected(body.expected)

        def update(case):
            if case.get("origin") == "ha_assist":
                from assistant_app.ha_assist.evaluation import validate_case
                validate_case({"input": case["input"], "expected": body.expected})
            case["history"].append({"at": now(), "expected": case.get("expected"), "revision": case["revision"]})
            case.update(expected=body.expected, status="approved", review_note=body.note)
        value = request.app.state.store.mutate("bad_case", id, request.state.workspace, update)
        return {k: v for k, v in value.items() if k not in ("snapshots", "config")}

    @app.post("/api/ha-assist/bad-cases", status_code=201)
    async def ha_bad_case(body: HABadCaseInput, request: Request):
        from assistant_app.ha_assist.evaluation import capture_bad_case
        return capture_bad_case(request.app.state.store, request.state.workspace,
                                body.report_id, body.case_id, body.note)

    @app.get("/api/ha-assist/config")
    async def ha_config():
        from assistant_app.ha_assist.evaluation import settings_from_env
        value = settings_from_env()
        return {k: v for k, v in value.items() if k != "token"} | {"configured": bool(value["token"]),
                "scope": "独立HA软件实体：书房灯、卧室灯；文本Conversation API"}

    @app.post("/api/evaluations", status_code=202)
    async def evaluate(request: Request):
        from assistant_app.evaluation import start_evaluation
        if len(request.app.state.jobs) >= 1:
            raise Conflict("已有评测在运行，请等待当前评测结束")
        body = await request.json()
        if body.get("suite") in ("ha_assist", "ha_assist_bad_cases"):
            from assistant_app.ha_assist.evaluation import start_evaluation as start_ha_evaluation
            value, job = start_ha_evaluation(request.app.state.store, settings, request.state.workspace, body)
        elif body.get("suite") in ("scene", "scene_bad_cases"):
            from assistant_app.scene.evaluation import start_scene_evaluation
            value, job = start_scene_evaluation(request.app.state.store, settings, request.state.workspace, body)
        else:
            value, job = start_evaluation(request.app.state.store, settings, request.state.workspace, body)
        request.app.state.jobs.add(job)
        job.add_done_callback(request.app.state.jobs.discard)
        request.app.state.evaluation_jobs[value["id"]] = job
        job.add_done_callback(lambda done: request.app.state.evaluation_jobs.pop(value["id"], None))
        return value

    @app.post("/api/evaluations/{id}/cancel")
    async def cancel_evaluation(id: str, request: Request):
        report = request.app.state.store.get("evaluation", id, request.state.workspace)
        job = request.app.state.evaluation_jobs.get(id)
        if job is not None:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            current = request.app.state.store.get("evaluation", id, request.state.workspace)
            if current["status"] == "running":
                current = request.app.state.store.mutate("evaluation", id, request.state.workspace,
                    lambda r: r.update(status="interrupted", error="评测在启动前已取消"))
            return current
        return report

    @app.get("/api/evaluations")
    async def evaluations(request: Request):
        return request.app.state.store.list("evaluation", request.state.workspace, 50)

    @app.get("/api/evaluations/compare/{left}/{right}")
    async def compare(left: str, right: str, request: Request):
        from assistant_app.evaluation import compare_reports
        store, workspace = request.app.state.store, request.state.workspace
        before, after = store.get("evaluation", left, workspace), store.get("evaluation", right, workspace)
        if before.get("origin") == "ha_assist" or after.get("origin") == "ha_assist":
            from assistant_app.ha_assist.evaluation import compare_reports as compare_ha
            return compare_ha(before, after)
        return compare_reports(before, after)

    @app.get("/api/evaluations/{id}")
    async def evaluation(id: str, request: Request):
        return request.app.state.store.get("evaluation", id, request.state.workspace)

    @app.post("/api/demo")
    async def demo(request: Request):
        imported = []
        for file in sorted((ROOT / "demo").glob("*")):
            if file.suffix in (".md", ".csv", ".json"):
                imported.append(Assets.public(request.app.state.assets.import_file(request.state.workspace, file.name, file.read_bytes())))
        return imported

    @app.post("/api/scene-demo-data")
    async def scene_demo_data(request: Request):
        return [Assets.public(request.app.state.assets.import_file(request.state.workspace, p.name, p.read_bytes()))
                for p in sorted((ROOT / "demo" / "scene").glob("*.md"))]

    app.mount("/static", StaticFiles(directory=ROOT / "assistant_app" / "static", check_dir=False), name="static")

    @app.get("/")
    async def index():
        return FileResponse(ROOT / "assistant_app" / "static" / "index.html")

    @app.get("/docs", include_in_schema=False)
    async def docs():
        return FileResponse(ROOT / "assistant_app" / "static" / "api-docs.html")

    return app


app = create_app()
