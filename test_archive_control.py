import json,os,tempfile,subprocess,time,unittest,threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from archive_control import ArchiveControl
from backend import ControlError,SSH

class ArchiveControlTests(unittest.TestCase):
    def setUp(self):
        disk=patch('archive_control.shutil.disk_usage',return_value=SimpleNamespace(free=1024**3))
        disk.start();self.addCleanup(disk.stop)

    def test_start_rejects_nonzero_exit_with_heartbeat_and_zero_exit_with_stale_status(self):
        for code,update in ((11,101),(0,100)):
            with self.subTest(code=code),tempfile.TemporaryDirectory() as d, \
                 patch.dict(os.environ,{'TEMP':d,'LOCALAPPDATA':d}), \
                 patch('archive_control.time.time',return_value=100), \
                 patch('archive_control.subprocess.Popen') as popen:
                control=ArchiveControl();control.root.mkdir(parents=True)
                (control.root/'status.json').write_text(json.dumps({'heartbeat_at':update}),encoding='utf-8')
                (control.root/'last-skip.json').write_text(json.dumps({'note':'skipped_busy','completed_at':99}),encoding='utf-8')
                popen.return_value.wait.return_value=code
                with self.assertRaisesRegex(ControlError,rf'Архиватор не запустился \(код {code}\)\. Проверьте место на диске и worker\.log\.'):
                    control._start()

    def test_start_accepts_a_fresh_heartbeat_completion_or_busy_skip(self):
        for filename,fields in (
            ('status.json',{'heartbeat_at':101}),
            ('status.json',{'completed_at':101,'note':'stopped'}),
            ('last-skip.json',{'completed_at':101,'note':'skipped_busy'}),
        ):
            with self.subTest(fields=fields),tempfile.TemporaryDirectory() as d, \
                 patch.dict(os.environ,{'TEMP':d,'LOCALAPPDATA':d}), \
                 patch('archive_control.time.time',return_value=100), \
                 patch('archive_control.subprocess.Popen') as popen:
                control=ArchiveControl();control.root.mkdir(parents=True)
                (control.root/filename).write_text(json.dumps(fields),encoding='utf-8')
                popen.return_value.wait.return_value=0
                control._start()
                popen.return_value.wait.assert_called_once_with(timeout=15)

    def test_running_worker_is_left_alone_after_startup_window(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'TEMP':d,'LOCALAPPDATA':d}), \
             patch('archive_control.subprocess.Popen') as popen:
            child=popen.return_value;child.poll.return_value=None
            child.wait.side_effect=subprocess.TimeoutExpired('worker',15)
            control=ArchiveControl();control.start(wait_for_start=True,scheduled=True)
            self.assertIn('--scheduled',popen.call_args.args[0])
            control.start()
            popen.assert_called_once()
            self.assertTrue(control.running)
            child.wait.assert_called_once_with(timeout=15)
            child.terminate.assert_not_called();child.kill.assert_not_called()

    def test_manual_start_checks_exit_in_background_and_publishes_to_timer_status(self):
        from archive_schedule import preference_path,timer_status
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'TEMP':d,'LOCALAPPDATA':d}), \
             patch('archive_control.subprocess.Popen') as popen:
            path=preference_path().with_name('archive-timer.json');path.parent.mkdir()
            path.write_text(json.dumps({'next_run_at':150,'interval_seconds':43200}),encoding='utf-8')
            waiting=threading.Event();allow_exit=threading.Event()
            def wait(timeout):
                waiting.set();allow_exit.wait(2);return 3
            popen.return_value.wait.side_effect=wait
            try:
                ArchiveControl().start()
                self.assertNotIn("--scheduled",popen.call_args.args[0])
                self.assertTrue(waiting.wait(.5));self.assertEqual(timer_status()['automatic_error'],'')
            finally:allow_exit.set()
            deadline=time.monotonic()+2
            while not timer_status()['automatic_error'] and time.monotonic()<deadline:time.sleep(.01)
            self.assertIn('код 3',timer_status()['automatic_error'])
            self.assertEqual(timer_status()['next_run_at'],150)
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['interval_seconds'],43200)

    def test_both_disks_are_checked_before_starting_a_worker(self):
        with tempfile.TemporaryDirectory() as d:
            temp=Path(d)/'temp';local=Path(d)/'local';temp.mkdir();local.mkdir()
            with patch.dict(os.environ,{'TEMP':str(temp),'LOCALAPPDATA':str(local)}):
                for low_disk in (temp,local):
                    with self.subTest(low_disk=low_disk),patch('archive_control.subprocess.Popen') as popen, \
                         patch('shutil.disk_usage',side_effect=lambda path:SimpleNamespace(
                               free=500*1024**2-(Path(path)==low_disk))):
                        control=ArchiveControl()
                        with self.assertRaisesRegex(ControlError,'Мало места на диске'):
                            control._start()
                        popen.assert_not_called();self.assertFalse(control.root.exists())

    def test_stop_waits_for_inflight_start_before_stopping_its_child(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'LOCALAPPDATA':d}),patch('archive_control.subprocess.Popen') as popen:
            spawning=threading.Event();release=threading.Event();stopped=threading.Event()
            child=Mock();child.poll.return_value=None
            def wait(timeout):
                if timeout==15:raise subprocess.TimeoutExpired('worker',timeout)
                return 0
            child.wait.side_effect=wait
            def spawn(*args,**kwargs):spawning.set();release.wait(2);return child
            popen.side_effect=spawn;control=ArchiveControl()
            starter=threading.Thread(target=control.start);starter.start()
            self.assertTrue(spawning.wait(2))
            stopper=threading.Thread(target=lambda:(control.stop(),stopped.set()));stopper.start()
            try:self.assertFalse(stopped.wait(.05))
            finally:release.set();starter.join(2);stopper.join(2)
            self.assertTrue(stopped.is_set());child.wait.assert_any_call(timeout=3)
            self.assertFalse(control.running)

    def test_native_ssh_never_boots_wsl(self):
        self.assertTrue(SSH[0].lower().endswith('ssh.exe'))
        self.assertFalse(any('wsl' in a.lower() or 'stationlab' in a.lower() for a in SSH))

    def test_manual_start_stop_keeps_receipts_and_owns_only_its_process(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'LOCALAPPDATA':d}),patch('archive_control.subprocess.Popen') as popen:
            child=popen.return_value;child.pid=456;child.poll.return_value=None
            child.wait.return_value=0
            control=ArchiveControl();control.root.mkdir(parents=True)
            receipt=control.root/'receipt.json';receipt.write_text('keep')
            (control.root/'stop').touch();control.start()
            args=popen.call_args.args[0]
            self.assertIn('--once',args);self.assertEqual(args[args.index('--owner-pid')+1],str(os.getpid()))
            self.assertFalse((control.root/'stop').exists());self.assertTrue(control.running)
            control.stop();self.assertFalse(control.running)
            self.assertTrue((control.root/'stop').exists());self.assertEqual(receipt.read_text(),'keep')

    def test_stuck_worker_tree_can_be_stopped_without_touching_other_processes(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'LOCALAPPDATA':d}),patch('archive_control.subprocess.run') as kill:
            c=ArchiveControl();c.root.mkdir(parents=True);c.process=Mock(pid=789)
            c.process.poll.return_value=None;c.process.wait.side_effect=subprocess.TimeoutExpired('worker',3)
            c.stop();self.assertEqual(kill.call_args.args[0],['taskkill.exe','/PID','789','/T','/F'])

    def test_closing_a_window_that_did_not_start_archive_does_nothing(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'LOCALAPPDATA':d}):
            c=ArchiveControl();c.stop();self.assertFalse(c.root.exists())

if __name__=='__main__':unittest.main()
