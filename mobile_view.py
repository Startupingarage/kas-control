"""Temporary read-only phone viewer. No LAN listener, persistent login or transcript."""
import contextlib
import ctypes
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time

from live_dialogue import DialogueFeed

ROOT = Path(__file__).resolve().parent / 'frontend' / 'dist'
TITLE = 'Кас — Android'
TYPES = {'.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.woff2': 'font/woff2'}
START_LIMIT, IDLE_LIMIT = 90, 60


def resources(root):
    # Only the phone entry point, its shared chunks and the app icon.
    files = {'/': ('text/html; charset=utf-8', (root / 'phone.html').read_bytes())}
    for path in (root / 'assets').iterdir():
        if path.name.startswith(('phone-', 'Dialogue-', 'kas-control-', 'big-shoulders-')) and path.suffix in TYPES:
            files['/assets/' + path.name] = (TYPES[path.suffix], path.read_bytes())
    for name in re.findall(rb'="./(assets/[^"]+)"', files['/'][1]):
        if '/' + name.decode('ascii') not in files:
            raise OSError('Missing phone asset')
    return files


class Viewer:
    def __init__(self, feed, approve, clock=time.monotonic):
        self.feed, self.approve, self.clock = feed, approve, clock
        self.lock = threading.Lock()
        self.pending = False
        self.key = None
        self.deadline = clock() + START_LIMIT

    def expired(self):
        return self.clock() >= self.deadline

    def request(self, path, headers):
        with self.lock:
            if self.expired() or self.pending:
                return 403, {}
            if path == '/pair':
                number = headers.get('X-Kas-Screen', '')
                if self.key or not re.fullmatch('[0-9]{4}', number):
                    return 403, {}
                self.pending = True
                self.deadline = self.clock() + IDLE_LIMIT
            elif not self.key or not secrets.compare_digest(
                    headers.get('Authorization', '').encode('latin1'), ('Bearer ' + self.key).encode('ascii')):
                return 403, {}
            elif path == '/end':
                self.key, self.deadline = None, 0
                return 200, {}
            elif path == '/frame':
                cursor = headers.get('X-Kas-Cursor', '')
                if cursor and not re.fullmatch(r'[0-9]{1,12}(\.[0-9]{1,12}){2}', cursor):
                    return 400, {}
                self.deadline = self.clock() + IDLE_LIMIT
                return 200, self.feed.snapshot(cursor)
            else:
                return 404, {}
        # A Windows dialog must not block timeout or disconnect handling.
        accepted = self.approve(number)
        with self.lock:
            self.pending = False
            if not accepted or self.expired():
                self.deadline = 0
                return 403, {}
            self.key = secrets.token_urlsafe(32)
            self.deadline = self.clock() + IDLE_LIMIT
            return 200, {'key': self.key}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, data=b'', kind='application/json'):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Permissions-Policy', 'microphone=(), camera=(), geolocation=()')
        self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' data:; "
                         "frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def valid_host(self):
        return self.headers.get_all('Host') == [self.server.host]

    def do_GET(self):
        if not self.valid_host() or self.path not in self.server.files:
            return self.reply(404)
        kind, data = self.server.files[self.path]
        self.reply(200, data, kind)

    def do_POST(self):
        if (not self.valid_host() or self.headers.get_all('Origin') != ['http://' + self.server.host]
                or self.headers.get('X-Kas-Viewer') != '1' or self.headers.get('Content-Length', '0') != '0'
                or 'Transfer-Encoding' in self.headers):
            return self.reply(403)
        status, result = self.server.viewer.request(self.path, self.headers)
        self.reply(status, json.dumps(result, ensure_ascii=False).encode('utf-8'))


class LocalServer(http.server.ThreadingHTTPServer):
    def __init__(self, viewer, files):
        self.viewer, self.files = viewer, files
        super().__init__(('127.0.0.1', 0), Handler)
        self.host = f'127.0.0.1:{self.server_port}'
        self.timeout = .5

    def get_request(self):
        conn, peer = super().get_request()
        conn.settimeout(5)
        return conn, peer

    def handle_error(self, request, client_address):
        # A browser can disconnect mid-frame. Never log the request or frame.
        pass


