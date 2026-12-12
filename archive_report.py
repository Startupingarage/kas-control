"""Report locally recorded archive activity without running the worker.

History comes from status-*.json: the worker keeps one final copy of
status.json per completed run (archive_desktop.write_status, last 120 runs).
status.json and observations.json themselves are overwritten on each run.
If the process start was recorded separately, include it as started_at (Unix
seconds) in the saved copy. Otherwise, times describe the observed portion.
New sources are IDs first seen in saved queues. Verified texts combine dated
voice receipts and ordinary.copied (verified text chunks). 429 counts cover
pauses visible in the saved evidence. The stop reason comes from the last
completed status.
"""

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import time


MAX_TIMESTAMP = datetime.max.replace(tzinfo=UTC).timestamp()


@dataclass(frozen=True)
class Snapshot:
    status: dict
    observed_at: float
    started_at: float | None
    start_source: str | None
    completed_at: float | None
    current: bool


def read_object(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ValueError(f'{path}: {error}') from error
    if not isinstance(value, dict):
        raise ValueError(f'{path}: expected a JSON object')
    return value


def timestamp(value):
    return value if type(value) in (int, float) and 0 < value < MAX_TIMESTAMP else None


def snapshots(root):
    current = root / 'status.json'
    by_update = {}
    start_fields = ('started_at', 'at', 'heartbeat_at')
    for path in [*sorted(root.glob('status-*.json')), current]:
        status = read_object(path)
        if status is None:
            continue
        times = {key: timestamp(status.get(key)) for key in (*start_fields, 'completed_at')}
        completed = times['completed_at']
        observed = completed or times['heartbeat_at'] or times['at'] or times['started_at']
        if observed is None:
            continue
        source = next((key for key in start_fields if times[key] is not None and times[key] <= observed), None)
        snapshot = Snapshot(status, observed, times.get(source), source, completed, path == current)
        key = status.get('pid'), observed
        previous = by_update.get(key)
        if previous is None or previous.start_source != 'started_at' or source == 'started_at':
            by_update[key] = snapshot
    return sorted(by_update.values(), key=lambda run: (run.started_at or run.observed_at, run.observed_at))


def verification_receipts(root):
    for path in root.glob('job-*.json'):
        job = read_object(path) or {}
        if job.get('state') not in ('deleting', 'deleted'):
            continue
        verified = timestamp(job.get('verified_at'))
        record = job.get('record') or {}
        empty = bool(record.get('empty_session'))
        if verified and job.get('archive_message_id') and (empty or record.get('messages')):
            yield verified, empty


def rate_limit_pauses(snapshot, queue, ordinary):
    intervals = []
    if snapshot.started_at is not None:
        for item in queue:
            if item.get('state') != 'rate_limited':
                continue
            checked, retry = timestamp(item.get('checked_at')), timestamp(item.get('retry_at'))
            if (checked is not None and retry is not None and checked < retry
                    and snapshot.started_at < retry and checked <= snapshot.observed_at):
                intervals.append((checked, retry))
    count = until = 0
    for checked, retry in sorted(intervals):
        if checked > until:
            count += 1
        until = max(until, retry)

    status = snapshot.status
    if status.get('note') in ('rate_limited', 'waiting_rate_limit') or ordinary.get('deferred') == 'rate_limited':
        return max(count, 1)
    errors = [status.get('error'), status.get('last_error'), *ordinary.get('errors', [])]
    if any(error and re.search(r'\b429\b', error.get('detail') or error.get('message') or '') for error in errors):
        return max(count, 1)
    return count


def stop_reason(snapshot, ordinary):
    note = snapshot.status.get('note')
    if not snapshot.completed_at or not note or note in ('running', 'browser_needed') or note.startswith('waiting_'):
        return None
    if note in ('checked', 'incomplete') and ordinary.get('deferred') == 'batch_limit':
        return 'batch_limit'
    return note


def utc(value):
    return datetime.fromtimestamp(value, UTC).isoformat() if value is not None else None


def build_report(root, days, now):
    cutoff = now - min(now, days * 86_400)
    receipts = None
    seen_sources = set()
    has_baseline = False
    report = []
    for snapshot in snapshots(root):
        start = snapshot.started_at
        when = start or snapshot.observed_at
        if when > now:
            continue
        status = snapshot.status
        queue = status.get('queue')
        new_sources = None
        if queue is not None:
            queue = {item['source_id']: item for item in queue}
            if has_baseline:
                new_sources = len(queue.keys() - seen_sources)
            seen_sources.update(queue)
            has_baseline = True
        if when < cutoff:
            continue

        queue_source = 'status' if queue is not None else None
        if queue is None and snapshot.current:
            queue = read_object(root / 'observations.json')
            if queue is not None:
                queue_source = 'observations.json'
        remaining = status.get('remaining_sources')
        if remaining is None and queue is not None:
            remaining = sum((item.get('content_state') or item.get('state')) not in ('empty', 'missing', 'deleted')
                            for item in queue.values())
        ordinary = status.get('ordinary') or {}
        verified = empty = duration = None
        if start is not None:
            if receipts is None:
                receipts = list(verification_receipts(root))
            matched = [is_empty for at, is_empty in receipts if start <= at <= snapshot.observed_at]
            empty = sum(matched)
            verified = len(matched) - empty + ordinary.get('copied', 0)
            if snapshot.completed_at is not None:
                duration = round(snapshot.completed_at - start, 3)
        report.append({
            'started_at': utc(start), 'start_source': snapshot.start_source, 'observed_at': utc(snapshot.observed_at),
            'duration_seconds': duration, 'new_sources': new_sources, 'verified_texts': verified,
            'empty_session': empty, 'rate_limit_pauses': rate_limit_pauses(snapshot, (queue or {}).values(), ordinary),
            'remaining_sources': remaining, 'queue_source': queue_source, 'stop_reason': stop_reason(snapshot, ordinary),
        })
    return report


def print_report(report):
    if not report:
        print('No saved runs in the selected period.')
        return
    print('Start (UTC) | Duration | New | Verified texts | empty_session | 429 pauses | Remaining | Stop')
    for run in report:
        approximate = '~' if run['start_source'] != 'started_at' else ''
        started = approximate + (run['started_at'] or run['observed_at'])
        seconds = run['duration_seconds']
        duration = f'{approximate}{seconds:g} s' if seconds is not None else None
        values = (started, duration, run['new_sources'], run['verified_texts'], run['empty_session'],
                  run['rate_limit_pauses'], run['remaining_sources'], run['stop_reason'])
        print(' | '.join('?' if value is None else str(value) for value in values))
    print('~ marks times based on observations. ? marks unavailable data. 429 pauses are observed counts.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--state', type=Path, help='archive directory (default LOCALAPPDATA/KasControl/Archive)')
    parser.add_argument('--days', type=int, default=7, help='rolling period in days (default %(default)s)')
    parser.add_argument('--json', action='store_true', help='print JSON instead of text')
    args = parser.parse_args(argv)
    if args.days <= 0:
        parser.error('--days must be positive')
    root = args.state
    if root is None:
        local = os.environ.get('LOCALAPPDATA')
        if not local:
            parser.error('--state is required when LOCALAPPDATA is unset')
        root = Path(local) / 'KasControl' / 'Archive'
    try:
        report = build_report(root, args.days, time.time())
    except ValueError as error:
        parser.exit(1, f'{parser.prog}: {error}\n')
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print_report(report)


if __name__ == '__main__':
    main()
