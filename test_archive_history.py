"""Completed archive runs leave history for archive_report.py."""
import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch

import archive_desktop
from archive_report import build_report


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
    def tearDown(self):self.temp.cleanup()

    def test_progress_writes_no_history(self):
        archive_desktop.write_status(self.root,{'pid':1,'note':'running','heartbeat_at':100.0})
        self.assertEqual([p.name for p in self.root.iterdir()],['status.json'])

    def test_completed_runs_are_kept_and_reported(self):
        for i,at in enumerate((1000.0,2000.0)):
            archive_desktop.write_status(self.root,{'pid':i,'at':at,'completed_at':at+30,'note':'checked','queue':[]})
        self.assertEqual(sorted(p.name for p in self.root.glob('status-*.json')),['status-1030000.json','status-2030000.json'])
        self.assertEqual(json.loads((self.root/'status.json').read_text())['pid'],1)
        self.assertEqual(len(build_report(self.root,1,3000.0)),2)

    def test_history_is_bounded(self):
        with patch.object(archive_desktop,'HISTORY_KEEP',3):
            for at in range(1000,1006):
                archive_desktop.write_status(self.root,{'pid':at,'completed_at':float(at),'note':'checked'})
        self.assertEqual(sorted(p.name for p in self.root.glob('status-*.json')),
                         ['status-1003000.json','status-1004000.json','status-1005000.json'])


if __name__=='__main__':unittest.main()
