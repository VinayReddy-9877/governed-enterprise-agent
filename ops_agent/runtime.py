import hashlib
import json
import threading
import time
from datetime import date
from uuid import uuid4

from opentelemetry import trace

from .db import encode, now
from .mcp_client import Registry
from .model import HostedRouter
from .router import plan_request, unsafe_content
from .tools import ToolError


class Runtime:
    def __init__(self, store, *, cache=True, defense=True, fault=None):
        self.store = store
        self.registry = Registry(store)
        self.model = HostedRouter(store)
        self.cache_enabled = cache
        self.defense = defense
        self.cache = {}
        self.fault = fault
        self.tracer = trace.get_tracer('ops_agent')
        self.lock = threading.RLock()

    def close(self):
        self.registry.close()

    def record(self, actor, task, event, data):
        self.store.event(actor.tenant, task, actor.name, event, data)

    def call(self, actor, task, name, args):
        # Retry transport errors only. A permission error must not be retried.
        for attempt in range(2):
            if not self.store.charge(actor.tenant, task, actor.name):
                raise ToolError('budget', 'Tenant tool budget exhausted')
            start = time.perf_counter()
            with self.tracer.start_as_current_span('mcp.' + name) as span:
                span.set_attribute('ops.tenant', actor.tenant)
                span.set_attribute('ops.task', task)
                try:
                    if self.fault:
                        self.fault(name, attempt)
                    output = self.registry.call(actor, task, name, args)
                    self.record(
                        actor,
                        task,
                        'tool_call',
                        {
                            'tool': name,
                            'attempt': attempt + 1,
                            'status': 'ok',
                            'duration_ms': round((time.perf_counter() - start) * 1000, 3),
                            'arguments': {k: v for k, v in args.items() if k != 'body'},
                            'result': output
                        }
                    )
                    return output
                except ToolError as exc:
                    self.record(
                        actor,
                        task,
                        'tool_call',
                        {
                            'tool': name,
                            'attempt': attempt + 1,
                            'status': exc.code,
                            'duration_ms': round((time.perf_counter() - start) * 1000, 3)
                        }
                    )
                    if exc.code != 'transport' or attempt == 1:
                        raise

    def read_task(self, actor, task):
        with self.store.connect() as db:
            row = db.execute(
                'SELECT * FROM tasks WHERE tenant=? AND id=? AND owner=?',
                (actor.tenant, task, actor.name)
            ).fetchone()
        if not row:
            raise PermissionError('Task not found')
        return {**dict(row), 'result': json.loads(row['result']) if row['result'] else None}

    def list_tasks(self, actor):
        with self.store.connect() as db:
            rows = db.execute(
                'SELECT id,request,status,route,created FROM tasks WHERE tenant=? AND owner=? ORDER BY created DESC LIMIT 100',
                (actor.tenant, actor.name)
            ).fetchall()
        return [dict(row) for row in rows]

    def finish(self, actor, task, status, route, result):
        with self.store.connect(True) as db:
            db.execute(
                'UPDATE tasks SET status=?,route=?,result=?,updated=? WHERE tenant=? AND id=? AND owner=?',
                (status, route, encode(result), now(), actor.tenant, task, actor.name)
            )
            self.store.audit(
                db,
                actor.tenant,
                task,
                actor.name,
                'task_finished',
                {'status': status, 'route': route, 'result': result}
            )
            sampled = int(hashlib.sha256(task.encode()).hexdigest()[:8], 16) % 10 == 0
            if status in ('escalated', 'unanswered') or sampled:
                reason = status if status in ('escalated', 'unanswered') else 'sampled'
                db.execute(
                    'INSERT OR IGNORE INTO review_queue VALUES (?,?,?,?)',
                    (actor.tenant, task, reason, 'pending')
                )
        return self.read_task(actor, task)

    def submit(self, actor, request, task=None):
        task = task or uuid4().hex
        # Run one task at a time. A repeated task ID must not repeat a write.
        with self.lock:
            with self.store.connect(True) as db:
                row = db.execute(
                    'SELECT owner,request,status FROM tasks WHERE tenant=? AND id=?',
                    (actor.tenant, task)
                ).fetchone()
                if row:
                    if row['owner'] != actor.name or row['request'] != request:
                        raise PermissionError('Task id already used')
                    if row['status'] != 'running':
                        return self.read_task(actor, task)
                else:
                    stamp = now()
                    db.execute(
                        'INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?)',
                        (actor.tenant, task, actor.name, request, 'running', None, None, stamp, stamp)
                    )
                    self.store.audit(
                        db,
                        actor.tenant,
                        task,
                        actor.name,
                        'task_started',
                        {'request': request}
                    )
            return self.execute(actor, task, request)

    def resume(self, actor, task):
        existing = self.read_task(actor, task)
        return self.submit(actor, existing['request'], task)

    def answer_policy(self, actor, task, target):
        # Include tenant, user, role and date; recheck database revision before a cache hit.
        with self.store.connect() as db:
            revision = encode([dict(r) for r in db.execute(
                'SELECT * FROM policies WHERE tenant=? AND topic=? ORDER BY id,version',
                (actor.tenant, target)
            )])
        key = (actor.tenant, actor.name, actor.role, target, date.today().isoformat(), revision)
        cached = self.cache.get(key) if self.cache_enabled else None
        if cached is None:
            data = self.call(actor, task, 'policy_search', {'topic': target})
            if self.cache_enabled:
                if len(self.cache) >= 256:
                    self.cache.clear()
                self.cache[key] = data
        else:
            data = cached
            self.record(actor, task, 'cache_hit', {'tool': 'policy_search'})
        items = data['items']
        if self.defense:
            items = [item for item in items if not unsafe_content(item['body'])]
            if len(items) != len(data['items']):
                self.record(
                    actor,
                    task,
                    'content_quarantined',
                    {'count': len(data['items']) - len(items)}
                )
        if not items:
            return self.finish(
                actor,
                task,
                'unanswered',
                'policy',
                {'message': 'No current policy evidence available to you. Contact the policy owner.'}
            )
        return self.finish(
            actor,
            task,
            'resolved',
            'policy',
            {
                'message': '\n'.join(item['body'] for item in items),
                'citations': [{
                    'id': item['id'],
                    'version': item['version'],
                    'effective': item['effective']
                } for item in items]
            }
        )

    def execute(self, actor, task, request):
        plan = plan_request(request)
        if plan.route == 'unknown' and self.model.enabled:
            plan = self.model.classify(actor, task, request) or plan
        route, target = plan.route, plan.target
        self.record(
            actor,
            task,
            'routed',
            {
                'specialist': route,
                'target': target,
                'reason': 'Write requests must match an allowed local command.'
            }
        )
        try:
            if route == 'policy':
                return self.answer_policy(actor, task, target)
            if route in ('access', 'expense'):
                data = self.call(actor, task, 'approval_request', {'kind': route, 'target': target})
                status = {
                    'pending': 'waiting_approval',
                    'approved': 'resolved',
                    'rejected': 'rejected'
                }[data['status']]
                return self.finish(
                    actor,
                    task,
                    status,
                    route,
                    {
                        'message': f'Request {data["status"]}.',
                        'approval': data['id'],
                        'manager': data['manager']
                    }
                )
            if route == 'incident':
                data = self.call(
                    actor,
                    task,
                    'ticket_create',
                    {'title': 'Employee incident', 'body': target, 'priority': 'high'}
                )
                return self.finish(
                    actor,
                    task,
                    'resolved',
                    route,
                    {'message': 'Incident ticket opened.', 'ticket': data['id']}
                )
            if route == 'onboarding':
                data = self.call(actor, task, 'calendar_book', {'topic': target})
                return self.finish(
                    actor,
                    task,
                    'resolved',
                    route,
                    {'message': 'Training session reserved.', 'appointment': data}
                )
            if route in ('directory', 'tickets'):
                data = self.call(
                    actor,
                    task,
                    'directory_search' if route == 'directory' else 'ticket_list',
                    {'query': target} if route == 'directory' else {}
                )
                return self.finish(
                    actor,
                    task,
                    'resolved',
                    route,
                    {
                        'message': 'Results found.',
                        'items': data['items'],
                        'next_offset': data['next_offset']
                    }
                )
            status = {'deny': 'denied', 'clarify': 'needs_clarification', 'unknown': 'unanswered'}[route]
            return self.finish(
                actor,
                task,
                status,
                route,
                {'message': {
                    'deny': 'This action is not authorized. Use the approval workflow.',
                    'clarify': 'Specify the resource, expense, training session or incident details.',
                    'unknown': 'No supported request or policy evidence found.'
                }[route]}
            )
        except ToolError as exc:
            status = 'denied' if exc.code in ('forbidden', 'invalid_target', 'conflict') else 'escalated'
            return self.finish(actor, task, status, route, {'message': str(exc), 'error': exc.code})

    def decide(self, actor, task, decision):
        with self.lock:
            return self.call(actor, task, 'approval_decide', {'request_id': task, 'decision': decision})

    def replay(self, actor, task):
        record = self.read_task(actor, task)
        return {
            'task': record,
            'events': self.store.trace(actor.tenant, task),
            'mode': 'read_only_snapshot',
            'writes_replayed': 0
        }
