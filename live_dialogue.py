"""Read-only, memory-only captions for a single, independently closable window."""
import json
import re
import subprocess
import threading
import time

from backend import B, SSH


def watch_command():
    client, state = B + '/bin/alisa-standalone', B + '/state'
    # Older face-enabled clients expose only the current assistant caption.
    # Whitelist the active frame on-device, never the settings or last_call.
    return f"""set -e
while :; do
  s=$({client} status {state}) || exit 1
  case "$s" in *'"live_dialogue_v1"'*) unset s; exec {client} watch-dialogue {state};; esac
  printf '%s\\n' "$s" | awk '
    /^  "audio":/ {{ audio=1 }}
    /^  [}}]/ {{ audio=0 }}
    audio && /^    "face":/ {{ face=1 }}
    /^    [}}]/ {{ face=0 }}
    face && /^      "text": / {{ text=substr($0,15); sub(/,$/, "", text) }}
    /^  "phase": / {{ phase=$2; sub(/,$/, "", phase) }}
    /^  "pid": / {{ pid=$2+0 }}
    /^  "calls": / {{ calls=$2+0 }}
    END {{ if(phase!="" && pid) printf "{{\\"legacy\\":true,\\"phase\\":%s,\\"session\\":\\"%d.%d\\",\\"caption\\":%s}}\\n", phase,pid,calls,(text==""?"null":text) }}'
  case "$s" in *'  "phase": "active"'*) sleep 0.8;; *) sleep 3;; esac
done"""


def decode_frame(raw, previous):
    """Only return public display fields. A cursor can never join two calls."""
    data = json.loads(raw)
    phase = data['phase']
    legacy = data.get('legacy') is True
    if phase in ('idle', 'connecting', 'stopping'):
        return {'phase': 'connecting' if phase == 'connecting' else 'idle', 'messages': [], 'limited': legacy}
    if phase != 'active' or not re.fullmatch(r'[0-9]{1,12}\.[0-9]{1,12}', data['session']):
        raise ValueError()
    session = data['session']
    if legacy:
        caption = data.get('caption')
        rows = []
        if isinstance(caption, str) and 0 < len(caption.encode('utf-8')) <= 4096:
            rows.append({'id': 1, 'role': 'assistant', 'text': caption, 'clipped': False})
        return {'phase': phase, 'limited': True, 'session': session, 'messages': rows}
    cursor = data['cursor']
    if not cursor.startswith(session + '.') or not re.fullmatch(r'[0-9]{1,12}', cursor[len(session)+1:]):
        raise ValueError()
    if 'messages' not in data:
        if previous.get('cursor') != cursor:
            raise ValueError()
        return previous
    rows = data['messages']
    if not isinstance(rows, list) or len(rows) > 24:
        raise ValueError()
    messages = []
    for row in rows:
        key, role, text = row['id'], row['role'], row['text']
        if (type(key) is not int or key <= 0 or (messages and key <= messages[-1]['id'])
                or role not in ('user', 'assistant') or not isinstance(text, str)
                or len(text.encode('utf-8')) > 4096):
            raise ValueError()
        messages.append({'id': key, 'role': role, 'text': text, 'clipped': row.get('clipped') is True})
    return {'phase': 'active', 'cursor': cursor, 'session': session, 'messages': messages}


class DialogueFeed:
    """One SSH process per open window. No settings, cookies or cloud polling."""
    def __init__(self):
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._process = None
        self._thread = None
        self._frame = {'phase': 'starting', 'messages': []}
        self._updated = time.monotonic()

    def snapshot(self, after=''):
        with self._lock:
            if self._done.is_set():
                return {'phase': 'offline', 'messages': []}
            if self._thread is None:
                self._thread = threading.Thread(target=self._listen, daemon=True)
                self._thread.start()
            if self._process and time.monotonic() - self._updated > 12:
                self._process.kill()
                self._frame = {'phase': 'offline', 'messages': []}
            if after and self._frame.get('cursor') == after:
                return {'phase': 'active', 'cursor': after}
            return self._frame

    def close(self):
        self._done.set()
        with self._lock:
            self._frame = {'phase': 'offline', 'messages': []}
            if self._process:
                self._process.kill()

    def _listen(self):
        # Probe once per connection, on the station. No status JSON crosses SSH.
        command = watch_command()
        while not self._done.is_set():
            try:
                with subprocess.Popen(SSH + [command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL,
                                      creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
                    try:
                        with self._lock:
                            self._process = process
                            self._updated = time.monotonic()
                        previous = {}
                        while not self._done.is_set():
                            raw = process.stdout.readline(640 * 1024)
                            if not raw.endswith(b'\n'):
                                break
                            previous = decode_frame(raw, previous)
                            with self._lock:
                                if self._done.is_set():
                                    return
                                self._frame = previous
                                self._updated = time.monotonic()
                    finally:
                        with self._lock:
                            self._process = None
                        if process.poll() is None:
                            process.kill()
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
                pass
            with self._lock:
                self._frame = {'phase': 'offline', 'messages': []}
            if self._done.wait(4):
                return
