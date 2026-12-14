"""Incremental native retrieval and an optional bounded QMD semantic sidecar."""
import hashlib
import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import subprocess
import sys
import time
import uuid

if __package__:
    from .checkpoints import atomic_json, checked_directory, key, plain_directory, sensitive
else:
    from checkpoints import atomic_json, checked_directory, key, plain_directory, sensitive

# These versions also partition derived caches shared by concurrent runtime releases.
FRONTMATTER_VERSION = '3'
FACETS_VERSION = '3'

QMD_SYNC_SCRIPT = """
const {createStore}=await import(process.argv[1]);
const collection=process.argv[3], path=process.argv[4];
const store=await createStore({dbPath:process.argv[2],config:{collections:{[collection]:{path,pattern:'**/*.md'}},models:{embed:process.argv[5]}}});
try {
  const existing=(await store.listCollections()).find(x=>x.name===collection);
  if(existing && existing.pwd.replaceAll('\\\\','/').toLowerCase()!==path.replaceAll('\\\\','/').toLowerCase()) throw Error('collection_path_mismatch');
  if(!existing) await store.addCollection(collection,{path,pattern:'**/*.md'});
  const update=await store.update({collections:[collection]});
  console.log(JSON.stringify({update}));
} finally {await store.close();}
"""


def terms(text):
    latin = re.findall(r'[a-z0-9_]+', text.lower())
    chinese = re.findall(r'[\u4e00-\u9fff]+', text)
    return list(dict.fromkeys(latin + [word[i:i + 2] for word in chinese for i in range(max(1, len(word) - 1))]))


def query_terms(text):
    """Bound only query selection. Keep the on-disk tokenizer and short requests unchanged."""
    ordered = {}
    for token in re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]+', text.lower()):
        if token.isascii():
            ordered[token] = None
        else:
            for i in range(max(1, len(token) - 1)):
                ordered[token[i:i + 2]] = None
    words = list(ordered)
    if len(words) <= 100:
        return words, False
    keep = set(words[:26] + words[-26:])
    for group in ([w for w in words if w.isascii()], [w for w in words if not w.isascii()]):
        keep.update(group[:12] + group[-12:])
    # Reserve a middle sample within the remaining budget after both ends.
    # Otherwise a dense single-language prompt loses its central task entirely.
    middle = len(words) // 2
    for word in words[middle - 10:middle + 10] + words:
        if len(keep) >= 100:
            break
        keep.add(word)
    return [word for word in words if word in keep], True


def reviewed_summary(facets):
    summary = facets.get('summary')
    return summary if facets['classification_status'] == 'reviewed' and isinstance(summary, str) else ''


def applicability_terms(title, facets):
    return set(terms(' '.join([title, reviewed_summary(facets), *facets['triggers'], *facets['task_types']])))


def frontmatter(text):
    if not text.startswith('---\n'):
        return {}
    block = text.split('---', 2)[1]
    meta = {k: v.strip().strip('"\'') for k, v in re.findall(r'^([a-z_]+):[ \t]*([^\n]*)$', block, re.M)}
    # Standard Skills keep identity scalars in the direct metadata mapping.
    # Other nested fields retain their original reference-data identity.
    in_metadata, indent = False, None
    for line in block.splitlines():
        if line and not line[0].isspace() and not line.startswith('#'):
            in_metadata = bool(re.fullmatch(r'metadata:[ \t]*', line))
            indent = None
            continue
        if not in_metadata or not line.strip() or line.lstrip().startswith('#'):
            continue
        indent = indent if indent is not None else len(line) - len(line.lstrip(' '))
        child = re.fullmatch(r'( +)([a-z_]+):[ \t]*([^\n]*)', line)
        if not child:
            continue
        field, value = child[2], child[3].strip()
        if len(child[1]) == indent and field in {'id', 'source', 'version', 'applies_to', 'verified_at'} and field not in meta and value and value[0] not in '[{|>&*!':
            meta[field] = value.strip('"\'')
    return meta


def values(value):
    if not value:
        return []
    if isinstance(value, list):
        return [str(x) for x in value]
    return [x.strip().strip('"\'') for x in str(value).strip('[]').split(',') if x.strip()]


def ordinary(path, root):
    try:
        path.resolve().relative_to(root.resolve())
        for component in [path, *path.parents]:
            if component == root.parent:
                break
            info = component.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                return False
        return True
    except (OSError, ValueError):
        return False


