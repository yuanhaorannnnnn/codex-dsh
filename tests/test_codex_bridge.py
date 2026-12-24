"""Unit tests for the Antigravity Desktop -> Codex Desktop bridge."""
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/cross-to/scripts/codex"
sys.path.insert(0, str(SCRIPTS))

import codex_bridge  # noqa: E402
import codex_worker  # noqa: E402


class FakeAppServer:
    def __init__(self):
        self.calls = []
        self._active_turns = {}
        self.goal = None

    def ensure_started(self):
        return {"codexHome": "/tmp/fake-codex", "userAgent": "test/0.3.0"}

    def call(self, method, params, timeout=30.0):
        self.calls.append((method, params))
        if method == "config/read":
            return {"config": {"sandbox_mode": "danger-full-access"}}
        if method == "thread/start":
            return {"thread": {"id": "11111111-1111-4111-8111-111111111111"}}
        if method == "thread/name/set":
            return {}
        if method == "thread/goal/set":
            self.goal = {
                "threadId": params["threadId"],
                "objective": params.get("objective") or (self.goal or {}).get("objective", ""),
                "status": params.get("status", "active"),
            }
            return {"goal": self.goal}
        if method == "thread/goal/get":
            return {"goal": self.goal}
        if method == "thread/goal/clear":
            self.goal = None
            return {"cleared": True}
        if method == "thread/resume":
            return {"thread": {"id": params["threadId"]}}
        if method == "turn/start":
            return {"turn": {"id": "turn-001", "status": "inProgress"}}
        if method == "turn/interrupt":
            return {}
        if method == "thread/read":
            return {
                "thread": {
                    "id": params["threadId"],
                    "name": "Test Thread",
                    "cwd": "/tmp",
                    "status": {"type": "idle"},
                    "turns": [
                        {
                            "id": "turn-001",
                            "status": "completed",
                            "items": [{"type": "agentMessage", "text": "DESKTOP-BIDIR-OK"}],
                        }
                    ],
                }
            }
        if method == "thread/list":
            return {"data": [{"id": "11111111-1111-4111-8111-111111111111", "name": "Test Thread", "cwd": "/tmp"}]}
        raise AssertionError(f"Unexpected RPC {method}")


