"""Запись счетчиков голосового сеанса. Enter ставит метку, Ctrl+C печатает сводку."""

import argparse
from bisect import bisect_right
from collections import defaultdict, deque
from datetime import datetime, timezone
from itertools import pairwise
import json
from math import isfinite
import os
from pathlib import Path
from queue import Empty, Queue
import shlex
from statistics import median
import subprocess
from subprocess import Popen
import sys
from threading import Thread
from time import monotonic, time

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import B, SSH
from diagnostics import COUNTERS, NETEQ


WINDOWS = os.name == "nt"
POLL_SECONDS = 1
STATUS_TIMEOUT = 35
WINDOW_SECONDS = 5
WINDOW_TOLERANCE = 0.5
MARK = "скрежет"
GAUGES = {"audio.jitter_ms", "neteq.mean_delay_ms", "neteq.current_delay_ms", "neteq.target_delay_ms"}

STATUS_END = "KAS_STATUS_END"
STATUS_ERROR = "KAS_STATUS_ERROR"
# The delimiter is a line outside the JSON document, which may span several lines.
STATUS_SCRIPT = f"""
while IFS= read -r tick; do
    if {B}/bin/alisa-standalone status {B}/state </dev/null 2>/dev/null; then
        printf '\\n{STATUS_END}\\n'
    else
        printf '\\n{STATUS_ERROR}\\n'
    fi
done
"""


def output_path():
    if WINDOWS:
        root = Path(os.environ["LOCALAPPDATA"]) / "KasControl" / "Diagnostics"
    else:
        root = Path.home() / ".local" / "state" / "kas-control"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return root / f"session-{stamp}.jsonl"


def ssh_command():
    # Linux resolves the same host alias through the user's OpenSSH config.
    command = SSH if WINDOWS else ["ssh", *SSH[1:SSH.index("-F")], SSH[-1]]
    return [*command, f"sh -c {shlex.quote(STATUS_SCRIPT)}"]


def numeric_fields(data, keys):
    fields = {}
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if type(value) is int or (type(value) is float and isfinite(value)):
                fields[key] = value
    return fields


def decode_sample(raw):
    try:
        state = json.loads(raw)
    except (ValueError, RecursionError):
        return {"error": "status"}
    if not isinstance(state, dict):
        return {"error": "status"}
    audio = state.get("audio")
    neteq = audio.get("neteq") if isinstance(audio, dict) else None
    return {"audio": numeric_fields(audio, COUNTERS), "neteq": numeric_fields(neteq, NETEQ)}


def read_marks(source, events):
    for line in source:
        if line in ("\n", "\r\n"):
            events.put((monotonic(), None, {"mark": MARK}))


def read_statuses(process, events):
    end = STATUS_END.encode("ascii")
    error = STATUS_ERROR.encode("ascii")
    raw = bytearray()
    try:
        for line in process.stdout:
            marker = line.rstrip(b"\r\n")
            if marker == end or marker == error:
                fields = decode_sample(raw) if marker == end else {"error": "status"}
                events.put((monotonic(), process, fields))
                raw.clear()
            else:
                raw.extend(line)
    except (OSError, ValueError):
        pass
    finally:
        events.put((monotonic(), process, {"error": "ssh"}))


def start_ssh(events):
    process = Popen(ssh_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    Thread(target=read_statuses, args=(process, events), daemon=True).start()
    return process


def stop_ssh(process):
    process.kill()
    process.wait()
    process.stdin.close()
    process.stdout.close()


def record_session(log, events):
    records = []
    # Keep elapsed times consistent even when the wall clock is adjusted.
    clock_origin = time() - monotonic()
    next_tick = monotonic()
    station = None
    requested_at = None
    try:
        while True:
            try:
                moment, source, fields = events.get(timeout=max(0, next_tick - monotonic()))
            except Empty:
                moment = monotonic()
                next_tick += (int((moment - next_tick) / POLL_SECONDS) + 1) * POLL_SECONDS
                source = None
                if requested_at is not None:
                    error = "missed_tick" if moment - requested_at < STATUS_TIMEOUT else "ssh"
                    fields = {"error": error}
                else:
                    try:
                        if station is None:
                            station = start_ssh(events)
                        # Send one request without buffering writes in the stdin pipe.
                        os.write(station.stdin.fileno(), b"\n")
                    except OSError:
                        fields = {"error": "ssh"}
                    else:
                        requested_at = monotonic()
                        continue

            if source is not None and source is not station:
                continue  # Ignore late output from a connection already replaced.
            if fields.get("error") == "ssh":
                if station is not None:
                    stop_ssh(station)
                    station = None
                requested_at = None
            elif source is not None:
                requested_at = None

            row = {"ts": clock_origin + moment, **fields}
            log.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
            log.flush()
            records.append(row)
    except KeyboardInterrupt:
        return records
    finally:
        if station is not None:
            stop_ssh(station)


def rolling_deltas(records):
    recent = deque()
    windows = []
    for row in sorted((row for row in records if "audio" in row), key=lambda row: row["ts"]):
        ts = row["ts"]
        metrics = {f"{group}.{key}": value for group in ("audio", "neteq")
                   for key, value in row[group].items()}
        deltas = {}
        if not metrics:
            recent.clear()
        else:
            recent.append((ts, metrics))
            target = ts - WINDOW_SECONDS
            while len(recent) > 1 and abs(recent[1][0] - target) <= abs(recent[0][0] - target):
                recent.popleft()
            start_ts, start = recent[0]
            if abs(start_ts - target) <= WINDOW_TOLERANCE:
                for key in start.keys() & metrics.keys():
                    values = [sample[key] for _, sample in recent if key in sample]
                    if key in GAUGES or all(a <= b for a, b in pairwise(values)):
                        deltas[key] = metrics[key] - start[key]
        windows.append((ts, deltas))
    return windows


def summarize(records):
    windows = rolling_deltas(records)
    ends = [ts for ts, _ in windows]
    by_field = defaultdict(list)
    for _, deltas in windows:
        for key, value in deltas.items():
            by_field[key].append(value)
    baseline = {key: median(values) for key, values in by_field.items()}
    errors = sum("error" in row for row in records)
    lines = [f"Замеров {len(windows)}, пропусков {errors}."]
    marks = sorted(row["ts"] for row in records if "mark" in row)
    if not marks:
        lines.append("Меток «скрежет» нет.")
    for mark in marks:
        stamp = datetime.fromtimestamp(mark, timezone.utc).isoformat(timespec="milliseconds")
        lines.append(f"Метка «{MARK}» {stamp}")
        index = bisect_right(ends, mark) - 1
        if index < 0 or mark - ends[index] > POLL_SECONDS + WINDOW_TOLERANCE or not windows[index][1]:
            lines.append("  Недостаточно данных за 5 с.")
            continue
        lines.append("  Счетчик | дельта за 5 с / медиана сеанса")
        for key, delta in sorted(windows[index][1].items()):
            lines.append(f"  {key} {delta:+g} / {baseline[key]:+g}")
    return "\n".join(lines)


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    path = output_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    events = Queue()
    with path.open("x", encoding="utf-8", newline="\n") as log:
        print(f"Запись {path}\nEnter ставит метку «{MARK}». Ctrl+C завершает запись.", flush=True)
        Thread(target=read_marks, args=(sys.stdin, events), daemon=True).start()
        records = record_session(log, events)
    print(summarize(records))


if __name__ == "__main__":
    main()
