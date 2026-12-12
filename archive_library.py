"""Local Markdown library for saved voice archive snapshots."""
import argparse
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile

from voice_archive import make_record


_ID = r'[A-Za-z0-9_-]{1,128}'
_SHA = r'[0-9a-f]{64}'
_MARKERS = re.compile(rf'^<!-- (?:kas-library:v1 (?P<cid>{_ID}) (?P<sha>{_SHA})|/kas-library) -->\n', re.M)
_DEVICES = re.compile(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]', re.I)


def default_root():
    return Path(os.environ['LOCALAPPDATA']) / 'KasControl' / 'Library'


def _validate_id(value):
    if not isinstance(value, str) or not re.fullmatch(_ID, value):
        raise ValueError('Invalid library identifier')


def _valid_time(value):
    return type(value) in (int, float) and math.isfinite(value)


def _date(snapshot, record):
    value = snapshot.get('create_time')
    note = ''
    if not _valid_time(value):
        # Older visible snapshots lack the conversation timestamp.
        times = [m['created_at'] for m in record['messages'] if _valid_time(m.get('created_at'))]
        if times:
            value, note = min(times), ' · по времени первой реплики'
        elif _valid_time(snapshot.get('_library_mtime')):
            value, note = snapshot['_library_mtime'], ' · по дате снимка'
        else:
            raise ValueError('Snapshot does not have a usable date')
    local = datetime.fromtimestamp(value)
    return local.date().isoformat()[:7], local.isoformat(sep=' ', timespec='seconds') + note


def _render(record, heading):
    cid, sha = record['source_id'], record['sha256']
    _validate_id(cid)
    if not isinstance(sha, str) or not re.fullmatch(_SHA, sha):
        raise ValueError('Invalid record checksum')
    sections = [f'<!-- kas-library:v1 {cid} {sha} -->', f'## {heading}']
    labels = {'user': 'Ты:', 'assistant': 'Кас:'}
    for message in record['messages']:
        text = '\n'.join(message['parts']).replace('\r\n', '\n').replace('\r', '\n')
        # Quote every line and make marker-like comments visible in Markdown.
        text = re.sub(r'<!--(?=\s*/?kas-library\b)', r'\\<!--', text)
        quoted = '\n'.join(f'> {line}' if line else '>' for line in text.split('\n'))
        sections.extend((f'**{labels[message["role"]]}**', quoted))
    sections.append('<!-- /kas-library -->')
    return '\n\n'.join(sections) + '\n'


def render(snapshot, record):
    """Render the visible branch of a make_record result with canonical LF endings."""
    if record.get('empty_session'):
        return ''
    _, heading = _date(snapshot, record)
    return _render(record, heading)