class TestCodexBridge(unittest.TestCase):
    def test_desktop_defaults_and_verbatim_prompt(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            extra = root / "other"
            extra.mkdir()
            project = {"id": "p", "name": "个人", "root_paths": [td, str(extra)]}
            task = "31222222-2222-4222-8222-222222222222"
            argv = ["bridge", "start", "--request", task, "--project", "个人", "--background"]
            prompt = "第一行  \n第二行\n"
            fake = FakeAppServer()
            ctrl = codex_worker.BridgeController(fake)
            def dispatch(action, **kw):
                return ctrl.handle(dict(action=action, **kw))
            with mock.patch.object(codex_bridge, "TASKS_ROOT", root / "tasks"), \
                 mock.patch.object(codex_bridge, "codex_registered_projects", return_value=[project]), \
                 mock.patch.object(codex_bridge, "call", side_effect=dispatch), \
                 mock.patch.object(sys, "argv", argv), mock.patch.object(sys, "stdin", io.StringIO(prompt)):
                codex_bridge.main()
            self.assertEqual([x[0] for x in fake.calls], ["config/read", "thread/start", "turn/start"])
            self.assertEqual(fake.calls[1][1], dict(cwd=td, runtimeWorkspaceRoots=[td, str(extra)],
                permissions=":danger-full-access", threadSource="user", historyMode="paginated", ephemeral=False))
            self.assertEqual(fake.calls[2][1]["input"], [{"type": "text", "text": prompt}])
            self.assertNotIn("model", fake.calls[2][1])
            self.assertEqual(fake.calls[2][1]["cyberAccessProgram"], "standard")
            self.assertNotIn("effort", fake.calls[2][1])

    def test_project_alias_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            alias = root / "文档"
            dest = root / "Documents"
            dest.mkdir()
            alias.symlink_to(dest)
            reg = root / "state.json"
            reg.write_text('{"local-projects":{"p":{"rootPaths":["%s","%s"]}}}' % (root, alias))
            with mock.patch.object(codex_bridge, "CODEX_GLOBAL_STATE", reg):
                self.assertEqual(codex_bridge.resolve_workspace(dest), (str(dest), [td, str(alias)]))

    def test_restricted_default_not_overridden(self):
        for cfg in ({"sandbox_mode": "read-only"}, {"default_permissions": "custom", "sandbox_mode": "danger-full-access"}):
            fake = FakeAppServer()
            original = fake.call
            fake.call = lambda method, args: {"config": cfg} if method == "config/read" else original(method, args)
            codex_worker.BridgeController(fake).handle({"action": "start", "cwd": "/tmp", "prompt": "Hello"})
            self.assertNotIn("permissions", fake.calls[0][1])
            self.assertNotIn("sandbox", fake.calls[0][1])

    def test_no_cli_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(codex_worker, "DESKTOP_BINARY", Path(td) / "absent"):
                with self.assertRaisesRegex(RuntimeError, "Desktop executable"):
                    codex_worker.find_codex_binary()

    def test_upgrade_refreshes_only_reader(self):
        with tempfile.TemporaryDirectory() as td:
            engine = Path(td) / "engine"
            engine.touch()
            old = mock.Mock(codex_bin=str(engine), binary_stat=engine.stat())
            replacement = Path(td) / "upgraded"
            replacement.touch()
            replacement.replace(engine)
            new = mock.Mock(codex_bin=str(engine), version="new", binary_stat=engine.stat())
            new.ensure_started.return_value = {}
            ctrl = codex_worker.SessionController(old, factory=lambda: new)
            writer = mock.Mock()
            ctrl.writers["busy"] = writer
            probe = ctrl.handle({"action": "probe"})
            self.assertEqual(probe["desktop_version"], "new")
            self.assertEqual(probe["writer_count"], 1)
            old.release.assert_called_once()
            writer.release.assert_not_called()

    def test_window_dispatch_once_and_queue_status(self):
        with tempfile.TemporaryDirectory() as td:
            tid = "11111111-1111-4111-8111-111111111111"
            request = "22222222-2222-4222-8222-222222222222"
            argv = ["bridge", "start", "--request", request, "--cwd", td, "--standalone"]
            body = "原文\n还有第二行"
            with mock.patch.object(codex_bridge, "TASKS_ROOT", Path(td) / "tasks"), \
                 mock.patch.object(codex_bridge, "call", return_value={"thread_id": tid}) as draft, \
                 mock.patch.object(codex_bridge.desktop_window, "enqueue", return_value="q") as send, \
                 mock.patch.object(codex_bridge.desktop_window, "status", return_value={"run_state": "queued"}), \
                 mock.patch.object(sys, "argv", argv):
                for _ in range(2):
                    with mock.patch.object(sys, "stdin", io.StringIO(body)):
                        result = codex_bridge.main()
                        self.assertEqual(result["run_state"], "queued")
                draft.assert_called_once()
                self.assertEqual(draft.call_args.kwargs["prompt"], "")
                send.assert_called_once_with(tid, body, request, td, True)

    def test_queue_never_falls_back_if_owner_changes(self):
        window = codex_bridge.desktop_window
        tid = "11111111-1111-4111-8111-111111111111"
        with mock.patch.object(window, "reader") as reader, \
             mock.patch.object(window, "open_thread", return_value=1), \
             mock.patch.object(window, "writer", return_value=2):
            rpc = reader.return_value.__enter__.return_value.call
            rpc.return_value = {"thread": {"id": tid}}
            with self.assertRaisesRegex(RuntimeError, "ownership"):
                window.enqueue(tid, "Hello", "request")
            self.assertEqual([c.args[0] for c in rpc.call_args_list], ["thread/read"])

    def test_status_matches_own_turn_only(self):
        window = codex_bridge.desktop_window
        with mock.patch.object(window, "reader") as reader:
            rpc = reader.return_value.__enter__.return_value.call
            my_turn = {"id": "a", "completedAt": None, "status": "interrupted", "items": [
                {"type": "userMessage", "clientId": "req"}, {"type": "agentMessage", "text": "mine"}]}
            other = {"id": "b", "completedAt": 1, "status": "completed", "items": [
                {"type": "userMessage", "clientId": "another"}, {"type": "agentMessage", "text": "another"}]}
            rpc.return_value = {"thread": {"id": "thread", "turns": [my_turn, other]}}
            self.assertEqual(window.status("thread", "req")["run_state"], "running")
            my_turn.update(completedAt=2, status="completed")
            self.assertEqual(window.status("thread", "req")["response"], "mine")

    def test_controller_lifecycle(self):
        fake = FakeAppServer()
        ctrl = codex_worker.BridgeController(fake)
        with tempfile.TemporaryDirectory() as td:
            p = ctrl.handle({"action": "probe"})
            self.assertEqual(p["status"], "available")
            self.assertEqual(p["backend"], "codex-desktop-app-server")

            started = ctrl.handle({
                "action": "start",
                "title": "Roadworld A1",
                "cwd": td,
                "model": "gpt-6.3-astra",
                "effort": "high",
                "sandbox": "workspace-write",
                "goal": "Ship A1 cleanly",
                "prompt": "Hello Astra",
            })
            self.assertEqual(started["status"], "created")
            self.assertEqual(started["thread_id"], "11111111-1111-4111-8111-111111111111")
            self.assertEqual(started["run_state"], "running")
            self.assertEqual(started["goal"]["status"], "active")

            st = ctrl.handle({"action": "status", "thread_id": started["thread_id"]})
            self.assertEqual(st["response"], "DESKTOP-BIDIR-OK")
            self.assertEqual(st["run_state"], "idle")

            paused = ctrl.handle({"action": "goal", "thread_id": started["thread_id"], "op": "pause"})
            self.assertEqual(paused["goal"]["status"], "paused")

            fu = ctrl.handle({"action": "followup", "thread_id": started["thread_id"], "prompt": "Next check"})
            self.assertEqual(fu["status"], "sent")

            stopped = ctrl.handle({"action": "stop", "thread_id": started["thread_id"]})
            self.assertEqual(stopped["status"], "interrupted")

            cleared = ctrl.handle({"action": "goal", "thread_id": started["thread_id"], "op": "clear"})
            self.assertTrue(cleared["cleared"])

    def test_validation_rejects_bad_inputs(self):
        ctrl = codex_worker.BridgeController(FakeAppServer())
        with self.assertRaises(ValueError):
            ctrl.handle({"action": "start", "title": "", "cwd": "/tmp"})
        with self.assertRaises(ValueError):
            ctrl.handle({"action": "start", "title": "x", "cwd": "/tmp", "sandbox": "invalid"})
        with self.assertRaises(ValueError):
            ctrl.handle({"action": "followup", "thread_id": "11111111-1111-4111-8111-111111111111", "prompt": "  "})

    def test_idempotency_conflict_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            tasks_dir = Path(td) / "codex-tasks"
            req_id = "22222222-2222-4222-8222-222222222222"
            with mock.patch.object(codex_bridge, "TASKS_ROOT", tasks_dir), \
                 mock.patch.object(codex_bridge, "call") as m_call:
                m_call.return_value = {"status": "created", "thread_id": "11111111-1111-4111-8111-111111111111", "run_state": "idle"}
                with mock.patch.object(sys, "argv", ["codex_bridge.py", "start", "--request", req_id, "--title", "T1", "--cwd", td, "--standalone", "--draft"]):
                    r1 = codex_bridge.main()
                    self.assertEqual(r1["thread_id"], "11111111-1111-4111-8111-111111111111")

                # Reusing same UUID with different title must fail
                with mock.patch.object(sys, "argv", ["codex_bridge.py", "start", "--request", req_id, "--title", "DIFFERENT", "--cwd", td, "--standalone", "--draft"]):
                    with self.assertRaises(ValueError):
                        codex_bridge.main()

    def test_unregistered_project_cwd_rejected_without_standalone(self):
        with tempfile.TemporaryDirectory() as td:
            reg_root = Path(td) / "registered-proj"
            worktree = Path(td) / "road-world-model/.worktrees/feature-x"
            reg_root.mkdir(parents=True)
            worktree.mkdir(parents=True)
            fake_projects = [{"id": "p-1", "name": "个人", "root_paths": [str(reg_root.resolve())]}]
            with mock.patch.object(codex_bridge, "codex_registered_projects", return_value=fake_projects):
                # Worktree outside registered rootPaths must be rejected
                with self.assertRaises(ValueError):
                    codex_bridge.validate_codex_project_cwd(worktree)
                # Registered root passes
                self.assertEqual(codex_bridge.validate_codex_project_cwd(reg_root), str(reg_root.resolve()))
                # --project resolves canonical project root
                self.assertEqual(
                    codex_bridge.validate_codex_project_cwd(worktree, project_hint="个人"),
                    str(reg_root.resolve()),
                )
                # Explicit --standalone allowed
                self.assertEqual(codex_bridge.validate_codex_project_cwd(worktree, standalone=True), str(worktree))


if __name__ == "__main__":
    unittest.main()
