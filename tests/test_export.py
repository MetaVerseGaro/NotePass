import os
from pathlib import Path
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from release import FILES, PREFIX, collect, check_text, write_zip


class Exports(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "clean"
        for key in FILES:
            target = self.repo / key
            target.parent.mkdir(parents=True, exist_ok=True)
            copyfile(ROOT / key, target)

    def test_deterministic_no_history(self):
        (self.repo / ".git").mkdir()
        (self.repo / ".git/config").write_text("ignored")
        files = collect(self.repo)
        first = self.base / "first.zip"
        self.assertEqual(write_zip(files, first), write_zip(files, self.base / "second.zip"))
        with ZipFile(first) as z:
            self.assertEqual(z.namelist(), [PREFIX + k for k in sorted(FILES)])
            self.assertEqual(z.comment, b"")
        with self.assertRaises(FileExistsError):
            write_zip(files, first)

    def test_reject_extra_ignored_path(self):
        (self.repo / ".env").write_text("unreviewed")
        with self.assertRaises(ValueError):
            collect(self.repo)

    def test_reject_linked_source(self):
        os.link(self.repo / "README.md", self.base / "copy.md")
        with self.assertRaises(ValueError):
            collect(self.repo)

    def test_synthetic_red_flags(self):
        for example in (b"ghp_" + b"x"*30, b"/" + b"home/" + b"example/note.md",
                        b"contact" + b"@" + b"example.invalid", b"password" + b"=abcdefghij"):
            with self.assertRaises(ValueError):
                check_text(example)

    def test_adjacent_private_text(self):
        for value in ["记录令牌"+"：text000000", "路径"+"Z"+":\\Folder\\test",
                      "代号"+"sk-"+"k"*22, "中文密码"+"=test1234",
                      "Bearer"+" "+"x"*20]:
            with self.assertRaises(ValueError):
                check_text(value.encode())

    def test_missing_file(self):
        (self.repo / "README.md").unlink()
        with self.assertRaises(ValueError):
            collect(self.repo)
