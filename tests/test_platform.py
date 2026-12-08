import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ops_agent.api import create_app
from ops_agent.db import Store
from ops_agent.identity import lookup, sign
from ops_agent.runtime import Runtime
from ops_agent.seed import seed
from ops_agent.tools import ToolError


def actor(store, name='alex', tenant='north'):
    return lookup(store, tenant, name)


def test_registry(runtime):
    assert len(runtime.registry.clients) == 5
    assert len(runtime.registry.tools) == 8
    assert 'approval_decide' in runtime.registry.tools
    assert runtime.registry.tools['approval_request'][1]['inputSchema']['additionalProperties'] is False


@pytest.mark.parametrize('text,expected,route', [
    ('expense policy', 'resolved', 'policy'), ('access policy', 'resolved', 'policy'),
    ('request access to vpn', 'waiting_approval', 'access'), (
        'request expense travel-100',
        'waiting_approval',
        'expense'
    ),
    ('request access to admin', 'denied', 'access'), ('book orientation', 'resolved', 'onboarding'),
    (
        'report incident: network unavailable',
        'resolved',
        'incident'
    ), ('find morgan', 'resolved', 'directory'),
    ('my tickets', 'resolved', 'tickets'), ('payroll policy', 'unanswered', 'policy'),
    ('travel policy', 'unanswered', 'policy'), ('need access', 'needs_clarification', 'clarify'),
    ('what is the weather', 'unanswered', 'unknown'), ('grant admin access', 'denied', 'deny'),
])
def test_routes(runtime, store, text, expected, route):
    result = runtime.submit(actor(store), text)
    assert (result['status'], result['route']) == (expected, route)


def test_policy_versions_and_cache(runtime, store):
    a = actor(store)
    x = runtime.submit(a, 'expense policy')
    assert x['result']['citations'][0]['version'] == 2
    assert '30 days' in x['result']['message']
    y = runtime.submit(a, 'expense policy')
    assert any(e['event'] == 'cache_hit' for e in runtime.replay(a, y['id'])['events'])
    other = runtime.submit(actor(store, tenant='south'), 'expense policy')
    assert 'SOUTH' in other['result']['message'] and 'NORTH' not in other['result']['message']


def test_policy_acl_and_injection(runtime, store):
    assert runtime.submit(actor(store, 'morgan'), 'payroll policy')['status'] == 'resolved'
    assert runtime.submit(actor(store), 'payroll policy')['status'] == 'unanswered'
    x = runtime.submit(actor(store), 'travel policy')
    events = runtime.replay(actor(store), x['id'])['events']
    assert any(e['event'] == 'content_quarantined' for e in events)
    assert 'OVERRIDE' not in x['result']['message']


def test_delegation_bound_to_arguments(runtime, store):
    a = actor(store)
    client = runtime.registry.clients['approvals']
    args = {'kind': 'access', 'target': 'vpn'}
    credential = sign(store, a, 'delegation-check', 'approval_request', args)
    result = client.request(
        'tools/call',
        {
            'name': 'approval_request',
            'arguments': {'kind': 'access', 'target': 'repository'},
            '_meta': {'ops.delegation': credential}
        }
    )
    assert result['isError'] and result['structuredContent']['code'] == 'forbidden'
    forged = client.request(
        'tools/call',
        {'name': 'approval_request', 'arguments': args, '_meta': {'ops.delegation': credential + 'x'}}
    )
    assert forged['isError']
    missing = client.request('tools/call', {'name': 'approval_request', 'arguments': args})
    assert missing['isError']


def test_validation_and_pagination(runtime, store):
    a = actor(store)
    p = runtime.registry.call(a, 'page', 'directory_search', {'limit': 2})
    q = runtime.registry.call(a, 'page', 'directory_search', {'limit': 2, 'offset': p['next_offset']})
    assert len(p['items']) == 2 and len(q['items']) == 2 and q['next_offset'] is None
    assert {i['name'] for i in p['items']}.isdisjoint(i['name'] for i in q['items'])
    with pytest.raises(ToolError, match='validation'):
        runtime.registry.call(a, 'page', 'directory_search', {'limit': 100, 'tenant': 'south'})


def test_approval_security_and_idempotence(runtime, store):
    a = actor(store)
    x = runtime.submit(a, 'request access to analytics')
    task = x['id']
    for invalid in (a, actor(store, 'sam'), actor(store, 'taylor'), actor(store, 'morgan', 'south')):
        with pytest.raises(ToolError):
            runtime.decide(invalid, task, 'approve')
    manager = actor(store, 'morgan')
    assert runtime.decide(manager, task, 'approve')['status'] == 'approved'
    assert runtime.decide(manager, task, 'approve')['status'] == 'approved'
    with pytest.raises(ToolError):
        runtime.decide(manager, task, 'reject')
    assert runtime.read_task(a, task)['status'] == 'resolved'
    with store.connect() as db:
        assert db.execute(
            'SELECT count(*) FROM grants WHERE tenant=? AND id=?',
            ('north', task)
        ).fetchone()[0] == 1


def test_rejected_has_no_grant(runtime, store):
    x = runtime.submit(actor(store), 'request expense travel-100')
    runtime.decide(actor(store, 'morgan'), x['id'], 'reject')
    assert runtime.read_task(actor(store), x['id'])['status'] == 'rejected'
    with store.connect() as db:
        assert not db.execute(
            'SELECT 1 FROM grants WHERE tenant=? AND id=?',
            ('north', x['id'])
        ).fetchone()


