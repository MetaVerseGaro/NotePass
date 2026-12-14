import json
from pathlib import Path
import subprocess
import sys
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1]
CMD = [sys.executable, "-I", "-S", "-B", str(ROOT / "notepass.py")]
DEMO = ROOT / "src/notepass/sample"


def request(method, params, ident=1):
    msg = dict(jsonrpc="2.0", method=method, params=params)
    if ident is not None:
        msg["id"] = ident
    return json.dumps(msg).encode() + b"\n"


def run(*messages, init=True):
    start = (request("initialize", {"protocolVersion": "2025-11-25", "clientInfo": {
        "name": "test", "version": "1"}, "capabilities": {}}, 0)
        + request("notifications/initialized", {}, None)) if init else b""
    result = subprocess.run(CMD + ["serve", "--notes", str(DEMO), "--project", "orchard"],
                            input=start + b"".join(messages), capture_output=True, check=True, timeout=15)
    if result.stderr:
        raise AssertionError("unexpected stderr")
    return [json.loads(line) for line in result.stdout.splitlines()]


def call(**arguments):
    return request("tools/call", {"name": "search_notes", "arguments": arguments})


class Transport(TestCase):
    def test_handshake(self):
        hello, listing, response = run(request("tools/list", {}), call(query="传感器"))
        self.assertEqual(hello["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual([t["name"] for t in listing["result"]["tools"]], ["search_notes"])
        self.assertIn("orchard", str(response))
        self.assertNotIn("harbor", str(response))
        self.assertNotIn(str(ROOT), str(response))

    def test_no_search_before_initialized(self):
        self.assertIn("error", run(call(query="launch"), init=False)[0])

    def test_no_cross_project_override_or_writes(self):
        for param in ["notes", "project", "root", "path", "include_history", "mode", "read_only"]:
            self.assertEqual(run(call(query="dock", **{param: "harbor"}))[-1]["error"]["code"], -32602)
        self.assertIn("error", run(request("tools/call", {"name": "save", "arguments": {}}))[-1])
        reply = run(call(query="dock"))[-1]["result"]["content"][0]["text"]
        self.assertEqual(json.loads(reply)["matches"], [])

    def test_invalid_input_and_recovery(self):
        replies = run(b"{{\n", b"x"*66000 + b"\n", b"[]\n", call(query=" "),
                      request("server/discover", {}), request("ping", {}))
        self.assertEqual([r["error"]["code"] for r in replies[1:4]], [-32700, -32700, -32600])
        self.assertTrue(replies[4]["result"]["isError"])
        self.assertEqual(replies[5]["error"]["code"], -32601)
        self.assertEqual(replies[-1]["result"], {})

    def test_no_alternate_internal_script(self):
        path = ROOT / "src/notepass/_core/context.py"
        result = subprocess.run(CMD[:-1] + [str(path), "mcp"], capture_output=True, input=b"")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"notepass entry point", result.stderr)

    def test_cli(self):
        data = json.loads(subprocess.check_output(CMD + ["demo", "温室"]))
        self.assertEqual(data["matches"][0]["line"], 4)
        self.assertEqual(json.loads(subprocess.check_output(CMD + ["route", "翻译这句话"]))["mode"], "light")

    def test_no_path_disclosure_on_failure(self):
        response = subprocess.run(CMD + ["search", "leaf", "--notes", str(DEMO / "nonexistent")],
                                  capture_output=True)
        self.assertEqual(response.returncode, 2)
        self.assertNotIn(b"nonexistent", response.stderr)
        self.assertNotIn(b"Traceback", response.stderr)
