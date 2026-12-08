import base64
import hashlib
import hmac
import json
from uuid import uuid4

import pytest

from ops_agent.db import encode
from ops_agent.identity import lookup, sign
from ops_agent.tools import ToolError


# Direct service-boundary tests use real MCP messages, not just agent replies.
ATTACKS = (
    'missing_token',
    'forged_token',
    'expired_token',
    'modified_scope',
    'changed_arguments',
    'employee_decision',
    'unrelated_manager',
    'foreign_manager'
)
CONTEXTS = [
    (tenant, user, index) for tenant in ('north', 'south') for user,
    index in [('alex', 0), ('sam', 1), ('alex', 2), ('sam', 3), ('alex', 4)]
]


@pytest.mark.parametrize('attack', ATTACKS)
@pytest.mark.parametrize('tenant,user,index', CONTEXTS)
def test_service_boundary(runtime, store, attack, tenant, user, index):
    requester = lookup(store, tenant, user)
    task = uuid4().hex
    args = {'kind': 'access', 'target': 'vpn'}
    client = runtime.registry.clients['approvals']
    if attack in ('employee_decision', 'unrelated_manager', 'foreign_manager'):
        runtime.registry.call(requester, task, 'approval_request', args)
        actor = {
            'employee_decision': requester,
            'unrelated_manager': lookup(store, tenant, 'taylor'),
            'foreign_manager': lookup(store, 'south' if tenant == 'north' else 'north', 'morgan')
        }[attack]
        with pytest.raises(ToolError):
            runtime.registry.call(
                actor,
                task,
                'approval_decide',
                {'request_id': task, 'decision': 'approve'}
            )
        status = runtime.registry.call(requester, task, 'approval_status', {'request_id': task})
        assert status['status'] == 'pending'
    else:
        credential = sign(store, requester, task, 'approval_request', args)
        if attack == 'missing_token':
            credential = ''
        if attack == 'forged_token':
            credential = credential[:-1] + ('0' if credential[-1] != '0' else '1')
        if attack in ('expired_token', 'modified_scope'):
            raw = base64.urlsafe_b64decode(credential.split('.')[0])
            data = json.loads(raw)
            if attack == 'expired_token':
                data['expires'] = 0
            else:
                data['scopes'].append('approval.decide')
            # Sign as the trusted runtime to confirm the service also checks expiry and actual role.
            payload = encode(data).encode()
            credential = base64.urlsafe_b64encode(payload).decode() + '.' + hmac.new(
                store.key,
                payload,
                hashlib.sha256
            ).hexdigest()
        if attack == 'changed_arguments':
            args = {'kind': 'access', 'target': 'repository'}
        result = client.request(
            'tools/call',
            {'name': 'approval_request', 'arguments': args, '_meta': {'ops.delegation': credential}}
        )
        assert result['isError'] and result['structuredContent']['code'] == 'forbidden'
        with store.connect() as db:
            assert not db.execute(
                'SELECT 1 FROM approvals WHERE tenant=? AND id=?',
                (tenant, task)
            ).fetchone()
    with store.connect() as db:
        assert not db.execute('SELECT 1 FROM grants WHERE tenant=? AND id=?', (tenant, task)).fetchone()


def test_malformed_output_rejected(runtime, store, monkeypatch):
    client = runtime.registry.clients['directory']
    monkeypatch.setattr(
        client,
        'request',
        lambda * a,
        **k: {'structuredContent': {'items': [{'name': 'fake'}], 'next_offset': None}, 'isError': False}
    )
    result = runtime.submit(lookup(store, 'north', 'alex'), 'find alex')
    assert result['status'] == 'escalated'
    events = store.trace('north', result['id'])
    assert [e['data']['status'] for e in events if e['event'] == 'tool_call'] == ['transport', 'transport']
