"""Import and replay anonymized ServiceNow incidents through the ticket service."""
import argparse
import csv
import hashlib
import json
import re
import secrets
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from ops_agent.db import Store, load_key
from ops_agent.identity import lookup
from ops_agent.runtime import Runtime
from ops_agent.seed import seed

SOURCE = 'https://doi.org/10.24432/C57S4H'
DOWNLOAD_URL = 'https://archive.ics.uci.edu/static/public/498/incident%2Bmanagement%2Bprocess%2Benriched%2Bevent%2Blog.zip'
EXPECTED_COUNTS = (141712, 24918)


def download_csv(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        archive = Path(temp) / 'source.zip'
        candidate = Path(temp) / 'incident_event_log.csv'
        with urlopen(DOWNLOAD_URL, timeout=60) as response, archive.open('wb') as target:
            shutil.copyfileobj(response, target)
        with ZipFile(archive) as source:
            members = [name for name in source.namelist() if Path(name).name == candidate.name]
            if len(members) != 1:
                raise ValueError('Expected one incident_event_log.csv in the UCI archive')
            with source.open(members[0]) as stream, candidate.open('wb') as target:
                shutil.copyfileobj(stream, target)
        rows, tickets = load_incidents(candidate)
        check_counts(rows, len(tickets))
        candidate.replace(path)
    return path


def check_counts(rows, incidents):
    if (rows, incidents) != EXPECTED_COUNTS:
        raise ValueError(f'Expected {EXPECTED_COUNTS} (events, incidents), got {(rows, incidents)}')

TENANT = 'historical-demo'
FIELDS = {'number', 'sys_updated_at', 'sys_mod_count', 'priority', 'incident_state', 'category'}


def event_order(row):
    stamp = datetime.strptime(row['sys_updated_at'].strip(), '%d/%m/%Y %H:%M')
    count = int(row['sys_mod_count'])
    return stamp, count


def load_incidents(path):
    latest = {}
    rows = 0
    with Path(path).open(encoding='utf-8-sig', newline='') as source:
        reader = csv.DictReader(source)
        if not FIELDS.issubset(reader.fieldnames or []):
            raise ValueError('Expected the original UCI incident_event_log.csv columns')
        for row in reader:
            rows += 1
            incident = row['number'].strip()
            if not re.fullmatch(r'INC\d+', incident):
                raise ValueError(f'Invalid incident ID on CSV row {rows + 1}')
            order = event_order(row)
            priority = row['priority'].strip()
            if not re.match(r'^[1-4](?:\s*-|$)', priority):
                raise ValueError(f'Unknown priority on CSV row {rows + 1}')
            ticket = {
                'id': incident,
                'title': f"ServiceNow {incident}",
                'body': json.dumps({key: row[key] for key in (
                    'incident_state',
                    'category',
                    'priority',
                    'sys_updated_at'
                )}),
                'priority': 'high' if priority[0] in '12' else 'normal',
            }
            if incident not in latest or order >= latest[incident][0]:
                latest[incident] = order, ticket
    if not latest:
        raise ValueError('CSV contains no incidents')
    return rows, [latest[key][1] for key in sorted(latest)]


def import_tickets(store, tickets):
    # Historical records are assigned to a synthetic archive operator, not their original callers.
    seed(store, tenants=(TENANT,), limit=100000)
    with store.connect(True) as db:
        db.execute(
            'DELETE FROM tickets WHERE tenant=? AND owner=? AND id LIKE ?',
            (TENANT, 'alex', 'INC%')
        )
        db.executemany('INSERT INTO tickets VALUES (?,?,?,?,?,?)', [
            (TENANT, t['id'], 'alex', t['title'], t['body'], t['priority']) for t in tickets
        ])


def replay(path, report, require_full=False):
    rows, tickets = load_incidents(path)
    if require_full:
        check_counts(rows, len(tickets))
    expected = [{k: t[k] for k in ('id', 'title', 'priority')} for t in tickets]
    with tempfile.TemporaryDirectory() as temp:
        store = Store(Path(temp) / 'replay.db', secrets.token_bytes(32))
        import_tickets(store, tickets)
        seed(store, tenants=('south',))
        rt = Runtime(store)
        try:
            actor = lookup(store, TENANT, 'alex')
            seen = []
            offset = 0
            durations = []
            pages = 0
            while offset is not None:
                start = time.perf_counter()
                result = rt.call(actor, 'archive-replay', 'ticket_list', {'offset': offset, 'limit': 20})
                durations.append((time.perf_counter() - start) * 1000)
                seen.extend(result['items'])
                pages += 1
                next_offset = result['next_offset']
                if next_offset is not None and next_offset <= offset:
                    raise RuntimeError('Pagination did not advance')
                offset = next_offset
            blocked = []
            for tenant, name in ((TENANT, 'sam'), ('south', 'alex')):
                result = rt.call(lookup(store, tenant, name), 'archive-isolation', 'ticket_list', {})
                blocked.extend(result['items'])
            audit_ok = store.verify(TENANT) and store.verify('south')
        finally:
            rt.close()
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    result = {
        'source': SOURCE,
        'published_counts_match': (rows, len(tickets)) == EXPECTED_COUNTS,
        'file_sha256': digest.hexdigest(),
        'event_rows': rows, 'unique_incidents': len(tickets), 'mcp_pages': pages,
        'returned_incidents': len(seen), 'exact_ordered_match': seen == expected,
        'unauthorized_records_returned': len(blocked), 'isolation_checks': 2,
        'audit_verified': audit_ok, 'p95_page_ms': round(
            sorted(durations)[max(0, (95 * len(durations) + 99) // 100 - 1)],
            3
        ),
    }
    report = Path(report)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path, nargs='?', default=Path('data/incident_event_log.csv'))
    parser.add_argument(
        '--download',
        action='store_true',
        help='Download and validate the original UCI archive'
    )
    parser.add_argument('--out', default='reports/real_incident_replay.json')
    parser.add_argument(
        '--import-state',
        type=Path,
        help='Optional local demo state directory; stop the API first'
    )
    args = parser.parse_args()
    if args.download:
        download_csv(args.csv)
    result = replay(args.csv, args.out, require_full=True)
    print(json.dumps(result, indent=2))
    if not result['exact_ordered_match'] or result['unauthorized_records_returned'] or not result['audit_verified']:
        raise SystemExit(1)
    if args.import_state:
        _, tickets = load_incidents(args.csv)
        store = Store(args.import_state / 'ops.db', load_key(args.import_state / 'signing.key'))
        import_tickets(store, tickets)


if __name__ == '__main__':
    main()
