import hashlib
import hmac
import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    tenant TEXT, name TEXT, role TEXT NOT NULL, manager TEXT,
    token_hash TEXT UNIQUE NOT NULL, PRIMARY KEY (tenant, name)
);
CREATE TABLE IF NOT EXISTS policies (
    tenant TEXT, id TEXT, topic TEXT, version INTEGER, effective TEXT,
    expires TEXT, role TEXT, body TEXT, PRIMARY KEY (tenant,id,version)
);
CREATE TABLE IF NOT EXISTS tasks (
    tenant TEXT, id TEXT, owner TEXT, request TEXT, status TEXT,
    route TEXT, result TEXT, created TEXT, updated TEXT,
    PRIMARY KEY (tenant,id)
);
CREATE TABLE IF NOT EXISTS tickets (
    tenant TEXT, id TEXT, owner TEXT, title TEXT, body TEXT, priority TEXT,
    PRIMARY KEY (tenant,id)
);
CREATE TABLE IF NOT EXISTS appointments (
    tenant TEXT, id TEXT, owner TEXT, topic TEXT, slot TEXT,
    PRIMARY KEY (tenant,id)
);
CREATE TABLE IF NOT EXISTS approvals (
    tenant TEXT, id TEXT, owner TEXT, manager TEXT, kind TEXT, target TEXT,
    status TEXT, decided_by TEXT, PRIMARY KEY (tenant,id)
);
CREATE TABLE IF NOT EXISTS grants (
    tenant TEXT, id TEXT, owner TEXT, kind TEXT, target TEXT, approved_by TEXT,
    PRIMARY KEY (tenant,id)
);
CREATE TABLE IF NOT EXISTS audit (
    tenant TEXT, seq INTEGER, task TEXT, actor TEXT, event TEXT, data TEXT,
    created TEXT, previous TEXT, digest TEXT, PRIMARY KEY (tenant,seq)
);
CREATE TABLE IF NOT EXISTS budget (
    tenant TEXT PRIMARY KEY, tool_limit INTEGER, used INTEGER DEFAULT 0,
    model_limit INTEGER DEFAULT 100000, model_reserved INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS model_usage (
    tenant TEXT, task TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER,
    reserved INTEGER, created TEXT
);
CREATE TABLE IF NOT EXISTS review_queue (
    tenant TEXT, task TEXT, reason TEXT, status TEXT, PRIMARY KEY (tenant,task)
);
"""


class Store:
    def __init__(self, path, key):
        self.path = str(path)
        self.key = key
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def audit(self, db, tenant, task, actor, event, data):
        last = db.execute(
            "SELECT seq,digest FROM audit WHERE tenant=? ORDER BY seq DESC LIMIT 1",
            (tenant,)
        ).fetchone()
        seq, previous = (last['seq'] + 1, last['digest']) if last else (1, '0' * 64)
        created = now()
        payload = [tenant, seq, task, actor, event, data, created, previous]
        digest = hmac.new(self.key, encode(payload).encode(), hashlib.sha256).hexdigest()
        db.execute(
            "INSERT INTO audit VALUES (?,?,?,?,?,?,?,?,?)",
            (tenant, seq, task, actor, event, encode(data), created, previous, digest)
        )
        return digest

    def event(self, tenant, task, actor, event, data):
        with self.connect(True) as db:
            self.audit(db, tenant, task, actor, event, data)

    def verify(self, tenant):
        previous = '0' * 64
        with self.connect() as db:
            rows = db.execute('SELECT * FROM audit WHERE tenant=? ORDER BY seq', (tenant,)).fetchall()
        for seq, row in enumerate(rows, 1):
            payload = [
                tenant,
                seq,
                row['task'],
                row['actor'],
                row['event'],
                json.loads(row['data']),
                row['created'],
                previous
            ]
            digest = hmac.new(self.key, encode(payload).encode(), hashlib.sha256).hexdigest()
            if row['seq'] != seq or row['previous'] != previous or not hmac.compare_digest(row['digest'], digest):
                return False
            previous = digest
        return True

    def trace(self, tenant, task):
        with self.connect() as db:
            rows = db.execute(
                'SELECT seq,actor,event,data,created,digest FROM audit WHERE tenant=? AND task=? ORDER BY seq',
                (tenant, task)
            ).fetchall()
        return [{**dict(row), 'data': json.loads(row['data'])} for row in rows]

    def charge(self, tenant, task, actor):
        with self.connect(True) as db:
            changed = db.execute(
                'UPDATE budget SET used=used+1 WHERE tenant=? AND used<tool_limit',
                (tenant,)
            ).rowcount
            if not changed:
                return False
            self.audit(db, tenant, task, actor, 'tool_budget', {'units': 1})
            return True


def load_key(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open('xb') as out:
            out.write(secrets.token_bytes(32))
        path.chmod(0o600)
    except FileExistsError:
        pass
    key = path.read_bytes()
    if len(key) != 32:
        raise ValueError('Signing key must contain 32 bytes')
    return key


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()
