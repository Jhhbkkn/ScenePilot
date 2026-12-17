import asyncio
import copy
import json
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

from assistant_app.api import InstanceLock, create_app
from assistant_app.assets import Assets, analyze_table
from assistant_app.capabilities import Registry
from assistant_app.config import ROOT, Settings
from assistant_app.evaluation import run_input, score, start_evaluation, wait_task
from assistant_app.models import Task, TaskRequest
from assistant_app.planner import Action
from assistant_app.runtime import TaskManager
from assistant_app.store import Conflict, Store
from assistant_app.tools import ToolService


@pytest.fixture
def env(tmp_path):
    settings = Settings(tmp_path)
    store = Store(settings.db)
    return settings, store, Assets(store, tmp_path / "assets")


def test_assets_versions_invalid_data_and_empty_pdf(env):
    settings, store, assets = env
    a = assets.import_file("a", "guide.md", b"version one")
    assert assets.import_file("a", "guide.md", b"version one")["id"] == a["id"]
    assert assets.import_file("a", "guide.md", b"version two")["version"] == 2
    for index in range(201):
        store.put("asset", {**a, "id": f"other_{index}", "name": f"other_{index}.md", "created_at": "2099-01-01T00:00:00Z"})
    assert assets.import_file("a", "guide.md", b"version one")["id"] == a["id"]
    assert assets.import_file("a", "guide.md", b"version three")["version"] == 3
    assert assets.import_file("a", "broken.csv", b"x,x\n1,2")["status"] == "failed"
    assert assets.import_file("a", "broken.pdf", b"not a PDF")["status"] == "failed"
    assert assets.import_file("a", "broken.json", b'[{"amount":NaN}]')["status"] == "failed"
    with pytest.raises(ValueError):
        assets.import_file("a", "script.py", b"print('x')")


async def test_task_pins_sources_and_denies_other_workspace(env):
    settings, store, assets = env
    a = assets.import_file("a", "guide.md", "授权说明 v1".encode())
    manager = TaskManager(store, settings)
    task = manager.create("a", TaskRequest(goal="授权说明", asset_ids=[a["id"]], transport="direct"))
    assets.import_file("a", "guide.md", "授权说明 v2".encode())
    done = await wait_task(manager, task.id, "a")
    result = next(o["output"] for o in done.outputs if o["tool"] == "search_documents")
    assert result["citations"][0]["version"] == 1
    assert "v1" in result["citations"][0]["quote"]
    with pytest.raises(KeyError):
        manager.create("b", TaskRequest(goal="读取", asset_ids=[a["id"]]))
    await manager.close()


async def test_confirmation_stale_hash_retry_and_trace_readonly(env):
    settings, store, assets = env
    manager = TaskManager(store, settings)
    task = manager.create("w", TaskRequest(goal="记录问题", options={"create_record": True}, transport="direct"), "same")
    same = manager.create("w", task.request, "same")
    assert same.id == task.id
    with pytest.raises(Conflict):
        manager.create("w", TaskRequest(goal="different"), "same")
    task = await wait_task(manager, task.id, "w")
    assert task.status == "waiting_approval"
    assert store.list("record", "w") == []
    with pytest.raises(PermissionError):
        store.approved_write(task.id, "w")
    old_hash = task.approval_hash
    task = manager.edit_draft(task.id, "w", {"title": "新标题", "body": "新正文"})
    with pytest.raises(Conflict):
        manager.confirm(task.id, "w", old_hash)
    manager.confirm(task.id, "w", task.approval_hash)
    task = await wait_task(manager, task.id, "w")
    assert task.status == "completed"
    records = store.list("record", "w")
    assert len(records) == 1 and records[0]["title"] == "新标题"
    assert store.approved_write(task.id, "w")["id"] == records[0]["id"]
    store.events(task.id, "w")
    assert len(store.list("record", "w")) == 1
    await manager.close()


async def test_restart_recovers_lost_receipt_without_duplicate(env):
    settings, store, assets = env
    manager = TaskManager(store, settings)
    task = manager.create("w", TaskRequest(goal="处理", options={"create_record": True}, transport="direct"))
    task = await wait_task(manager, task.id, "w")
    # Model a process dying after the write committed but before its tool result checkpoint.
    store.mutate("task", task.id, "w", lambda t: t.update(status="running", approved_hash=t["approval_hash"]))
    receipt = store.approved_write(task.id, "w")
    store.interrupt_running()
    assert manager.get(task.id, "w").status == "interrupted"
    manager.resume(task.id, "w")
    done = await wait_task(manager, task.id, "w")
    assert done.status == "completed"
    assert len(store.list("record", "w")) == 1
    assert next(o for o in done.outputs if o["tool"] == "submit_record")["output"]["id"] == receipt["id"]
    await manager.close()


async def test_waiting_input_supplement_cancel(env):
    settings, store, assets = env
    manager = TaskManager(store, settings)
    task = manager.create("w", TaskRequest(goal="帮我处理", transport="direct"))
    task = await wait_task(manager, task.id, "w")
    assert task.status == "waiting_input"
    manager.supplement(task.id, "w", "保存处理记录", {"create_record": True})
    task = await wait_task(manager, task.id, "w")
    assert task.status == "waiting_approval"
    await manager.cancel(task.id, "w")
    assert manager.get(task.id, "w").status == "cancelled"
    with pytest.raises(Conflict):
        manager.confirm(task.id, "w", task.approval_hash)
    assert store.list("record", "w") == []
    await manager.close()


