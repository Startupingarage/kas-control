from http.client import HTTPConnection
import json
import threading
import unittest
from unittest.mock import Mock, patch

import mobile_view as mobile


class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.now = 10
        self.approve = Mock(return_value=True)
        self.feed = Mock()
        self.feed.snapshot.return_value = {'phase': 'idle', 'messages': []}
        self.viewer = mobile.Viewer(self.feed, self.approve, lambda: self.now)
        self.server = mobile.LocalServer(self.viewer, {'/': ('text/html', b'phone')})
        thread = threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def send(self, path, method='POST', **extra):
        con = HTTPConnection('127.0.0.1', self.server.server_port, timeout=2)
        try:
            headers = {'Origin': 'http://' + self.server.host, 'X-Kas-Viewer': '1', 'X-Kas-Screen': '4098'}
            con.request(method, path, headers={**headers, **extra})
            res = con.getresponse()
            self.assertEqual(res.getheader('Cache-Control'), 'no-store')
            self.assertEqual(res.getheader('X-Frame-Options'), 'DENY')
            self.assertIsNone(res.getheader('Access-Control-Allow-Origin'))
            return res.status, res.read()
        finally:
            con.close()

    def pair(self):
        status, data = self.send('/pair')
        self.assertEqual(status, 200)
        return {'Authorization': 'Bearer ' + json.loads(data)['key']}

    def test_only_local_page_and_no_read_on_get(self):
        self.assertEqual(self.server.server_address[0], '127.0.0.1')
        self.assertEqual(self.send('/', 'GET'), (200, b'phone'))
        for path in ['/frame', '/pair', '/end', '/index.html', '/assets/../.env', '/?demo=1']:
            self.assertEqual(self.send(path, 'GET')[0], 404)
        self.feed.snapshot.assert_not_called()

    def test_rejects_foreign_page_and_bad_headers(self):
        for extra in [{'Host': 'example.org'}, {'Origin': 'null'}, {'Origin': 'http://example.org'},
                      {'X-Kas-Viewer': ''}, {'X-Kas-Screen': 'oops'}, {'Content-Length': '50'}]:
            self.assertEqual(self.send('/pair', **extra)[0], 403)
        self.approve.assert_not_called()
        self.feed.snapshot.assert_not_called()

    def test_denial_and_expiry_do_not_open_ssh(self):
        self.approve.return_value = False
        self.assertEqual(self.send('/pair')[0], 403)
        self.assertTrue(self.viewer.expired())
        self.assertEqual(self.send('/frame')[0], 403)
        self.feed.snapshot.assert_not_called()

    def test_one_viewer_no_remote_controls_and_explicit_close(self):
        auth = self.pair()
        self.approve.assert_called_once_with('4098')
        self.assertEqual(self.send('/pair')[0], 403)
        self.assertEqual(self.send('/frame')[0], 403)
        self.assertEqual(self.send('/frame', Authorization='Bearer incorrect')[0], 403)
        self.assertEqual(self.send('/end')[0], 403)
        self.assertEqual(self.send('/frame', **auth, **{'X-Kas-Cursor': 'bad'})[0], 400)
        for path in ['/archive', '/call', '/settings', '/bootstrap', '/voice', '/frame?after=0']:
            self.assertEqual(self.send(path, **auth)[0], 404)
        self.feed.snapshot.assert_not_called()
        self.now += 35
        status, body = self.send('/frame', **auth, **{'X-Kas-Cursor': '75.2.3'})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), self.feed.snapshot.return_value)
        self.feed.snapshot.assert_called_once_with('75.2.3')
        self.now += 30
        self.assertFalse(self.viewer.expired())
        self.assertEqual(self.send('/end', **auth)[0], 200)
        self.assertEqual(self.send('/frame', **auth)[0], 403)
        self.assertTrue(self.viewer.expired())

    def test_timeout_without_a_phone_and_after_backgrounding(self):
        self.now += mobile.START_LIMIT - 1
        auth = self.pair()
        self.now += mobile.IDLE_LIMIT
        self.assertEqual(self.send('/frame', **auth)[0], 403)
        self.assertTrue(self.viewer.expired())
        self.feed.snapshot.assert_not_called()

    def test_expired_approval_cannot_grant_a_late_connection(self):
        def late(number):
            self.now += mobile.IDLE_LIMIT
            return True
        self.approve.side_effect = late
        self.assertEqual(self.send('/pair')[0], 403)
        self.assertTrue(self.viewer.expired())
        self.assertIsNone(self.viewer.key)


