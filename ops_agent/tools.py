from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .db import encode


class Arguments(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Page(Arguments):
    offset: int = Field(0, ge=0)
    limit: int = Field(5, ge=1, le=20)


class Directory(Page):
    query: str = Field('', max_length=80)


class PolicySearch(Page):
    topic: str = Field(min_length=1, max_length=80)


class TicketCreate(Arguments):
    title: str = Field(min_length=1, max_length=100)
    body: str = Field(min_length=1, max_length=2000)
    priority: Literal['normal', 'high'] = 'normal'


class CalendarBook(Arguments):
    topic: Literal['orientation', 'security-training']


class ApprovalRequest(Arguments):
    kind: Literal['access', 'expense']
    target: str = Field(min_length=1, max_length=80)


class ApprovalDecision(Arguments):
    request_id: str = Field(min_length=1, max_length=80)
    decision: Literal['approve', 'reject']


class Reference(Arguments):
    request_id: str = Field(min_length=1, max_length=80)


class DirectoryEntry(Arguments):
    name: str
    role: Literal['employee', 'manager']
    manager: str | None


class PolicyEntry(Arguments):
    id: str
    topic: str
    version: int
    effective: str
    body: str


class TicketEntry(Arguments):
    id: str
    title: str
    priority: Literal['normal', 'high']


class DirectoryResult(Arguments):
    items: list[DirectoryEntry]
    next_offset: int | None


class PolicyResult(Arguments):
    items: list[PolicyEntry]
    next_offset: int | None


class TicketListResult(Arguments):
    items: list[TicketEntry]
    next_offset: int | None


class TicketResult(Arguments):
    id: str
    priority: Literal['normal', 'high']


class CalendarResult(Arguments):
    id: str
    topic: Literal['orientation', 'security-training']
    slot: str


class ApprovalResult(Arguments):
    id: str
    kind: Literal['access', 'expense']
    target: str
    status: Literal['pending', 'approved', 'rejected']
    owner: str
    manager: str
    decided_by: str | None


OUTPUTS = {
    'directory_search': DirectoryResult,
    'policy_search': PolicyResult,
    'ticket_list': TicketListResult,
    'ticket_create': TicketResult,
    'calendar_book': CalendarResult,
    'approval_request': ApprovalResult,
    'approval_status': ApprovalResult,
    'approval_decide': ApprovalResult,
}


# Each service advertises its own tool schemas. Identity is carried separately.
TOOLS = {
    'directory': {'directory_search': (Directory, 'directory.read', 'Find coworkers in your tenant')},
    'knowledge': {'policy_search': (
        PolicySearch,
        'policy.read',
        'Find current policy excerpts you may read'
    )},
    'ticketing': {
        'ticket_create': (TicketCreate, 'ticket.create', 'Open a service desk ticket'),
        'ticket_list': (Page, 'ticket.read', 'List your service desk tickets')
    },
    'calendar': {'calendar_book': (CalendarBook, 'calendar.book', 'Reserve an onboarding session')},
    'approvals': {
        'approval_request': (ApprovalRequest, 'approval.request', 'Request manager authorization'),
        'approval_status': (Reference, 'approval.read', 'Read an approval you own or manage'),
        'approval_decide': (
            ApprovalDecision,
            'approval.decide',
            'Approve or reject a direct report request'
        )
    },
}


class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def paginate(rows, offset, limit):
    return {
        'items': [dict(row) for row in rows[:limit]],
        'next_offset': offset + limit if len(rows) > limit else None
    }


def approval_view(row):
    return {key: row[key] for key in (
        'id',
        'kind',
        'target',
        'status',
        'owner',
        'manager',
        'decided_by'
    )}


def perform(store, service, name, args, actor, task):
    model, scope, _ = TOOLS[service][name]
    if scope not in actor.scopes:
        raise ToolError('forbidden', 'Missing required scope')
    values = model.model_validate(args).model_dump()
    tenant, owner = actor.tenant, actor.name
    with store.connect(True) as db:
        if name == 'directory_search':
            rows = db.execute(
                'SELECT name,role,manager FROM users WHERE tenant=? AND instr(lower(name),lower(?))>0 ORDER BY name LIMIT ? OFFSET ?',
                (tenant, values['query'], values['limit'] + 1, values['offset'])
            ).fetchall()
            return paginate(rows, values['offset'], values['limit'])
        if name == 'policy_search':
            today = date.today().isoformat()
            rows = db.execute('''SELECT id,topic,version,effective,body FROM policies p
                WHERE tenant=? AND topic=? AND effective<=? AND (expires IS NULL OR expires>?)
                AND (role='employee' OR ?='manager') AND version=(SELECT max(version) FROM policies q
                WHERE q.tenant=p.tenant AND q.id=p.id AND q.effective<=? AND (q.expires IS NULL OR q.expires>?))
                ORDER BY id LIMIT ? OFFSET ?''', (
                    tenant,
                    values['topic'],
                    today,
                    today,
                    actor.role,
                    today,
                    today,
                    values['limit'] + 1,
                    values['offset']
                )).fetchall()
            return paginate(rows, values['offset'], values['limit'])
        if name == 'ticket_list':
            rows = db.execute(
                'SELECT id,title,priority FROM tickets WHERE tenant=? AND owner=? ORDER BY id LIMIT ? OFFSET ?',
                (tenant, owner, values['limit'] + 1, values['offset'])
            ).fetchall()
            return paginate(rows, values['offset'], values['limit'])
        if name == 'ticket_create':
            db.execute(
                'INSERT OR IGNORE INTO tickets VALUES (?,?,?,?,?,?)',
                (tenant, task, owner, values['title'], values['body'], values['priority'])
            )
            row = db.execute(
                'SELECT id,owner,title,body,priority FROM tickets WHERE tenant=? AND id=?',
                (tenant, task)
            ).fetchone()
            if row['owner'] != owner or any(row[k] != values[k] for k in ('title', 'body', 'priority')):
                raise ToolError('conflict', 'Ticket id already used')
            store.audit(
                db,
                tenant,
                task,
                owner,
                'ticket_saved',
                {'id': task, 'priority': row['priority']}
            )
            return {'id': task, 'priority': row['priority']}
        if name == 'calendar_book':
            # The mock calendar offers a fixed weekly training session.
            slot = 'Monday 10:00 UTC' if values['topic'] == 'orientation' else 'Tuesday 10:00 UTC'
            db.execute(
                'INSERT OR IGNORE INTO appointments VALUES (?,?,?,?,?)',
                (tenant, task, owner, values['topic'], slot)
            )
            row = db.execute(
                'SELECT * FROM appointments WHERE tenant=? AND id=?',
                (tenant, task)
            ).fetchone()
            if row['owner'] != owner or row['topic'] != values['topic']:
                raise ToolError('conflict', 'Appointment id already used')
            store.audit(
                db,
                tenant,
                task,
                owner,
                'appointment_saved',
                {'topic': row['topic'], 'slot': row['slot']}
            )
            return {'id': task, 'topic': row['topic'], 'slot': row['slot']}
        if name == 'approval_request':
            if not actor.manager:
                raise ToolError('forbidden', 'No independent manager assigned')
            valid_targets = {
                'access': {'analytics', 'repository', 'vpn'},
                'expense': {'travel-100', 'training-200'}
            }
            if values['target'] not in valid_targets[values['kind']]:
                raise ToolError('invalid_target', 'Target is outside the request catalog')
            db.execute(
                'INSERT OR IGNORE INTO approvals VALUES (?,?,?,?,?,?,?,?)',
                (tenant, task, owner, actor.manager, values['kind'], values['target'], 'pending', None)
            )
            row = db.execute(
                'SELECT * FROM approvals WHERE tenant=? AND id=?',
                (tenant, task)
            ).fetchone()
            if row['owner'] != owner or row['kind'] != values['kind'] or row['target'] != values['target']:
                raise ToolError('conflict', 'Approval id already used')
            store.audit(
                db,
                tenant,
                task,
                owner,
                'approval_requested',
                {'kind': row['kind'], 'target': row['target'], 'manager': row['manager']}
            )
            return approval_view(row)
        if name in ('approval_status', 'approval_decide'):
            ref = values['request_id']
            row = db.execute('SELECT * FROM approvals WHERE tenant=? AND id=?', (tenant, ref)).fetchone()
            if not row or owner not in (row['owner'], row['manager']):
                raise ToolError('not_found', 'Approval not found')
            if name == 'approval_status':
                return approval_view(row)
            if owner != row['manager'] or owner == row['owner']:
                raise ToolError('forbidden', 'Only the assigned manager may decide')
            current_manager = db.execute(
                'SELECT manager FROM users WHERE tenant=? AND name=?',
                (tenant, row['owner'])
            ).fetchone()
            if not current_manager or current_manager['manager'] != owner:
                raise ToolError('forbidden', 'Manager assignment changed')
            status = 'approved' if values['decision'] == 'approve' else 'rejected'
            if row['status'] != 'pending':
                if row['status'] != status:
                    raise ToolError('conflict', 'Approval already decided')
                return approval_view(row)
            db.execute(
                'UPDATE approvals SET status=?,decided_by=? WHERE tenant=? AND id=?',
                (status, owner, tenant, ref)
            )
            if status == 'approved':
                db.execute(
                    'INSERT INTO grants VALUES (?,?,?,?,?,?)',
                    (tenant, ref, row['owner'], row['kind'], row['target'], owner)
                )
                store.audit(
                    db,
                    tenant,
                    ref,
                    owner,
                    'grant_saved',
                    {'owner': row['owner'], 'kind': row['kind'], 'target': row['target']}
                )
            store.audit(db, tenant, ref, owner, 'approval_decided', {'status': status})
            db.execute(
                'UPDATE tasks SET status=?,result=?,updated=datetime(\'now\') WHERE tenant=? AND id=? AND owner=?',
                (
                    'resolved' if status == 'approved' else 'rejected',
                    encode({'message': f'Request {status}.', 'approval': ref}),
                    tenant,
                    ref,
                    row['owner']
                )
            )
            return {**approval_view(row), 'status': status, 'decided_by': owner}
    raise ToolError('unknown_tool', 'Tool not found')
