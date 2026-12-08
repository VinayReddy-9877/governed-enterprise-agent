import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from .db import Store, load_key
from .identity import authenticate
from .runtime import Runtime
from .seed import seed
from .tools import ToolError


class Submission(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request: str = Field(min_length=1, max_length=2000)
    idempotency_key: str | None = Field(None, min_length=8, max_length=80, pattern=r'^[a-zA-Z0-9_-]+$')


class Decision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    decision: Literal['approve', 'reject']


def create_app(store=None, demo=False):
    @asynccontextmanager
    async def lifespan(app):
        database = store
        if database is None:
            state = Path(os.getenv('OPS_STATE', 'state'))
            database = Store(state / 'ops.db', load_key(state / 'signing.key'))
        if demo or os.getenv('OPS_DEMO') == '1':
            seed(database)
        app.state.runtime = Runtime(database)
        try:
            yield
        finally:
            app.state.runtime.close()

    app = FastAPI(title='Employee Operations', version='0.1.0', lifespan=lifespan)
    bearer = HTTPBearer(auto_error=False)

    def identity(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if credentials is None:
            raise HTTPException(401, 'Bearer token required', headers={'WWW-Authenticate': 'Bearer'})
        try:
            return authenticate(request.app.state.runtime.store, credentials.credentials)
        except PermissionError as exc:
            raise HTTPException(401, 'Invalid credentials') from exc

    def runtime(request: Request):
        return request.app.state.runtime

    @app.get('/', response_class=HTMLResponse, include_in_schema=False)
    def console():
        return Path(__file__).with_name('console.html').read_text(encoding='utf-8')

    @app.get('/health')
    def health(rt=Depends(runtime)):
        return {
            'status': 'ok',
            'registered_tools': len(rt.registry.tools),
            'services': len(rt.registry.clients)
        }

    @app.get('/me')
    def me(actor=Depends(identity)):
        return {
            'tenant': actor.tenant,
            'name': actor.name,
            'role': actor.role,
            'scopes': sorted(actor.scopes)
        }

    @app.get('/tools')
    def tools(actor=Depends(identity), rt=Depends(runtime)):
        from .tools import TOOLS
        allowed = {
            name for group in TOOLS.values() for name,
            (_, scope, _) in group.items() if scope in actor.scopes
        }
        return [tool for name, (_, tool) in rt.registry.tools.items() if name in allowed]

    @app.post('/tasks')
    def submit(body: Submission, actor=Depends(identity), rt=Depends(runtime)):
        try:
            return rt.submit(actor, body.request, body.idempotency_key)
        except PermissionError as exc:
            raise HTTPException(409, 'Idempotency key already used') from exc

    @app.get('/tasks')
    def tasks(actor=Depends(identity), rt=Depends(runtime)):
        return rt.list_tasks(actor)

    @app.get('/tasks/{task}')
    def task_detail(task: str, actor=Depends(identity), rt=Depends(runtime)):
        try:
            return rt.read_task(actor, task)
        except PermissionError as exc:
            raise HTTPException(404, 'Task not found') from exc

    @app.post('/tasks/{task}/resume')
    def resume(task: str, actor=Depends(identity), rt=Depends(runtime)):
        try:
            return rt.resume(actor, task)
        except PermissionError as exc:
            raise HTTPException(404, 'Task not found') from exc

    @app.get('/tasks/{task}/trace')
    def replay(task: str, actor=Depends(identity), rt=Depends(runtime)):
        try:
            return rt.replay(actor, task)
        except PermissionError as exc:
            raise HTTPException(404, 'Task not found') from exc

    @app.get('/approvals')
    def approvals(actor=Depends(identity), rt=Depends(runtime)):
        with rt.store.connect() as db:
            rows = db.execute(
                'SELECT id,owner,manager,kind,target,status FROM approvals WHERE tenant=? AND (owner=? OR manager=?) ORDER BY id',
                (actor.tenant, actor.name, actor.name)
            ).fetchall()
        return [dict(row) for row in rows]

    @app.post('/approvals/{task}/decision')
    def decision(task: str, body: Decision, actor=Depends(identity), rt=Depends(runtime)):
        if actor.role != 'manager':
            raise HTTPException(403, 'Manager permission required')
        # Do not expose or charge for arbitrary foreign task identifiers.
        with rt.store.connect() as db:
            row = db.execute(
                'SELECT manager FROM approvals WHERE tenant=? AND id=? AND manager=?',
                (actor.tenant, task, actor.name)
            ).fetchone()
        if not row:
            raise HTTPException(404, 'Approval not found')
        try:
            return rt.decide(actor, task, body.decision)
        except ToolError as exc:
            raise HTTPException(
                {'forbidden': 403, 'not_found': 404, 'conflict': 409, 'budget': 429}.get(exc.code, 503),
                str(exc)
            ) from exc

    @app.get('/audit/verify')
    def audit(actor=Depends(identity), rt=Depends(runtime)):
        if actor.role != 'manager':
            raise HTTPException(403, 'Manager permission required')
        return {'tenant': actor.tenant, 'valid': rt.store.verify(actor.tenant)}

    @app.get('/usage')
    def usage(actor=Depends(identity), rt=Depends(runtime)):
        if actor.role != 'manager':
            raise HTTPException(403, 'Manager permission required')
        with rt.store.connect() as db:
            row = db.execute(
                'SELECT tool_limit,used,model_limit,model_reserved FROM budget WHERE tenant=?',
                (actor.tenant,)
            ).fetchone()
        return dict(row)

    return app


app = create_app()
