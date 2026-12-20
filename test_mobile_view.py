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

    def test_skip_tv_unauthorized_unknown_and_duplicate(self):
        for rows in [self.TV, self.PHONE.replace('device', 'unauthorized'),
                     self.PHONE + self.PHONE.replace('wanted', 'other'), 'other device model:phone\n']:
            self.assertIsNone(mobile.phone_serial(rows, 'EXAMPLE-123'))
        self.assertIsNone(mobile.phone_serial(self.TV, 'MiTV_AFMU0'))
        self.assertEqual(mobile.phone_serial(self.TV + self.PHONE, 'EXAMPLE-123'), 'wanted')

    def test_no_device_commands_for_box(self):
        with patch.object(mobile, 'find_adb', return_value='adb'), patch.object(mobile.subprocess, 'run') as run:
            run.return_value.stdout = self.TV
            self.assertIn('USB', mobile.launch('EXAMPLE-123'))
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
