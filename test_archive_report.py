import json
import os
from datetime import UTC, datetime
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import pytest


SCRIPT = Path(__file__).with_name('archive_report.py')
# Audit the real CLI in a child so the hook applies only to reporting.
READ_ONLY = '''
import os
import runpy
import sys


def audit(event, args):
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
    if event == 'open' and args[2] & write_flags:
        raise AssertionError(f'Write attempt: {args[0]}')
    if event.startswith(('socket.', 'subprocess.')) or event in {
        'os.mkdir', 'os.remove', 'os.rename', 'os.rmdir',
    }:
        raise AssertionError(f'Unexpected operation: {event}')


script = sys.argv.pop(1)
sys.argv[0] = script
sys.addaudithook(audit)
runpy.run_path(script, run_name='__main__')
'''


@pytest.fixture
def state():
    with TemporaryDirectory() as directory:
        root = Path(directory) / 'KasControl' / 'Archive'
        root.mkdir(parents=True)
        yield root


def save(root, name, value):
    (root / name).write_text(json.dumps(value), encoding='utf-8')


def receipt(root, source, at, *, state='deleted', empty=False):
    record = {'source_id': source, 'project_id': 'project',
              'messages': [{'role': 'user', 'parts': ['text']}]}
    if empty:
        record.update(messages=[], empty_session={'create_time': at - 90010, 'update_time': at - 90000})
    job = {'record': record, 'state': state, 'archive_id': 'reserve'}
    if at is not None:
        job.update(verified_at=at, archive_message_id='proof-' + source)
    if state == 'deleted':
        job['deleted_at'] = at + 1
    save(root, f'job-{source}.json', job)


def queue_item(source, state='waiting', **observation):
    return {'source_id': source, 'project_id': 'project', 'state': state, **observation}


def write_sample_archive(root, now):
    first = now - 30 * 3600
    second = first + 12 * 3600
    third = second + 12 * 3600
    save(root, 'status-first.json', {
        'pid': 101, 'started_at': first, 'at': first + 40, 'completed_at': first + 100,
        'note': 'incomplete', 'remaining_sources': 2,
        'ordinary': {'copied': 1, 'checked': 12, 'deferred': 'batch_limit'},
        'queue': [queue_item('carry'), queue_item('returning'), queue_item('old-empty', 'empty'),
                  queue_item('early-empty', 'empty')],
    })
    save(root, 'status-second.json', {
        'pid': 102, 'at': second, 'completed_at': second + 80,
        'note': 'rate_limited', 'ordinary': {'copied': 0, 'checked': 4, 'deferred': 'rate_limited'},
        'queue': [
            queue_item('carry', 'rate_limited', checked_at=second + 45, retry_at=second + 120),
            queue_item('new-limited', 'rate_limited', checked_at=second + 48, retry_at=second + 120),
            queue_item('early-empty', 'rate_limited', content_state='empty',
                       checked_at=second + 10, retry_at=second + 35),
            queue_item('old-empty', 'rate_limited', content_state='empty', checked_at=first + 10, retry_at=first + 150),
        ],
    })
    last = {
        'pid': 101, 'heartbeat_at': third, 'completed_at': third + 60,
        'note': 'voice_active', 'voice_phase': 'active', 'ordinary': {'deferred': 'voice_active'},
        'queue': [queue_item('returning'), queue_item('new-voice', 'voice_busy'), queue_item('old-empty', 'empty')],
    }
    save(root, 'status-third.json', last)
    save(root, 'status.json', last)
    receipt(root, 'archived-text', first + 25)
    receipt(root, 'archived-empty', first + 30, empty=True)
    receipt(root, 'carry', second + 40, state='deleting')
    receipt(root, 'old-text', first - 1)
    receipt(root, 'only-copied', None, state='copied')
    return first, second, third


def run_cli(root, *args, default_state=False):
    state_args = () if default_state else ('--state', str(root))
    return subprocess.run(
        [sys.executable, '-B', '-X', 'utf8', '-c', READ_ONLY, str(SCRIPT), *state_args, *args],
        env={**os.environ, 'LOCALAPPDATA': str(root.parents[1])},
        capture_output=True, encoding='utf-8', check=False,
    )


def test_json_reports_three_runs_with_separate_counts(state):
    timestamps = write_sample_archive(state, int(time.time()))
    result = run_cli(state, '--days', '2', '--json', default_state=True)
    assert result.returncode == 0, result.stderr
    runs = json.loads(result.stdout)
    assert [r['started_at'] for r in runs] == [datetime.fromtimestamp(t, UTC).isoformat() for t in timestamps]
    assert [r['start_source'] for r in runs] == ['started_at', 'at', 'heartbeat_at']
    fields = ('duration_seconds', 'new_sources', 'verified_texts', 'empty_session',
              'rate_limit_pauses', 'remaining_sources', 'stop_reason')
    assert [tuple(run[field] for field in fields) for run in runs] == [
        (100, None, 2, 1, 0, 2, 'batch_limit'),
        (80, 1, 1, 0, 2, 2, 'rate_limited'),
        (60, 1, 0, 0, 0, 2, 'voice_active'),
    ]


def test_days_filter_keeps_older_queue_as_baseline(state):
    write_sample_archive(state, int(time.time()))
    result = run_cli(state, '--days', '1', '--json')
    assert result.returncode == 0, result.stderr
    runs = json.loads(result.stdout)
    assert [r['stop_reason'] for r in runs] == ['rate_limited', 'voice_active']
    assert [r['new_sources'] for r in runs] == [1, 1]


def test_current_wait_uses_observations_without_claiming_stop(state):
    now = int(time.time())
    save(state, 'status.json', {'pid': 105, 'at': now - 10, 'heartbeat_at': now - 1, 'note': 'waiting_voice'})
    save(state, 'observations.json', {
        'waiting': {'state': 'waiting'},
        'known-empty': {'state': 'voice_busy', 'content_state': 'empty'},
        'missing': {'state': 'missing'},
    })
    result = run_cli(state, '--json')
    assert result.returncode == 0, result.stderr
    run, = json.loads(result.stdout)
    assert run['remaining_sources'] == 1
    assert run['new_sources'] is None
    assert run['duration_seconds'] is None
    assert run['stop_reason'] is None


def test_text_report_marks_estimated_times_and_unknown_values(state):
    write_sample_archive(state, int(time.time()))
    result = run_cli(state)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert any('| 100 s | ? | 2 | 1 | 0 | 2 | batch_limit' in line for line in lines)
    assert any(line.startswith('~') and '| ~80 s | 1 | 1 | 0 | 2 | 2 | rate_limited' in line for line in lines)


def test_empty_state_and_invalid_period(state):
    result = run_cli(state, '--json')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == []
    result = run_cli(state, '--days', '0')
    assert result.returncode == 2
    assert '--days' in result.stderr
