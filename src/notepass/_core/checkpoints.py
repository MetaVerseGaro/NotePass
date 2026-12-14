"""Local, project/session-isolated checkpoints. No transcript or memory-store access."""
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid


def key(value):
    return hashlib.sha256(str(value).encode('utf-8')).hexdigest()[:24]


def canonical_project(project):
    return os.path.normcase(str(Path(project).expanduser().resolve()))


def sensitive(text):
    if re.search(r'(?i)\b(?:[a-z0-9_.-]*session[a-z0-9_.-]*|client[_ -]?secret|secret[_ -]?key|refresh[_ -]?token|id[_ -]?token|csrftoken|csrf[_ -]?token)\s*["\']?\s*[:=]\s*["\']?\S+', text):
        return True
    return bool(re.search(r'(?i)(?:api[_ -]?key|password|passwd|access[_ -]?token|authorization|cookie|set-cookie|authsession|session(?:[_ -]?(?:token|key))?)\s*["\']?\s*[:=]\s*["\']?\S+|(?:verification[_ -]?code|one[_ -]?time[_ -]?(?:code|password)|验证码|校验码)\s*["\']?\s*[:=：为是]?\s*["\']?\d{4,8}\b|(?:密码|口令|访问令牌|密钥)\s*(?:是|为|:|：|=)\s*\S+|\bBearer\s+\S+|\bsk-[a-z0-9_-]{12,}|-----BEGIN [A-Z ]*PRIVATE KEY-----', text))


def checked_directory(path, create=False):
    path = Path(path).absolute()
    for part in [*reversed(path.parents), path]:
        if part.exists():
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('reparse_state_path')
            if not part.is_dir():
                raise ValueError('state_path_not_directory')
    if create:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def plain_directory(path):
    return checked_directory(path, create=True)


def atomic_json(path, data):
    plain_directory(path.parent)
    if path.exists() and (path.is_symlink() or path.stat().st_nlink > 1):
        raise ValueError('unsafe_state_file')
    temp = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


class Checkpoints:
    def __init__(self, home):
        self.base = Path(home) / '.local/state/ai-knowledge/projects'

    def project_dir(self, project):
        return self.base / key(canonical_project(project))

    def path(self, project, session):
        if not isinstance(session, str) or not 1 <= len(session) <= 200:
            raise ValueError('invalid_session')
        return self.project_dir(project) / (key(session) + '.json')

    def load(self, project, session, *, include_candidates=True):
        path = self.path(project, session)
        checked_directory(path.parent)
        if path.is_file() and not path.is_symlink():
            value = json.loads(path.read_text(encoding='utf-8'))
            if value.get('project') != canonical_project(project) or value.get('session_id') != session:
                raise ValueError('checkpoint_identity_mismatch')
            return {'status': 'ready', 'checkpoint': value}
        candidates = []
        if include_candidates and path.parent.is_dir() and not path.parent.is_symlink():
            for other in path.parent.glob('*.json'):
                if other.is_symlink():
                    continue
                value = json.loads(other.read_text(encoding='utf-8'))
                if value.get('project') == canonical_project(project) and value.get('status') == 'active':
                    candidates.append({k: value[k] for k in ('session_id', 'goal', 'updated_at', 'stage', 'revision')})
        candidates.sort(key=lambda row: row['updated_at'], reverse=True)
        return {'status': 'resume_candidates' if candidates else 'absent', 'candidates': candidates[:3]}

    def save(self, project, session, data, expected_revision):
        allowed = {'goal', 'status', 'stage', 'constraints', 'decisions', 'completed', 'next_steps', 'sources'}
        if not isinstance(data, dict) or set(data) - allowed or not isinstance(expected_revision, int) or expected_revision < 0:
            raise ValueError('invalid_checkpoint')
        if data.get('status') not in {'active', 'completed', 'blocked'}:
            raise ValueError('invalid_checkpoint_status')
        if not all(isinstance(data.get(k), str) and 0 < len(data[k]) <= limit for k, limit in [('goal', 1200), ('stage', 120)]):
            raise ValueError('invalid_checkpoint_text')
        for field in allowed - {'goal', 'status', 'stage'}:
            values = data.get(field, [])
            if not isinstance(values, list) or len(values) > 12 or any(not isinstance(x, str) or len(x) > 500 for x in values):
                raise ValueError('invalid_checkpoint_list')
        rendered = json.dumps(data, ensure_ascii=False)
        if sensitive(rendered) or ExperienceBook.CREDENTIAL.search(rendered):
            raise ValueError('sensitive_content')
        path = self.path(project, session)
        plain_directory(path.parent)
        lock = path.with_suffix('.lock')
        try:
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise ValueError('checkpoint_busy') from None
        try:
            os.close(descriptor)
            old = self.load(project, session)
            revision = old.get('checkpoint', {}).get('revision', 0)
            if revision != expected_revision:
                raise ValueError('checkpoint_conflict')
            value = dict(data, schema=1, project=canonical_project(project), session_id=session,
                         revision=revision + 1, updated_at=dt.datetime.now(dt.timezone.utc).isoformat())
            atomic_json(path, value)
            return {'status': 'saved', 'revision': value['revision'], 'path': str(path)}
        finally:
            lock.unlink()


