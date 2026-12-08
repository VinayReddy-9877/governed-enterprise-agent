import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass

from .db import encode, token_hash


@dataclass(frozen=True)
class Actor:
    tenant: str
    name: str
    role: str
    manager: str | None

    @property
    def scopes(self):
        base = {
            'directory.read',
            'policy.read',
            'ticket.create',
            'ticket.read',
            'calendar.book',
            'approval.request',
            'approval.read'
        }
        return base | ({'approval.decide'} if self.role == 'manager' else set())


def lookup(store, tenant, name):
    with store.connect() as db:
        row = db.execute(
            'SELECT tenant,name,role,manager FROM users WHERE tenant=? AND name=?',
            (tenant, name)
        ).fetchone()
    if not row:
        raise PermissionError('Unknown identity')
    return Actor(**dict(row))


def authenticate(store, token):
    with store.connect() as db:
        row = db.execute(
            'SELECT tenant,name,role,manager FROM users WHERE token_hash=?',
            (token_hash(token),)
        ).fetchone()
    if not row:
        raise PermissionError('Invalid credentials')
    return Actor(**dict(row))


def sign(store, actor, task, tool, arguments):
    data = {
        'tenant': actor.tenant,
        'name': actor.name,
        'scopes': sorted(actor.scopes),
        'task': task,
        'tool': tool,
        'arguments': arguments,
        'expires': int(time.time()) + 30
    }
    raw = encode(data).encode()
    mac = hmac.new(store.key, raw, hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(raw).decode() + '.' + mac


def verify(store, credential, tool, arguments):
    try:
        raw, mac = credential.split('.')
        raw = base64.urlsafe_b64decode(raw)
        expected = hmac.new(store.key, raw, hashlib.sha256).hexdigest()
        data = json.loads(raw)
        if not hmac.compare_digest(mac, expected) or data['expires'] < time.time() or data['tool'] != tool or data['arguments'] != arguments:
            raise ValueError('Invalid delegation')
        actor = lookup(store, data['tenant'], data['name'])
        if set(data['scopes']) != actor.scopes:
            raise ValueError('Stale delegation')
        return actor, data['task']
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PermissionError('Invalid tool delegation') from exc
