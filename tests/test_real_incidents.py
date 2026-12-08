import csv

import pytest

from evaluation.real_incidents import load_incidents, replay


@pytest.fixture
def incident_csv(tmp_path):
    path = tmp_path / 'fixture.csv'
    fields = ['number', 'sys_updated_at', 'sys_mod_count', 'priority', 'incident_state', 'category']
    with path.open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for i in range(21):
            writer.writerow(dict(
                number=f'INC{i:05}',
                sys_updated_at='01/03/2016 10:00',
                sys_mod_count='0',
                priority='3 - Moderate',
                incident_state='New',
                category='Category 1'
            ))
        writer.writerow(dict(
            number='INC00000',
            sys_updated_at='02/03/2016 11:00',
            sys_mod_count='1',
            priority='2 - High',
            incident_state='Closed',
            category='Category 1'
        ))
    return path


def test_latest_event(incident_csv):
    count, tickets = load_incidents(incident_csv)
    assert count == 22
    assert len(tickets) == 21
    assert tickets[0]['priority'] == 'high'
    assert 'Closed' in tickets[0]['body']


def test_replay_and_isolation(incident_csv, tmp_path):
    result = replay(incident_csv, tmp_path / 'report.json')
    assert result['exact_ordered_match']
    assert result['returned_incidents'] == 21
    assert result['mcp_pages'] == 2
    assert result['unauthorized_records_returned'] == 0
    assert result['audit_verified']


def test_bad_schema(tmp_path):
    path = tmp_path / 'bad.csv'
    path.write_text('wrong\nvalue\n')
    with pytest.raises(ValueError, match='columns'):
        load_incidents(path)


def test_download_and_validate(incident_csv, tmp_path, monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile
    from evaluation import real_incidents as module

    archive = BytesIO()
    with ZipFile(archive, 'w') as zipped:
        zipped.write(incident_csv, 'nested/incident_event_log.csv')
    data = archive.getvalue()
    monkeypatch.setattr(module, 'urlopen', lambda url, timeout: BytesIO(data))
    monkeypatch.setattr(module, 'EXPECTED_COUNTS', (22, 21))
    target = tmp_path / 'download' / 'incident_event_log.csv'
    assert module.download_csv(target) == target
    assert target.read_bytes() == incident_csv.read_bytes()
    monkeypatch.setattr(module, 'EXPECTED_COUNTS', (141712, 24918))
    with pytest.raises(ValueError, match='Expected'):
        module.download_csv(target)
    assert target.read_bytes() == incident_csv.read_bytes()


def test_full_replay_rejects_partial_dataset(incident_csv, tmp_path):
    report = tmp_path / 'report.json'
    with pytest.raises(ValueError, match='Expected'):
        replay(incident_csv, report, require_full=True)
    assert not report.exists()
