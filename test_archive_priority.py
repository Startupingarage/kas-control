import json,sys,time,unittest
from unittest.mock import Mock,patch
from curl_cffi import requests

from backend import CHATGPT_API,PROJECT_SIDEBAR,Cloud
from test_archive_batch import BatchTests
from test_backend import ipv4_records
from test_ordinary_archive import OrdinaryTests
from archive_worker import ArchiveWorker,ConversationForbidden,QueueMonitor,NotSubmitted
from archive_desktop import ArchiveCloud,main,run,prepare_with_retry


class PriorityTests(__import__("unittest").TestCase):
    setUp=BatchTests.setUp

    def stage_sources(self,ids,staged=None):
        from test_voice_archive import source
        self.identities=[{**self.identity,'id':'slot-'+cid,'conversation_id':cid} for cid in ids]
        worker=ArchiveWorker(self.root,self.cloud,Mock(),lambda:(self.identities,self.status,self.routes))
        for item in self.identities:
            cid=item['conversation_id']
            self.cloud.docs[cid]={**source(),'conversation_id':cid}
            if staged is None or cid in staged:worker.process(item,0)
        return worker

    def test_vpn_on_six_pending_sources_are_sent_despite_seven_legacy_403s(self):
        from test_voice_archive import destination
        forbidden=[f'denied-{n}' for n in range(7)]
        pending=[f'pending-{n}' for n in range(6)]
        worker=self.stage_sources(forbidden+pending,staged=forbidden[:1]+pending)
        worker.save(forbidden[0],{**worker.job(forbidden[0]),'state':'submitting'})
        (self.root/'observations.json').write_text(json.dumps({
            cid:{'state':'error','detail':'Conversation read HTTP 403','checked_at':0,'retry_at':120}
            for cid in forbidden
        }),encoding='utf-8')
        clock=[10000];deadline=10360;next_read=[0];reads=[];writes=[];access=[]
        self.controller.station.status.return_value=self.status
        self.controller.station.run.return_value=json.dumps({'access_token':'fixture'})
        self.controller.cloud=Cloud(self.controller.station)
        archive_cloud=ArchiveCloud(self.controller)

        def pace():
            clock[0]=max(clock[0],next_read[0]);next_read[0]=clock[0]+65

        def request(session,method,url,**kwargs):
            path=url.removeprefix(CHATGPT_API)
            if path==PROJECT_SIDEBAR:
                self.assertEqual((method,kwargs['params']['limit']),('GET',1));access.append(path)
                return Mock(status_code=200)
            if path=='/gizmos/project/conversations' and method=='GET':
                return Mock(status_code=200,json=Mock(return_value={'items':[
                    {'id':cid,'gizmo_id':'project'} for cid in self.cloud.docs]}))
            cid=path.rsplit('/',1)[1]
            if path.startswith('/conversation/id/') and method=='DELETE':
                self.cloud.delete(cid);return Mock(status_code=204)
            self.assertEqual(method,'GET');reads.append(cid)
            if cid in forbidden:return Mock(status_code=403)
            doc=self.cloud.read(cid)
            return Mock(status_code=200 if doc else 404,json=Mock(return_value=doc))

        def writer(project,cid,text):
            writes.append((clock[0],text))
            self.cloud.docs['archive']={**destination(text),'title':'Резервный голосовой чат'}
            return 'archive'

        with patch('backend.socket.getaddrinfo',return_value=ipv4_records('192.0.2.1')), \
             patch.object(requests.Session,'request',autospec=True,side_effect=request), \
             patch('archive_desktop.pace_chat_read',side_effect=pace), \
             patch('archive_desktop.require_cloud_ready'),patch('chat_requests.require_cloud_ready'), \
             patch('archive_desktop.BrowserWriter',return_value=writer), \
             patch('archive_profile.import_archive_login'), \
             patch('ordinary_archive.projects',return_value={}), \
             patch('archive_desktop.time.time',side_effect=lambda:clock[0]), \
             patch('archive_desktop.time.monotonic',side_effect=lambda:clock[0]), \
             patch('archive_desktop.time.sleep',side_effect=lambda n:clock.__setitem__(0,clock[0]+n)):
            self.assertTrue(prepare_with_retry(self.root,self.controller,deadline=deadline,cloud=archive_cloud))
            self.assertEqual(reads,[])
            run(Mock(),self.root,once=True,deadline=deadline,cloud=archive_cloud)

        self.assertEqual(access,[PROJECT_SIDEBAR])
        self.assertEqual(reads[0],pending[0])
        self.assertEqual(len(writes),1);self.assertLess(writes[0][0],deadline)
        for cid in pending:
            self.assertIn('"source_id": "'+cid+'"',writes[0][1])
            self.assertIn(worker.job(cid)['state'],('copied','deleted'))
        for cid in forbidden:
            self.assertNotIn(cid,writes[0][1]);self.assertIn(cid,self.cloud.docs)
        self.assertEqual(worker.job(forbidden[0])['state'],'submitting')
        report=json.loads((self.root/'status.json').read_text(encoding='utf-8'))
        self.assertEqual(report['forbidden_sources'],7)

    def test_scheduled_probes_precede_ordinary_work_and_share_browser_budget(self):
        ids=['repeated','first','second','third']
        self.stage_sources(ids,staged=())
        monitor=QueueMonitor(self.root/'observations.json')
        monitor.items={cid:{'state':'forbidden','retry_at':1} for cid in ids}
        monitor.items['repeated'].update(forbidden_rechecked=True,retry_at=0)
        monitor.report(self.identities)
        self.cloud.scheduled=True
        self.cloud.controller=self.controller
        events=[]
        def read(cid,*,probe=False):
            self.assertTrue(probe)
            events.append(cid)
            return self.cloud.docs[cid]
        def batch(*args,**kwargs):
            events.append('ordinary')
            saved=QueueMonitor(monitor.path)
            self.assertEqual(saved.items['first']['state'],'waiting')
            return {'copied':0,'checked':0,'pending':int(events.count('ordinary')==1)}
        with patch.object(self.cloud,'read',side_effect=read), \
             patch('archive_profile.import_archive_login'), \
             patch('ordinary_archive.batch',side_effect=batch), \
             patch('archive_desktop.time.sleep',side_effect=AssertionError('unexpected wait')):
            self.assertTrue(prepare_with_retry(self.root,self.controller,cloud=self.cloud))
            run(Mock(),self.root,once=True,cloud=self.cloud)
        self.assertEqual(events,['first','second','ordinary','ordinary'])
        self.assertEqual(json.loads((self.root/'status.json').read_text())['forbidden_reads'],2)
        self.assertFalse(self.cloud.deleted)

    def test_scheduled_probe_with_pending_voice_keeps_uncertain_job_intact(self):
        worker=self.stage_sources(['uncertain','pending'])
        original={**worker.job('uncertain'),'state':'submitting'}
        worker.save('uncertain',original)
        monitor=QueueMonitor(self.root/'observations.json')
        monitor.items={'uncertain':{'state':'forbidden','retry_at':0}}
        monitor.report(self.identities)
        self.cloud.scheduled=True
        with patch.object(self.cloud,'read',return_value=self.cloud.docs['uncertain']) as read:
            self.assertTrue(prepare_with_retry(self.root,self.controller,cloud=self.cloud))
        read.assert_called_once_with('uncertain',probe=True)
        self.assertEqual(worker.job('uncertain'),original)
        self.assertFalse(self.cloud.deleted)

    def test_preflight_probes_only_two_forbidden_sources_before_finishing(self):
        ids=['first','second','third','fourth']
        self.stage_sources(ids,staged=())
        monitor=QueueMonitor(self.root/'observations.json')
        for cid in ids:monitor.update(cid,0,error=RuntimeError('Conversation read HTTP 403'))
        monitor.report(self.identities)
        wait=Mock(side_effect=AssertionError('forbidden is deferred to another run'))
        with patch.object(self.cloud,'read',side_effect=RuntimeError('Conversation read HTTP 403')) as read, \
             patch('ordinary_archive.projects',return_value={}), \
             patch('archive_desktop.time.time',return_value=3600):
            self.assertFalse(prepare_with_retry(self.root,self.controller,wait=wait))
        self.assertEqual([call.args[0] for call in read.call_args_list],ids[:2])
        self.assertEqual(QueueMonitor(monitor.path).items['first']['retry_at'],25200)
        self.assertFalse(self.cloud.deleted)

    def test_inconclusive_forbidden_probes_keep_sources_blocked_and_leave_room_for_others(self):
        ids=['first','second','third']
        self.stage_sources(ids,staged=())
        monitor=QueueMonitor(self.root/'observations.json')
        for cid in ids:monitor.update(cid,0,error=ConversationForbidden(cid))
        monitor.report(self.identities)
        with patch.object(self.cloud,'read',return_value=None) as read, \
             patch('ordinary_archive.projects',return_value={}), \
             patch('archive_desktop.time.time',return_value=3600) as now:
            self.assertFalse(prepare_with_retry(self.root,self.controller))
            now.return_value=3601
            self.assertFalse(prepare_with_retry(self.root,self.controller))
        self.assertEqual([call.args[0] for call in read.call_args_list],ids)
        report=json.loads((self.root/'status.json').read_text(encoding='utf-8'))
        self.assertEqual((report['blocked_sources'],report['forbidden_sources']),(3,3))

    def test_successful_access_allows_two_legacy_probes_during_the_old_backoff(self):
        ids=['first','second','third']
        self.stage_sources(ids,staged=())
        monitor=QueueMonitor(self.root/'observations.json')
        monitor.items={cid:{'state':'forbidden','checks':{'forbidden':4},'retry_at':604900} for cid in ids}
        monitor.report(self.identities)
        with patch.object(self.cloud,'check_access') as access, \
             patch.object(self.cloud,'read',side_effect=[self.cloud.docs['first'],ConversationForbidden('second')]) as read, \
             patch('ordinary_archive.projects',return_value={}),patch('archive_desktop.time.time',return_value=100):
            self.assertFalse(prepare_with_retry(self.root,self.controller))
        self.assertTrue(access.called)
        self.assertEqual([call.args[0] for call in read.call_args_list],ids[:2])
        monitor=QueueMonitor(monitor.path)
        self.assertEqual(monitor.items['first']['state'],'waiting')
        self.assertEqual(monitor.items['second']['checks']['forbidden'],5)
        self.assertFalse(monitor.forbidden_probe_ready('second',101))
        self.assertTrue(monitor.forbidden_probe_ready('third',101))

    def test_submitting_reconciliation_cannot_bypass_forbidden_read_cap(self):
        denied=['denied-a','denied-b','denied-c']
        worker=self.stage_sources(denied+['uncertain'],staged=['uncertain'])
        original={**worker.job('uncertain'),'state':'submitting'}
        worker.save('uncertain',original)
        monitor=QueueMonitor(self.root/'observations.json')
        for cid in denied:monitor.update(cid,0,error=ConversationForbidden(cid))
        monitor.report(self.identities)
        cloud=ArchiveCloud(self.controller);reads=[]
        self.controller.station.status.return_value={'phase':'idle'}
        self.controller.cloud.chats.return_value=[{'id':cid} for cid in denied]

        def request(method,path,**kwargs):
            if path==PROJECT_SIDEBAR:return Mock(status_code=200)
            cid=path.rsplit('/',1)[1];reads.append(cid)
            if cid in denied:return Mock(status_code=403)
            return Mock(status_code=200,json=Mock(return_value=self.cloud.docs[cid]))

        with patch.object(cloud,'request',side_effect=request), \
             patch('archive_desktop.ArchiveCloud',return_value=cloud), \
             patch('ordinary_archive.projects',return_value={}), \
             patch('archive_desktop.time.time',return_value=3600):
            self.assertFalse(prepare_with_retry(self.root,self.controller))

        self.assertEqual(reads,['uncertain',*denied[:2]])
        self.assertEqual(worker.job('uncertain'),original)

    def test_forbidden_submitting_and_copied_jobs_stay_intact_across_browser_passes(self):
        from test_voice_archive import destination
        from voice_archive import archive_message
        worker=self.stage_sources(['uncertain','copied','later'])
        worker.save('uncertain',{**worker.job('uncertain'),'state':'submitting'})
        copied={**worker.job('copied'),'state':'copied','archive_id':'archive'}
        worker.save('copied',copied)
        self.cloud.docs['archive']=destination(archive_message([copied['record']]))
        original={cid:worker.job(cid) for cid in ('uncertain','copied','later')}
        monitor=QueueMonitor(self.root/'observations.json')
        for cid in original:
            monitor.update(cid,0,error=ConversationForbidden('archive' if cid=='copied' else cid))
        monitor.report(self.identities)
        clock=[3600];writer=Mock();real_read=self.cloud.read

        def read(cid,*,probe=False):
            if cid=='uncertain':raise RuntimeError('Conversation read HTTP 403')
            return real_read(cid)

        retry={'copied':0,'checked':0,'pending':0,'retry_after':15}
        finished={'copied':0,'checked':0,'pending':0}
        with patch.object(self.cloud,'read',side_effect=read) as cloud_read, \
             patch('archive_desktop.Controller',return_value=self.controller), \
             patch('archive_desktop.BrowserWriter',return_value=writer), \
             patch('archive_profile.import_archive_login'), \
             patch('ordinary_archive.batch',side_effect=[retry,finished]) as ordinary, \
             patch('archive_desktop.time.time',side_effect=lambda:clock[0]), \
             patch('archive_desktop.time.monotonic',side_effect=lambda:clock[0]), \
             patch('archive_desktop.time.sleep',side_effect=lambda n:clock.__setitem__(0,clock[0]+n)):
            run(Mock(),self.root,once=True)

        self.assertEqual(ordinary.call_count,2)
        self.assertEqual([call.args[0] for call in cloud_read.call_args_list],['uncertain','archive'])
        self.assertEqual({cid:worker.job(cid) for cid in original},original)
        writer.assert_not_called();self.assertFalse(self.cloud.deleted)

    @unittest.skipUnless(sys.platform=='win32','Windows worker lock')
    def test_busy_main_marks_skip_without_overwriting_active_status_or_history(self):
        import msvcrt
        status=self.root/'status.json';history=self.root/'status-1000.json'
        status.write_text('{"note":"running"}',encoding='utf-8')
        history.write_text('{"completed_at":1}',encoding='utf-8')
        with (self.root/'worker.lock').open('w+b') as lock, \
             patch.object(sys,'argv',['archive_desktop.py','--once','--state',str(self.root)]), \
             patch('archive_desktop.Controller') as controller:
            lock.write(b'0');lock.flush();lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            main()
        controller.assert_not_called()
        self.assertEqual(status.read_text(encoding='utf-8'),'{"note":"running"}')
        self.assertEqual(list(self.root.glob('status-*.json')),[history])
        skip=json.loads((self.root/'last-skip.json').read_text(encoding='utf-8'))
        self.assertEqual(skip['note'],'skipped_busy');self.assertGreater(skip['completed_at'],0)

    def test_stop_during_preflight_records_completed_status_under_own_lock(self):
        def stop(*args,**kwargs):
            (self.root/'stop').touch()
            return None

        with patch.object(sys,'argv',['archive_desktop.py','--once','--state',str(self.root)]), \
             patch.dict(sys.modules,{'msvcrt':Mock(LK_NBLCK=1)}), \
             patch('archive_desktop.Controller',return_value=self.controller), \
             patch('archive_desktop.prepare_with_retry',side_effect=stop):
            main()
        status=json.loads((self.root/'status.json').read_text(encoding='utf-8'))
        self.assertEqual(status['note'],'stopped');self.assertGreater(status['completed_at'],0)
        self.assertEqual(len(list(self.root.glob('status-*.json'))),1)

    def test_voice_stability_wait_cannot_be_spent_on_ordinary_scan(self):
        from test_voice_archive import destination
        clock=[100.0];events=[]
        def writer(project,cid,text):
            events.append('voice');self.cloud.docs['archive']=destination(text);return 'archive'
        def ordinary(*args,**kwargs):
            events.append('ordinary')
            self.assertEqual(self.cloud.deleted,['source'])
            return {'copied':0,'checked':0,'pending':0,'errors':[]}
        with patch('archive_desktop.Controller',return_value=self.controller),patch('archive_desktop.BrowserWriter',return_value=writer),patch('archive_profile.import_archive_login'),patch('ordinary_archive.batch',side_effect=ordinary),patch('archive_desktop.time.time',side_effect=lambda:clock[0]),patch('archive_desktop.time.monotonic',side_effect=lambda:clock[0]),patch('archive_desktop.time.sleep',side_effect=lambda n:clock.__setitem__(0,clock[0]+n)):
            run(Mock(),self.root,once=True)
        self.assertEqual(events,['voice','ordinary'])
        self.assertEqual(json.loads((self.root/'status.json').read_text())['voice_copied'],1)

    def test_long_cooldown_exits_instead_of_polling_for_six_minutes(self):
        (self.root/'ordinary-rate-limit.json').write_text(json.dumps({'retry_at':time.time()+900}))
        wait=Mock(side_effect=AssertionError('must exit'))
        self.assertFalse(prepare_with_retry(self.root,self.controller,limit=360,wait=wait))
        wait.assert_not_called()

    def test_preflight_network_retry_keeps_ordinary_scan_out_of_voice_wait(self):
        from archive_desktop import prepare_batch
        with patch.object(self.cloud,'read',side_effect=TimeoutError('network down')),patch('ordinary_archive.batch') as ordinary:
            self.assertFalse(prepare_batch(self.root,self.controller))
        ordinary.assert_not_called()

    def test_waiting_is_not_a_failed_chat(self):
        q=QueueMonitor(self.root/'observations.json')
        q.update('voice',10,error=ValueError('Voice is active or its state is not confirmed'))
        q.update('rate',10,error=ValueError('HTTP 429'))
        self.assertEqual(q.report([{'conversation_id':c} for c in ('voice','rate')])['blocked_sources'],0)

    def test_retry_after_is_not_replaced_by_fixed_five_minutes(self):
        (self.root/'ordinary-rate-limit.json').write_text(json.dumps({'retry_at':103}))
        q=QueueMonitor(self.root/'observations.json')
        with patch('chat_requests.time.time',return_value=100):
            q.update('source',100,error=ValueError('HTTP 429'))
        self.assertEqual(q.items['source']['retry_at'],103)

    def test_verified_copy_is_counted_even_when_delete_gets_429(self):
        from test_voice_archive import destination
        clock=[100.0]
        def writer(project,cid,text):
            self.cloud.docs['archive']=destination(text);return 'archive'
        with patch('archive_desktop.Controller',return_value=self.controller),patch('archive_desktop.BrowserWriter',return_value=writer),patch('archive_profile.import_archive_login'),patch('ordinary_archive.projects',return_value={}),patch.object(self.cloud,'delete',side_effect=RuntimeError('HTTP 429')),patch('archive_desktop.time.time',side_effect=lambda:clock[0]),patch('archive_desktop.time.monotonic',side_effect=lambda:clock[0]),patch('archive_desktop.time.sleep',side_effect=lambda n:clock.__setitem__(0,clock[0]+n)):
            run(Mock(),self.root,once=True,deadline=200)
        self.assertEqual(json.loads((self.root/'status.json').read_text())['voice_copied'],1)
        self.assertIn('source',self.cloud.docs)


class DraftBatchTests(__import__("unittest").TestCase):
    setUp=OrdinaryTests.setUp
    write=OrdinaryTests.write
    def test_project_draft_is_tried_only_once_per_run(self):
        self.cloud.chats.side_effect=lambda p:['a','b','c'] if p=='project' else ['other']
        def process(cid,project):
            if project=='project':raise NotSubmitted('Existing composer draft retained; no overwrite')
            return 'unchanged'
        blocked=set()
        from ordinary_archive import batch
        with patch('ordinary_archive.projects',return_value={'project':True,'later':True}),patch('ordinary_archive.OrdinaryArchive.process',side_effect=process) as work:
            first=batch(self.worker,[],{'phase':'idle'},self.root,blocked_projects=blocked)
            batch(self.worker,[],{'phase':'idle'},self.root,blocked_projects=blocked)
        self.assertEqual(sum(c.args[1]=='project' for c in work.call_args_list),1)
        self.assertEqual(len(first['errors']),1)
        self.cloud.delete.assert_not_called()


del BatchTests,OrdinaryTests
