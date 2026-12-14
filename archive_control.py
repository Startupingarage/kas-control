"""Manual archive lifetime belongs to the desktop window."""
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import threading
from backend import ControlError

MIN_FREE_BYTES=500*1024**2

class ArchiveControl:
    def __init__(self):
        self.local_appdata=Path(os.environ['LOCALAPPDATA'])
        self.root=self.local_appdata/'KasControl/Archive'
        self.process=None;self.started_at=0
        self._start_guard=threading.Lock()

    @property
    def running(self):return self.process is not None and self.process.poll() is None

    @property
    def working(self):
        if self.running:return True
        if not (self.root/'worker.lock').exists():return False
        import msvcrt
        with (self.root/'worker.lock').open('r+b') as lock:
            try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            except OSError:return True
            msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)
        return False

    def request_stop(self):
        with self._start_guard:
            if self.running:self._stop()
            elif self.working:(self.root/'stop').touch()

    def start(self,*,wait_for_start=False,scheduled=False):
        try:
            self._start(background=not wait_for_start,scheduled=scheduled)
        except ControlError as error:
            if not wait_for_start:self._publish_start_error(str(error))
            raise

    def _start(self,*,background=False,scheduled=False):
        with self._start_guard:
            if self.working:return
            for path in (Path(os.environ.get('TEMP') or tempfile.gettempdir()),self.local_appdata):
                try:free=shutil.disk_usage(path).free
                except OSError:raise ControlError(f'Не удалось проверить место на диске {path}.') from None
                if free<MIN_FREE_BYTES:
                    raise ControlError(f'Мало места на диске {path}. Освободите не менее 500 МБ.')
            if getattr(sys,'frozen',False):
                command=[str(Path(sys.executable).parent/'KasArchiveWorker.exe')]
            else:command=[sys.executable,str(Path(__file__).parent/'archive_desktop.py')]
            if scheduled:command.append('--scheduled')
            self.root.mkdir(parents=True,exist_ok=True)
            (self.root/'stop').unlink(missing_ok=True)
            started_at=self.started_at=time.time()
            try:
                with (self.root/'worker.log').open('ab') as log:
                    process=self.process=subprocess.Popen(command+['--state',str(self.root),'--owner-pid',str(os.getpid()),'--once'],
                        stdin=subprocess.DEVNULL,stdout=log,stderr=log,
                        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            except OSError:raise ControlError('Не удалось запустить архиватор. Проверьте наличие KasArchiveWorker.exe рядом с пультом.') from None
        if background:
            threading.Thread(target=self._check_manual_start,args=(process,started_at),
                             name='KasArchiveStartup',daemon=True).start()
        else:self._check_start(process,started_at)

    def _check_start(self,process,started_at):
        try:code=process.wait(timeout=15)
        except subprocess.TimeoutExpired:return
        if code or not self._startup_reported(started_at):
            raise ControlError(f'Архиватор не запустился (код {code}). Проверьте место на диске и worker.log.')

    def _startup_reported(self,started_at):
        for name in ('status.json','last-skip.json'):
            try:status=json.loads((self.root/name).read_text(encoding='utf-8'))
            except (OSError,ValueError):continue
            if not isinstance(status,dict):continue
            if name=='last-skip.json':
                if status.get('note')!='skipped_busy':continue
                timestamps=(status.get('completed_at'),)
            else:timestamps=(status.get('heartbeat_at'),status.get('completed_at'))
            if any(type(at) in (int,float) and math.isfinite(at) and at>started_at for at in timestamps):return True
        return False

    def _check_manual_start(self,process,started_at):
        error=''
        try:self._check_start(process,started_at)
        except ControlError as failure:error=str(failure)
        with self._start_guard:
            if self.process is process:self._publish_start_error(error)

    def _publish_start_error(self,error):
        from archive_schedule import write_timer_status
        write_timer_status(self.root.parent/'archive-timer.json',error)

    def stop(self):
        with self._start_guard:self._stop()

    def _stop(self):
        if not self.running:return
        (self.root/'stop').touch()
        try:self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            subprocess.run(['taskkill.exe','/PID',str(self.process.pid),'/T','/F'],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=10)
        self.process=None
