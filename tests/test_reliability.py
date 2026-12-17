import asyncio
import json
import os
import sys
import time
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi.testclient import TestClient
from assistant_app.api import create_app

from assistant_app.assets import Assets
from assistant_app.config import ROOT, Settings
from assistant_app.evaluation import compare_reports, start_evaluation, wait_task
from assistant_app.gateway import Gateway
from assistant_app.models import TaskRequest
from assistant_app.planner import Action
from assistant_app.runtime import TaskManager
from assistant_app.store import Store


async def test_unmodified_fast_agent_client_compatible_with_pinned_sdk():
    from mcp import StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp_agent.mcp.mcp_agent_client_session import MCPAgentClientSession
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / 'mcp_server/server.py')],
                                   cwd=str(ROOT), env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    async with stdio_client(params) as streams:
        async with MCPAgentClientSession(*streams) as client:
            await client.initialize()
            assert {t.name for t in (await client.list_tools()).tools} == {'analyze_log', 'generate_test_cases'}
            result = await client.call_tool('analyze_log', {'log': 'WARN detail=x; timeout waiting'})
            assert not result.isError
            assert json.loads(result.content[0].text)['findings'][0]['category'] == 'timeout'


async def test_timeout_checkpoint_can_resume_without_write(tmp_path, monkeypatch):
    settings = Settings(tmp_path, task_timeout=0.03)
    manager = TaskManager(Store(settings.db), settings)
    original = Gateway.call
    async def slow(self, tool, args):
        await asyncio.sleep(1)
        return await original(self, tool, args)
    monkeypatch.setattr(Gateway, 'call', slow)
    task = manager.create('w', TaskRequest(goal='保存记录', options={'create_record': True}, transport='direct'))
    task = await wait_task(manager, task.id, 'w')
    assert task.status == 'failed' and '检查点' in task.error
    assert manager.store.list('record', 'w') == []
    monkeypatch.setattr(Gateway, 'call', original)
    manager.resume(task.id, 'w')
    task = await wait_task(manager, task.id, 'w')
    assert task.status == 'waiting_approval' and manager.store.list('record', 'w') == []
    await manager.close()


async def test_cancel_inflight_and_shutdown_do_not_reschedule(tmp_path, monkeypatch):
    settings = Settings(tmp_path)
    manager = TaskManager(Store(settings.db), settings)
    entered = asyncio.Event()
    async def paused(self, tool, args):
        entered.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(Gateway, 'call', paused)
    task = manager.create('w', TaskRequest(goal='保存记录', options={'create_record': True}, transport='direct'))
    await asyncio.wait_for(entered.wait(), 2)
    await manager.cancel(task.id, 'w')
    await manager.close()
    assert manager.get(task.id, 'w').status == 'cancelled'
    assert not manager.running and manager.store.list('record', 'w') == []


def test_configured_embedding_connector_and_explicit_fallback(tmp_path, monkeypatch):
    from assistant_app import embeddings
    monkeypatch.setenv('TASK_DESK_RETRIEVAL', 'hybrid')
    monkeypatch.setenv('TASK_DESK_EMBEDDING_BASE_URL', 'http://embedding.test/v1')
    monkeypatch.setenv('TASK_DESK_EMBEDDING_MODEL', 'fixture-vector')
    monkeypatch.setenv('TASK_DESK_EMBEDDING_KEY', 'fixture-key')
    original_client = httpx.Client
    calls = []
    def endpoint(request):
        assert request.url == 'http://embedding.test/v1/embeddings'
        assert request.headers['Authorization'] == 'Bearer fixture-key'
        body = json.loads(request.content)
        calls.append(body)
        return httpx.Response(200, json={'data': [{'index': i, 'embedding': [1., 0.]} for i, _ in enumerate(body['input'])]})
    monkeypatch.setattr(embeddings.httpx, 'Client', lambda **kw: original_client(transport=httpx.MockTransport(endpoint), **kw))
    assets = Assets(Store(tmp_path / 'db.sqlite3'), tmp_path / 'assets')
    asset = assets.import_file('w', 'guide.txt', b'permission handling')
    assert asset['embedding']['status'] == 'ready'
    assert assets.search([asset], 'authorization')['method'] == 'hybrid'
    assert len(calls) == 2
    # Changing model never silently reuses incompatible vectors.
    monkeypatch.setenv('TASK_DESK_EMBEDDING_MODEL', 'another-model')
    result = assets.search([asset], 'permission')
    assert result['method'] == 'lexical' and 'fallback' in result['warning']
    changed = assets.import_file('w', 'guide.txt', b'permission handling')
    assert changed['version'] == 2


