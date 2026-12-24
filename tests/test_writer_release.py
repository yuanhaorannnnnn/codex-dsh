"""Exercise the real app-server and bridge over a private socket. No account or external model."""

import fcntl
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from unittest import mock
import unittest

if not (Path(__file__).parent / "codex_worker.py").exists():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cross-to/scripts/codex"))
import codex_worker as worker


class Endpoint(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if not self.path.endswith("/responses"):
            self.send_error(404)
            return
        data = self.rfile.read(int(self.headers.get("content-length", "0")))
        if b"LOCK_TEST_HOLD" in data:
            self.server.waiting.set()
            self.server.resume.wait(40)
        if b"LOCK_TEST_FAIL" in data:
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        rid = "resp_" + uuid.uuid4().hex
        item = dict(
            id="msg_" + uuid.uuid4().hex,
            type="message",
            role="assistant",
            status="completed",
            phase="final_answer",
            content=[dict(type="output_text", text="LOCK-TEST-OK", annotations=[])],
        )
        events = [
            dict(type="response.created", response=dict(id=rid, status="in_progress")),
            dict(type="response.output_item.done", output_index=0, item=item),
            dict(type="response.completed", response=dict(id=rid, status="completed", output=[item])),
        ]
        try:
            for rec in events:
                self.wfile.write(
                    ("event: " + rec["type"] + "\ndata: " + json.dumps(rec) + "\n\n").encode()
                )
                self.wfile.flush()
        except OSError:
            pass


def locked(home, tid):
    file = home / "thread-writer-locks" / (tid + ".lock")
    try:
        with file.open() as fd:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def until(predicate, limit=18):
    start = time.monotonic()
    while not predicate():
        if time.monotonic() - start > limit:
            raise AssertionError("timeout: " + str(predicate))
        time.sleep(0.05)
    return round(time.monotonic() - start, 2)


class LockTest(unittest.TestCase):
    def test_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / ".codex"
            home.mkdir()
            self.home = home
            self.env = {
                "HOME": tmp,
                "CODEX_HOME": str(home),
                "PATH": os.environ["PATH"],
                "LANG": "C.UTF-8",
            }
            with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as api:
                api.waiting = threading.Event()
                api.resume = threading.Event()
                threading.Thread(target=api.serve_forever, daemon=True).start()
                (home / "config.toml").write_text(
                    """model="gpt-6.3-astra"
model_provider="localtest"
model_reasoning_effort="high"
approval_policy="never"
sandbox_mode="danger-full-access"
[model_providers.localtest]
name="Local test"
wire_api="responses"
base_url="http://127.0.0.1:%d/v1"
requires_openai_auth=false
[features]
apps=false
"""
                    % api.server_port
                )
                try:
                    with mock.patch.dict(os.environ, self.env, clear=True):
                        self.run_bridge(root, api)
                finally:
                    api.resume.set()
                    api.shutdown()

    def run_bridge(self, root, api):
        script = Path(worker.__file__).resolve()
        process = subprocess.Popen([sys.executable, "-B", str(script)], env=self.env, cwd=root)
        socket = root / ".local/state/codex-antigravity-desktop/codex-bridge.sock"

        def rpc(action, tid=None, **kw):
            import socket as net

            request = dict(action=action, **kw)
            if tid:
                request["thread_id"] = tid
            if action == "start":
                request.update(cwd=str(root), title="local lock test")
            with net.socket(net.AF_UNIX, net.SOCK_STREAM) as c:
                c.settimeout(20)
                c.connect(str(socket))
                c.sendall(json.dumps(request).encode() + b"\n")
                with c.makefile("rb") as f:
                    res = json.loads(f.readline())
            if res.get("status") == "error":
                raise RuntimeError(res["error"])
            return res

        def free(tid):
            return until(lambda: not locked(self.home, tid))

        def takeover(tid, delete=False):
            other = worker.WorkerClient()
            try:
                self.assertEqual(other.ensure_started()["codexHome"], str(self.home))
                action = "thread/delete" if delete else "thread/resume"
                other.call(action, {"threadId": tid})
                if not delete:
                    self.assertTrue(locked(self.home, tid))
            finally:
                other.release(None if delete else tid)

        try:
            until(socket.exists)
            probe = rpc("probe")
            self.assertEqual(probe["codex_home"], str(self.home))
            self.assertEqual(probe["desktop_binary"], str(worker.DESKTOP_BINARY))
            self.assertEqual(probe["desktop_version"], worker.desktop_version(worker.find_codex_binary()))
            normal = rpc("start", prompt="LOCK_TEST_DEFAULT")["thread_id"]
            free(normal)
            rpc("followup", normal, prompt="LOCK_TEST_FOLLOW")
            free(normal)
            rollout = next((self.home / "sessions").glob("*/*/*/*" + normal + ".jsonl"))
            turns = [e["payload"] for e in map(json.loads, rollout.read_text().splitlines())
                     if e["type"] == "turn_context"]
            self.assertEqual(len(turns), 2)
            for t in turns:
                self.assertEqual(t.get("active_permission_profile"), {"id": ":danger-full-access"})
                self.assertEqual(t["approval_policy"], "never")
                self.assertEqual(t.get("sandbox_policy"), {"type": "danger-full-access"})
            takeover(normal, delete=True)
            d = rpc("start", prompt="")["thread_id"]
            self.assertFalse(locked(self.home, d))
            gui = worker.WorkerClient()
            try:
                resumed = gui.call("thread/resume", {"threadId": d})
                self.assertEqual(resumed["reasoningEffort"], "high")
                self.assertEqual(resumed["activePermissionProfile"]["id"], ":danger-full-access")
                self.assertEqual(resumed["approvalPolicy"], "never")
                self.assertTrue(locked(self.home, d))
            finally:
                gui.release(d)
            self.assertEqual(
                rpc("goal", d, op="set", objective="Keep test active")["goal"]["status"], "active"
            )
            self.assertEqual(rpc("goal", d, op="pause")["goal"]["status"], "paused")
            free(d)
            self.assertEqual(rpc("goal", d, op="get")["goal"]["status"], "paused")
            self.assertEqual(rpc("goal", d, op="clear")["status"], "ok")
            free(d)
            takeover(d)
            print("draft free, independent writer OK", flush=True)
            a = rpc("start", prompt="LOCK_TEST_HOLD")["thread_id"]
            self.assertTrue(api.waiting.wait(15))
            self.assertTrue(locked(self.home, a))
            self.assertEqual(rpc("status", a)["run_state"], "running")
            self.assertEqual(rpc("probe")["writer_count"], 1)
            b = rpc("start", prompt="LOCK_TEST_NORMAL", sandbox="read-only", approval_policy="never")[
                "thread_id"
            ]
            print("normal release without status", free(b), flush=True)
            self.assertEqual(rpc("status", b)["response"], "LOCK-TEST-OK")
            self.assertTrue(locked(self.home, a))
            takeover(b)
            r = rpc("followup", b, prompt="LOCK_TEST_FOLLOW")
            print("followup release", free(b), flush=True)
            s = rpc("status", b)
            self.assertEqual(s["turn_count"], 2)
            self.assertEqual(s["turn_id"], r["turn_id"])
            self.assertEqual(s["turn_status"], "completed")
            self.assertTrue(locked(self.home, a))
            history = next((self.home / "sessions").glob("*/*/*/*" + b + ".jsonl"))
            with history.open() as f:
                meta = json.loads(next(f))["payload"]
            self.assertEqual(meta["originator"], "Codex Desktop")
            self.assertEqual(meta["cli_version"], probe["desktop_version"])
            self.assertEqual(meta["thread_source"], "user")
            self.assertEqual(meta["history_mode"], "paginated")
            self.assertEqual(meta["runtime_workspace_roots"], [str(root)])
            contexts = [
                json.loads(x)["payload"]
                for x in history.read_text().splitlines()
                if json.loads(x)["type"] == "turn_context"
            ]
            self.assertEqual(
                [(x["sandbox_policy"]["type"], x["approval_policy"]) for x in contexts],
                [("read-only", "never"), ("read-only", "never")],
            )
            takeover(b, delete=True)
            print("followup + independent delete OK; parallel writer still running", flush=True)
            rpc("stop", a)
            print("stop release", free(a), flush=True)
            api.resume.set()
            self.assertEqual(rpc("status", a)["turn_status"], "interrupted")
            takeover(a)
            failed = rpc("start", prompt="LOCK_TEST_FAIL")["thread_id"]
            print("failure release", free(failed), flush=True)
            self.assertEqual(rpc("status", failed)["turn_status"], "failed")
            takeover(failed)
            self.assertEqual(rpc("delete", d)["status"], "deleted")
            self.assertFalse(locked(self.home, d))
            self.assertEqual(rpc("archive", a)["status"], "archived")
            self.assertFalse(locked(self.home, a))
            until(lambda: rpc("probe")["writer_count"] == 0)
            print("archive + delete OK", flush=True)
        finally:
            api.resume.set()
            process.terminate()
            process.wait(timeout=7)


if __name__ == "__main__":
    unittest.main()
