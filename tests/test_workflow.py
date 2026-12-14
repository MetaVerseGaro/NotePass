"""Optional workflow mode uses operator-selected data and local state."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from notepass.workflow import Workflow

SAMPLE = ROOT / "src/notepass/sample"


class WorkflowTests(TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.state = Path(d.name).resolve()
        self.first = self.app()
        self.experience = {"topic":"sensor-review", "guidance":"Check the north sensor",
                           "triggers":["greenhouse sensor", "温室传感器"],
                           "applies_when":"Before greenhouse rollout", "source":"user_feedback",
                           "evidence":"Operator confirmed the checklist", "expected_version":0}

    def app(self, project="orchard", session="demo"):
        return Workflow(SAMPLE, project, self.state, session)

    def test_planning_and_no_read_side_effects(self):
        self.assertEqual(self.first.call("task_context", {"request":"翻译这句话"}), {})
        data = self.first.call("task_context", {"request":"请开发温室传感器表格"})
        self.assertEqual(data["route"]["mode"], "substantive")
        self.assertIn("orchard", str(data))
        self.assertNotIn(str(SAMPLE), str(data))
        self.assertEqual(list(self.state.iterdir()), [])

    def test_project_and_revision_boundaries(self):
        self.first.call("experience_record", self.experience)
        second = self.app(session="separate")
        task = {"request":"请开发温室传感器工具"}
        self.assertIn("north sensor", str(second.call("task_context", task)))
        self.assertNotIn("north sensor", str(self.app("harbor").call("task_context", task)))
        edit = dict(self.experience, guidance="Check the south sensor", expected_version=1)
        second.call("experience_record", edit)
        hits = self.first.call("knowledge_find", {"query":"greenhouse sensor"})
        self.assertIn("south sensor", str(hits))
        self.assertNotIn("north sensor", str(hits))
        with self.assertRaises(ValueError):
            self.first.call("experience_record", self.experience)
        self.first.call("experience_record", dict(edit, expected_version=2, source="retired"))
        self.assertNotIn("experience", second.call("task_context", task))

    def test_state_and_explicit_resume(self):
        value = {"goal":"Inspect sensor", "stage":"dry run", "status":"active",
                 "next_steps":["Measure power use"]}
        result = self.first.call("checkpoint_save", {"data":value, "expected_revision":0})
        self.assertEqual(result, {"status":"saved", "revision":1})
        second = self.app(session="other")
        self.assertEqual(second.call("checkpoint_load", {})["status"], "resume_candidates")
        selected = second.call("checkpoint_load", {"selected_session":"demo"})
        self.assertNotIn("project", selected["checkpoint"])
        self.assertEqual(selected["checkpoint"]["next_steps"], value["next_steps"])
        self.assertEqual(self.app("harbor").call("checkpoint_load", {})["status"], "absent")

    def test_no_client_path_or_session_override(self):
        for key in ["project", "session", "path", "root", "state", "home"]:
            with self.assertRaises(ValueError):
                self.first.call("experience_record", dict(self.experience, **{key:"override"}))
        with self.assertRaises(ValueError):
            Workflow(SAMPLE, "orchard", SAMPLE / "shared", "demo")
        with self.assertRaises(ValueError):
            self.app(session="../bad")

    def test_no_implicit_archive_search_or_private_checkpoints(self):
        with self.assertRaises(ValueError):
            self.first.call("knowledge_find", {"query": "test", "include_history": True})
        state = {"goal": "保存令牌" + "：EXAMPLEONLY", "stage":"test", "status":"active"}
        with self.assertRaises(ValueError):
            self.first.call("checkpoint_save", {"data":state, "expected_revision":0})
        self.assertEqual(list(self.state.iterdir()), [])

    def test_real_stdio_workflow(self):
        cmd = [sys.executable, "-I", "-S", "-B", str(ROOT / "notepass.py"), "serve",
               "--notes", str(SAMPLE), "--project", "orchard", "--state", str(self.state), "--session", "A"]
        requests = [{"method":"initialize", "params":{"protocolVersion":"2025-11-25"}, "id":1},
                    {"method":"notifications/initialized"}, {"method":"tools/list", "id":2},
                    {"method":"tools/call", "id":3, "params":{"name":"experience_record",
                                                               "arguments":self.experience}},
                    {"method":"tools/call", "id":4, "params":{"name":"task_context",
                     "arguments":{"request":"Implement greenhouse sensor dashboard"}}}]
        data = "".join(json.dumps(dict(m, jsonrpc="2.0"))+"\n" for m in requests).encode()
        raw = subprocess.check_output(cmd, input=data, timeout=15)
        hello, listing, saved, review = map(json.loads, raw.splitlines())
        self.assertEqual(len(listing["result"]["tools"]), 6)
        self.assertIn("saved", str(saved))
        self.assertIn("north sensor", str(review))
        self.assertNotIn(str(self.state), str(review))
        self.assertNotIn(str(SAMPLE), str(review))
