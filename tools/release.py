"""Verify a clean checkout, then optionally export a reproducible source ZIP."""
import argparse
import hashlib
from pathlib import Path
import re
import stat
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "notepass-0.2.0/"
FILES = frozenset("""
.gitattributes
.github/workflows/test.yml
.gitignore
CONTRIBUTING.md
LICENSE
README.md
README.zh-CN.md
SECURITY.md
notepass.py
pyproject.toml
src/notepass/__init__.py
src/notepass/__main__.py
src/notepass/_core/__init__.py
src/notepass/_core/checkpoints.py
src/notepass/_core/context.py
src/notepass/_core/retrieval.py
src/notepass/cli.py
src/notepass/library.py
src/notepass/mcp.py
src/notepass/workflow.py
src/notepass/sample/projects/harbor/launch.md
src/notepass/sample/projects/orchard/launch.md
src/notepass/sample/shared/guide.md
tests/test_library.py
tests/test_stdio.py
tests/test_workflow.py
tests/test_export.py
tools/release.py
""".split())
PATTERNS = (
    r"(?i)(?<![a-z0-9])[a-z]:[\\/]|/(?:home|Users|mnt|private|Volumes|var|tmp|root)/[^/\s]+/",
    r"(?i)[\w.+-]+@[\w.-]+\.[a-z]{2,}",
    r"(?i)(?<![a-z0-9])(?:github_pat_|gh[pousr]_|sk-|AKIA|xox[baprs]-)[a-z0-9_-]{10,}",
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    r"(?i)(?:password|passwd|api[_ -]?key|access[_ -]?token|令牌|密钥|口令|密码|验证码|secret|token)"
    r"\s*['\x22]?\s*[:=：]\s*['\x22]?[a-z0-9_./+=\-\u4e00-\u9fff]{4,}",
    r"(?i)(?<![a-z0-9])bearer\s+[a-z0-9_.+/-]{8,}",
    r"(?i)https?://[^/\s]+@",
    r"(?i)[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}",
)


def check_text(data):
    text = data.decode("utf-8")
    if b"\0" in data or b"\r" in data or any(re.search(p, text) for p in PATTERNS):
        raise ValueError("Review sensitive data or line endings locally")


def collect(root):
    found = {}
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            key = path.relative_to(root).as_posix()
            if key == ".git":
                continue
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError("Linked path")
            if stat.S_ISDIR(info.st_mode):
                if not any(name.startswith(key + "/") for name in FILES):
                    raise ValueError("Unexpected directory")
                pending.append(path)
            elif (key not in FILES or not stat.S_ISREG(info.st_mode) or
                  info.st_nlink != 1 or info.st_size > 1024 * 1024):
                raise ValueError("Unexpected file")
            else:
                found[key] = path.read_bytes()
                check_text(found[key])
    if found.keys() != FILES:
        raise ValueError("Incomplete source tree")
    return found


def write_zip(files, output):
    if files.keys() != FILES or output.resolve().is_relative_to(ROOT):
        raise ValueError("Use a new destination outside the checkout")
    with zipfile.ZipFile(output, "x") as archive:
        for name, data in sorted(files.items()):
            check_text(data)
            info = zipfile.ZipInfo(PREFIX + name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_STORED)
    with zipfile.ZipFile(output, "r") as archive:
        if archive.namelist() != [PREFIX + name for name in sorted(FILES)]:
            raise ValueError("Unexpected ZIP member")
        for name, data in files.items():
            if archive.read(PREFIX + name) != data:
                raise ValueError("Export mismatch")
    return hashlib.sha256(output.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path)
    args = parser.parse_args()
    files = collect(ROOT)
    print(f"Checked {len(files)} files")
    if args.zip:
        print(write_zip(files, args.zip))


if __name__ == "__main__":
    main()