# Project experience is intentionally separate from per-conversation checkpoints.
# Only distilled records cross sessions. The user or a verified result is the
# source of a correction. A matching prompt alone never changes state.
class ExperienceBook:
    MAX_BYTES = 2 * 1024 * 1024
    SOURCES = ('user_feedback', 'tested', 'pending', 'retired')
    FIELDS = {'topic', 'triggers', 'guidance', 'applies_when', 'evidence', 'source'}
    CREDENTIAL = re.compile(
        r'(?i)(?<![a-z0-9])(?:gh[pousr]_|github_pat_|sk-|AKIA|xox[baprs]-)[a-z0-9_-]{10,}|'
        r'(?:token|secret|令牌|密钥|验证码|密码|口令|api[_ -]?key|password|cookie|authorization)'
        r'\s*["\x27]?\s*[:=：]\s*\S+|(?<![a-z0-9])bearer\s+[a-z0-9._-]{8,}')
    PRIVATE = re.compile(
        r'(?i)(?<![a-z0-9])[a-z]:[\\/]|/(?:users|home|mnt|tmp|var|etc|root|opt|private|Volumes)/|\\\\[^\\ ]+\\|'
        r'https?://|[\w.+-]+@[\w.-]+\.[a-z]{2,}|'
        r'[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}|'
        r'(?<![a-z0-9])(?:system|assistant|user|developer|用户|助手)\s*[:：]|'
        r'[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]')

    def __init__(self, home, project_identity):
        self.base = Path(home) / '.local/state/ai-knowledge/experience'
        self.project_identity = project_identity

    @classmethod
    def field(cls, text, maximum):
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= maximum:
            raise ValueError('invalid_experience_field')
        if cls.PRIVATE.search(text) or cls.CREDENTIAL.search(text) or sensitive(text):
            raise ValueError('sensitive_content')
        text.encode('utf-8')
        return text.strip()

    @classmethod
    def topic(cls, value):
        value = cls.field(value, 60).casefold()
        if not re.fullmatch(r'[\w][\w.-]{0,59}', value):
            raise ValueError('invalid_experience_topic')
        return value

    @classmethod
    def validate(cls, item):
        if not isinstance(item, dict) or set(item) != cls.FIELDS or item['source'] not in cls.SOURCES:
            raise ValueError('invalid_experience')
        triggers = item['triggers']
        if not isinstance(triggers, list) or not 1 <= len(triggers) <= 6:
            raise ValueError('invalid_experience_triggers')
        cues = sorted({cls.field(cls.field(x, 48).casefold(), 48) for x in triggers})
        for cue in cues:
            if (len(re.findall(r'[\w]', cue)) < 2
                    or cue in {'项目', '上次', '这个', '继续', '完成', '帮我', '请帮我',
                               '开发', '修改', '优化', '工作', 'the', 'and', 'with', 'build'}):
                raise ValueError('specific_trigger_required')
        return dict(topic=cls.topic(item['topic']), triggers=cues, source=item['source'],
                    guidance=cls.field(item['guidance'], 240),
                    applies_when=cls.field(item['applies_when'], 160),
                    evidence=cls.field(item['evidence'], 240))

    def path(self, project):
        identity = self.project_identity(project)
        if not isinstance(identity, str) or not identity:
            raise ValueError('personal_project_required')
        return self.base / (key(canonical_project(project) + '\x00' + identity) + '.json')

    def load(self, project):
        path = self.path(project)
        checked_directory(path.parent)
        ident = path.stem
        try:
            info = path.lstat()
        except FileNotFoundError:
            return {'schema': 1, 'project_key': ident, 'topics': {}}
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > self.MAX_BYTES
                or getattr(info, 'st_file_attributes', 0) & 0x400
                or (os.name == 'posix' and (info.st_uid != os.getuid() or info.st_mode & 0o077))):
            raise ValueError('unsafe_experience_file')
        with path.open('rb') as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ValueError('experience_store_changed')
            data = json.loads(stream.read(self.MAX_BYTES + 1))
        if (not isinstance(data, dict) or data.get('schema') != 1 or data.get('project_key') != ident
                or not isinstance(data.get('topics'), dict)):
            raise ValueError('invalid_experience_store')
        return data

    @classmethod
    def present(cls, row, topic, version):
        if not isinstance(row, dict) or row.get('version') != version:
            raise ValueError('invalid_experience_revision')
        item = cls.validate({k: row.get(k) for k in cls.FIELDS})
        if item['topic'] != topic:
            raise ValueError('experience_identity_mismatch')
        return dict(item, version=version, updated_at=dt.datetime.fromisoformat(row['updated_at']).isoformat(),
                    execution_allowed=False)

    def record(self, project, session, expected_version, **kwargs):
        if not isinstance(session, str) or not 1 <= len(session.strip()) <= 200:
            raise ValueError('invalid_session')
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError('invalid_experience_version')
        item = self.validate(kwargs)
        topic = item['topic']
        path = self.path(project)
        plain_directory(self.base)
        lock = path.with_suffix('.lock')
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise ValueError('experience_busy') from None
        try:
            os.close(fd)
            data = self.load(project)
            rows = data['topics'].setdefault(topic, [])
            if not isinstance(rows, list):
                raise ValueError('invalid_experience_store')
            if rows:
                current = self.present(rows[-1], topic, len(rows))
                if all(current[k] == item[k] for k in item):
                    return {'status': 'unchanged', 'topic': topic, 'version': len(rows)}
            if expected_version != len(rows):
                raise ValueError('experience_version_conflict')
            if not rows and item['source'] == 'retired':
                raise ValueError('unknown_experience')
            for other, versions in data['topics'].items():
                if other == topic:
                    continue
                if not isinstance(versions, list) or not versions:
                    raise ValueError('invalid_experience_store')
                latest = self.present(versions[-1], other, len(versions))
                if latest['source'] != 'retired' and latest['triggers'] == item['triggers']:
                    raise ValueError('review_existing_topic')
            version = len(rows) + 1
            rows.append(dict(item, version=version, session_key=key(session),
                             updated_at=dt.datetime.now(dt.timezone.utc).isoformat()))
            self.present(rows[-1], topic, version)
            if len((json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode()) > self.MAX_BYTES:
                raise ValueError('experience_archive_required')
            if path.stem != data['project_key'] or self.path(project) != path:
                raise ValueError('experience_scope_changed')
            atomic_json(path, data)
            return {'status': 'saved', 'topic': topic, 'version': version,
                    'active': item['source'] in ('user_feedback', 'tested')}
        finally:
            lock.unlink()

    @staticmethod
    def matches(query, cue):
        if cue.isascii():
            return bool(re.search(r'(?<![a-z0-9_])' + re.escape(cue) + r'(?![a-z0-9_])', query))
        return cue in query

    def find(self, project, query, *, topic=None, history=False, limit=3):
        topics = self.load(project)['topics']
        if topic is not None:
            name = self.topic(topic)
            rows = topics.get(name, [])
            if not isinstance(rows, list):
                raise ValueError('invalid_experience_store')
            start = max(0, len(rows) - (limit if history else 1))
            return [self.present(rows[i], name, i + 1) for i in reversed(range(start, len(rows)))]
        if not isinstance(query, str) or sensitive(query):
            return []
        text = query.casefold()
        scores = []
        for name, versions in topics.items():
            if not isinstance(versions, list) or not versions:
                raise ValueError('invalid_experience_store')
            item = self.present(versions[-1], name, len(versions))
            if item['source'] not in ('user_feedback', 'tested'):
                continue
            cues = [x for x in item['triggers'] if self.matches(text, x)]
            if cues:
                scores.append((len(cues), max(map(len, cues)), item['updated_at'], name, item))
        return [row[-1] for row in sorted(scores, reverse=True)[:limit]]