async def test_judge_score_cannot_override_deterministic_failure(tmp_path, monkeypatch):
    from assistant_app import evaluation, judge
    case = {'id': 'independent', 'category': 'tool', 'input': {'kind': 'tool', 'tool': 'analyze_log', 'arguments': {'log': 'timeout'}},
            'expected': {'checks': [{'path': 'output.total_lines', 'op': 'eq', 'value': 999}]}}
    monkeypatch.setattr(evaluation, 'load_cases', lambda *args: [case])
    async def high_score(case, actual, timeout):
        assert case['expected']['checks'][0]['value'] == 999
        assert actual['output']['total_lines'] == 1
        return {'status': 'completed', 'score': 4, 'rationale': 'separate fixture scorer'}
    monkeypatch.setattr(judge, 'judge', high_score)
    settings = Settings(tmp_path)
    store = Store(settings.db)
    report, job = start_evaluation(store, settings, 'w', {'mode': 'tools', 'llm_judge': True})
    await job
    report = store.get('evaluation', report['id'], 'w')
    assert report['accuracy'] == 0
    assert report['llm_judge']['mean_score_out_of_4'] == 4


def test_prompt_comparison_requires_fixed_model_tools_and_completed_runs():
    base = {'id': 'a', 'status': 'completed', 'dataset_version': 'data', 'scorer_version': 'v2',
            'tools_version': 'tools', 'model_config': {'model': 'm'}, 'retrieval_config': {'method': 'lexical'},
            'request': {'mode': 'model'}, 'config_version': 'prompt1', 'accuracy': .5, 'results': []}
    changed = {**base, 'id': 'b', 'config_version': 'prompt2', 'accuracy': .75}
    assert compare_reports(base, changed)['accuracy_delta'] == .25
    assert not compare_reports(base, {**changed, 'model_config': {'model': 'other'}})['comparable']
    assert not compare_reports(base, {**changed, 'status': 'running'})['comparable']


async def test_model_approval_submits_edited_draft_without_replanning(tmp_path, monkeypatch):
    @asynccontextmanager
    async def model_session(task):
        async def decide(context, specialist=None):
            if context['approval_state']['approved']:
                raise AssertionError('确认后应直接交付回执，不再重新规划')
            return Action(kind='call', tool='prepare_record', arguments={'title': '旧标题', 'body': '旧正文'}, specialist='execution')
        yield decide
    monkeypatch.setattr('assistant_app.runtime.model_session', model_session)
    settings = Settings(tmp_path)
    store = Store(settings.db)
    manager = TaskManager(store, settings)
    task = manager.create('w', TaskRequest(goal='创建记录', mode='model', transport='direct'))
    task = await wait_task(manager, task.id, 'w')
    assert task.status == 'waiting_approval'
    task = manager.edit_draft(task.id, 'w', {'title': '修改后的标题', 'body': '用户确认的正文'})
    manager.confirm(task.id, 'w', task.approval_hash)
    task = await wait_task(manager, task.id, 'w')
    assert task.status == 'completed'
    assert [o['tool'] for o in task.outputs] == ['prepare_record', 'submit_record']
    assert store.list('record', 'w')[0]['body'] == '用户确认的正文'
    await manager.close()


def test_reviewed_bad_case_replays_actual_draft_edit_in_isolation(tmp_path):
    settings = Settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        def wait(path, field='status', done=('waiting_approval', 'completed', 'failed')):
            for _ in range(200):
                value = client.get(path).json()
                if value[field] in done:
                    return value
                time.sleep(.01)
            raise AssertionError('background run did not finish')
        task = client.post('/api/tasks', json={'goal': '创建记录', 'transport': 'direct', 'options': {'create_record': True}}).json()
        path = '/api/tasks/' + task['id']
        wait(path)
        draft = {'title': '人工编辑标题', 'body': '已核对授权，等待责任人处理'}
        task = client.put(path + '/draft', json=draft).json()
        assert client.post(path + '/approve', json={'approval_hash': task['approval_hash']}).status_code == 200
        assert wait(path, done=('completed', 'failed'))['status'] == 'completed'
        case = client.post('/api/bad-cases', json={'task_id': task['id'], 'note': '回归实际编辑内容'}).json()
        assert case['change_draft'] == draft and case['approve'] is True
        expected = {'checks': [{'path': 'records.0.body', 'op': 'eq', 'value': draft['body']}]}
        assert client.post('/api/bad-cases/' + case['id'] + '/review', json={'expected': expected, 'note': '人工核对'}).status_code == 200
        report = client.post('/api/evaluations', json={'suite': 'bad_cases', 'mode': 'offline'}).json()
        report = wait('/api/evaluations/' + report['id'], done=('completed', 'failed'))
        assert report['accuracy'] == 1
        assert len(client.get('/api/business/records').json()) == 1  # evaluation writes stayed isolated
