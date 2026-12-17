import copy
import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest

from assistant_app.config import Settings
from assistant_app.ha_assist.client import HAClient
from assistant_app.ha_assist.evaluation import (
    LIGHTS, assess, capture_bad_case, compare_reports, load_cases, reset_environment,
    run_input, start_evaluation, summarize, validate_case,
)
from assistant_app.store import Store


def test_dataset_scope_and_no_answer_to_agent():
    cases = load_cases(None, None, "ha_assist")
    assert len(cases) == 26
    for c in cases:
        validate_case(c)
        assert "expected" not in c["input"]
    illegal = copy.deepcopy(cases[0])
    illegal["input"]["initial"] = {"lock.front_door": {"state": "on"}}
    with pytest.raises(ValueError):
        validate_case(illegal)


def test_judgement_requires_independent_complete_evidence():
    expected = {"checks": [{"path": "entities.study.state", "op": "eq", "value": "on"}]}
    actual = {"entities": {"study": {"state": "off"}}, "responses": [{"speech": "已打开"}],
              "observation": {"complete": True}, "request_error": None}
    assert assess(expected, actual)["verdict"] == "FAIL"
    actual["entities"]["study"]["state"] = "on"
    assert assess(expected, actual)["verdict"] == "PASS"
    actual["observation"]["complete"] = False
    assert assess(expected, actual)["verdict"] == "INCONCLUSIVE"
    actual["observation"]["complete"] = True
    actual["request_error"] = "conversation_request_uncertain"
    assert assess(expected, actual)["verdict"] == "INCONCLUSIVE"


class FakeHA:
    def __init__(self, timeout=False):
        self.values = {e: {"state": "off", "attributes": {"brightness": 128}} for e in LIGHTS}
        self.actions, self.conversations, self.timeout = [], [], timeout
        self.subscribed = False

    async def action(self, domain, service, data):
        assert domain in ("input_boolean", "light")
        self.actions.append((domain, service, data))
        if domain == "light":
            value = self.values[data["entity_id"]]
            value["state"] = "on" if service == "turn_on" else "off"
            if "brightness" in data:
                value["attributes"]["brightness"] = data["brightness"]

    async def states(self, entities):
        return copy.deepcopy(self.values)

    @asynccontextmanager
    async def observe(self, entities):
        self.subscribed = True
        yield {"events": [], "complete": True}

    async def converse(self, text, agent, conversation_id, language):
        assert self.subscribed
        self.conversations.append((text, agent, conversation_id, language))
        self.values[LIGHTS[0]]["state"] = "on"
        if self.timeout:
            raise httpx.ReadTimeout("response lost after side effect")
        return {"conversation_id": "opaque-conversation", "response": {}}


@pytest.mark.asyncio
async def test_no_write_retry_after_uncertain_response():
    client = FakeHA(timeout=True)
    actual = await run_input(client, {"turns": ["打开书房灯", "关闭书房灯"], "settle_seconds": 0},
                             {"agent_id": "conversation.home_assistant", "language": "zh-CN"})
    assert len(client.conversations) == 1
    assert actual["after"][LIGHTS[0]]["state"] == "on"
    assert actual["request_error"]


@pytest.mark.asyncio
async def test_schema_rejection_is_environment_error_not_uncertain_execution():
    class RejectedHA(FakeHA):
        async def converse(self, *args):
            self.conversations.append(args)
            response = httpx.Response(400, request=httpx.Request("POST", "http://isolated.test/api/conversation/process"))
            raise httpx.HTTPStatusError("invalid agent ID", request=response.request, response=response)

    client = RejectedHA()
    actual = await run_input(client, {"turns": ["打开书房灯"], "settle_seconds": 0},
                             {"agent_id": "invalid-agent", "language": "zh-CN"})
    assert len(client.conversations) == 1
    assert actual["request_rejected"] == 400
    assert actual["request_error"] != "conversation_request_uncertain"
    assert assess({"checks": [{"path": "reply_received", "op": "eq", "value": True}]}, actual)["verdict"] == "INFRA_ERROR"


@pytest.mark.asyncio
async def test_recovery_mode_is_rejected_before_fixture_or_actions():
    from assistant_app.ha_assist.evaluation import target_identity

    class RecoveryHA:
        async def config(self):
            return {"version": "fixed", "state": "RUNNING", "recovery_mode": True}

        async def request(self, *args):
            pytest.fail("Recovery mode must be rejected before accessing fixtures")

    with pytest.raises(ValueError, match="尚未正常运行"):
        await target_identity(RecoveryHA(), {"rule_agent": "conversation.home_assistant"}, "rule")


@pytest.mark.asyncio
async def test_new_case_new_conversation_and_multiturn_continuation():
    client = FakeHA()
    target = {"agent_id": "conversation.home_assistant", "language": "zh-CN"}
    await run_input(client, {"turns": ["第一轮", "第二轮"], "settle_seconds": 0}, target)
    await run_input(client, {"turns": ["另一个用例"], "settle_seconds": 0}, target)
    assert [r[2] for r in client.conversations] == [None, "opaque-conversation", None]
    assert all(set(a[2]).issubset({"entity_id", "brightness"}) for a in client.actions)


def test_approval_and_credentials_fail_before_mutation(tmp_path, monkeypatch):
    store = Store(tmp_path / "test.db")
    settings = Settings(tmp_path)
    monkeypatch.delenv("HA_ASSIST_TOKEN", raising=False)
    with pytest.raises(PermissionError):
        start_evaluation(store, settings, "a", {})
    with pytest.raises(ValueError, match="TOKEN"):
        start_evaluation(store, settings, "a", {"approve": True})
    assert not store.list("evaluation", "a")
    with pytest.raises(ValueError):
        HAClient("http://secret:password@localhost:8123", "token")


