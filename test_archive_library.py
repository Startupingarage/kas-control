from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

import archive_library as library
from archive_desktop import prepare_batch
from archive_worker import ArchiveWorker
from test_archive_worker import Cloud
from test_voice_archive import destination, message, source
from voice_archive import make_record, visible_snapshot


CREATED = datetime(2026, 1, 31, 23, 59, 12).timestamp()
NEXT_MONTH = datetime(2026, 2, 1, 0, 0, 2).timestamp()


def conversation(cid='source', reply='На связи.'):
    value = source()
    value.update(conversation_id=cid, create_time=CREATED, update_time=NEXT_MONTH)
    value['mapping']['u']['message'] = message('user', ['Привет, Кас.'], create_time=NEXT_MONTH)
    value['mapping']['a']['message'] = message('assistant', [reply], create_time=NEXT_MONTH, channel='final')
    return value


def snapshot_and_record(value):
    record = make_record(value, value['conversation_id'], value['gizmo_id'])
    return {**visible_snapshot(value), 'create_time': value['create_time']}, record


def empty_conversation():
    return dict(conversation_id='empty', gizmo_id='project', current_node='root',
                create_time=CREATED, update_time=NEXT_MONTH,
                mapping={'root': {'id': 'root', 'parent': None, 'children': [], 'message': None}})


def test_render_uses_local_conversation_date_and_visible_branch():
    value = conversation(reply='На связи.\r\nСлышу тебя.')
    value['mapping']['hidden'] = {'parent': 'u', 'message': message('assistant', ['internal'], channel='analysis')}
    value['mapping']['a']['parent'] = 'hidden'
    snapshot, record = snapshot_and_record(value)

    assert library.render(snapshot, record) == (
        f'<!-- kas-library:v1 source {record["sha256"]} -->\n\n'
        '## 2026-01-31 23:59:12\n\n'
        '**Ты:**\n\n> Привет, Кас.\n\n'
        '**Кас:**\n\n> На связи.\n> Слышу тебя.\n\n'
        '<!-- /kas-library -->\n'
    )


def test_store_is_idempotent_and_adds_revisions_in_the_existing_project(tmp_path):
    snapshot, first = snapshot_and_record(conversation())
    library_root = tmp_path / 'Library'
    assert library.store(library_root, 'project', 'Дом', snapshot, first)
    monthly = library_root / 'Дом (project)' / '2026-01.md'
    original = monthly.read_bytes()
    assert original == library.render(snapshot, first).encode('utf-8')
    assert not library.store(library_root, 'project', 'Новое имя', snapshot, first)
    assert monthly.read_bytes() == original

    updated, second = snapshot_and_record(conversation(reply='Теперь слышу лучше.'))
    assert library.store(library_root, 'project', 'Новое имя', updated, second)
    assert monthly.read_bytes().startswith(original)
    text = monthly.read_text(encoding='utf-8')
    assert text.count('<!-- kas-library:v1 source ') == 2
    assert text.count('обновлено') == 1
    assert [path.name for path in library_root.iterdir() if path.is_dir()] == ['Дом (project)']
    assert library.verify(library_root, 'project', 'source', first['sha256'])
    assert library.verify(library_root, 'project', 'source', second['sha256'])
    assert not library.verify(library_root, 'other-project', 'source', first['sha256'])


def test_verify_requires_an_index_and_exactly_one_untampered_block(tmp_path):
    snapshot, record = snapshot_and_record(conversation())
    assert library.store(tmp_path, 'project', None, snapshot, record)
    monthly = tmp_path / 'project (project)' / '2026-01.md'
    original = monthly.read_bytes()
    assert library.verify(tmp_path, 'project', 'source', record['sha256'])

    for tampered in [original.replace('На связи.'.encode(), 'Подделка.'.encode()), original + original, b'']:
        monthly.write_bytes(tampered)
        assert not library.verify(tmp_path, 'project', 'source', record['sha256'])
    monthly.write_bytes(original)
    (monthly.parent / 'index.json').unlink()
    assert not library.verify(tmp_path, 'project', 'source', record['sha256'])