class PhoneTests(unittest.TestCase):
    TV = 'unrelated device product:box model:MiTV_AFMU0 transport_id:5\n'
    PHONE = 'wanted device product:phone model:EXAMPLE_123 transport_id:6\n'

    def test_skip_tv_unauthorized_unknown_and_emulators(self):
        for rows in [self.TV, self.PHONE.replace('device', 'unauthorized'),
                     'a offline model:EXAMPLE_123', 'absent device product:unknown',
                     'b device model:Android_TV', 'c device model:Unknown',
                     'emulator-5554 device model:handset', '127.0.0.1:5555 device model:Test']:
            self.assertEqual(mobile.phones(rows), [])
        self.assertEqual(mobile.phones(self.TV, 'MiTV_AFMU0'), [])
        self.assertEqual(mobile.phones(self.PHONE, 'OtherPhone'), [])
        self.assertEqual(mobile.phones(self.TV + self.PHONE, 'EXAMPLE-123'),
                         [mobile.Phone('EXAMPLE_123', ('-t', '6'), False)])

    def test_new_phone_does_not_need_a_model_in_the_shortcut(self):
        rows = self.TV + self.PHONE + 'adb-test._adb-tls-connect._tcp device model:Other transport_id:19\n'
        phones = mobile.phones(rows)
        self.assertEqual(len(phones), 2)
        with patch.object(mobile.ctypes, 'windll', create=True) as win:
            box = win.user32.MessageBoxW
            box.side_effect = [7, 6]
            self.assertEqual(mobile.select_phone(phones), mobile.Phone('Other', ('-t', '19'), True))
            self.assertIn('EXAMPLE_123', box.call_args_list[0].args[1])
            self.assertIn('Wi-Fi', box.call_args_list[1].args[1])
            self.assertNotIn('adb-test', box.call_args_list[1].args[1])
        self.assertEqual(mobile.phones('old device model:Older')[0].target, ('-s', 'old'))

    def test_duplicate_unauthorized_or_cancel_never_opens_a_tunnel(self):
        duplicate = self.PHONE + self.PHONE.replace('wanted', 'other').replace('id:6', 'id:7')
        with patch.object(mobile, 'find_adb', return_value='adb'), patch.object(mobile.subprocess, 'run') as run, \
                patch.object(mobile.ctypes, 'windll', create=True) as win:
            run.return_value.stdout = duplicate
            self.assertIn('одинаковые', mobile.launch())
            run.return_value.stdout = self.TV + 'somephone unauthorized transport_id:7\n'
            self.assertIn('доверие', mobile.launch())
            win.user32.MessageBoxW.assert_not_called()
            run.return_value.stdout = self.TV + self.PHONE
            win.user32.MessageBoxW.return_value = 2
            self.assertIsNone(mobile.launch())
            self.assertEqual(run.call_count, 3)
            for call in run.call_args_list:
                self.assertEqual(call.args[0], ['adb', 'devices', '-l'])

    def test_retry_uses_fresh_inventory_and_only_chosen_transport(self):
        actions = []

        def fake_adb(args, **kwargs):
            actions.append(args[1:])
            if args[1:] == ['devices', '-l']:
                return Mock(stdout=self.TV if len(actions) == 1 else self.TV + self.PHONE)
            self.assertEqual(args[1:3], ['-t', '6'])
            if args[3:6] == ['reverse', '--no-rebind', 'tcp:0']:
                return Mock(stdout='30550\n')
            if args[3:6] == ['shell', 'am', 'start']:
                self.assertEqual(args[-1], 'http://127.0.0.1:30550/')
                return Mock(stdout='Error: no browser')
            if args[3:] == ['reverse', '--list']:
                return Mock(stdout='UsbFfs tcp:30550 ' + actions[2][-1] + '\n')
            self.assertEqual(args[3:], ['reverse', '--remove', 'tcp:30550'])
            return Mock(stdout='')

        with patch.object(mobile, 'find_adb', return_value='adb'), \
                patch.object(mobile.subprocess, 'run', side_effect=fake_adb), \
                patch.object(mobile, 'resources', return_value={}), \
                patch.object(mobile.ctypes, 'windll', create=True) as win, \
                patch.object(mobile.sys, 'argv', ['KasPhone.exe']):
            win.user32.MessageBoxW.side_effect = [4, 6, 2]
            self.assertEqual(mobile.main(), 1)
            self.assertEqual(len(actions), 6)
            self.assertIn('браузер', win.user32.MessageBoxW.call_args.args[1])

    def test_no_device_commands_for_box(self):
        with patch.object(mobile, 'find_adb', return_value='adb'), patch.object(mobile.subprocess, 'run') as run:
            run.return_value.stdout = self.TV
            self.assertIn('USB', mobile.launch())
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], ['adb', 'devices', '-l'])

    def test_remove_owned_tunnel_even_when_browser_fails(self):
        run = Mock(side_effect=['32567\n', 'UsbFfs tcp:32567 tcp:42123\n', ''])
        with self.assertRaises(RuntimeError):
            with mobile.reverse(run, 42123) as host:
                self.assertEqual(host, '127.0.0.1:32567')
                raise RuntimeError()
        self.assertEqual([call.args for call in run.call_args_list], [
            ('reverse', '--no-rebind', 'tcp:0', 'tcp:42123'),
            ('reverse', '--list'), ('reverse', '--remove', 'tcp:32567')])

    def test_preserve_other_tunnel_when_mapping_changed(self):
        run = Mock(side_effect=['32567\n', 'UsbFfs tcp:32567 tcp:8000\n'])
        with mobile.reverse(run, 42123):
            pass
        self.assertEqual(run.call_count, 2)


if __name__ == '__main__':
    unittest.main()