def report():
    return {"id": "one", "origin": "ha_assist", "status": "completed", "dataset_version": "d",
            "scorer_version": "s", "harness_version": "h", "target": {"configuration_verified": True, "kind": "model",
            "model": {"model": "qwen", "prompt_hash": "p", "tools_hash": "t"}},
            "results": [{"id": "a", "verdict": "FAIL"}], "judged": 1, "accuracy": 0}


def test_comparison_controls_and_metric_denominator():
    left = report()
    right = copy.deepcopy(left)
    right.update(id="two", accuracy=1)
    right["results"][0]["verdict"] = "PASS"
    right["target"]["model"]["prompt_hash"] = "p2"
    assert compare_reports(left, right)["accuracy_delta"] == 1
    assert left["target"]["model"]["prompt_hash"] == "p"
    right["target"]["model"]["tools_hash"] = "changed"
    assert compare_reports(left, right)["accuracy_delta"] is None
    right = copy.deepcopy(left)
    right["results"][0]["id"] = "other"
    assert not compare_reports(left, right)["comparable"]
    summary = summarize([{"verdict": v} for v in ("PASS", "FAIL", "INCONCLUSIVE", "INFRA_ERROR", "NOT_APPLICABLE")])
    assert summary["accuracy"] == 0.5 and summary["judged"] == 2 and summary["completed"] == 5


def test_bad_case_is_workspace_scoped_and_requires_human_review(tmp_path):
    store = Store(tmp_path / "test.db")
    source = load_cases(None, None, "ha_assist")[0]
    value = {**report(), "workspace": "a", "input_cases": [source],
             "results": [{"id": source["id"], "verdict": "FAIL"}]}
    store.put("evaluation", value)
    with pytest.raises(KeyError):
        capture_bad_case(store, "b", "one", source["id"], "问题")
    candidate = capture_bad_case(store, "a", "one", source["id"], "问题")
    assert candidate["status"] == "candidate"
    assert load_cases(store, "a", "ha_assist_bad_cases") == []
    store.mutate("bad_case", candidate["id"], "a", lambda c: c.update(status="approved"))
    assert len(load_cases(store, "a", "ha_assist_bad_cases")) == 1


@pytest.mark.asyncio
async def test_websocket_filter_and_disconnect_are_evidence_boundaries():
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    async def events(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "auth_required"})
        assert (await ws.receive_json())["access_token"] == "local-test-token"
        await ws.send_json({"type": "auth_ok"})
        for _ in range(3):
            message = await ws.receive_json()
            await ws.send_json({"id": message["id"], "success": True, "type": "result"})
        await ws.send_json({"type": "event", "event": {"event_type": "state_changed", "data": {"entity_id": LIGHTS[0]}}})
        await ws.send_json({"type": "event", "event": {"event_type": "state_changed", "data": {"entity_id": "light.unrelated"}}})
        await ws.close()
        return ws

    app = web.Application()
    app.router.add_get("/api/websocket", events)
    server = TestServer(app)
    await server.start_server()
    try:
        client = HAClient(str(server.make_url("/")), "local-test-token")
        async with client.observe(LIGHTS) as evidence:
            await asyncio.sleep(0.1)
        assert len(evidence["events"]) == 1
        assert not evidence["complete"]
    finally:
        await server.close()


def test_api_keeps_credentials_private_and_requires_execution_approval(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from assistant_app.api import create_app
    monkeypatch.setenv("HA_ASSIST_TOKEN", "private-test-token")
    with TestClient(create_app(Settings(tmp_path))) as client:
        response = client.get("/api/ha-assist/config")
        assert response.status_code == 200 and response.json()["configured"]
        assert "private-test-token" not in response.text
        assert client.post("/api/evaluations", json={"suite": "ha_assist"}).status_code == 403
        assert client.post("/api/evaluations", json={"suite": "ha_assist", "approve": True, "case_ids": ["missing"]}).status_code == 422


@pytest.mark.asyncio
async def test_cancel_quarantines_external_environment_without_reset_race(tmp_path, monkeypatch):
    import assistant_app.ha_assist.evaluation as evaluator
    started = asyncio.Event()
    clients = []

    class HangingHA(FakeHA):
        def __init__(self, *args, **kwargs):
            super().__init__()
            clients.append(self)

        async def config(self):
            return {"version": "fixed-test-version", "state": "RUNNING", "recovery_mode": False}

        async def request(self, *args):
            return {"scope": "software_only", "fixture_hash": "fixed-fixture",
                    "entities": [{"entity_id": e} for e in LIGHTS]}

        async def converse(self, *args):
            self.values[LIGHTS[0]]["state"] = "on"
            started.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(evaluator, "HAClient", HangingHA)
    monkeypatch.setattr(evaluator, "ROOT", tmp_path)
    store = Store(tmp_path / "test.db")
    store.put("evaluation", {"id": "cancel-test", "workspace": "w", "status": "running"})
    config = {"url": "http://isolated-ha.test", "token": "private", "rule_agent": "conversation.home_assistant", "language": "zh-CN"}
    task = asyncio.create_task(evaluator.run_evaluation(store, "w", "cancel-test", evaluator.HAEvaluationRequest(approve=True),
                               load_cases(None, None, "ha_assist")[:1], config))
    await asyncio.wait_for(started.wait(), 3)
    actions_before_cancel = len(clients[0].actions)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(clients[0].actions) == actions_before_cancel
    assert list((tmp_path / "var" / "ha-leases").glob("*.quarantine"))
    assert store.get("evaluation", "cancel-test", "w")["status"] == "interrupted"
