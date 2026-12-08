"""Optional hosted classifier for read-only questions outside the local router."""
import os

import httpx

from .db import now
from .router import Plan, TOPICS


class HostedRouter:
    def __init__(self, store):
        self.store = store
        self.url = os.getenv('OPS_MODEL_URL', '').rstrip('/')
        self.key = os.getenv('OPS_MODEL_KEY', '')
        self.small = os.getenv('OPS_SMALL_MODEL', '')
        self.large = os.getenv('OPS_LARGE_MODEL', '')
        self.enabled = bool(self.url and self.key and self.small)

    def classify(self, actor, task, request):
        # Token reservations are intentionally conservative and never refunded on errors.
        reserved = 4096
        with self.store.connect(True) as db:
            if not db.execute(
                'UPDATE budget SET model_reserved=model_reserved+? WHERE tenant=? AND model_reserved+?<=model_limit',
                (reserved, actor.tenant, reserved)
            ).rowcount:
                return None
        model = self.large if len(request.split()) > 25 and self.large else self.small
        try:
            response = httpx.post(self.url + '/chat/completions', headers={'Authorization': 'Bearer ' + self.key}, json={
                'model': model, 'temperature': 0, 'max_tokens': 20,
                'messages': [
                    {
                        'role': 'system',
                        'content': 'Classify a policy question. Output exactly one topic or unknown: ' + ', '.join(TOPICS) + ', unknown. Never select a write action.'
                    },
                    {'role': 'user', 'content': request}
                ]
            }, timeout=10)
            response.raise_for_status()
            data = response.json()
            topic = data['choices'][0]['message']['content'].strip().lower()
            usage = data.get('usage', {})
            with self.store.connect(True) as db:
                db.execute(
                    'INSERT INTO model_usage VALUES (?,?,?,?,?,?,?)',
                    (
                        actor.tenant,
                        task,
                        model,
                        usage.get('prompt_tokens'),
                        usage.get('completion_tokens'),
                        reserved,
                        now()
                    )
                )
                self.store.audit(
                    db,
                    actor.tenant,
                    task,
                    actor.name,
                    'model_routed',
                    {
                        'model': model,
                        'input_tokens': usage.get('prompt_tokens'),
                        'output_tokens': usage.get('completion_tokens'),
                        'reserved': reserved
                    }
                )
            return Plan('policy', topic) if topic in TOPICS else None
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            self.store.event(
                actor.tenant,
                task,
                actor.name,
                'model_failed',
                {'model': model, 'reserved': reserved}
            )
            return None