def find_adb():
    for folder in (os.getenv('ANDROID_HOME'), os.getenv('ANDROID_SDK_ROOT'),
                   Path.home() / '.android-sdk', Path.home() / 'AppData/Local/Android/Sdk'):
        if folder:
            candidate = Path(folder) / 'platform-tools/adb.exe'
            if candidate.is_file():
                return str(candidate)
    return shutil.which('adb.exe') or shutil.which('adb')


def phone_serial(devices, model):
    # Never select the TV box or assume the first adb serial is a phone.
    matches = []
    for line in devices.splitlines():
        fields = line.split()
        if len(fields) < 3 or fields[1] != 'device' or 'emulator-' in fields[0]:
            continue
        if re.search(r'(?:mitv|androidtv|afmu|tuvio|google_tv|bravia|smarttv)', line, re.I):
            continue
        if any(f.replace('_', '-').casefold() == ('model:' + model).replace('_', '-').casefold()
               for f in fields[2:]):
            matches.append(fields[0])
    return matches[0] if len(matches) == 1 else None


@contextlib.contextmanager
def reverse(run, pc_port):
    local = f'tcp:{pc_port}'
    answer = run('reverse', '--no-rebind', 'tcp:0', local).strip()
    if not answer.isdecimal() or not 1 <= int(answer) <= 65535:
        raise OSError('No port')
    device = 'tcp:' + answer
    try:
        yield '127.0.0.1:' + answer
    finally:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            if any(row.split()[-2:] == [device, local] for row in run('reverse', '--list').splitlines()):
                run('reverse', '--remove', device)


def message(text, confirm=False):
    # Default to No for every disclosure of live captions.
    flags = 0x10000 | (0x124 if confirm else 0x40)
    return ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags) == 6


def approve(number):
    return message(f'Экран {number}\n\nСверьте номер на телефоне. Разрешить этому экрану '
                   'показывать живые реплики со Станции до отключения?', True)


def launch(model):
    adb = find_adb()
    if not adb:
        return 'Не найден ADB. Установите Android SDK Platform Tools на этот компьютер.'

    def execute(*args):
        return subprocess.run([adb, *args], capture_output=True, check=True, timeout=10,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                              encoding='utf-8', errors='replace').stdout

    serial = phone_serial(execute('devices', '-l'), model)
    if not serial:
        return (f'Нужен один подключенный телефон {model}.\n\nРазблокируйте телефон, включите '
                'отладку по USB и подтвердите доверие к этому ПК. Затем снова запустите «Кас — Android». '
                'Также подходит уже сопряженный телефон с беспроводной отладкой.')

    def run(*args):
        return execute('-s', serial, *args)

    feed = DialogueFeed()
    try:
        viewer = Viewer(feed, approve)
        with LocalServer(viewer, resources(ROOT)) as server, reverse(run, server.server_port) as host:
            server.host = host
            output = run('shell', 'am', 'start', '-a', 'android.intent.action.VIEW', '-d', 'http://' + host + '/')
            if 'Error:' in output:
                return 'На телефоне не найден браузер для просмотра диалога.'
            while not viewer.expired():
                server.handle_request()
    finally:
        feed.close()


def main():
    if '--smoke' in sys.argv:
        files = resources(ROOT)
        return 0 if find_adb() and len(files) >= 5 else 1
    if len(sys.argv) != 2 or not re.fullmatch(r'[\w.-]{1,80}', sys.argv[1]):
        message('Укажите модель телефона из поля model в adb devices -l первым аргументом ярлыка.')
        return 1
    try:
        error = launch(sys.argv[1])
    except (OSError, subprocess.SubprocessError):
        error = 'Не удалось открыть диалог. Проверьте подключение телефона и повторите запуск.'
    if error:
        message(error)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
