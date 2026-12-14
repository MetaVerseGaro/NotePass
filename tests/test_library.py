import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from notepass.library import Library, MAX_FILE, _ReadOnlyIndex
from notepass._core.checkpoints import Checkpoints
from notepass._core.context import classify
from notepass._core.retrieval import SearchIndex


class ScopedSearch(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.notes = self.base / "notes"
        self.shared = self.put("shared/guide.md", "# Welcome\nA reusable lantern.\n")
        self.a = self.put("projects/apple/a.md", "# Lantern\n\n打开温室通风口\n")
        self.b = self.put("projects/berry/b.md", "# Lantern\n\nA private flag.\n")
        self.view = Library(self.notes, "apple")

    def put(self, name, text):
        path = self.notes / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        return path

    def paths(self, query="lantern", view=None):
        return {row["path"] for row in (view or self.view).search(query)["matches"]}

    def test_default_shared_only(self):
        self.assertEqual(self.paths(view=Library(self.notes)), {"shared/guide.md"})

    def test_selected_project_only(self):
        self.assertEqual(self.paths(), {"shared/guide.md", "projects/apple/a.md"})
        self.assertFalse(self.paths("private"))
        self.assertEqual(self.paths("private", Library(self.notes, "berry")), {"projects/berry/b.md"})

    def test_chinese_and_provenance(self):
        row, = self.view.search("温室通风口")["matches"]
        self.assertEqual(row["line"], 3)
        self.assertEqual(row["excerpt"], "打开温室通风口")
        self.assertEqual(row["sha256"], hashlib.sha256(self.a.read_bytes()).hexdigest())
        self.assertNotIn(str(self.notes), str(row))

    def test_machine_notes_archives_and_foreign_scope(self):
        for name, value in (("device", "machine-specific"), ("other", "project-specific")):
            self.put("shared/" + name + ".md",
                     f"---\nreuse_scope: {value}\norigin_projects: [berry]\n---\nconfidential")
        self.put("shared/archive/past.md", "confidential")
        self.put("shared/old.md", "---\nlifecycle: superseded\n---\nconfidential")
        self.assertFalse(self.paths("confidential"))

    def test_misleading_frontmatter_cannot_change_root(self):
        self.put("projects/berry/request.md", "---\norigin_projects: [apple]\n---\nforbidden")
        self.assertFalse(self.paths("forbidden"))

    def test_no_directory_traversal(self):
        for project in ("", "..", "archive", "releases", "Apple", "apple.", "apple/", "../berry", "a:b", "a\\b", "a"*49):
            with self.subTest(project=project), self.assertRaises(ValueError):
                Library(self.notes, project)

    def test_skip_hidden_and_large_files(self):
        for name in (".secret.md", ".git/config.md", "other.txt", "hidden/../.env.md"):
            self.put("shared/" + name, "ignored")
        self.put("shared/big.md", "ignored" + "x"*MAX_FILE)
        self.put("unselected.md", "ignored")
        self.assertFalse(self.paths("ignored"))

    def test_hardlink_never_indexed(self):
        os.link(self.b, self.shared.parent / "copied.md")
        self.assertFalse(self.paths("private"))

    def test_symlink_and_directory_link(self):
        try:
            (self.shared.parent / "file.md").symlink_to(self.b)
            (self.shared.parent / "linked").symlink_to(self.b.parent, target_is_directory=True)
            link = self.base / "alias"
            link.symlink_to(self.notes, target_is_directory=True)
        except OSError:
            self.skipTest("host does not permit symlinks")
        self.assertFalse(self.paths("private"))
        with self.assertRaises(ValueError):
            Library(link)

    def test_handle_replacement_rejected(self):
        old = self.a.stat()
        self.a.rename(self.a.with_suffix(".old"))
        self.a.write_bytes(b"replacement")
        with self.assertRaises(ValueError):
            _ReadOnlyIndex(self.notes, "apple").read_source(self.a, old)

    def test_input_bounds(self):
        for query, count in ((" ", 1), (None, 1), ("z"*513, 1), ("a", True), ("b", 6), ("b", 0)):
            with self.assertRaises(ValueError):
                self.view.search(query, count)
        self.assertEqual(len(self.view.search("lantern", 1)["matches"]), 1)

    def test_no_writes_no_persistent_state_or_sidecar(self):
        def tree():
            return {str(p): p.read_bytes() if p.is_file() else None for p in self.notes.rglob("*")}
        before = tree()
        with mock.patch.object(SearchIndex, "local_scope", side_effect=AssertionError), \
             mock.patch.object(SearchIndex, "qmd", side_effect=AssertionError), \
             mock.patch.object(SearchIndex, "connect", side_effect=AssertionError):
            self.assertTrue(self.paths())
        self.assertEqual(before, tree())
        for name in ("find", "build", "connect", "qmd_sync", "classify_note", "documents"):
            self.assertFalse(hasattr(self.view, name))

    def test_live_edits(self):
        self.a.write_text("newword", encoding="utf8")
        self.assertEqual(self.paths("newword"), {"projects/apple/a.md"})
        self.a.unlink()
        self.assertFalse(self.paths("newword"))

    def test_bad_encoding_fails_closed(self):
        self.a.write_bytes(b"\xff\xff")
        with self.assertRaises(UnicodeError):
            self.view.search("lantern")
        self.assertFalse(hasattr(self.view, "documents"))

    def test_budget(self):
        with mock.patch("notepass.library.MAX_NOTES", 1), self.assertRaises(ValueError):
            self.view.search("lantern")

    def test_neutral_default_and_trusted_binding(self):
        engine = SearchIndex(self.notes, self.base)
        self.assertEqual(engine.project_aliases(self.notes), {"vault-root"})
        engine.root_origin = "test-root"
        self.assertEqual(engine.project_aliases(self.notes), {"test-root"})
        self.assertEqual(engine.local_scope()[0][self.notes], {"test-root"})

    def test_session_conflicts_and_isolation(self):
        state = Checkpoints(self.base)
        item = {"goal": "test", "stage": "start", "status": "active"}
        state.save(self.a.parent, "one", item, 0)
        with self.assertRaisesRegex(ValueError, "conflict"):
            state.save(self.a.parent, "one", item, 0)
        for root, session in ((self.b.parent, "one"), (self.a.parent, "other")):
            self.assertEqual(state.load(root, session, include_candidates=False)["status"], "absent")

    def test_light_and_substantive(self):
        self.assertEqual(classify("翻译这句话")["mode"], "light")
        self.assertEqual(classify("Implement a parser")["mode"], "substantive")