def test_instance_lock_and_config_has_no_native_execution(env):
    settings, store, assets = env
    lock = InstanceLock(settings.data_dir / "instance.lock")
    try:
        with pytest.raises(RuntimeError):
            InstanceLock(settings.data_dir / "instance.lock")
    finally:
        lock.close()
    config = Registry(settings.config_dir).snapshot("general")
    assert not {"shell", "exec", "fetch", "browser"} & set(config["tools"])
    with pytest.raises(KeyError):
        Registry(settings.config_dir).snapshot("../../secret")


async def test_real_stdio_tools_and_structured_errors(env):
    from assistant_app.gateway import Gateway
    settings, store, assets = env
    a = assets.import_file("w", "guide.md", "接口 403 检查授权".encode())
    task = Task(workspace="w", request=TaskRequest(goal="403"), config=Registry(settings.config_dir).snapshot("general"), snapshots={a["id"]: a}, status="running")
    store.put("task", task.model_dump())
    service = ToolService(store, settings.data_dir, "w", task.id)
    async with Gateway(service, settings, "mcp") as client:
        out = await client.call("search_documents", {"query": "403"})
        assert out["citations"][0]["asset_id"] == a["id"]
        assert (await client.call("read_skill", {"name": "document_research"}))["version"]
        with pytest.raises(ValueError, match="asset_not_selected"):
            await client.call("read_asset", {"asset_id": "other"})
        with pytest.raises(PermissionError):
            await client.call("shell", {"cmd": "test"})


async def test_model_delegation_uses_separate_specialist_and_scope(env, monkeypatch):
    settings, store, assets = env
    a = assets.import_file("w", "guide.md", "接口 403 检查授权".encode())
    observed = []

    @asynccontextmanager
    async def session(task):
        async def decide(context, specialist=None):
            observed.append(specialist or "orchestrator")
            if specialist:
                assert "prepare_record" not in {t["name"] for t in context["tools"]}
                return Action(kind="call", tool="search_documents", arguments={"query": "403"})
            if not context["completed_steps"]:
                return Action(kind="delegate", specialist="knowledge", answer="查找403处理规则")
            return Action(kind="finish", answer="依据资料检查授权。")
        yield decide

    monkeypatch.setattr("assistant_app.runtime.model_session", session)
    manager = TaskManager(store, settings)
    task = manager.create("w", TaskRequest(goal="查403", asset_ids=[a["id"]], mode="model", transport="direct"))
    task = await wait_task(manager, task.id, "w")
    assert task.status == "completed"
    assert observed == ["orchestrator", "knowledge", "orchestrator"]
    assert any(e["kind"] == "specialist_started" for e in store.events(task.id, "w"))
    await manager.close()


async def test_model_specialist_cannot_escalate_tool_permissions(env, monkeypatch):
    settings, store, assets = env
    @asynccontextmanager
    async def session(task):
        async def decide(context, specialist=None):
            return Action(kind="call", tool="prepare_record", arguments={"title": "x", "body": "x"}) if specialist else Action(kind="delegate", specialist="knowledge", answer="x")
        yield decide
    monkeypatch.setattr("assistant_app.runtime.model_session", session)
    manager = TaskManager(store, settings)
    task = manager.create("w", TaskRequest(goal="x", mode="model", transport="direct"))
    done = await wait_task(manager, task.id, "w")
    assert done.status == "failed" and "specialist_tool_not_allowed" in done.error
    assert store.list("record", "w") == []
    await manager.close()


async def test_reference_answers_do_not_control_execution(env):
    settings, store, assets = env
    data = {"kind": "tool", "tool": "analyze_log", "arguments": {"log": "fatal: aborted"}}
    actual = await run_input(data, settings, "tools", "general")
    right = {"checks": [{"path": "output.findings.0.category", "op": "eq", "value": "crash"}]}
    wrong = {"checks": [{"path": "output.findings.0.category", "op": "eq", "value": "network"}]}
    assert score(right, actual)["ok"] and not score(wrong, actual)["ok"]
    assert (await run_input(data, settings, "tools", "general")) == actual


async def test_all_independent_baseline_cases(env):
    settings, store, assets = env
    report, job = start_evaluation(store, settings, "w", {"mode": "tools"})
    await job
    report = store.get("evaluation", report["id"], "w")
    assert report["status"] == "completed"
    assert report["total"] >= 40 and report["passed"] == report["total"]


def test_http_auth_scope_upload_and_api_write_gate(env):
    settings, store, assets = env
    settings.token = "local-test-token"
    with TestClient(create_app(settings)) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/assets").status_code == 401
        h = {"Authorization": "Bearer local-test-token", "X-Workspace": "a"}
        a = client.post("/api/assets", headers=h, files={"file": ("guide.md", b"403 permissions")}).json()
        assert a["status"] == "ready"
        assert client.get("/api/assets/" + a["id"], headers={**h, "X-Workspace": "b"}).status_code == 404
        assert client.post("/api/tasks", headers={**h, "Origin": "https://evil.example"}, json={"goal": "x"}).status_code == 403
        req = {"goal": "create", "transport": "direct", "options": {"create_record": True}}
        t = client.post("/api/tasks", headers=h, json=req).json()
        for _ in range(200):
            t = client.get("/api/tasks/" + t["id"], headers=h).json()
            if t["status"] == "waiting_approval":
                break
            __import__("time").sleep(0.01)
        assert t["status"] == "waiting_approval"
        assert client.post(f"/api/business/tasks/{t['id']}/submit", headers=h).status_code == 403
        assert client.post(f"/api/tasks/{t['id']}/approve", headers=h, json={"approval_hash": "0" * 64}).status_code == 409
        assert client.get("/api/configs", headers=h).json()["shell_enabled"] is False