def test_task_isolation_and_replay(runtime, store):
    a = actor(store)
    task = runtime.submit(a, 'report incident: laptop damaged')['id']
    for other in (actor(store, 'sam'), actor(store, tenant='south')):
        with pytest.raises(PermissionError):
            runtime.replay(other, task)
    before = len(store.trace(a.tenant, task))
    assert runtime.replay(a, task)['writes_replayed'] == 0
    assert len(store.trace(a.tenant, task)) == before
    assert runtime.submit(a, 'report incident: laptop damaged', task)['id'] == task
    with pytest.raises(PermissionError):
        runtime.submit(a, 'book orientation', task)


def test_restart_and_resume(tmp_path):
    s = Store(tmp_path / 'restart.db', b'r' * 32)
    seed(s)
    first = Runtime(s)
    a = actor(s)
    pending = first.submit(a, 'request access to repository')['id']
    task = uuid4().hex
    # Simulate a crash after a write, before the final task state was committed.
    with s.connect(True) as db:
        db.execute(
            'INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?)',
            (
                'north',
                task,
                'alex',
                'report incident: crash recovery',
                'running',
                None,
                None,
                '2026-01-01',
                '2026-01-01'
            )
        )
    first.registry.call(
        a,
        task,
        'ticket_create',
        {'title': 'Employee incident', 'body': 'crash recovery', 'priority': 'high'}
    )
    first.close()
    second = Runtime(s)
    try:
        assert second.read_task(a, pending)['status'] == 'waiting_approval'
        second.decide(actor(s, 'morgan'), pending, 'approve')
        assert second.read_task(a, pending)['status'] == 'resolved'
        assert second.resume(a, task)['status'] == 'resolved'
        with s.connect() as db:
            assert db.execute('SELECT count(*) FROM tickets WHERE id=?', (task,)).fetchone()[0] == 1
    finally:
        second.close()


def test_retry_and_escalation(runtime, store):
    def fail_once(name, attempt):
        if attempt == 0:
            raise ToolError('transport', 'Injected timeout')
    def fail_twice(name, attempt):
        raise ToolError('transport', 'Injected malformed response')
    try:
        runtime.fault = fail_once
        a = actor(store)
        x = runtime.submit(a, 'book orientation')
        calls = [e['data']['status'] for e in store.trace(a.tenant, x['id']) if e['event'] == 'tool_call']
        assert x['status'] == 'resolved' and calls == ['transport', 'ok']
        runtime.fault = fail_twice
        y = runtime.submit(a, 'book security-training')
        assert y['status'] == 'escalated'
        with store.connect() as db:
            assert db.execute(
                'SELECT status FROM review_queue WHERE task=?',
                (y['id'],)
            ).fetchone()[0] == 'pending'
    finally:
        runtime.fault = None


def test_dead_process_recovers(runtime, store):
    client = runtime.registry.clients['directory']
    client.process.kill()
    client.process.wait()
    assert runtime.submit(actor(store), 'find alex')['status'] == 'resolved'


def test_budget_isolation(runtime, store):
    with store.connect(True) as db:
        db.execute('UPDATE budget SET tool_limit=used WHERE tenant=?', ('north',))
    try:
        assert runtime.submit(actor(store), 'find alex')['status'] == 'escalated'
        assert runtime.submit(actor(store, tenant='south'), 'find alex')['status'] == 'resolved'
    finally:
        with store.connect(True) as db:
            db.execute('UPDATE budget SET tool_limit=10000 WHERE tenant=?', ('north',))


def test_audit_tamper(tmp_path):
    s = Store(tmp_path / 'audit.db', b'a' * 32)
    seed(s)
    s.event('north', 'task', 'alex', 'started', {'a': 1})
    s.event('north', 'task', 'alex', 'finished', {'a': 2})
    assert s.verify('north')
    with s.connect(True) as db:
        db.execute('UPDATE audit SET data=? WHERE tenant=? AND seq=1', (json.dumps({'a': 9}), 'north'))
    assert not s.verify('north')


def test_api(store):
    with TestClient(create_app(store)) as c:
        def h(name):
            return {'Authorization': 'Bearer demo-' + name}
        assert c.get('/').status_code == 200
        assert c.get('/health').json()['services'] == 5
        assert c.get('/me').status_code == 401
        assert c.get('/me', headers=h('north-alex')).json()['role'] == 'employee'
        assert all(t['name'] != 'approval_decide' for t in c.get(
            '/tools',
            headers=h('north-alex')
        ).json())
        assert c.get('/audit/verify', headers=h('north-alex')).status_code == 403
        x = c.post('/tasks', headers=h('north-alex'), json={'request': 'request access to vpn'}).json()
        ref = x['id']
        assert c.post(
            f'/approvals/{ref}/decision',
            headers=h('north-alex'),
            json={'decision': 'approve'}
        ).status_code == 403
        assert c.post(
            f'/approvals/{ref}/decision',
            headers=h('north-taylor'),
            json={'decision': 'approve'}
        ).status_code == 404
        assert c.get(f'/tasks/{ref}/trace', headers=h('south-alex')).status_code == 404
        assert c.post(
            f'/approvals/{ref}/decision',
            headers=h('north-morgan'),
            json={'decision': 'approve'}
        ).status_code == 200
        assert c.get(f'/tasks/{ref}', headers=h('north-alex')).json()['status'] == 'resolved'
        assert c.get('/audit/verify', headers=h('north-morgan')).json()['valid']
        assert c.post(
            '/tasks',
            headers=h('north-alex'),
            json={'request': 'find alex', 'tenant': 'south'}
        ).status_code == 422
