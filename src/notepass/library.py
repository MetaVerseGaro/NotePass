"""An explicit, read-only project view over a curated notes directory."""
import hashlib
import os
from pathlib import Path
import re
import stat

from ._core.retrieval import SearchIndex, ordinary, query_terms

MAX_FILE = 512 * 1024
MAX_BYTES = 16 * 1024 * 1024
MAX_NOTES = 1000


def physical(path, *, directory):
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & 0x402:  # hidden or reparse point
        return False
    if directory:
        return stat.S_ISDIR(info.st_mode)
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def visible(name):
    return not name.startswith(".") and not re.search(r"[:\\\x00-\x1f\x7f]", name)


def validate_root(path):
    path = Path(path).absolute()
    if ".." in path.parts or path == path.parent:
        raise ValueError("Choose a dedicated notes directory")
    for part in [*reversed(path.parents), path]:
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Choose an ordinary directory")
    return path.resolve(strict=True)


class _ReadOnlyIndex(SearchIndex):
    """Collect only shared notes and one operator-selected project."""

    def __init__(self, notes, project=None):
        root = validate_root(notes)
        if project is not None and (not isinstance(project, str) or
                project in {"archive", "archives", "release", "releases"} or
                not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", project)):
            raise ValueError("Invalid project slug")
        super().__init__(root, root)
        self.vault = root
        self.project = project
        self.documents = {}

    def catalog(self):
        self.catalog_hash = hashlib.sha256(b"").hexdigest()
        return {"schema": 1, "overrides": {}}

    def connect(self):
        raise PermissionError("No persistent index")

    def _current_snapshot(self):
        return None  # No persistent caches or machine configuration.

    def scope(self, project):
        return ({self.project} if self.project else set()), set()

    def source_files(self):
        self.documents.clear()
        total = count = 0
        validate_root(self.vault)
        roots = [("shared",)]
        if self.project:
            roots.append(("projects", self.project))
        for segments in roots:
            folder = self.vault
            for segment in segments:
                # Exact spelling even on case-insensitive file systems.
                if segment not in os.listdir(folder):
                    break
                folder = folder / segment
                if not physical(folder, directory=True):
                    break
            else:
                for parent, dirs, files in os.walk(folder, followlinks=False):
                    base = Path(parent)
                    if not ordinary(base, self.vault):
                        raise ValueError("Folder changed")
                    dirs[:] = sorted(n for n in dirs if visible(n) and
                                     physical(base / n, directory=True))
                    for name in sorted(files):
                        path = base / name
                        if not visible(name) or path.suffix != ".md":
                            continue
                        if not physical(path, directory=False) or not ordinary(path, self.vault):
                            continue
                        size = path.stat().st_size
                        if size > MAX_FILE:
                            continue
                        total += size
                        count += 1
                        if count > MAX_NOTES or total > MAX_BYTES:
                            raise ValueError("Collection too large")
                        yield path

    def read_source(self, path, info):
        if not ordinary(path, self.vault) or not physical(path, directory=False):
            raise ValueError("Note changed")
        with path.open("rb") as stream:
            current = os.fstat(stream.fileno())
            if (not os.path.samestat(info, current) or current.st_nlink != 1 or
                    current.st_size != info.st_size or not ordinary(path, self.vault)):
                raise ValueError("Note replaced")
            raw = stream.read(MAX_FILE + 1)
            if len(raw) != current.st_size or len(raw) > MAX_FILE:
                raise ValueError("Note size changed")
        relative = path.relative_to(self.vault).as_posix()
        self.documents[relative] = raw.decode("utf-8-sig").replace("\r\n", "\n")
        return raw

    def search(self, query, limit=3):
        if not isinstance(query, str) or not query.strip() or len(query) > 512:
            raise ValueError("Invalid query")
        query.encode("utf-8")
        if type(limit) is not int or not 1 <= limit <= 5:
            raise ValueError("Invalid limit")
        try:
            data = self.find(query, None, limit, mode="fast", read_only=True)
            tokens, _ = query_terms(query)
            hits = []
            for row in data["candidates"]:
                text = self.documents[row["path"]]
                line, quote = excerpt(text, tokens)
                hits.append({"path": row["path"], "title": row["title"][:120],
                             "line": line, "excerpt": quote, "sha256": row["source_hash"]})
            return {"matches": hits, "terms_truncated": data["terms_truncated"]}
        finally:
            self.documents.clear()


class Library:
    """Search a dedicated collection. Every call creates a fresh, isolated view."""

    def __init__(self, notes, project=None):
        view = _ReadOnlyIndex(notes, project)
        self._notes = view.vault
        self._project = project

    def search(self, query, limit=3):
        return _ReadOnlyIndex(self._notes, self._project).search(query, limit)


def excerpt(text, tokens):
    """Quote the line with the most distinct query tokens, preserving line numbers."""
    lines = text.split("\n")
    def score(i):
        lower = lines[i].lower()
        return sum(token in lower for token in tokens)
    best = max(range(len(lines)), key=score)
    line = lines[best]
    lower = line.lower()
    first = min((lower.index(t) for t in tokens if t in lower), default=0)
    start = max(0, first - 80)
    return best + 1, line[start:start + 360]