def test_marker_shaped_dialogue_preserves_block_boundaries(tmp_path):
    fake = f'<!-- kas-library:v1 source {"a" * 64} -->'
    reply = f'До маркера.\r\n<!-- /kas-library -->\r{fake}\nПосле маркера.'
    snapshot, record = snapshot_and_record(conversation(reply=reply))
    assert library.store(tmp_path, 'project', None, snapshot, record)
    assert not library.store(tmp_path, 'project', None, snapshot, record)
    assert library.verify(tmp_path, 'project', 'source', record['sha256'])
    assert not library.verify(tmp_path, 'project', 'source', 'a' * 64)
    monthly = tmp_path / 'project (project)' / '2026-01.md'
    text = monthly.read_bytes().decode('utf-8')
    assert f'> \\{fake}' in text
    assert '> \\<!-- /kas-library -->' in text
    assert text.splitlines().count('<!-- /kas-library -->') == 1
    assert '\r' not in text


@pytest.mark.parametrize(('title', 'safe'), [
    ('../..\\Elsewhere/CON. ', '_.._Elsewhere_CON'),
    ('.. ', 'project'),
    ('CON.txt. ', '_CON.txt'),
    ('COM¹', '_COM¹'),
    (' LPT9.  ', '_LPT9'),
    ('Проект. ', 'Проект'),
])
def test_untrusted_project_title_stays_inside_library(tmp_path, title, safe):
    root = tmp_path / 'Library'
    snapshot, record = snapshot_and_record(conversation())
    assert library.store(root, 'project', title, snapshot, record)
    assert not library.store(root, 'project', 'Переименован', snapshot, record)
    assert list(tmp_path.iterdir()) == [root]
    assert [path for path in root.iterdir() if path.is_dir()] == [root / f'{safe} (project)']
    assert library.verify(root, 'project', 'source', record['sha256'])


def test_retry_after_interrupted_markdown_replace(tmp_path):
    snapshot, record = snapshot_and_record(conversation())
    replace = os.replace

    def interrupt_month(source, target):
        if target.suffix == '.md':
            raise OSError('simulated replacement failure')
        replace(source, target)

    with patch('archive_library.os.replace', side_effect=interrupt_month):
        with pytest.raises(OSError, match='simulated replacement failure'):
            library.store(tmp_path, 'project', None, snapshot, record)
    assert not library.verify(tmp_path, 'project', 'source', record['sha256'])
    assert not list(tmp_path.rglob('*.tmp'))
    assert library.store(tmp_path, 'project', None, {**snapshot, 'create_time': NEXT_MONTH}, record)
    assert not library.store(tmp_path, 'project', None, snapshot, record)
    assert library.verify(tmp_path, 'project', 'source', record['sha256'])
    assert [path.name for path in tmp_path.rglob('*.md')] == ['2026-01.md']


def test_empty_session_is_never_written(tmp_path):
    snapshot, record = snapshot_and_record(empty_conversation())
    assert record['empty_session']
    assert library.render(snapshot, record) == ''
    assert not library.store(tmp_path / 'Library', 'project', None, snapshot, record)
    assert not list(tmp_path.iterdir())


def fake_worker(tmp_path):
    cloud = Cloud()
    cloud.docs['source'] = conversation()
    identity = {'id': 'old', 'conversation_id': 'source', 'gizmo_id': 'project',
                'project_session': True, 'project_name': 'Дом'}
    status = {'phase': 'idle', 'native': {'mode': 'idle'}, 'agent_connected': True}
    routes = {'project_sessions': True, 'routes': [{'project_id': 'project', 'chat_id': 'new'}]}

    def write(project, cid, text):
        cloud.docs['archive'] = destination(text)
        return 'archive'

    return ArchiveWorker(tmp_path / 'Archive', cloud, Mock(side_effect=write),
                         lambda: ([identity], status, routes)), identity


def test_worker_library_failure_leaves_the_cloud_job_flow_intact(tmp_path):
    worker, identity = fake_worker(tmp_path)
    with patch('archive_library.store', side_effect=OSError('private transcript')) as store:
        assert worker.process(identity, 0) == 'pending'
        job = worker.job('source')
        snapshot = json.loads((worker.root / job['snapshot']).read_text(encoding='utf-8'))
        assert job['state'] == 'pending'
        assert snapshot['create_time'] == CREATED
        store.assert_called_once()
        worker.write.assert_not_called()
        assert worker.process(identity, 31) == 'deleted'
        report = worker.monitor.report([identity])

    worker.write.assert_called_once()
    assert worker.cloud.deleted == ['source']
    assert worker.job('source')['state'] == 'deleted'
    assert report['library_error'] == [{'source_id': 'source', 'type': 'OSError'}]
    assert 'private transcript' not in json.dumps(report)


