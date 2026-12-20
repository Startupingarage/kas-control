import io
import json
import threading
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from desktop import Bridge, DialogueBridge, saved_finish
from live_dialogue import DialogueFeed, decode_frame, watch_command
from tray_host import DIALOGUE, DIALOGUE_LIGHT, TrayArchiveClient, TrayHost


def frame(**values):
    base = dict(phase='active', session='12.1', cursor='12.1.3',
                messages=[dict(id=1, role='user', text='example', opaque='omitted')])
    return json.dumps({**base, **values}).encode('utf-8')


class DialogueTests(unittest.TestCase):
    def test_only_public_caption_fields_and_unchanged_cursor(self):
        state = decode_frame(frame(opaque=42), {})
        self.assertNotIn('opaque', str(state))
        update = dict(phase='active', session='12.1', cursor=state['cursor'])
        self.assertIs(decode_frame(json.dumps(update), state), state)
        with self.assertRaises(ValueError):
            decode_frame(json.dumps({**update, 'session': '12.2'}), state)

    def test_invalid_or_private_frames_are_rejected(self):
        bad = [frame(messages=[dict(id=1, role='tool', text='private')]),
               frame(messages=[dict(id=1, role='user', text='я'*2049)]),
               frame(messages=[{}]*25), frame(phase='bad'),frame(cursor='invalid')]
        for raw in bad:
            with self.assertRaises(ValueError):
                decode_frame(raw, {})

    def test_close_clears_text_even_if_server_sends_stale_rows(self):
        for phase in ('idle','stopping','connecting'):
            state = decode_frame(frame(phase=phase), decode_frame(frame(), {}))
            self.assertEqual(state['messages'], [])
            self.assertNotIn('cursor', state)

    def test_legacy_is_explicitly_one_sided(self):
        old = decode_frame(frame(legacy=True,caption='caption'), {})
        self.assertTrue(old['limited'])
        self.assertEqual([x['role'] for x in old['messages']], ['assistant'])
        self.assertNotIn('example', str(old))
        self.assertEqual(decode_frame(frame(legacy=True,caption=None), old)['messages'], [])
        self.assertNotIn('settings.json',watch_command())
        self.assertNotIn('/api/command',watch_command())

    def test_single_process_ends_when_window_closes(self):
        next_read=threading.Event()
        stop=threading.Event()
        lines=io.BytesIO(frame()+b'\n')
        def read(n):
            line=lines.readline(n)
            if not line:
                next_read.set()
                stop.wait(3)
            return line
        with patch('live_dialogue.subprocess.Popen') as popen:
            proc=popen.return_value.__enter__.return_value
            proc.stdout.readline.side_effect=read
            proc.kill.side_effect=stop.set
            feed=DialogueFeed()
            try:
                feed.snapshot()
                self.assertTrue(next_read.wait(3))
                snapshot=feed.snapshot()
                self.assertEqual(snapshot['messages'][0]['text'],'example')
                self.assertNotIn('messages',feed.snapshot(snapshot['cursor']))
                self.assertEqual(popen.call_count,1)
            finally:
                feed.close()
                feed._thread.join(3)
            self.assertFalse(feed._thread.is_alive())
            self.assertEqual(feed.snapshot()['messages'],[])
            proc.kill.assert_called()

    def test_dialogue_bridge_rejects_external_and_main_window(self):
        api=DialogueBridge()
        api._feed=Mock()
        self.assertFalse(hasattr(api,'open_project'))
        self.assertFalse(hasattr(api,'start_archive'))
        home='http://127.0.0.1:8123/'
        api._window=SimpleNamespace(get_current_url=Mock(),_server=SimpleNamespace(address=home))
        for url in (home,'https://example.org/?view=dialogue','http://127.0.0.1:8124/?view=dialogue'):
            api._window.get_current_url.return_value=url
            self.assertFalse(api.dialogue_frame()['ok'])
            self.assertFalse(api.dialogue_pin('on')['ok'])
        api._feed.snapshot.assert_not_called()
        api._window.get_current_url.return_value=home+'?view=dialogue'
        self.assertTrue(api.dialogue_frame('12.3.4')['ok'])
        api._feed.snapshot.assert_called_once_with('12.3.4')
        self.assertTrue(api.dialogue_pin('on')['data'])
        self.assertFalse(api.dialogue_pin('off')['data'])

    def test_open_only_from_control_window(self):
        api=Bridge(manager=Mock())
        with patch.object(TrayArchiveClient,'_send') as send:
            self.assertFalse(api.open_dialogue()['ok'])
            send.assert_not_called()
            api._window=SimpleNamespace(get_current_url=lambda:'http://127.0.0.1:8123/',
                _server=SimpleNamespace(address='http://127.0.0.1:8123/'))
            self.assertTrue(api.open_dialogue('aluminium')['ok'])
            self.assertTrue(api.open_dialogue('unknown')['ok'])
            self.assertEqual([c.args[0] for c in send.call_args_list],[DIALOGUE_LIGHT,DIALOGUE])

    def test_finish_survives_new_webview_port_without_storing_dialogue(self):
        api=Bridge(manager=Mock())
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ',LOCALAPPDATA=folder):
            self.assertFalse(api.save_finish('aluminium')['ok'])
            self.assertEqual(saved_finish(),'graphite')
            api._window=SimpleNamespace(get_current_url=lambda:'http://127.0.0.1:8123/',
                _server=SimpleNamespace(address='http://127.0.0.1:8123/'))
            self.assertTrue(api.save_finish('aluminium')['ok'])
            self.assertFalse(api.save_finish('unknown')['ok'])
            other=Bridge(manager=Mock())
            other._window=SimpleNamespace(get_current_url=lambda:'http://127.0.0.1:8432/',
                _server=SimpleNamespace(address='http://127.0.0.1:8432/'))
            other._manager.bootstrap_local.return_value={'project_sessions':True}
            self.assertEqual(other.bootstrap_local()['data']['finish'],'aluminium')

    def test_tray_owns_only_one_dialogue_independent_of_ui(self):
        host=TrayHost()
        host.user=Mock()
        host.window=1
        host.timer=Mock()
        host.archive=Mock()
        with patch('tray_host.subprocess.Popen') as spawn:
            spawn.return_value.poll.return_value=None
            self.assertEqual(host.dispatch(1,DIALOGUE_LIGHT,0,0),1)
            self.assertEqual(spawn.call_args.args[0][-3:],['--dialogue','--finish','aluminium'])
            host.dispatch(1,DIALOGUE,0,0)
            spawn.assert_called_once()
            self.assertIsNone(host.ui)
            host.exit()
            spawn.return_value.wait.assert_called_once()
            self.assertEqual(host.dispatch(1,DIALOGUE,0,0),0)
