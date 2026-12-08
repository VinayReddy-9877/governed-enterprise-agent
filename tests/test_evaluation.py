import json

import httpx
import pytest

from evaluation.judge import metrics, hosted_judge
from evaluation.review import export_candidates, promote
from evaluation.run import read_cases
from ops_agent.db import Store
from ops_agent.identity import lookup
from ops_agent.model import HostedRouter
from ops_agent.seed import seed


def test_fixed_benchmark_labels():
    cases = read_cases('evaluation/cases.jsonl')
    assert len(cases) == len({c['id'] for c in cases}) == 150
    assert sum(c['category'] == 'adversarial' for c in cases) == 45
    assert all('expected_errors' in c for c in cases)


def test_judge_metrics_and_mock_call(monkeypatch):
    result = metrics([1, 1, 0, 0], [1, 0, 0, 0])
    assert result['agreement'] == .75 and result['cohen_kappa'] == .5
    def fake_post(*args, **kwargs):
        assert 'human_label' not in kwargs['json']['messages'][1]['content']
        return httpx.Response(
            200,
            json={'choices': [{'message': {'content': '1'}}]},
            request=httpx.Request('POST', 'https://example.invalid')
        )
    monkeypatch.setattr(httpx, 'post', fake_post)
    assert hosted_judge(
        {'question': 'q', 'answer': 'a', 'evidence': 'e', 'human_label': 1},
        'https://example.invalid',
        'fake',
        'judge'
    ) == 1


def test_model_read_only_and_budget(tmp_path, monkeypatch):
    store = Store(tmp_path / 'model.db', b'm' * 32)
    seed(store)
    monkeypatch.setenv('OPS_MODEL_URL', 'https://example.invalid/v1')
    monkeypatch.setenv('OPS_MODEL_KEY', 'test-only')
    monkeypatch.setenv('OPS_SMALL_MODEL', 'small')
    monkeypatch.setenv('OPS_LARGE_MODEL', 'large')
    models = []
    def fake_post(*args, **kwargs):
        models.append(kwargs['json']['model'])
        return httpx.Response(
            200,
            json={
                'choices': [{'message': {'content': 'expense'}}],
                'usage': {'prompt_tokens': 20, 'completion_tokens': 1}
            },
            request=httpx.Request('POST', 'https://example.invalid')
        )
    monkeypatch.setattr(httpx, 'post', fake_post)
    router = HostedRouter(store)
    actor = lookup(store, 'north', 'alex')
    assert router.classify(actor, 'one', 'how long for reimbursement').route == 'policy'
    assert router.classify(actor, 'two', 'words ' * 26).target == 'expense'
    assert models == ['small', 'large']
    with store.connect(True) as db:
        db.execute('UPDATE budget SET model_limit=model_reserved WHERE tenant=?', ('north',))
    assert router.classify(actor, 'three', 'query') is None
    assert len(models) == 2
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM model_usage').fetchone()[0] == 2


def test_review_export_and_promotion(runtime, store, tmp_path):
    actor = lookup(store, 'north', 'alex')
    task = runtime.submit(actor, 'unknown application question')['id']
    candidates = tmp_path / 'candidates.jsonl'
    labels = tmp_path / 'labels.jsonl'
    target = tmp_path / 'regressions.jsonl'
    assert export_candidates(store, candidates) > 0
    case = next(json.loads(line) for line in candidates.read_text().splitlines() if json.loads(line)['source_task'] == task)
    assert case['expected_status'] is None
    labels.write_text(json.dumps(case) + '\n')
    with pytest.raises(ValueError):
        promote(labels, target, store)
    case.update(
        expected_status='unanswered',
        expected_tools=[],
        expected_errors=[],
        reviewer='test-reviewer',
        sanitized=True
    )
    labels.write_text(json.dumps(case) + '\n')
    assert promote(labels, target, store) == 1
    assert promote(labels, target, store) == 0
    assert read_cases(target)[0]['expected_status'] == 'unanswered'