def change_time(path, info):
    """Metadata-only freshness; Windows st_ctime denotes creation rather than change."""
    if os.name != 'nt':
        return info.st_ctime_ns
    import ctypes
    from ctypes import wintypes
    class BasicInfo(ctypes.Structure):
        _fields_ = [(name, ctypes.c_longlong) for name in ('creation', 'access', 'write', 'change')] + [('attributes', wintypes.DWORD)]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    full = str(path.absolute())
    full = '\\\\?\\UNC\\' + full[2:] if full.startswith('\\\\') else '\\\\?\\' + full
    handle = kernel.CreateFileW(full, 0x80, 7, None, 3, 0x00200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise OSError('source_metadata_unavailable')
    try:
        basic = BasicInfo()
        if not kernel.GetFileInformationByHandleEx(handle, 0, ctypes.byref(basic), ctypes.sizeof(basic)):
            raise OSError('source_metadata_unavailable')
        return basic.change
    finally:
        kernel.CloseHandle(handle)


class SearchIndex:
    # Trusted launchers may bind their own reserved root identity before use.
    root_origin = "vault-root"

    def __init__(self, root, home):
        self.root, self.home = Path(root).resolve(), Path(home).resolve()
        self.vault = self.root / 'vault'
        self.identity = key(os.path.normcase(str(self.root)))
        namespace = f'{self.identity}-fm{FRONTMATTER_VERSION}-f{FACETS_VERSION}'
        self.base = self.home / '.local/share/ai-knowledge/index' / namespace
        self.database = self.base / 'search.sqlite'
        self.mirror = self.home / '.local/share/ai-knowledge/search-docs' / namespace
        self.collection = 'knowledge-' + namespace

    def catalog(self):
        path = self.vault / 'Routes/reuse-catalog.json'
        if path.exists() and (not ordinary(path, self.vault) or path.stat().st_nlink != 1):
            raise ValueError('unsafe_catalog_file')
        raw = path.read_bytes() if path.is_file() else b'{"schema":1,"overrides":{}}'
        self.catalog_hash = hashlib.sha256(raw).hexdigest()
        value = json.loads(raw)
        if value.get('schema') != 1 or not isinstance(value.get('overrides'), dict):
            raise ValueError('invalid_reuse_catalog')
        return value

    def source_files(self):
        wiki = self.vault / 'Wiki'
        if wiki.is_dir():
            for parent, folders, files in os.walk(wiki, followlinks=False):
                folders[:] = [name for name in folders if not name.startswith('.') and ordinary(Path(parent) / name, self.vault)]
                for name in sorted(files):
                    path = Path(parent) / name
                    if path.suffix == '.md' and ordinary(path, self.vault) and path.stat().st_size <= 2_000_000:
                        yield path
        skills = self.vault / 'Skills'
        if skills.is_dir():
            for path in skills.glob('*/SKILL.md'):
                if ordinary(path, self.vault):
                    yield path

    def facets(self, path, meta, text, catalog, content_hash=None):
        historical_query = path.startswith('Wiki/Queries/') and meta.get('type') == 'query' and meta.get('status') == 'derived'
        historical = historical_query or any(part.lower() in {'releases', 'release', 'archive', 'archives'} for part in Path(path).parts) or Path(path).name.startswith('RELEASES')
        result = {name: values(meta.get(name)) for name in ('domains', 'task_types', 'origin_projects', 'triggers', 'requirements', 'limitations')}
        result.update({'reuse_scope': meta.get('reuse_scope', 'reference-only'), 'lifecycle': 'historical' if historical else meta.get('lifecycle', 'current'),
                  'evidence': meta.get('evidence_kind', 'planned' if meta.get('type') in {'plan', 'design'} or 'pending' in meta.get('status', '') else 'reference'), 'classification_status': meta.get('classification_status', 'needs_classification'),
                  'applies_to': meta.get('applies_to', 'unknown'), 'verified_at': meta.get('verified_at', 'unknown'),
                  'duplicate_group': meta.get('id', path)})
        for rule in catalog.get('rules', []):
            if re.search(rule['pattern'], path + '\n' + text[:2000], re.I):
                for name in ('domains', 'task_types', 'triggers'):
                    result[name] = list(dict.fromkeys(result[name] + rule.get(name, [])))
        result.update(catalog['overrides'].get(path, {}))
        reviewed_hash = result.get('reviewed_source_hash')
        content_hash = content_hash or hashlib.sha256(text.encode('utf-8')).hexdigest()
        result['content_hash'] = content_hash
        reason = ('content_changed' if reviewed_hash and reviewed_hash != content_hash else
                  'review_unbound' if result['classification_status'] == 'reviewed' and not reviewed_hash else
                  'missing_classification' if result['classification_status'] != 'reviewed' else None)
        if reason:
            result['classification_status'] = 'needs_review' if reviewed_hash or reason == 'review_unbound' else 'needs_classification'
        result['maintenance_reason'] = reason
        trace = result.get('origin_trace', {})
        result['origin_review_status'] = ('pending' if trace.get('status') in {'partial', 'unresolved'}
                                         or 'unknown' in result['origin_projects'] else
                                         'documented' if trace.get('status') in {'confirmed', 'corroborated'} else 'needs_evidence')
        lifecycle = meta.get('lifecycle', '')
        if historical or 'superseded' in meta.get('status', '') or lifecycle in {'historical', 'superseded', 'archived'}:
            result['lifecycle'] = lifecycle if lifecycle in {'historical', 'superseded', 'archived'} else 'historical'
        return result

    def classify_note(self, path, classification, expected_source_hash, expected_catalog_hash):
        """Commit one reviewed metadata entry; note bodies and executable files stay read-only."""
        required = {'summary', 'domains', 'task_types', 'origin_projects', 'reuse_scope', 'triggers',
                    'requirements', 'limitations', 'lifecycle', 'evidence', 'review_basis', 'origin_trace'}
        if (not isinstance(path, str) or '\\' in path or ':' in path or
                any(part in {'', '.', '..'} for part in path.split('/')) or
                not (path.startswith('Wiki/') and path.endswith('.md') or
                     re.fullmatch(r'Skills/[^/]+/SKILL\.md', path))):
            raise ValueError('classification_path_out_of_scope')
        if not isinstance(classification, dict) or not required <= classification.keys() or classification.keys() - required - {'duplicate_group'}:
            raise ValueError('incomplete_classification')
        for field in ('domains', 'task_types', 'origin_projects', 'triggers', 'requirements', 'limitations'):
            value = classification[field]
            if not isinstance(value, list) or not 1 <= len(value) <= 20 or any(not isinstance(x, str) or not x.strip() or len(x) > 1200 for x in value):
                raise ValueError('invalid_classification_list')
        for field in ('summary', 'review_basis'):
            if not isinstance(classification[field], str) or not 1 <= len(classification[field].strip()) <= 3000:
                raise ValueError('invalid_classification_text')
        if 'duplicate_group' in classification and (not isinstance(classification['duplicate_group'], str) or not 1 <= len(classification['duplicate_group'].strip()) <= 500):
            raise ValueError('invalid_duplicate_group')
        if (classification['reuse_scope'] not in {'cross-project', 'project-specific', 'machine-specific', 'reference-only'} or
                classification['lifecycle'] not in {'current', 'historical', 'superseded', 'archived'} or
                classification['evidence'] not in {'verified-method', 'reviewed-method', 'source-reference', 'planned', 'historical-result', 'reference'}):
            raise ValueError('invalid_classification_enum')
        trace = classification['origin_trace']
        if (not isinstance(trace, dict) or trace.get('status') not in {'confirmed', 'corroborated', 'partial', 'unresolved'} or
                not isinstance(trace.get('evidence'), list) or not trace['evidence'] or
                any(not isinstance(x, dict) or not x.get('kind') or len(x) < 2 for x in trace['evidence']) or
                not isinstance(trace.get('basis'), str) or not trace['basis'].strip() or
                not isinstance(trace.get('limits'), list) or not trace['limits'] or
                any(not isinstance(x, str) or not x.strip() for x in trace['limits'])):
            raise ValueError('origin_evidence_required')
        if ((trace['status'] in {'partial', 'unresolved'} and (not isinstance(trace.get('unresolved_reason'), str) or not trace['unresolved_reason'].strip())) or
                ('unknown' in classification['origin_projects'] and trace['status'] not in {'partial', 'unresolved'})):
            raise ValueError('origin_pending_reason_required')
        encoded_classification = json.dumps(classification, ensure_ascii=False)
        if len(encoded_classification) > 25_000 or sensitive(encoded_classification):
            raise ValueError('unsafe_classification_content')
        if any(not isinstance(x, str) or not re.fullmatch('[0-9a-f]{64}', x) for x in (expected_source_hash, expected_catalog_hash)):
            raise ValueError('expected_hash_required')
        note = self.vault / PurePosixPath(path)
        catalog_path = self.vault / 'Routes/reuse-catalog.json'
        if not ordinary(note, self.vault) or not note.is_file() or note.stat().st_nlink != 1 or note.stat().st_size > 2_000_000:
            raise ValueError('ordinary_source_required')
        lock_dir = plain_directory(self.root / '.state')
        lock = lock_dir / 'knowledge-classify.lock'
        try:
            descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise ValueError('classification_busy') from None
        os.close(descriptor)
        try:
            source = note.read_bytes()
            if hashlib.sha256(source).hexdigest() != expected_source_hash:
                raise ValueError('source_conflict')
            catalog = self.catalog()
            if self.catalog_hash != expected_catalog_hash:
                raise ValueError('catalog_conflict')
            previous = catalog['overrides'].get(path)
            updated = dict(previous or {}, **classification)
            prior_trace = (previous or {}).get('origin_trace', {})
            merged_trace = dict(prior_trace, **trace)
            evidence = prior_trace.get('evidence', []) + trace['evidence']
            merged_trace['evidence'] = list({json.dumps(item, sort_keys=True, ensure_ascii=False): item for item in evidence}.values())
            updated['origin_trace'] = merged_trace
            original = source.decode('utf-8-sig').replace('\r\n', '\n')
            metadata = frontmatter(original)
            # Older catalog entries copy these fields and override the note at query time.
            for field in ('applies_to', 'verified_at'):
                if field in updated and metadata.get(field):
                    updated[field] = metadata[field]
            updated.update(classification_status='reviewed', reviewed_source_version=metadata.get('version', 'unknown'),
                           reviewed_source_hash=hashlib.sha256(original.encode('utf-8')).hexdigest())
            if all((previous or {}).get(k) == v for k, v in updated.items()):
                return {'status': 'unchanged', 'path': path, 'catalog_hash': self.catalog_hash}
            updated['classification_reviewed_at'] = datetime.now(timezone.utc).date().isoformat()
            catalog['overrides'][path] = updated
            raw = (json.dumps(catalog, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
            after_hash = hashlib.sha256(raw).hexdigest()
            receipt_path = self.home / '.local/state/ai-knowledge/classification-writes' / self.identity / (uuid.uuid4().hex + '.json')
            receipt = {'schema': 1, 'status': 'prepared', 'root': str(self.root), 'path': path,
                       'before_catalog_hash': expected_catalog_hash, 'after_catalog_hash': after_hash,
                       'source_hash': expected_source_hash, 'before_entry': previous, 'after_entry': updated,
                       'rollback': 'Under the same catalog lock, restore only before_entry when the current entry equals after_entry; preserve other entries and note bodies.'}
            atomic_json(receipt_path, receipt)
            # Recheck immediately before publication; cooperative writers share this lock.
            if (not ordinary(note, self.vault) or note.stat().st_nlink != 1 or hashlib.sha256(note.read_bytes()).hexdigest() != expected_source_hash):
                raise ValueError('source_conflict')
            self.catalog()
            if self.catalog_hash != expected_catalog_hash:
                raise ValueError('catalog_conflict')
            atomic_json(catalog_path, catalog)
            receipt['status'] = 'applied'
            atomic_json(receipt_path, receipt)
            return {'status': 'classified', 'path': path, 'catalog_hash': after_hash, 'receipt': str(receipt_path),
                    'origin_review_status': 'pending' if trace['status'] in {'partial', 'unresolved'} else 'documented'}
        finally:
            lock.unlink()

    def local_scope(self):
        """Only an explicit, machine-local mapping can add projects or device notes."""
        knowledge = {self.root: {self.root_origin}}
        path = self.home / '.local/state/ai-knowledge/retrieval-scope.json'
        try:
            if not path.is_file() or not ordinary(path, self.home):
                return knowledge, set()
            info = path.stat()
            if info.st_nlink != 1 or info.st_size > 262144:
                return knowledge, set()
            if os.name == 'posix' and (info.st_uid != os.getuid() or info.st_mode & 0o022):
                return knowledge, set()
            config = json.loads(path.read_bytes())
            if (not isinstance(config, dict) or config.get('schema') != 1
                    or config.get('root') != str(self.root)
                    or not isinstance(config.get('projects'), dict)
                    or not isinstance(config.get('machine_notes'), list)
                    or any(not isinstance(p, str) for p in config['machine_notes'])):
                return knowledge, set()
            approved = dict(knowledge)
            for raw, ids in config['projects'].items():
                root = Path(raw)
                # A moved root or a retargeted symlink cannot grant a former identity.
                if not root.is_absolute() or root == root.parent or '..' in root.parts or root in approved:
                    return knowledge, set()
                if (not isinstance(ids, list) or not ids or
                        any(not isinstance(x, str) or not x.strip() or x.casefold() in {'unknown', '.', '..', self.root_origin} for x in ids)):
                    return knowledge, set()
                approved[root] = {x.casefold() for x in ids}
            return approved, set(config['machine_notes'])
        except (OSError, ValueError, RuntimeError, RecursionError):
            return knowledge, set()

    def project_aliases(self, project):
        """Prefer the domain-aware registry. Its presence disables all legacy fallbacks."""
        try:
            if not project or not Path(project).is_absolute():
                return set()
            actual = Path(project).resolve(strict=True)
            if not actual.is_dir():
                return set()
            if actual.is_relative_to(self.root):
                return {self.root_origin}
            file = self.home / '.local/state/ai-knowledge/project-roots.json'
            try:
                info = file.lstat()
            except FileNotFoundError:
                roots, _ = self.local_scope()
                return next((roots[x] for x in (actual, *actual.parents) if x in roots), set())
            if (not stat.S_ISREG(info.st_mode) or not ordinary(file, self.home)
                    or info.st_nlink != 1 or info.st_size > 128 * 1024
                    or (os.name == 'posix' and (info.st_uid != os.getuid() or info.st_mode & 0o022))):
                return set()
            config = json.loads(file.read_bytes())
            if not isinstance(config, dict) or config.get('schema') != 1 or not isinstance(config.get('projects'), list):
                return set()
            roots = {}
            for item in config['projects']:
                if not isinstance(item, dict) or not all(isinstance(item.get(k), str)
                                                         for k in ('root', 'domain', 'project_id')):
                    return set()
                root = Path(item['root'])
                domain, ident = item['domain'], item['project_id'].casefold()
                if (domain not in {'company', 'side'} or ident in {self.root_origin, 'unknown', '.', '..'}
                        or not re.fullmatch(r'[\w.-]+', ident) or not root.is_absolute()
                        or root == root.parent or '..' in root.parts or root in roots):
                    return set()
                roots[root] = {domain + '/' + ident}
                if domain == 'side':
                    roots[root].add(ident)
            return next((roots[x] for x in (actual, *actual.parents) if x in roots), set())
        except (OSError, ValueError, TypeError, RuntimeError):
            return set()

    def scope(self, project):
        _, machine_notes = self.local_scope()
        return self.project_aliases(project), machine_notes

    @staticmethod
    def allowed(path, facets, scope):
        aliases, machine_notes = scope
        if facets.get('reuse_scope') == 'project-specific':
            return bool(aliases.intersection(str(x).casefold() for x in facets.get('origin_projects', [])))
        if facets.get('reuse_scope') == 'machine-specific':
            return path in machine_notes and facets.get('classification_status') == 'reviewed'
        return True

    def applicable(self, path, facets, scope, include_history):
        if not include_history and facets['lifecycle'] in {'historical', 'superseded', 'archived'}:
            return False
        return self.allowed(path, facets, scope)

    @staticmethod
    def _schema(connection):
        connection.row_factory = sqlite3.Row
        connection.execute('CREATE TABLE IF NOT EXISTS documents(path TEXT PRIMARY KEY, title TEXT, body TEXT, meta TEXT, facets TEXT, signature TEXT, sha256 TEXT)')
        connection.execute('CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(path UNINDEXED, title, signals, body, tokenize="unicode61")')
        connection.execute('CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)')

    @contextlib.contextmanager
    def connect(self):
        plain_directory(self.base)
        for path in (self.database, Path(str(self.database) + '-wal'), Path(str(self.database) + '-shm')):
            if path.exists() and (not ordinary(path, self.base) or path.stat().st_nlink > 1):
                raise ValueError('unsafe_index_file')
        connection = sqlite3.connect(self.database, timeout=5)
        try:
            connection.execute('PRAGMA journal_mode=WAL')
            self._schema(connection)
            with connection:
                yield connection
        finally:
            connection.close()

    def _cache_signature(self):
        """An immutable reader must never ignore a live writer's journal."""
        if not self.database.is_file() or not ordinary(self.database, self.home):
            return None
        info = self.database.stat()
        if info.st_nlink != 1 or (os.name == 'posix' and
                (info.st_uid != os.getuid() or info.st_mode & 0o022)):
            return None
        def stamp(path, item):
            return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, change_time(path, item)
        signature = [stamp(self.database, info)]
        # macOS can keep an empty WAL and shared-memory file after the last close.
        for suffix in ('-wal', '-shm', '-journal'):
            path = Path(str(self.database) + suffix)
            if not os.path.lexists(path):
                signature.append(None)
                continue
            item = path.lstat()
            if (not stat.S_ISREG(item.st_mode) or item.st_nlink != 1 or not ordinary(path, self.home)
                    or suffix == '-journal' or (suffix == '-wal' and item.st_size)):
                return None
            signature.append(stamp(path, item))
        return tuple(signature)

    def _current_snapshot(self):
        """Borrow a closed, current cache without opening any writable SQLite handle."""
        db = None
        try:
            signature = self._cache_signature()
            if signature is None or sqlite3.sqlite_version_info < (3, 22, 0):
                return None
            db = sqlite3.connect(self.database.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=0)
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA temp_store=MEMORY')
            db.execute('PRAGMA query_only=ON')
            if db.execute('PRAGMA temp_store').fetchone()[0] != 2:
                return None
            settings = dict(db.execute('SELECT key, value FROM settings'))
            if (settings.get('frontmatter_version') != FRONTMATTER_VERSION
                    or settings.get('facets_version') != FACETS_VERSION or not settings.get('generation')):
                return None
            catalog = self.catalog()
            if settings.get('catalog') != hashlib.sha256(json.dumps(
                    catalog, sort_keys=True, ensure_ascii=False).encode()).hexdigest():
                return None
            indexed = dict(db.execute('SELECT path, signature FROM documents'))
            for path in self.source_files():
                info = path.stat()
                if indexed.pop(path.relative_to(self.vault).as_posix(), None) != json.dumps(
                        [info.st_size, info.st_mtime_ns, change_time(path, info)]):
                    return None
            if indexed or signature != self._cache_signature():
                return None
            self.catalog_paths = set(catalog['overrides'])
            ready, db = db, None
            return ready, signature
        except (OSError, ValueError, sqlite3.Error):
            return None
        finally:
            if db is not None:
                db.close()

    @contextlib.contextmanager
    def snapshot(self, read_only, scope=None):
        if not isinstance(read_only, bool):
            raise ValueError('invalid_read_only')
        if not read_only:
            self.build()
            with self.connect() as db:
                self.snapshot_kind = 'incremental_index'
                yield db
            return
        cached = self._current_snapshot()
        if cached is not None:
            db, signature = cached
            with contextlib.closing(db):
                self.snapshot_kind = 'verified_immutable_index'
                yield db
                if self._cache_signature() != signature:
                    raise ValueError('read_only_snapshot_changed')
            return
        # A plain mode=ro WAL reader can still create sidecars. Use fresh memory instead.
        with contextlib.closing(sqlite3.connect(':memory:')) as db:
            db.execute('PRAGMA temp_store=MEMORY')
            if db.execute('PRAGMA temp_store').fetchone()[0] != 2:
                raise ValueError('memory_temp_store_unavailable')
            self._schema(db)
            self._populate(db, scope=scope)
            self.snapshot_kind = 'scoped_sources_in_memory' if scope is not None else 'sources_in_memory'
            yield db

    def build(self, mirror=False):
        with self.connect() as db:
            return self._populate(db, mirror=mirror)

    def read_source(self, path, info):
        return path.read_bytes()

    def _populate(self, db, mirror=False, scope=None):
        catalog = self.catalog()
        self.catalog_paths = set(catalog['overrides'])
        catalog_sha = hashlib.sha256(json.dumps(catalog, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        reads, changed = 0, 0
        previous = db.execute('SELECT value FROM settings WHERE key="catalog"').fetchone()
        facet_version = db.execute('SELECT value FROM settings WHERE key="facets_version"').fetchone()
        frontmatter_version = db.execute('SELECT value FROM settings WHERE key="frontmatter_version"').fetchone()
        identity_changed = not frontmatter_version or frontmatter_version['value'] != FRONTMATTER_VERSION
        catalog_changed = not previous or previous['value'] != catalog_sha or not facet_version or facet_version['value'] != FACETS_VERSION
        known = {row['path']: row for row in db.execute('SELECT * FROM documents')}
        seen = set()
        for path in self.source_files():
            relative = path.relative_to(self.vault).as_posix()
            if scope is not None and not self.allowed(relative, catalog['overrides'].get(relative, {}), scope):
                continue
            seen.add(relative)
            info = path.stat()
            signature = json.dumps([info.st_size, info.st_mtime_ns, change_time(path, info)])
            cached = known.get(relative)
            unchanged = cached is not None and cached['signature'] == signature
            if unchanged and not catalog_changed and not identity_changed:
                continue
            if unchanged:
                text, meta, title, source_hash = cached['body'], json.loads(cached['meta']), cached['title'], cached['sha256']
                if identity_changed:
                    meta = frontmatter(text)
                content_hash = json.loads(cached['facets']).get('content_hash')
            else:
                raw = self.read_source(path, info)
                reads += 1
                source_hash = hashlib.sha256(raw).hexdigest()
                text = raw.decode('utf-8-sig').replace('\r\n', '\n')
                meta = frontmatter(text)
                heading = re.search(r'^#\s+(.+)$', text, re.M)
                title = heading[1] if heading else path.stem
                content_hash = None
            facets = self.facets(relative, meta, text, catalog, content_hash)
            signals = ' '.join([relative, reviewed_summary(facets), meta.get('applies_to', ''), *facets['domains'], *facets['task_types'], *facets['triggers']])
            db.execute('INSERT OR REPLACE INTO documents VALUES(?,?,?,?,?,?,?)', (relative, title, text,
                json.dumps(meta, ensure_ascii=False), json.dumps(facets, ensure_ascii=False), signature, source_hash))
            if cached is not None:
                db.execute('DELETE FROM search WHERE path=?', (relative,))
            db.execute('INSERT INTO search VALUES(?,?,?,?)', (relative, ' '.join(terms(title)), ' '.join(terms(signals)), ' '.join(terms(text))))
            changed += 1
        for missing in set(known) - seen:
            db.execute('DELETE FROM documents WHERE path=?', (missing,))
            db.execute('DELETE FROM search WHERE path=?', (missing,))
            changed += 1
        db.execute('INSERT OR REPLACE INTO settings VALUES("catalog",?)', (catalog_sha,))
        db.execute('INSERT OR REPLACE INTO settings VALUES("facets_version",?)', (FACETS_VERSION,))
        db.execute('INSERT OR REPLACE INTO settings VALUES("frontmatter_version",?)', (FRONTMATTER_VERSION,))
        count = db.execute('SELECT count(*) FROM documents').fetchone()[0]
        previous_generation = db.execute('SELECT value FROM settings WHERE key="generation"').fetchone()
        if changed or not previous_generation:
            generation = hashlib.sha256(json.dumps([(row['path'], row['sha256'], row['facets']) for row in db.execute('SELECT path,sha256,facets FROM documents ORDER BY path')], ensure_ascii=False).encode()).hexdigest()
            db.execute('INSERT OR REPLACE INTO settings VALUES("generation",?)', (generation,))
        else:
            generation = previous_generation['value']
        if mirror:
            self.export_mirror(db)
        return {'status': 'ready', 'indexed': count, 'content_reads': reads, 'changed': changed, 'generation': generation, 'database': str(self.database), 'mirror': str(self.mirror)}

    def export_mirror(self, db):
        plain_directory(self.mirror)
        expected = set()
        for row in db.execute('SELECT * FROM documents'):
            facets = json.loads(row['facets'])
            if facets['lifecycle'] in {'historical', 'superseded', 'archived'}:
                continue
            target = self.mirror / row['path']
            plain_directory(target.parent)
            if target.exists() and (not ordinary(target, self.mirror) or target.stat().st_nlink > 1):
                raise ValueError('unsafe_mirror_file')
            body = '# ' + row['title'] + '\n\nOriginal source: ' + row['path'] + '\nApplicability reference data: ' + json.dumps(facets, ensure_ascii=False) + '\n\n' + row['body']
            expected.add(target.relative_to(self.mirror).as_posix())
            if not target.exists() or target.read_text(encoding='utf-8') != body:
                temporary = target.with_name('.' + target.name + '.' + uuid.uuid4().hex)
                try:
                    with temporary.open('x', encoding='utf-8', newline='\n') as stream:
                        stream.write(body)
                    os.replace(temporary, target)
                finally:
                    if temporary.exists():
                        temporary.unlink()
        for parent, folders, files in os.walk(self.mirror, followlinks=False):
            folders[:] = [name for name in folders if ordinary(Path(parent) / name, self.mirror)]
            for name in files:
                path = Path(parent) / name
                if path.suffix == '.md' and ordinary(path, self.mirror) and path.relative_to(self.mirror).as_posix() not in expected:
                    path.unlink()

    def semantic_generation(self):
        with self.connect() as db:
            current = db.execute('SELECT value FROM settings WHERE key="generation"').fetchone()
        marker = self.base / 'qmd-ready.json'
        if not marker.is_file() or not ordinary(marker, self.base):
            return False
        try:
            value = json.loads(marker.read_text(encoding='utf-8'))
            return bool(current and isinstance(value, dict) and value.get('schema') == 1
                        and value.get('collection') == self.collection and value.get('generation') == current['value'])
        except (ValueError, OSError):
            return False

    def qmd_sync(self):
        binding = self.home / '.local/state/ai-knowledge/qmd.json'
        if not binding.is_file():
            return {'status': 'not_configured'}
        built = self.build(mirror=True)
        config = json.loads(binding.read_text(encoding='utf-8'))
        env = self.qmd_environment(config)
        sdk = Path(config['entry']).parent.parent / 'index.js'
        database = Path(env.get('XDG_CACHE_HOME', str(self.home / '.cache'))) / 'qmd/index.sqlite'
        plain_directory(database.parent)
        collection = self.collection
        # An owned config and cache isolate this vault from other QMD collections,
        # model defaults and project-local .qmd hooks. JSON is valid YAML.
        config_path = Path(env['QMD_CONFIG_DIR']) / 'index.yml'
        desired = {'collections': {collection: {'path': str(self.mirror), 'pattern': '**/*.md'}}, 'models': {'embed': env['QMD_EMBED_MODEL']}}
        atomic_json(config_path, desired)
        lock_path = self.base / 'qmd-sync.lock'
        if lock_path.exists() and (not ordinary(lock_path, self.base) or lock_path.stat().st_nlink > 1):
            raise ValueError('unsafe_index_lock')
        with lock_path.open('a+b') as guard:
            try:
                if os.name == 'nt':
                    import msvcrt
                    guard.seek(0)
                    if not guard.read(1):
                        guard.write(b'0')
                        guard.flush()
                    guard.seek(0)
                    msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return {'status': 'busy'}
            try:
                result = subprocess.run([config['node'], '--input-type=module', '-e', QMD_SYNC_SCRIPT, sdk.as_uri(), str(database), collection, str(self.mirror), env.get('QMD_EMBED_MODEL', '')],
                    capture_output=True, env=env, cwd=self.base, encoding='utf-8', errors='replace', timeout=30,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                if result.returncode:
                    return {'status': 'unavailable', 'reason': 'qmd_scoped_update_failed'}
                # An explicit cold refresh embeds the entire collection. QMD reuses completed
                # documents when the same collection is refreshed again.
                embed_timeout = 30 * 60
                try:
                    result = subprocess.run([config['node'], config['entry'], 'embed', '-c', collection],
                        capture_output=True, env=env, cwd=self.base, encoding='utf-8', errors='replace', timeout=embed_timeout,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                except subprocess.TimeoutExpired:
                    return {'status': 'unavailable', 'reason': 'qmd_embedding_timeout', 'timeout_seconds': embed_timeout,
                            'recovery': 'Retry knowledge_refresh or context.py index --qmd to embed remaining documents in this collection.'}
                if result.returncode:
                    return {'status': 'unavailable', 'reason': 'qmd_embedding_failed'}
                current = self.build()
                if current['generation'] != built['generation']:
                    return {'status': 'stale', 'reason': 'sources_changed_during_sync'}
                atomic_json(self.base / 'qmd-ready.json', {'schema': 1, 'generation': built['generation'], 'collection': collection})
                return {'status': 'ready', 'generation': built['generation'], 'collection': collection, 'indexed': built['indexed']}
            except (OSError, ValueError, subprocess.TimeoutExpired):
                return {'status': 'unavailable', 'reason': 'qmd_sync_failed'}

    def qmd_environment(self, config):
        env = os.environ.copy()
        env.update(config.get('env', {}))
        env['QMD_CONFIG_DIR'] = str(self.base / 'qmd-config')
        env['XDG_CACHE_HOME'] = str(self.base / 'qmd-cache')
        return env

    def qmd(self, query, mode):
        binding = self.home / '.local/state/ai-knowledge/qmd.json'
        if not binding.is_file():
            return [], {'status': 'not_configured', 'used': False}
        if not self.semantic_generation():
            return [], {'status': 'stale', 'used': False, 'recovery': 'knowledge_refresh or context.py index --qmd'}
        try:
            config = json.loads(binding.read_text(encoding='utf-8'))
            command = [config['node'], config['entry']]
            env = self.qmd_environment(config)
            collection = self.collection
            clean_query = ' '.join(query.replace('"', ' ').split())
            typed_query = ('lex: ' + clean_query + '\n' if mode == 'hybrid' else '') + 'vec: ' + clean_query
            arguments = ['query', typed_query, '--no-rerank', '-c', collection, '--json', '-n', '12']
            result = subprocess.run(command + arguments, env=env, cwd=self.base, capture_output=True, timeout=30, encoding='utf-8', errors='replace',
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if result.returncode:
                return [], {'status': 'unavailable', 'used': True}
            output = json.loads(result.stdout)
            hits = output.get('results') if isinstance(output, dict) else output
            if not isinstance(hits, list) or not all(isinstance(hit, dict) and isinstance(hit.get('file', hit.get('path')), str) for hit in hits):
                return [], {'status': 'unavailable', 'used': True, 'reason': 'invalid_results'}
            return hits, {'status': 'ready', 'used': True, 'engine': 'qmd', 'mode': mode}
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            return [], {'status': 'unavailable', 'used': True}

    def qmd_path(self, hit):
        value = str(hit.get('file', hit.get('path', ''))).replace('\\', '/')
        if value.startswith('qmd://'):
            prefix = 'qmd://' + self.collection + '/'
            if not value.startswith(prefix):
                return None
            value = value[len(prefix):]
        else:
            try:
                value = Path(value).resolve().relative_to(self.mirror.resolve()).as_posix()
            except ValueError:
                return None
        if value.startswith(('Wiki/', 'Skills/')) and '..' not in Path(value).parts:
            return value
        return None

    @contextlib.contextmanager
    def scoped_lexical(self, db, scope):
        """BM25 uses global term statistics. Rank over approved documents only."""
        allowed = {row['path']: facets for row in db.execute('SELECT path, facets FROM documents')
                   if self.allowed(row['path'], facets := json.loads(row['facets']), scope)}
        if len(allowed) == db.execute('SELECT count(*) FROM documents').fetchone()[0]:
            yield db, allowed
            return
        # Reuse stored tokens without reopening any source body or materializing
        # an excluded path's title, signals or body in the ranking database.
        with contextlib.closing(sqlite3.connect(':memory:')) as subset:
            subset.execute('PRAGMA temp_store=MEMORY')
            if subset.execute('PRAGMA temp_store').fetchone()[0] != 2:
                raise ValueError('memory_temp_store_unavailable')
            self._schema(subset)
            ids = [r['rowid'] for r in db.execute('SELECT rowid,path FROM search') if r['path'] in allowed]
            for offset in range(0, len(ids), 400):
                batch = ids[offset:offset + 400]
                marks = ','.join('?' for _ in batch)
                rows = db.execute('SELECT path,title,signals,body FROM search WHERE rowid IN (' + marks + ')', batch)
                subset.executemany('INSERT INTO search VALUES(?,?,?,?)', rows)
            yield subset, allowed

    def find(self, query, project, limit=5, mode='auto', include_history=False, read_only=False):
        started = time.monotonic()
        if not isinstance(query, str) or not 1 <= len(query) <= 4000 or mode not in {'fast', 'auto', 'semantic', 'hybrid'}:
            raise ValueError('invalid_query')
        if not isinstance(limit, int) or not 1 <= limit <= 12:
            raise ValueError('invalid_limit')
        if not isinstance(include_history, bool):
            raise ValueError('invalid_include_history')
        if read_only and mode == 'semantic':
            raise ValueError('read_only_requires_lexical_mode')
        tokens, truncated = query_terms(query)
        scope = self.scope(project)
        matches, semantic = {}, {'status': 'not_requested', 'used': False}
        with self.snapshot(read_only, scope) as db, self.scoped_lexical(db, scope) as (ranking, allowed):
            lexical = {}
            if tokens:
                expression = ' OR '.join('"' + term.replace('"', '') + '"' for term in tokens)
                rows = ranking.execute("""SELECT path, bm25(search,0,4,3,1) AS rank
                                          FROM search WHERE search MATCH ? ORDER BY rank, path""", (expression,))
                for row in rows:
                    if row['path'] not in allowed or not self.applicable(row['path'], allowed[row['path']], scope, include_history):
                        continue
                    matches[row['path']] = 1 / (30 + len(matches))
                    lexical[row['path']] = -row['rank']
                    if len(matches) == 80:
                        break
            strong_lexical = False
            for path in list(matches)[:20]:
                row = db.execute('SELECT * FROM documents WHERE path=?', (path,)).fetchone()
                facets = json.loads(row['facets'])
                overlap = len(set(tokens) & applicability_terms(row['title'], facets)) / max(1, len(tokens))
                if overlap >= .35:
                    strong_lexical = True
                    break
            if read_only and mode != 'fast':
                semantic = {'status': 'read_only_lexical', 'used': False}
            elif mode in {'semantic', 'hybrid'} or (mode == 'auto' and not strong_lexical):
                vector_hits, semantic = self.qmd(query, 'semantic' if mode != 'hybrid' else 'hybrid')
                eligible_vectors = [path for item in vector_hits if (path := self.qmd_path(item)) in allowed
                                    and self.applicable(path, allowed[path], scope, include_history)]
                if eligible_vectors and semantic.get('status') == 'ready':
                    matches = {path: score * .01 for path, score in matches.items()}
                for position, path in enumerate(eligible_vectors):
                    matches[path] = matches.get(path, 0) + 1 / (30 + position)
            results, groups = [], set()
            for path, score in matches.items():
                row = db.execute('SELECT * FROM documents WHERE path=?', (path,)).fetchone()
                if not row:
                    continue
                facets, meta = json.loads(row['facets']), json.loads(row['meta'])
                if not self.applicable(path, facets, scope, include_history):
                    continue
                if facets['reuse_scope'] == 'project-specific':
                    score *= 1.3
                if facets['classification_status'] == 'reviewed':
                    score *= 1.2
                if path.startswith('Wiki/'):
                    score *= 1.1
                # Evidence identity is returned for assessment; designs can directly
                # answer design tasks without a blanket relevance penalty.
                result = dict(facets, path=path, title=row['title'], source=meta.get('source', 'unknown'), version=meta.get('version', 'unknown'),
                              status=meta.get('status', 'unknown'), score=round(score, 6), source_hash=row['sha256'], execution_allowed=False,
                              snippet=row['body'].split('---', 2)[-1].strip()[:380])
                results.append(result)
            results.sort(key=lambda row: (-row['score'], row['path']))
            unique = []
            for row in results:
                group = row['duplicate_group']
                if group not in groups:
                    unique.append(row)
                    groups.add(group)
            # Ranking places useful references first. A hook should volunteer a
            # source only when eligible lexical matches stand out from neighbors.
            eligible = sorted((lexical[row['path']], row['path']) for row in unique if row['path'] in lexical)
            suggested = []
            if eligible:
                peak = eligible[-1][0]
                background = eligible[-4][0] if len(eligible) >= 4 else 0
                suggested = [path for strength, path in reversed(eligible[-3:])
                             if strength >= .8 * peak and strength > 1.25 * background]
            candidates = unique[:limit]
            for row in candidates:
                row['absolute_path'] = str(self.vault / row['path'])
            suggested = [row['path'] for row in candidates if row['path'] in suggested]
            return {'status': 'ready', 'mode': mode, 'candidates': candidates, 'suggested_paths': suggested, 'semantic': semantic, 'catalog_hash': self.catalog_hash,
                    'withheld_project_specific': 0, 'elapsed_ms': round((time.monotonic() - started) * 1000),
                    'read_only': read_only, 'snapshot': self.snapshot_kind,
                    'terms_truncated': truncated, 'terms_truncation_reason': 'query_term_limit_100' if truncated else None,
                    'coverage_requires_assessment': True, 'execution_allowed': False}

    def audit(self, read_only=False):
        with self.snapshot(read_only) as db:
            rows = [{'path': row['path'], **json.loads(row['facets'])} for row in db.execute('SELECT path,facets FROM documents ORDER BY path')]
        def origins(entries):
            return {s: sum(x['origin_review_status'] == s for x in entries)
                    for s in ('documented', 'pending', 'needs_evidence')}
        all_counts = origins(rows)
        return {'schema': 1, 'pages': len(rows), 'reviewed': sum(x['classification_status'] == 'reviewed' for x in rows),
                'read_only': read_only, 'snapshot': self.snapshot_kind,
                'origin_needs_evidence_count': all_counts['needs_evidence'],
                'origin_counts': all_counts,
                'catalog_origin_counts': origins([x for x in rows if x['path'] in self.catalog_paths]),
                'uncatalogued_origin_counts': origins([x for x in rows if x['path'] not in self.catalog_paths]),
                'catalog_hash': self.catalog_hash, 'origin_pending': [x['path'] for x in rows if x['origin_review_status'] == 'pending'],
                'historical': sum(x['lifecycle'] == 'historical' for x in rows), 'needs_classification': [x['path'] for x in rows if x['classification_status'] != 'reviewed'], 'entries': rows}