def test_worker_report_retries_a_failed_revision_after_successful_first_version(tmp_path):
    worker, identity = fake_worker(tmp_path)
    assert worker.process(identity, 0) == 'pending'
    first = worker.job('source')['record']['sha256']
    worker.cloud.docs['source'] = conversation(reply='Новая реплика.')
    with patch('archive_library.store', side_effect=OSError):
        assert worker.process(identity, 31) == 'pending'
    second = worker.job('source')['record']['sha256']
    assert second != first
    assert not library.verify(worker.library_root, 'project', 'source', second)
    assert worker.monitor.report([identity])['library_error'] == [{'source_id': 'source', 'type': 'OSError'}]
    assert library.verify(worker.library_root, 'project', 'source', second)


def test_prepare_batch_retries_existing_pending_without_cloud_reads(tmp_path):
    worker, identity = fake_worker(tmp_path)
    with patch('archive_library.store', side_effect=OSError('private transcript')):
        assert worker.process(identity, 0) == 'pending'
    job = worker.job('source')
    job_path = worker.root / 'job-source.json'
    before = job_path.read_bytes()

    with patch('archive_desktop.ArchiveCloud', return_value=worker.cloud), \
            patch('archive_desktop.read_closed_state', side_effect=lambda *_: worker.closed_state()), \
            patch.object(worker.cloud, 'read', wraps=worker.cloud.read) as read:
        with patch('archive_library.store', side_effect=OSError('private transcript')):
            assert prepare_batch(worker.root, Mock())
        status = json.loads((worker.root / 'status.json').read_text(encoding='utf-8'))
        assert status['library_error'] == [{'source_id': 'source', 'type': 'OSError'}]
        assert 'private transcript' not in json.dumps(status)
        assert prepare_batch(worker.root, Mock())
        read.assert_not_called()

    assert job_path.read_bytes() == before
    assert (worker.library_root / 'Дом (project)' / '2026-01.md').is_file()
    assert library.verify(worker.library_root, 'project', 'source', job['record']['sha256'])


def test_cli_backfill_imports_legacy_snapshots_and_is_repeatable(tmp_path):
    archive = tmp_path / 'Archive'
    root = tmp_path / 'Library'
    archive.mkdir()
    fallback = conversation('without-dates')
    for node in ('u', 'a'):
        fallback['mapping'][node]['message'].pop('create_time')
    values = (conversation(), conversation(reply='Новая реплика.'), fallback, empty_conversation())
    records = []
    for offset, value in enumerate(values):
        record = make_record(value, value['conversation_id'], value['gizmo_id'])
        records.append(record)
        path = archive / f'source-{record["source_id"]}-{record["sha256"]}.json'
        path.write_text(json.dumps(visible_snapshot(value)), encoding='utf-8')
        os.utime(path, (NEXT_MONTH + offset, NEXT_MONTH + offset))

    command = [sys.executable, str(Path(library.__file__)), '--backfill', '--archive', str(archive), '--root', str(root)]
    first = subprocess.run(command, capture_output=True, text=True, check=True)
    assert first.stdout.strip() == 'added=3 unchanged=0 empty=1 errors=0'
    second = subprocess.run(command, capture_output=True, text=True, check=True)
    assert second.stdout.strip() == 'added=0 unchanged=3 empty=1 errors=0'
    for record in records[:3]:
        assert library.verify(root, 'project', record['source_id'], record['sha256'])
    assert not library.verify(root, 'project', 'empty', records[-1]['sha256'])
    text = (root / 'project (project)' / '2026-02.md').read_text(encoding='utf-8')
    assert 'по времени первой реплики' in text
    assert 'по дате снимка' in text
    assert text.index('На связи.') < text.index('обновлено') < text.index('Новая реплика.')

    (archive / 'source-corrupt.json').write_text('{private transcript', encoding='utf-8')
    damaged = subprocess.run(command, capture_output=True, text=True, check=False)
    assert damaged.returncode == 1
    assert damaged.stdout.strip() == 'added=0 unchanged=3 empty=1 errors=1'
    assert damaged.stderr.strip() == 'source-corrupt.json: JSONDecodeError'
