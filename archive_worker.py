"""Durable copy/verify/delete queue, independent of voice activation."""
import json
import os
import re
from pathlib import Path

import archive_library
from voice_archive import damaged_copy_id, repair_message
from backend import CHATGPT_CONNECTION_ERRORS, ControlError, validate_id
from voice_archive import ArchiveError, archive_message, make_record, verify_archive, verify_closed_source, visible_snapshot

FORBIDDEN_BACKOFF=(3600,6*3600,24*3600,7*86400)


class NotSubmitted(RuntimeError):
    """The transport confirms that no message submission was attempted."""


class ArchiveRunError(ControlError):
    def __init__(self,note,message):
        super().__init__(message)
        self.note=note


def raise_run_error(error):
    # A browser precondition can stop the run and still confirm no send was attempted.
    if isinstance(error,NotSubmitted):error=error.__cause__
    if isinstance(error,ArchiveRunError):raise error from None


class ConversationForbidden(ControlError):
    def __init__(self,cid):
        super().__init__('Conversation read HTTP 403')
        self.conversation_id=cid


def forbidden_read(detail):
    return detail=='Conversation read HTTP 403' or detail.startswith('Conversation read HTTP 403:')


def _forbidden_delay(checks):
    return FORBIDDEN_BACKOFF[min(checks,len(FORBIDDEN_BACKOFF))-1]


class QueueMonitor:
    """Observations do not alter archive jobs or authorize deletion."""
    def __init__(self,path,*,library_report=None):
        self.path=Path(path)
        self.library_report=library_report
        self.items=json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {}
        self.forbidden_probes=set()
        self.processing_source=None
        for cid,item in self.items.items():
            if item.get('state')=='error':
                detail=item.get('detail','')
                if forbidden_read(detail):
                    checks=max(1,item.get('checks',{}).get('forbidden',0))
                    item.update(state='forbidden',forbidden_id=item.get('forbidden_id',cid),
                                retry_at=item.get('checked_at',0)+_forbidden_delay(checks))
                    continue
                if 'Voice is active or its state is not confirmed' in detail:item['state']='voice_busy'
                elif 'Non-text attachments require a separate verified backup' in detail:item['state']='attachments'
            if item.get('content_state'):continue
            if item.get('state') in ('empty','missing'):item['content_state']=item['state']
            elif item.get('state')=='rate_limited' and not (self.path.parent/('job-'+validate_id(cid)+'.json')).exists():
                kinds=[k for k in ('empty','missing') if item.get('checks',{}).get(k)]
                if len(kinds)==1:item['content_state']=kinds[0]

    def ready(self,cid,now):return cid not in self.forbidden_probes and now>=self.items.get(cid,{}).get('retry_at',0)

    def forbidden(self,cid):return self.items.get(cid,{}).get('state')=='forbidden'

    def forbidden_target(self,cid):
        return self.forbidden(cid) or any(
            item.get('state')=='forbidden' and item.get('forbidden_id')==cid for item in self.items.values()
        )

    def runnable(self,cid,now):return not self.forbidden(cid) and self.ready(cid,now)

    def forbidden_probe_ready(self,cid,now):
        # Older observations predate the account-wide access check.
        return self.forbidden(cid) and cid not in self.forbidden_probes and (
            not self.items[cid].get('forbidden_rechecked') or self.ready(cid,now))

    def defer_forbidden(self,cid,now):
        item=self.items[cid]
        item['retry_at']=now+_forbidden_delay(item.get('checks',{}).get('forbidden',1))
        item['forbidden_rechecked']=True

    def throttled(self,now):
        return any(i['state']=='rate_limited' and i.get('retry_at',0)>now for i in self.items.values())

    def retry_delay(self,now,exclude=()):
        times=[i.get('retry_at',now) for cid,i in self.items.items()
               if cid not in exclude and i.get('state') in ('voice_busy','rate_limited','temporary_error')]
        return max(0,min(times)-now) if times else None

    def priority(self,cid,job_state):
        state=self.items.get(cid,{}).get('state','waiting')
        if state=='forbidden':return 4
        if state=='error':return 3
        if job_state in ('deleting','copied','pending'):return 0
        return 1 if job_state=='submitting' or state=='waiting' else 2

    def update(self,cid,now,state=None,error=None):
        previous=self.items.get(cid,{})
        detail=str(error)[:200] if error else ''
        if error:
            if forbidden_read(detail):state,delay='forbidden',0
            elif 'Empty session is awaiting final persistence' in detail:state,delay='empty',3600
            elif 'No user transcript to archive' in detail:state,delay='empty',300
            elif 'Source is missing without a verified deletion receipt' in detail:state,delay='missing',3600
            elif '429' in detail:
                from chat_requests import cooldown_remaining
                state,delay='rate_limited',cooldown_remaining(self.path.parent) or 300
            elif 'draft' in detail.lower():state,delay='blocked_draft',120
            elif 'Voice is active or its state is not confirmed' in detail:state,delay='voice_busy',15
            elif 'Non-text attachments require a separate verified backup' in detail:state,delay='attachments',3600
            elif (isinstance(error,CHATGPT_CONNECTION_ERRORS)
                  or re.search(r'\bHTTP 50[0-4]\b',detail)
                  or 'TimeoutError: web client preparation failed' in detail
                  or 'ChatGPT недоступен с ПК.' in detail):state,delay='temporary_error',30
            else:state,delay='error',120
        else:delay=0
        content=previous.get('content_state') if state in ('rate_limited','voice_busy','temporary_error') else state if state in ('empty','missing') else None
        checks=dict(previous.get('checks',{}))
        if state in ('empty','missing','forbidden'):
            checks[state]=checks.get(state,0)+1
            if state=='forbidden':delay=_forbidden_delay(checks[state])
            elif checks[state]>1:delay=3600 if state=='empty' else 86400
        item={'state':state,'content_state':content,'checked_at':now,'retry_at':now+delay,'detail':detail,'checks':checks}
        if state=='forbidden':
            read_error=error if isinstance(error,ConversationForbidden) else getattr(error,'__cause__',None)
            item['forbidden_id']=getattr(read_error,'conversation_id',previous.get('forbidden_id',cid))
            item['forbidden_rechecked']=True
        self.items[cid]=item

    def report(self,candidates):
        self.items={i['conversation_id']:self.items.get(i['conversation_id'],{'state':'waiting'}) for i in candidates}
        atomic_json(self.path,self.items)
        states=[x.get('content_state') or x['state'] for x in self.items.values()]
        report={'remaining_sources':sum(s not in ('empty','missing','deleted') for s in states),
                'empty_sources':states.count('empty'),'missing_sources':states.count('missing'),
                'forbidden_sources':states.count('forbidden'),
                'blocked_sources':sum(s in ('blocked_draft','error','attachments','temporary_error','forbidden') for s in states),
                'queue':[{'source_id':i['conversation_id'],'title':i.get('title'),'project_id':i.get('gizmo_id'),
                          **self.items[i['conversation_id']]} for i in candidates]}
        if self.library_report is not None:
            report.update(self.library_report(candidates))
        return report


