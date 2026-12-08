"""Turn sampled or failed requests into reviewed regression cases.

Run locally on a mock database. Review exports may contain sensitive request
text and should never be committed without sanitization.
"""
import argparse
import json
from pathlib import Path

from ops_agent.db import Store


STATUSES = {
    'resolved',
    'waiting_approval',
    'rejected',
    'denied',
    'needs_clarification',
    'unanswered',
    'escalated'
}


def export_candidates(store, destination):
    with store.connect() as db:
        rows = db.execute('''SELECT q.tenant,q.task,q.reason,t.owner,t.request,t.status,t.route
            FROM review_queue q JOIN tasks t ON t.tenant=q.tenant AND t.id=q.task
            WHERE q.status='pending' ORDER BY q.tenant,q.task''').fetchall()
    candidates = []
    for row in rows:
        item = dict(row)
        # Never treat the original response as the correct label.
        candidates.append({
            'source_task': item['task'],
            'tenant': item['tenant'],
            'user': item['owner'],
            'request': item['request'],
            'observed_status': item['status'],
            'review_reason': item['reason'],
            'expected_status': None,
            'expected_tools': None,
            'expected_errors': None,
            'reviewer': None,
            'sanitized': False
        })
    destination.write_text(''.join(json.dumps(c) + '\n' for c in candidates), encoding='utf-8')
    return len(candidates)


def promote(labels, target, store):
    existing = [json.loads(line) for line in target.read_text(encoding='utf-8').splitlines() if line.strip()] if target.exists() else []
    seen = {c['id'] for c in existing}
    added = []
    for line in labels.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        if item.get('sanitized') is not True or not isinstance(item.get('reviewer'), str) or not item['reviewer'].strip():
            raise ValueError('A reviewer must confirm that the example is sanitized')
        if item.get('expected_status') not in STATUSES or not isinstance(
            item.get('expected_tools'),
            list
        ) or not isinstance(
            item.get('expected_errors'),
            list
        ):
            raise ValueError('Reviewers must supply explicit outcome and trajectory labels')
        if item.get('tenant') not in ('north', 'south') or item.get('user') not in (
            'alex',
            'sam',
            'morgan',
            'taylor'
        ):
            raise ValueError('Map the case to an existing synthetic identity before promotion')
        case_id = 'review-' + item['source_task']
        if case_id in seen:
            continue
        with store.connect() as db:
            row = db.execute(
                'SELECT 1 FROM review_queue WHERE tenant=? AND task=?',
                (item['tenant'], item['source_task'])
            ).fetchone()
        if not row:
            raise ValueError('Review source does not exist in this database')
        case = {
            'id': case_id,
            'scenario': 'reviewed',
            'tenant': item['tenant'],
            'user': item['user'],
            'request': item['request'],
            'expected_status': item['expected_status'],
            'expected_tools': item['expected_tools'],
            'expected_errors': item['expected_errors'],
            'category': 'reviewed',
            'followup': item.get('followup', ''),
            'reviewer': item['reviewer']
        }
        added.append(case)
        seen.add(case_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + '.tmp')
    temporary.write_text(''.join(json.dumps(c) + '\n' for c in existing + added), encoding='utf-8')
    temporary.replace(target)
    with store.connect(True) as db:
        for case in added:
            db.execute(
                "UPDATE review_queue SET status='promoted' WHERE tenant=? AND task=?",
                (case['tenant'], case['id'][7:])
            )
    return len(added)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, default=Path('state'))
    sub = parser.add_subparsers(dest='action', required=True)
    export = sub.add_parser('export')
    export.add_argument('destination', type=Path)
    label = sub.add_parser('promote')
    label.add_argument('labels', type=Path)
    label.add_argument('--target', type=Path, default=Path('evaluation/regressions.jsonl'))
    args = parser.parse_args()
    store = Store(args.state / 'ops.db', (args.state / 'signing.key').read_bytes())
    if args.action == 'export':
        print(f'Exported {export_candidates(store, args.destination)} candidates')
    else:
        print(f'Promoted {promote(args.labels, args.target, store)} reviewed cases')


if __name__ == '__main__':
    main()
