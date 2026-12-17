import asyncio
import copy
import json
import os
import socket
import subprocess
import sys
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from assistant_app.api import create_app
from assistant_app.config import ROOT, Settings
from assistant_app.evaluation import wait_task
from assistant_app.gateway import Gateway
from assistant_app.models import TaskRequest, digest
from assistant_app.planner import Action
from assistant_app.runtime import TaskManager
from assistant_app.scene.client import SceneClient
from assistant_app.scene.contracts import ScenePlanEdit, SceneRequest
from assistant_app.scene.runtime import SceneEngine, decision_contract, edit_plan
from assistant_app.scene.simulator import Simulation
from assistant_app.store import Conflict, Store
from assistant_app.tools import ToolService


@pytest.fixture(scope="module")
def scene_server(tmp_path_factory):
    folder = tmp_path_factory.mktemp("scene-http")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen([sys.executable, "-m", "assistant_app", "--data", str(folder), "simulator", "--port", str(port)],
                               cwd=ROOT, env={**os.environ, "PYTHONIOENCODING":"utf-8"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic()+15
        while True:
            try:
                if httpx.get(url+"/health", timeout=.3, trust_env=False).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.monotonic()>deadline:
                raise RuntimeError("scene HTTP fixture did not start")
            time.sleep(.05)
        yield url
    finally:
        process.terminate()
        process.wait(timeout=10)


async def prepare(tmp_path, scene_server, condition="normal", scenario="welcome", duplicate=False, transport="direct", issue=False):
    settings = Settings(tmp_path, simulator_url=scene_server)
    env = await asyncio.to_thread(SceneClient(settings,"w","operator").create_environment,condition)
    manager = TaskManager(Store(settings.db), settings)
    task = manager.create("w",TaskRequest(goal="核验场景"+("并创建问题单" if issue else ""), transport=transport,
           options={"create_record":issue}, scene=SceneRequest(scenario=scenario,environment_id=env["environment_id"],
           fixture_ids=["registered_user_nearby","duplicate_user_nearby"] if duplicate else ["registered_user_nearby"])))
    task = await wait_task(manager,task.id,"w",20)
    return manager,task


@pytest.mark.parametrize("condition,verdict",[("normal","PASS"),("response_lost","PASS"),("feedback_missing","INCONCLUSIVE"),
    ("permission_denied","FAIL"),("state_unknown","INCONCLUSIVE"),("late_feedback","FAIL"),("reordered_events","PASS"),("event_conflict","INCONCLUSIVE")])
async def test_http_scene_contracts_and_one_approval(tmp_path,scene_server,condition,verdict):
    manager,t = await prepare(tmp_path,scene_server,condition)
    try:
        assert t.status=="waiting_approval" and not t.scene["commands"]
        with pytest.raises(Conflict): manager.confirm(t.id,"w","0"*64)
        manager.confirm(t.id,"w",t.approval_hash)
        t=await wait_task(manager,t.id,"w",20)
        assert t.status=="completed",t.error
        assert t.scene["assessment"]["verdict"]==verdict
        assert len([o for o in t.outputs if o["tool"]=="inject_fixture_event"])==1
        assert all("condition" not in o["output"] for o in t.outputs)
        assert len(t.artifact_ids)==2
        assert t.scene["commands"]["registered_user_nearby"]["queried"]
    finally: await manager.close()


@pytest.mark.parametrize("condition,verdict,effects",[("normal","PASS",1),("duplicate_execution","FAIL",2)])
async def test_business_dedup_is_distinct_from_transport_idempotence(tmp_path,scene_server,condition,verdict,effects):
    manager,t=await prepare(tmp_path,scene_server,condition,duplicate=True)
    try:
        manager.confirm(t.id,"w",t.approval_hash)
        t=await wait_task(manager,t.id,"w",20)
        assert t.status=="completed",t.error
        assert t.scene["assessment"]["verdict"]==verdict
        assert t.scene["commands"]["duplicate_user_nearby"]["receipt"]["effect_count"]==effects
    finally: await manager.close()


async def test_industrial_readonly_adapter_real_mcp(tmp_path,scene_server):
    manager,t=await prepare(tmp_path,scene_server,scenario="industrial",transport="mcp")
    try:
        manager.confirm(t.id,"w",t.approval_hash)
        t=await wait_task(manager,t.id,"w",20)
        assert t.status=="completed",t.error
        assert t.scene["assessment"]["verdict"]=="PASS"
        assert not any(o["tool"]=="inject_fixture_event" for o in t.outputs)
        manager.update(t.id,"w",status="running")
        with pytest.raises(PermissionError): ToolService(manager.store,tmp_path,"w",t.id,manager.settings).call("inject_fixture_event",{"fixture_id":"registered_user_nearby"})
    finally: await manager.close()


async def test_mcp_cleanup_shutdown_preserves_completed_and_waiting_states(tmp_path,scene_server):
    manager,t=await prepare(tmp_path,scene_server,transport="mcp")
    await manager.close()
    assert manager.get(t.id,"w").status=="waiting_approval"
    replacement=TaskManager(Store(manager.settings.db),manager.settings)
    replacement.confirm(t.id,"w",t.approval_hash)
    t=await wait_task(replacement,t.id,"w",20)
    assert t.status=="completed",t.error
    await replacement.close()
    assert replacement.get(t.id,"w").status=="completed"


async def test_issue_confirmation_is_separate_and_json_body_works_over_mcp(tmp_path,scene_server):
    manager,t=await prepare(tmp_path,scene_server,condition="permission_denied",transport="mcp",issue=True)
    try:
        first=t.approval_hash
        manager.confirm(t.id,"w",first)
        t=await wait_task(manager,t.id,"w",20)
        assert t.status=="waiting_approval",t.error
        assert t.scene["pending_approval"]=="issue" and not manager.store.list("record","w")
        with pytest.raises(Conflict):manager.confirm(t.id,"w",first)
        # A delayed issue approval has its own short commit window; it cannot replay device actions.
        manager.store.mutate("task",t.id,"w",lambda v:v["scene"].update(deadline_epoch=1))
        manager.confirm(t.id,"w",t.approval_hash)
        t=await wait_task(manager,t.id,"w",20)
        assert t.status=="completed",t.error
        assert len(manager.store.list("record","w"))==1
        assert len([o for o in t.outputs if o["tool"]=="inject_fixture_event"])==1
    finally: await manager.close()


async def test_crash_after_external_commit_resumes_without_another_injection(tmp_path,scene_server,monkeypatch):
    manager,t=await prepare(tmp_path,scene_server)
    original=Gateway.call
    async def crash(self,tool,args):
        result=await original(self,tool,args)
        if tool=="inject_fixture_event": raise RuntimeError("application crashed after external commit")
        return result
    monkeypatch.setattr(Gateway,"call",crash)
    manager.confirm(t.id,"w",t.approval_hash)
    t=await wait_task(manager,t.id,"w",20)
    assert t.status=="failed" and t.scene["commands"]["registered_user_nearby"]["status"]=="applied"
    command=t.scene["commands"]["registered_user_nearby"]["command_id"]
    consumed=t.cursor
    await manager.close()
    monkeypatch.setattr(Gateway,"call",original)
    replacement=TaskManager(Store(manager.settings.db),manager.settings)
    try:
        replacement.resume(t.id,"w")
        t=await wait_task(replacement,t.id,"w",20)
        assert t.status=="completed",t.error
        assert t.scene["commands"]["registered_user_nearby"]["command_id"]==command and t.cursor>consumed
        client=SceneClient(replacement.settings,"w",t.id)
        receipt=await asyncio.to_thread(client.request,"GET","/scene/operations/"+command)
        assert receipt["effect_count"]==1
    finally: await replacement.close()


async def test_plan_changes_invalidate_old_confirmation_and_scope(tmp_path,scene_server):
    manager,t=await prepare(tmp_path,scene_server)
    try:
        old=t.approval_hash
        t=edit_plan(manager,t.id,"w",ScenePlanEdit(fixture_ids=["registered_user_nearby","duplicate_user_nearby"],max_tool_steps=30))
        assert t.approval_hash!=old
        with pytest.raises(Conflict):manager.confirm(t.id,"w",old)
        with pytest.raises(KeyError):manager.get(t.id,"other")
        manager.confirm(t.id,"w",t.approval_hash)
        t=await wait_task(manager,t.id,"w",20)
        assert t.status=="completed" and t.scene["assessment"]["verdict"]=="PASS"
    finally: await manager.close()


async def test_missing_config_can_be_supplemented_without_preapproval_effect(tmp_path,scene_server):
    manager,t=await prepare(tmp_path,scene_server,"missing_config")
    try:
        assert t.status=="waiting_input" and not t.scene["commands"]
        client=SceneClient(manager.settings,"w","operator")
        await asyncio.to_thread(client.request,"PUT",f"/admin/environments/{t.request.scene.environment_id}/readiness",body={"ready":True},admin=True)
        manager.supplement(t.id,"w","管理端已补全配置",{})
        t=await wait_task(manager,t.id,"w",20)
        assert t.status=="waiting_approval" and not t.scene["commands"]
    finally: await manager.close()


def test_external_idempotent_receipts_survive_service_restart(tmp_path):
    sim=Simulation(tmp_path/"simulator.sqlite3")
    config=sim.config("default","welcome","device-1")
    owner="a"*64
    prepare={"environment_id":"default","scenario":"welcome","target":"device-1","config_hash":config["config_hash"],"command_id":"cmd_prepare"}
    receipt,_=sim.command(owner,"prepare",prepare)
    args={"fixture_id":"registered_user_nearby","command_id":"cmd_inject"}
    first,_=sim.command(owner,"inject",args,receipt["run_id"])
    restarted=Simulation(tmp_path/"simulator.sqlite3")
    second,_=restarted.command(owner,"inject",args,receipt["run_id"])
    assert first==second and restarted.run(receipt["run_id"],owner)["effect_count"]==1
    with pytest.raises(Conflict):restarted.command(owner,"inject",{**args,"fixture_id":"duplicate_user_nearby"},receipt["run_id"])
    assert restarted.receipt("cmd_inject","b"*64)["status"]=="unknown"


async def test_bounded_multi_action_children_checkpoint_and_parent_budget(tmp_path,scene_server):
    manager,t=await prepare(tmp_path,scene_server)
    try:
        manager.update(t.id,"w",status="running")
        # Deterministic protocol test; not a model quality evaluation.
        engine=SceneEngine(manager,t.id,"w")
        engine.scene(configuration={})
        actions=iter([Action(kind="call",tool="read_skill",arguments={"name":"scene_contract"}),Action(kind="call",tool="get_scene_config"),Action(kind="finish",answer="规则已核对")])
        async def decide(context,specialist=None):return next(actions)
        async with Gateway(engine.service,manager.settings,"direct") as gateway:
            await engine.child(gateway,decide,"knowledge","核对规则")
        task=manager.get(t.id,"w")
        assert task.subtasks[0]["steps"]==2 and task.subtasks[0]["status"]=="completed"
        assert task.cursor==t.cursor+2
        assert decision_contract(task)["phase"]=="proposal"
        engine.scene(deadline_epoch=1)
        with pytest.raises(TimeoutError):engine.budget()
    finally: await manager.close()


def test_scene_api_schema_and_workspace_scoped_environment(tmp_path,scene_server):
    with TestClient(create_app(Settings(tmp_path,simulator_url=scene_server))) as c:
        assert c.get('/api/scenes').status_code==200
        e=c.post('/api/scene-environments',json={"condition":"normal"})
        assert e.status_code==201,e.text
        id=e.json()["environment_id"]
        assert c.put('/api/scene-environments/'+id+'/readiness',headers={"X-Workspace":"other"},json={"ready":True}).status_code==404


async def test_scene_scope_and_untrusted_extra_arguments_cannot_expand_authority(tmp_path,scene_server):
    manager,t=await prepare(tmp_path,scene_server)
    try:
        manager.update(t.id,"w",status="running")
        tools=ToolService(manager.store,tmp_path,"w",t.id,manager.settings)
        with pytest.raises(PermissionError): tools.call("prepare_scene",{})
        # Text supplied in a document or goal cannot replace the hash-bound approval state.
        assert not manager.get(t.id,"w").scene["commands"]
        with pytest.raises(ValueError): tools.call("get_scene_config",{"url":"https://example.invalid/"})
        manager.update(t.id,"w",status="waiting_approval")
        manager.confirm(t.id,"w",t.approval_hash)
        t=await wait_task(manager,t.id,"w",20)
        manager.update(t.id,"w",status="running")
        with pytest.raises(PermissionError):tools.call("inject_fixture_event",{"fixture_id":"duplicate_user_nearby"})
        manager.store.mutate("task",t.id,"w",lambda v:v["scene"]["plan"].update(target="other-device"))
        with pytest.raises(PermissionError):tools.call("prepare_scene",{})
    finally:await manager.close()


async def test_event_cursor_replay_dedup_and_no_skipping(tmp_path,scene_server):
    manager,t=await prepare(tmp_path,scene_server)
    try:
        manager.confirm(t.id,"w",t.approval_hash)
        t=await wait_task(manager,t.id,"w",20)
        manager.update(t.id,"w",status="running")
        tools=ToolService(manager.store,tmp_path,"w",t.id,manager.settings)
        with pytest.raises(PermissionError):tools.call("collect_scene_events",{"after":999})
        replay=tools.call("collect_scene_events",{"after":0,"limit":100})
        assert replay["unique_events"]==5 and replay["duplicates_ignored"]==5
        assert tools.call("verify_event_contract",{})["verdict"]=="PASS"
        engine=SceneEngine(manager,t.id,"w")
        manager.update(t.id,"w",cursor=t.scene["plan"]["max_tool_steps"])
        with pytest.raises(RuntimeError):engine.budget(tool=True)
        assert engine.budget()==t.scene["plan"]["max_tool_steps"] # delivery does not consume an extra tool
    finally:await manager.close()


def test_local_profile_does_not_forward_ancestor_cloud_key(tmp_path,monkeypatch):
    from assistant_app.model_support import make_fast
    (tmp_path/'fastagent.secrets.yaml').write_text('generic:\n  api_key: fake-cloud-key-do-not-forward\n',encoding='utf-8')
    local=tmp_path/'local.yaml'
    local.write_text('generic:\n  base_url: http://127.0.0.1:1234/v1\ndefault_model: generic.qwen/qwen3.5-9b\nscenepilot:\n  provider: lmstudio\nlogger:\n  type: none\n',encoding='utf-8')
    monkeypatch.setenv('TASK_DESK_MODEL_CONFIG',str(local))
    monkeypatch.delenv('SCENEPILOT_LMSTUDIO_TOKEN',raising=False)
    fast=make_fast('local-credential-isolation-test')
    assert fast.app._config_or_path.generic.api_key=='lm-studio-local'