def atomic_json(path, value, *, temporary=None):
    temporary=temporary if temporary is not None else path.with_suffix('.tmp')
    try:
        with temporary.open('w',encoding='utf-8') as f:
            json.dump(value,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
        os.replace(temporary,path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def verified_archive_draft(text,root):
    """Only a complete known archive payload backed by its snapshot may be replaced."""
    root=Path(root).resolve()
    from ordinary_archive import payload,verify
    for path in root.glob('ordinary-proof-*.json'):
        try:
            receipt=json.loads(path.read_text(encoding='utf-8'))
            if payload(receipt['record'])==text:return True
        except (OSError,ValueError,KeyError,TypeError):continue
    for path in root.glob('job-*.json'):
        try:
            job=json.loads(path.read_text(encoding='utf-8'))
            if job.get('state') not in ('copied','deleting','deleted'):continue
            record=job['record']
            if archive_message([record])!=text:continue
            snapshot=(root/job['snapshot']).resolve()
            if snapshot.parent!=root:continue
            source=json.loads(snapshot.read_text(encoding='utf-8'))
            if make_record(source,record['source_id'],record['project_id'])==record:return True
        except (OSError,ValueError,KeyError,TypeError):continue
    return False


def recoverable_archive_draft(text,root,project):
    """Recognize only complete generated payloads, including the observed HTML decoding.

    This permits replacing a backed-up composer draft, never verifying a cloud copy.
    Pending submission state remains unchanged and still requires reconciliation.
    """
    import html
    from ordinary_archive import payload
    from voice_archive import _block
    root=Path(root).resolve()
    voice=[]
    for path in list(root.glob('ordinary-*.json'))+list(root.glob('job-*.json')):
        try:
            job=json.loads(path.read_text(encoding='utf-8'))
            record=job.get('record') or job.get('pending',{}).get('record')
            if not record or record.get('project_id')!=project:continue
            if path.name.startswith('job-'):
                snapshot=(root/job['snapshot']).resolve()
                if snapshot.parent!=root:continue
                source=json.loads(snapshot.read_text(encoding='utf-8'))
                if make_record(source,record['source_id'],project)!=record:continue
                expected=archive_message([record])
                block=_block(record)
                positions=[text.find(value) for value in (block,html.unescape(block)) if value in text]
                if positions:voice.append((min(positions),record))
            else:
                if 'pending' in job and (job.get('source_id')!=record['source_id'] or job.get('project_id')!=project):continue
                expected=payload(record)
            if text==expected or text==html.unescape(expected):return True
        except (OSError,ValueError,KeyError,TypeError,AttributeError):continue
    if voice:
        expected=archive_message([record for _,record in sorted(voice,key=lambda item:item[0])])
        return text==expected or text==html.unescape(expected)
    return False


class ArchiveWorker:
    def __init__(self,root,cloud,write,closed_state):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self.cloud=cloud;self.write=write;self.closed_state=closed_state
        self.library_root=(self.root.parent if self.root.name.casefold()=='archive' else self.root)/'Library'
        self._library_stored={}
        self._library_errors={}
        self.monitor=QueueMonitor(self.root/'observations.json',library_report=self._library_report)
        self.bindings_path=self.root/'bindings.json'
        self.bindings=json.loads(self.bindings_path.read_text(encoding='utf-8')) if self.bindings_path.exists() else {}

    def job(self,cid):
        path=self.root/('job-'+validate_id(cid)+'.json')
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}

    def save(self,cid,job):
        atomic_json(self.root/('job-'+validate_id(cid)+'.json'),job)

    def _store_library(self,identity,job=None):
        cid=identity['conversation_id']
        try:
            if job is None and cid in self._library_stored:
                return
            job=self.job(cid) if job is None else job
            name=job.get('snapshot','')
            if not name.startswith('source-') or name==self._library_stored.get(cid):
                return
            self._library_stored.pop(cid,None)
            record=job['record']
            if record.get('empty_session'):
                self._library_stored[cid]=name
                return
            if Path(name).name!=name:
                raise ValueError('Invalid source snapshot path')
            snapshot,saved_record=archive_library.read_snapshot(self.root/name)
            if saved_record!=record or record['source_id']!=cid:
                raise ValueError('Library snapshot does not match the archive job')
            project=record['project_id']
            title=snapshot.get('project_title')
            if identity.get('gizmo_id')==project:
                title=identity.get('project_name') or title
            archive_library.store(self.library_root,project,title,snapshot,record)
            self._library_stored[cid]=name
        except Exception as error:
            self._library_errors[cid]=type(error).__name__

    def _library_report(self,candidates):
        # Both preflight and the browser pass report the queue, even when pending jobs are skipped.
        for identity in candidates:
            self._store_library(identity)
        errors=[{'source_id':cid,'type':kind} for cid,kind in self._library_errors.items()]
        self._library_errors.clear()
        return {'library_error':errors} if errors else {}

    def _bind(self,project,cid):
        validate_id(cid)
        if project in self.bindings and self.bindings[project]!=cid:
            raise ArchiveError('Reserved chat identity conflict')
        self.bindings[project]=cid
        atomic_json(self.bindings_path,self.bindings)

    def _closed(self,record):
        identities,status,routes=self.closed_state()
        matches=[i for i in identities if i.get('conversation_id')==record['source_id']]
        if len(matches)!=1:raise ArchiveError('Managed source identity is ambiguous')
        verify_closed_source(record,matches[0],status,routes)

    def _reconcile_copy(self,record,source):
        project=record['project_id']
        candidates=[self.bindings[project]] if project in self.bindings else self.cloud.chats(project)[:20]
        found=[]
        for cid in candidates:
            if cid==record['source_id']:continue
            archive=self.cloud.read(cid)
            if not archive:continue
            try:verify_archive(record,archive,source)
            except ArchiveError:continue
            found.append(cid)
        if len(found)!=1:raise ArchiveError('Submission uncertain; no unique verified copy, no automatic resend')
        return found[0]

    def _check_repair_snapshot(self,job):
        r=job['record']
        name=job['snapshot']
        if (name!=f"source-{r['source_id']}-{r['sha256']}.json"
                or archive_library.read_snapshot(self.root/name)[1]!=r
                or not archive_library.verify(self.library_root,r['project_id'],r['source_id'],r['sha256'])):
            raise ArchiveError('Local repair evidence unavailable; retain source')

    def repair_copy(self,identity,expected_sha,now):
        """One explicit, version-pinned repair. Ordinary retries only reconcile."""
        cid=validate_id(identity['conversation_id'])
        project=validate_id(identity['gizmo_id'])
        job=self.job(cid)
        r=job.get('record',{})
        bound=self.bindings.get(project)
        if (job.get('state')!='submitting' or job.get('repair') or not bound or bound==cid
                or r.get('source_id')!=cid or r.get('project_id')!=project
                or r.get('sha256')!=expected_sha or not r.get('messages')
                or not self.monitor.runnable(cid,now)):
            raise ArchiveError('Repair requires an eligible unresolved submission')
        self._closed(r)
        self._check_repair_snapshot(job)
        source=self.cloud.read(cid)
        archive=self.cloud.read(bound)
        if not source or not archive or archive.get('conversation_id')!=bound:
            raise ArchiveError('Repair source or destination unavailable')
        prior=damaged_copy_id(r,archive,source)
        self._closed(r)
        job['repair']={'previous_message_id':prior,'archive_id':bound,'started_at':now}
        self.save(cid,job)
        try:
            actual=self.write(project,bound,repair_message(r))
        except NotSubmitted:
            job.pop('repair')
            self.save(cid,job)
            raise
        if actual!=bound:raise ArchiveError('Unexpected repair destination')
        saved=getattr(self.write,'confirmed_archive',None)
        if not isinstance(saved,dict):saved=self.cloud.read(bound)
        if not saved or saved.get('conversation_id')!=bound:
            raise ArchiveError('Repair not confirmed')
        verify_archive(r,saved,source)
        job.update(state='copied',archive_id=bound)
        self.save(cid,job)

    def _pending_batch(self,cid,job,source,now):
        batch=[(cid,job,source)]
        for path in sorted(self.root.glob('job-*.json')):
            try:
                other=json.loads(path.read_text(encoding='utf-8'));record=other['record'];other_id=validate_id(record['source_id'])
                if (other_id==cid or path.name!='job-'+other_id+'.json' or other.get('state')!='pending'
                        or record['project_id']!=job['record']['project_id'] or now-other['stable_since']<30):continue
                if not self.monitor.runnable(other_id,now) or self.monitor.priority(other_id,'pending')!=0:continue
                snapshot=(self.root/other['snapshot']).resolve()
                if snapshot.parent!=self.root.resolve():continue
                saved=json.loads(snapshot.read_text(encoding='utf-8'))
                if make_record(saved,other_id,record['project_id'])!=record:continue
                self._closed(record)
                if len(archive_message([j['record'] for _,j,_ in batch]+[record]))>200000:continue
                batch.append((other_id,other,saved))
            except (OSError,ValueError,KeyError,TypeError):continue
        return batch

    def process(self,identity,now):
        archive=None
        cid=validate_id(identity.get('conversation_id'))
        project=validate_id(identity.get('gizmo_id'))
        self.monitor.processing_source=cid
        job=self.job(cid)
        if job.get('state')=='deleted':return 'deleted'
        if self.monitor.forbidden(cid):raise ConversationForbidden(cid)
        self._closed({'source_id':cid,'project_id':project})
        copied_at_entry=job.get('state')=='copied'
        if copied_at_entry:archive=self.cloud.read(job['archive_id'])
        source=self.cloud.read(cid)
        if source is None:
            if job.get('state')!='deleting':raise ArchiveError('Source is missing without a verified deletion receipt')
            snapshot=json.loads((self.root/job['snapshot']).read_text(encoding='utf-8'))
            proof=self.root/('copy-proof-'+cid+'-'+job['record']['sha256']+'.json')
            # This receipt was flushed before DELETE; recovery need not refetch a large reserve.
            archive=json.loads(proof.read_text(encoding='utf-8')) if proof.exists() else self.cloud.read(job['archive_id'])
            if verify_archive(job['record'],archive,snapshot)!=job.get('archive_message_id'):
                raise ArchiveError('Deletion receipt does not match the verified copy')
            job['state']='deleted';job['deleted_at']=now;self.save(cid,job)
            return 'deleted'
        record=make_record(source,cid,project)
        if record.get('empty_session'):
            self._closed(record)
            if now-record['empty_session']['update_time']<86400:
                raise ArchiveError('Empty session is awaiting final persistence; retain source')
        if job.get('state')=='deleting':raise ArchiveError('Previous deletion remains unconfirmed; no repeat')
        if job.get('record',{}).get('sha256')!=record['sha256']:
            if job.get('state')=='submitting':
                old_source=json.loads((self.root/job['snapshot']).read_text(encoding='utf-8'))
                archive_id=self._reconcile_copy(job['record'],old_source)
                self._bind(project,archive_id)
            snapshot='source-'+cid+'-'+record['sha256']+'.json'
            saved=visible_snapshot(source)
            created=source.get('create_time')
            if type(created) in (int,float):
                saved['create_time']=created
            atomic_json(self.root/snapshot,saved)
            job={'state':'pending','record':record,'snapshot':snapshot,'stable_since':now}
            self.save(cid,job)
            self._store_library(identity,job)
            return 'pending'
        if job['state']=='pending':
            if now-job['stable_since']<30:return 'pending'
            batch=self._pending_batch(cid,job,source,now)
            bound=self.bindings.get(project)
            if bound:
                destination=self.cloud.read(bound)
                if (not destination or bound==cid or destination.get('gizmo_id')!=project
                        or destination.get('is_archived')):
                    raise ArchiveError('Reserved chat moved, hidden or missing; no transcript sent')
            # One submission only. A crash here is reconciled from cloud history.
            for member_id,member,_ in batch:
                member['state']='submitting';self.save(member_id,member)
            try:
                archive_id=self.write(project,self.bindings.get(project),archive_message([j['record'] for _,j,_ in batch]))
            except NotSubmitted:
                for member_id,member,_ in batch:
                    member['state']='pending';self.save(member_id,member)
                raise
            archive=getattr(self.write,'confirmed_archive',None)
            if not isinstance(archive,dict) or archive.get('conversation_id')!=archive_id:
                archive=self.cloud.read(archive_id)
            # Establish the accepted copy first; the fresh source check below still gates deletion.
            for _,member,saved in batch:verify_archive(member['record'],archive,saved)
            self._bind(project,archive_id)
            for member_id,member,_ in batch:
                member.update(state='copied',archive_id=archive_id);self.save(member_id,member)
        elif job['state']=='submitting':
            archive_id=self._reconcile_copy(record,source)
            self._bind(project,archive_id)
            job.update(state='copied',archive_id=archive_id);self.save(cid,job)
        if job['state']!='copied':raise ArchiveError('Unknown archive job state')
        if archive is None:archive=self.cloud.read(job['archive_id'])
        # On resume the source was just read after the archive; no write happened since.
        fresh=source if copied_at_entry else self.cloud.read(cid)
        if fresh is None:raise ArchiveError('Source disappeared before deletion')
        proof=verify_archive(record,archive,fresh)
        self.cloud.rename(job['archive_id'],'Резервный голосовой чат')
        self._closed(record)
        atomic_json(self.root/('copy-proof-'+cid+'-'+record['sha256']+'.json'),visible_snapshot(archive))
        if job.get('repair'):
            self._check_repair_snapshot(job)
            receipt=json.loads((self.root/('copy-proof-'+cid+'-'+record['sha256']+'.json')).read_text(encoding='utf-8'))
            if verify_archive(record,receipt,fresh)!=proof:
                raise ArchiveError('Repair receipt does not match; retain source')
        job.update(state='deleting',archive_message_id=proof,verified_at=now)
        self.save(cid,job)
        self.cloud.delete(cid)
        if self.cloud.read(cid) is not None or cid in self.cloud.chats(project):
            raise ArchiveError('Deletion has not been confirmed')
        job.update(state='deleted',deleted_at=now);self.save(cid,job)
        return 'deleted'
