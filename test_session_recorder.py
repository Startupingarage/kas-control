from io import StringIO
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

import pytest

from tools import session_recorder as recorder


@pytest.fixture
def scratch():
    with TemporaryDirectory() as directory:
        yield Path(directory)


@pytest.mark.parametrize("windows", [True, False])
def test_uses_platform_state_directory_and_ssh_profile(windows, monkeypatch, scratch):
    monkeypatch.setattr(recorder, "WINDOWS", windows)
    monkeypatch.setenv("LOCALAPPDATA", str(scratch / "appdata"))
    monkeypatch.setattr(Path, "home", lambda: scratch / "home")
    profile = ["configured-ssh.exe", "-T", "-o", "BatchMode=yes", "-F", "fake-config", "station"]
    monkeypatch.setattr(recorder, "SSH", profile)

    path = recorder.output_path()
    assert path.match("session-*.jsonl")
    if windows:
        assert path.parent == scratch / "appdata" / "KasControl" / "Diagnostics"
        assert recorder.ssh_command()[:-1] == profile
    else:
        assert path.parent == scratch / "home" / ".local" / "state" / "kas-control"
        assert recorder.ssh_command()[:-1] == ["ssh", "-T", "-o", "BatchMode=yes", "station"]


def test_status_whitelist_excludes_private_data_and_last_call():
    raw = json.dumps({
        "error": "PRIVATE_ERROR",
        "settings": {"account_id": 987654, "access_token": "PRIVATE_TOKEN"},
        "audio": {
            "received": 20, "sent": "PRIVATE_TEXT", "account_id": 12345,
            "alsa_underruns": 2, "jitter_ms": float("nan"),
            "face": {"text": "PRIVATE_DIALOGUE"},
            "neteq": {"packets": 7, "current_delay_ms": 52.5, "token": "PRIVATE_TOKEN"},
        },
        "last_call": {"received": 9999},
    }).encode()

    assert recorder.decode_sample(raw) == {
        "audio": {"received": 20, "alsa_underruns": 2},
        "neteq": {"packets": 7, "current_delay_ms": 52.5},
    }
    assert recorder.decode_sample(b'{"last_call":{"received":9999}}') == {"audio": {}, "neteq": {}}
    assert recorder.decode_sample(b"PRIVATE_MALFORMED") == {"error": "status"}


def example_rows():
    rows = []
    for second in range(16):
        if second == 6:
            rows.append({"ts": 6, "error": "ssh"})
            continue
        rows.append({
            "ts": second,
            "audio": {"received": second + (6 if second >= 7 else 0)},
            "neteq": {
                "concealed_samples": 2 * second + (20 if second >= 7 else 0),
                "current_delay_ms": 60 if second >= 7 else 90,
            },
        })
    rows.extend([{"ts": 8.25, "mark": "скрежет"}, {"ts": 14.25, "mark": "скрежет"}])
    return rows


def test_summary_compares_five_second_deltas_to_session_medians_across_a_gap():
    summary = recorder.summarize(example_rows())

    assert summary.count("скрежет") == 2
    assert "audio.received +11 / +5" in summary
    assert "neteq.concealed_samples +30 / +10" in summary
    assert "neteq.current_delay_ms -30 / +0" in summary
    assert "audio.received +5 / +5" in summary


def test_summary_omits_counter_resets_and_stale_or_incomplete_windows():
    rows = [
        {"ts": ts, "audio": {"received": received}, "neteq": {"current_delay_ms": 60 - ts}}
        for ts, received in enumerate([8, 9, 10, 0, 9, 12])
    ]
    rows.extend({"ts": ts, "mark": "скрежет"} for ts in (2, 5, 9))

    summary = recorder.summarize(rows)

    assert "audio.received" not in summary
    assert "neteq.current_delay_ms -5 / -5" in summary
    assert summary.count("Недостаточно данных") == 2


def test_summary_uses_the_sample_closest_to_the_five_second_boundary():
    rows = [
        {"ts": ts, "audio": {"received": received}, "neteq": {}}
        for ts, received in [(0, 0), (0.75, 8), (5.45, 12)]
    ]
    rows.append({"ts": 5.5, "mark": "скрежет"})

    assert "audio.received +4 / +4" in recorder.summarize(rows)


def test_records_mark_and_recovers_from_a_missed_tick_ssh_disconnect_and_timeout(scratch, monkeypatch):
    fake = scratch / "station_feed.py"
    fake.write_text('''
import json
import sys
import time

connection = int(sys.argv[1])
for attempt, _ in enumerate(sys.stdin):
    if connection == 1 and attempt == 1:
        time.sleep(1.2)
        print("PRIVATE_REMOTE_ERROR")
        print("KAS_STATUS_ERROR")
    elif connection == 1 and attempt == 2:
        sys.exit(255)
    elif connection == 2:
        time.sleep(20)
    else:
        print(json.dumps({"audio": {"received": 10 * connection}, "token": "PRIVATE"}, indent=2))
        print("KAS_STATUS_END")
''', encoding="utf-8")
    launches = []

    def fake_popen(args, **kwargs):
        launches.append(args)
        return subprocess.Popen([sys.executable, "-u", str(fake), str(len(launches))], cwd=scratch, **kwargs)

    deadline = monotonic() + 15

    class Events(Queue):
        def get(self, block=True, timeout=None):
            assert monotonic() < deadline, "Timed out waiting for the recorder to recover"
            event = super().get(block, timeout)
            if event is None:
                raise KeyboardInterrupt
            sample = event[2].get("audio", {}).get("received")
            if sample == 10:
                recorder.read_marks(StringIO("\nPRIVATE_INPUT\n"), self)
            if sample == 30:
                self.put(None)
            return event

    monkeypatch.setattr(recorder, "Popen", fake_popen)
    monkeypatch.setattr(recorder, "STATUS_TIMEOUT", 2)
    output = scratch / "session.jsonl"
    with output.open("w", encoding="utf-8") as log:
        records = recorder.record_session(log, Events())

    raw = output.read_text(encoding="utf-8")
    assert "PRIVATE" not in raw
    assert records == [json.loads(line) for line in raw.splitlines()]
    assert [row["audio"]["received"] for row in records if "audio" in row] == [10, 30]
    assert [row["mark"] for row in records if "mark" in row] == ["скрежет"]
    errors = [row["error"] for row in records if "error" in row]
    assert "missed_tick" in errors
    assert [error for error in errors if error != "missed_tick"] == ["status", "ssh", "ssh"]
    assert all(isinstance(row["ts"], float) for row in records)
    assert launches == [recorder.ssh_command()] * 3