def _unlinked(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError('Unexpected filesystem link')
    return path


def _project_dir(root, project_id, title=None, *, create=False):
    _validate_id(project_id)
    suffix = f' ({project_id})'
    matches = [path for path in root.iterdir() if path.name.endswith(suffix)]
    if matches:
        if len(matches) != 1 or not _unlinked(matches[0]).is_dir():
            raise ValueError('Ambiguous library project directory')
        return matches[0]
    if not create:
        return None
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', title if isinstance(title, str) else '')
    title = title.encode('utf-8', errors='ignore')[:80].decode('utf-8', errors='ignore').strip(' .') or project_id[:80]
    if _DEVICES.fullmatch(title.split('.', 1)[0].rstrip(' ')):
        title = '_' + title
    path = root / (title + suffix)
    path.mkdir()
    return path


@contextmanager
def _write_lock(root):
    # Serialize the folder lookup and both replacements against a concurrent backfill.
    root.mkdir(parents=True, exist_ok=True)
    with _unlinked(root / '.library.lock').open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield  # Closing the handle releases the lock, including on failure.


def _atomic_text(path, text):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                         dir=path.parent, prefix='.library-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read_text(path):
    try:
        return _unlinked(path).read_bytes().decode('utf-8')
    except FileNotFoundError:
        return None


def _index(directory):
    text = _read_text(directory / 'index.json')
    if text is not None:
        return json.loads(text)
    if any(directory.glob('*.md')):
        raise ValueError('Library index is missing')
    return {}


def _month_path(directory, month):
    if not re.fullmatch(r'[0-9]{4}-(?:0[1-9]|1[0-2])', month):
        raise ValueError('Invalid library month')
    return directory / (month + '.md')


def _find_block(text, cid, sha):
    match = opening = None
    for marker in _MARKERS.finditer(text):
        if marker['cid'] is not None:
            if opening is not None:
                raise ValueError('Nested library block')
            opening = marker
        else:
            if opening is None:
                raise ValueError('Unexpected library block end')
            if (opening['cid'], opening['sha']) == (cid, sha):
                if match is not None:
                    raise ValueError('Duplicate library block')
                match = text[opening.start():marker.end()]
            opening = None
    if opening is not None:
        raise ValueError('Unclosed library block')
    return match


def _digest(block):
    return hashlib.sha256(block.encode('utf-8')).hexdigest()


def store(root, project_id, project_title, snapshot, record):
    """Append a new version, using the default library directory if root is None."""
    if record.get('empty_session'):
        return False
    cid, sha = record['source_id'], record['sha256']
    if (snapshot.get('conversation_id') != cid or snapshot.get('gizmo_id') != project_id
            or record['project_id'] != project_id):
        raise ValueError('Library source/project mismatch')
    root = Path(root) if root is not None else default_root()
    with _write_lock(root):
        directory = _project_dir(root, project_id, project_title, create=True)
        index = _index(directory)
        versions = index.setdefault(cid, {})
        entry = versions.get(sha)
        if entry is None:
            month, heading = _date(snapshot, record)
            if versions:
                heading += ' · обновлено'
        else:
            month, heading = entry['month'], entry['heading']
        monthly = _month_path(directory, month)
        text = _read_text(monthly) or ''
        existing = _find_block(text, cid, sha)
        if existing is not None:
            if entry is None or _digest(existing) != entry['sha256']:
                raise ValueError('Library block checksum mismatch')
            return False

        block = _render(record, heading)
        digest = _digest(block)
        if entry is None:
            # Publish the checksum first. A failed Markdown replace stays unverifiable
            # and can be retried with the same heading and month.
            versions[sha] = {'month': month, 'heading': heading, 'sha256': digest}
            _atomic_text(directory / 'index.json', json.dumps(index, ensure_ascii=False, indent=2) + '\n')
        elif digest != entry['sha256']:
            raise ValueError('Library block checksum mismatch')
        if text and not text.endswith('\n\n'):
            text += '\n' if text.endswith('\n') else '\n\n'
        _atomic_text(monthly, text + block)
        return True


def verify(root, project_id, cid, sha):
    """Verify one complete on-disk block, including delimiters and its final LF."""
    try:
        root = Path(root) if root is not None else default_root()
        directory = _project_dir(root, project_id)
        if directory is None:
            return False
        entry = _index(directory)[cid][sha]
        text = _read_text(_month_path(directory, entry['month']))
        block = _find_block(text, cid, sha) if text is not None else None
        return block is not None and _digest(block) == entry['sha256']
    except (OSError, ValueError, KeyError, TypeError):
        return False


def read_snapshot(path):
    """Rebuild the record and confirm the identity and digest in the snapshot name."""
    with _unlinked(path).open(encoding='utf-8') as stream:
        snapshot = json.load(stream)
        snapshot['_library_mtime'] = os.fstat(stream.fileno()).st_mtime
    cid, project = snapshot['conversation_id'], snapshot['gizmo_id']
    _validate_id(cid)
    _validate_id(project)
    record = make_record(snapshot, cid, project)
    if path.name != f'source-{cid}-{record["sha256"]}.json':
        raise ValueError('Snapshot identity or checksum mismatch')
    return snapshot, record


def backfill(archive, root):
    counts = dict(added=0, unchanged=0, empty=0, errors=0)
    files = []
    for path in archive.iterdir():
        if path.name.startswith('source-') and path.suffix == '.json':
            try:
                files.append((_unlinked(path).stat().st_mtime_ns, path))
            except (OSError, ValueError) as error:
                counts['errors'] += 1
                print(f'{path.name}: {type(error).__name__}', file=sys.stderr)
    for _, path in sorted(files):
        try:
            snapshot, record = read_snapshot(path)
            if record.get('empty_session'):
                counts['empty'] += 1
            else:
                added = store(root, record['project_id'], snapshot.get('project_title'), snapshot, record)
                counts['added' if added else 'unchanged'] += 1
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError) as error:
            counts['errors'] += 1
            print(f'{path.name}: {type(error).__name__}', file=sys.stderr)
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backfill', action='store_true', required=True, help='import existing source-*.json snapshots')
    parser.add_argument('--archive', type=Path, help='source directory (default: Archive next to Library)')
    parser.add_argument('--root', type=Path, help='library directory (default: LOCALAPPDATA/KasControl/Library)')
    args = parser.parse_args(argv)
    try:
        root = args.root or (args.archive.parent / 'Library' if args.archive is not None else default_root())
        counts = backfill(args.archive or root.parent / 'Archive', root)
    except (KeyError, OSError) as error:
        parser.exit(1, f'{parser.prog}: {error}\n')
    print(' '.join(f'{key}={value}' for key, value in counts.items()))
    return int(bool(counts['errors']))


if __name__ == '__main__':
    sys.exit(main())
