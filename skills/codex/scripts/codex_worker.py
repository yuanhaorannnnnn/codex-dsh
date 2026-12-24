"""Persistent local bridge hosting official `codex app-server` for Antigravity Desktop -> Codex Desktop."""
import fcntl
import weakref
import json
import os
from pathlib import Path
import queue
import socketserver
import subprocess
import sys
import threading
from uuid import UUID

ROOT = Path.home() / ".local/state/codex-antigravity-desktop"
CODEX_SOCKET = ROOT / "codex-bridge.sock"
PID_FILE = ROOT / "codex-bridge.pid"
LIMIT = 2 * 1024 * 1024


DESKTOP_BINARY = Path("/usr/lib/chatgpt/resources/codex")


def find_codex_binary():
    override = os.environ.get("CROSS_TO_CODEX_BINARY", "").strip()
    candidate = Path(override).expanduser() if override else DESKTOP_BINARY
    if not candidate.is_file() or not os.access(candidate, os.X_OK):
        raise RuntimeError(f"Codex Desktop executable missing or not executable: {candidate}")
    return str(candidate)


def desktop_version(binary):
    try:
        output = subprocess.check_output(
            [binary, "--version"], text=True, timeout=5, stderr=subprocess.PIPE
        ).strip()
    except subprocess.SubprocessError as err:
        raise RuntimeError(f"Cannot read Codex Desktop engine version from {binary}") from err
    if not output.startswith("codex-cli ") or len(output.split()) != 2:
        raise RuntimeError("Unable to identify the installed Codex Desktop engine version.")
    return output.split()[1]


class AppServerClient:
    """Thread-safe JSON-RPC v2 client over official `codex app-server` stdio transport."""

    def __init__(self, codex_bin=None):
        self.codex_bin = codex_bin or find_codex_binary()
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending = {}
        self._next_id = 1
        self._proc = None
        self._reader = None
        self._server_info = None
        self._active_turns = {}  # thread_id -> latest turn_id / status

    def ensure_started(self):
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._server_info
            self._start_locked()
            return self._server_info

    def _start_locked(self):
        self.binary_stat = os.stat(self.codex_bin)
        self.version = desktop_version(self.codex_bin)
        self._pending.clear()
        self._proc = subprocess.Popen(
            [self.codex_bin, "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        res = self._call_raw(
            "initialize",
            {
                "clientInfo": {"name": "Codex Desktop", "title": "Antigravity · Codex Desktop", "version": self.version},
                "capabilities": {"experimentalApi": True},
            },
            timeout=15.0,
        )
        self._send_raw({"method": "initialized", "params": {}})
        self._server_info = res

    def _send_raw(self, payload):
        with self._write_lock:
            if self._proc is None or self._proc.poll() is not None or self._proc.stdin is None:
                raise RuntimeError("codex app-server process is not running.")
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()

    def _read_loop(self):
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        try:
            for raw in proc.stdout:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if "id" in msg and ("result" in msg or "error" in msg):
                    req_id = msg["id"]
                    q = self._pending.pop(req_id, None)
                    if q is not None:
                        q.put(msg)
                elif "method" in msg:
                    self._handle_notification(msg)
        finally:
            for req_id in list(self._pending.keys()):
                q = self._pending.pop(req_id, None)
                if q is not None:
                    q.put({"error": {"message": "codex app-server closed unexpectedly"}})

    def _handle_notification(self, msg):
        method = msg.get("method", "")
        params = msg.get("params") or {}
        tid = params.get("threadId")
        if not tid:
            return
        if method == "turn/started":
            turn = params.get("turn") or {}
            self._active_turns[tid] = {"turn_id": turn.get("id"), "status": "running"}
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            self._active_turns[tid] = {
                "turn_id": turn.get("id"),
                "status": turn.get("status") or "completed",
            }
        elif method == "thread/status/changed":
            st = params.get("status")
            if isinstance(st, dict):
                st = st.get("type") or str(st)
            if tid in self._active_turns:
                self._active_turns[tid]["thread_status"] = st

    def _call_raw(self, method, params, timeout=30.0):
        req_id = self._next_id
        self._next_id += 1
        q = queue.Queue(maxsize=1)
        self._pending[req_id] = q
        try:
            self._send_raw({"id": req_id, "method": method, "params": params})
            reply = q.get(timeout=timeout)
        except queue.Empty:
            self._pending.pop(req_id, None)
            raise RuntimeError(f"codex app-server timeout on {method}")
        if "error" in reply and reply["error"] is not None:
            err = reply["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise RuntimeError(f"codex app-server error on {method}: {msg}")
        return reply.get("result")

    def call(self, method, params, timeout=30.0):
        self.ensure_started()
        return self._call_raw(method, params, timeout=timeout)

    def close(self):
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
            self._proc = None


def extract_thread_summary(read_result, active_hint=None):
    thread = read_result.get("thread") if isinstance(read_result, dict) else None
    if not isinstance(thread, dict):
        thread = read_result if isinstance(read_result, dict) else {}
    turns = thread.get("turns") or []
    latest_turn = turns[-1] if turns else {}
    turn_id = latest_turn.get("id") or (active_hint or {}).get("turn_id")
    turn_status = latest_turn.get("status") or (active_hint or {}).get("status") or "unknown"
    thread_status = thread.get("status")
    if isinstance(thread_status, dict):
        thread_status = thread_status.get("type") or str(thread_status)

    answer = None
    for item in reversed(latest_turn.get("items") or []):
        itype = item.get("type")
        if itype in ("agentMessage", "assistantMessage", "agent_message"):
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                answer = text
                break
            content = item.get("content")
            if isinstance(content, list):
                parts = [c.get("text", "") for c in content if isinstance(c, dict) and isinstance(c.get("text"), str)]
                joined = "\n".join(p for p in parts if p.strip())
                if joined:
                    answer = joined
                    break

    is_running = str(turn_status).lower() in ("inprogress", "in_progress", "running") or str(thread_status).lower() == "active"
    out = {
        "thread_id": thread.get("id"),
        "title": thread.get("name") or thread.get("preview") or None,
        "cwd": thread.get("cwd"),
        "turn_count": len(turns),
        "turn_id": turn_id,
        "turn_status": turn_status,
        "run_state": "running" if is_running else "idle",
    }
    if answer is not None:
        out["response"] = answer
    return out


class BridgeController:
    def __init__(self, client):
        self.client = client

    def handle(self, req):
        action = req.get("action")
        if action == "probe":
            info = self.client.ensure_started()
            return {
                "status": "available",
                "backend": "codex-desktop-app-server",
                "codex_home": (info or {}).get("codexHome"),
                "user_agent": (info or {}).get("userAgent"),
                "pid": os.getpid(),
                "desktop_binary": getattr(self.client, "codex_bin", None),
                "desktop_version": getattr(self.client, "version", None),
            }

        if action == "list":
            limit = int(req.get("limit", 10))
            res = self.client.call("thread/list", {"limit": max(1, min(limit, 50))})
            items = []
            for t in (res or {}).get("data") or []:
                items.append({
                    "thread_id": t.get("id"),
                    "title": t.get("name") or (t.get("preview") or "")[:80],
                    "cwd": t.get("cwd"),
                    "updated_at": t.get("updatedAt"),
                })
            return {"status": "ok", "threads": items}

        if action == "start":
            title = str(req.get("title") or "").strip()
            if len(title) > 160 or (not title and not str(req.get("prompt") or "").strip()):
                raise ValueError("Codex thread title must be 1–160 characters.")
            cwd = str(Path(req["cwd"]).resolve(strict=True))
            if not Path(cwd).is_dir():
                raise ValueError("Workspace cwd must be an existing directory.")
            sandbox = req.get("sandbox")
            if sandbox is not None and sandbox not in ("read-only", "workspace-write", "danger-full-access"):
                raise ValueError("Unsupported sandbox mode.")
            approval = req.get("approval_policy")
            if approval is not None and approval not in ("untrusted", "on-request", "never"):
                raise ValueError("Unsupported approval policy.")

            start_params = {
                "cwd": cwd,
                "ephemeral": False,
                "threadSource": "user",
                "historyMode": "paginated",
                "runtimeWorkspaceRoots": req.get("workspace_roots") or [cwd],
            }
            # Omit unset overrides so app-server resolves the current project profile.
            if sandbox:
                start_params["sandbox"] = sandbox
            else:
                # Only name the full-access profile when the effective project
                # configuration already selects it. Respect custom profiles and
                # let the server enforce all managed restrictions.
                cfg = self.client.call("config/read", {"cwd": cwd, "includeLayers": False})["config"]
                if not cfg.get("default_permissions") and cfg.get("sandbox_mode") == "danger-full-access":
                    start_params["permissions"] = ":danger-full-access"
            if approval:
                start_params["approvalPolicy"] = approval
            if req.get("model"):
                start_params["model"] = req["model"]
            started = self.client.call("thread/start", start_params)
            thread = (started or {}).get("thread") or {}
            thread_id = thread.get("id")
            if not thread_id:
                raise RuntimeError("Codex app-server did not return a thread id.")

            if title:
                self.client.call("thread/name/set", {"threadId": thread_id, "name": title})

            if not req.get("prompt") and started.get("model"):
                # An empty rollout alone does not preserve the resolved profile
                # across unsubscribe/resume. Commit it before handing off to Desktop.
                settings = {"threadId": thread_id, "model": started["model"]}
                if start_params.get("permissions"):
                    settings["permissions"] = start_params["permissions"]
                effort = req.get("effort") or started.get("reasoningEffort")
                if effort:
                    settings["effort"] = effort
                self.client.call("thread/settings/update", settings)

            goal_info = None
            if req.get("goal"):
                g_res = self.client.call(
                    "thread/goal/set",
                    {
                        "threadId": thread_id,
                        "objective": str(req["goal"]),
                        "status": "active",
                        "origin": "user",
                    },
                )
                goal_info = (g_res or {}).get("goal")

            turn_id = None
            prompt = str(req.get("prompt") or "")
            if prompt.strip():
                turn_params = {
                    "threadId": thread_id,
                    "input": [{"type": "text", "text": prompt}],
                    "cyberAccessProgram": "standard",
                    "cwd": cwd,
                }
                if req.get("model"):
                    turn_params["model"] = req["model"]
                if req.get("effort"):
                    turn_params["effort"] = req["effort"]
                add_dirs = [str(Path(d).resolve(strict=True)) for d in (req.get("add_dirs") or [])]
                if add_dirs and sandbox == "workspace-write":
                    roots = list(dict.fromkeys([cwd, *add_dirs]))
                    turn_params["sandboxPolicy"] = {"type": "workspaceWrite", "writableRoots": roots}
                t_res = self.client.call("turn/start", turn_params)
                turn = (t_res or {}).get("turn") or {}
                turn_id = turn.get("id")
                self.client._active_turns[thread_id] = {"turn_id": turn_id, "status": "running"}

            return {
                "status": "created",
                "thread_id": thread_id,
                "title": title,
                "cwd": cwd,
                "turn_id": turn_id,
                "run_state": "running" if turn_id else "idle",
                "goal": goal_info,
            }

        if action == "status":
            thread_id = str(UUID(req["thread_id"]))
            read_res = self.client.call("thread/read", {"threadId": thread_id, "includeTurns": True})
            summary = extract_thread_summary(read_res, self.client._active_turns.get(thread_id))
            try:
                g_res = self.client.call("thread/goal/get", {"threadId": thread_id})
                if (g_res or {}).get("goal"):
                    summary["goal"] = g_res["goal"]
            except RuntimeError:
                pass
            return {"status": "ok", **summary}

        if action == "followup":
            thread_id = str(UUID(req["thread_id"]))
            prompt = str(req.get("prompt") or "")
            if not prompt.strip():
                raise ValueError("Follow-up prompt cannot be empty.")
            self.client.call("thread/resume", {"threadId": thread_id})
            turn_params = {
                "threadId": thread_id,
                "input": [{"type": "text", "text": prompt}],
                "cyberAccessProgram": "standard",
            }
            if req.get("model"):
                turn_params["model"] = req["model"]
            if req.get("effort"):
                turn_params["effort"] = req["effort"]
            t_res = self.client.call("turn/start", turn_params)
            turn = (t_res or {}).get("turn") or {}
            turn_id = turn.get("id")
            self.client._active_turns[thread_id] = {"turn_id": turn_id, "status": "running"}
            return {"status": "sent", "thread_id": thread_id, "turn_id": turn_id, "run_state": "running"}

        if action == "goal":
            thread_id = str(UUID(req["thread_id"]))
            op = req.get("op")
            if op == "clear":
                res = self.client.call("thread/goal/clear", {"threadId": thread_id, "origin": "user"})
                return {"status": "ok", "thread_id": thread_id, "cleared": bool((res or {}).get("cleared"))}
            if op == "get":
                res = self.client.call("thread/goal/get", {"threadId": thread_id})
                return {"status": "ok", "thread_id": thread_id, "goal": (res or {}).get("goal")}
            if op in ("set", "pause", "resume"):
                params = {"threadId": thread_id, "origin": "user"}
                if op == "set":
                    obj = str(req.get("objective") or "").strip()
                    if not obj:
                        raise ValueError("Goal objective is required for set.")
                    params["objective"] = obj
                    params["status"] = "active"
                elif op == "pause":
                    params["status"] = "paused"
                else:
                    params["status"] = "active"
                res = self.client.call("thread/goal/set", params)
                return {"status": "ok", "thread_id": thread_id, "goal": (res or {}).get("goal")}
            raise ValueError("Unsupported goal op.")

        if action == "stop":
            thread_id = str(UUID(req["thread_id"]))
            turn_id = req.get("turn_id")
            if not turn_id:
                hint = self.client._active_turns.get(thread_id) or {}
                turn_id = hint.get("turn_id")
            if not turn_id:
                read_res = self.client.call("thread/read", {"threadId": thread_id, "includeTurns": True})
                summary = extract_thread_summary(read_res)
                turn_id = summary.get("turn_id")
            if not turn_id:
                return {"status": "idle", "thread_id": thread_id}
            self.client.call("turn/interrupt", {"threadId": thread_id, "turnId": turn_id})
            self.client._active_turns[thread_id] = {"turn_id": turn_id, "status": "interrupted"}
            return {"status": "interrupted", "thread_id": thread_id, "turn_id": turn_id}

        if action == "delete":
            thread_id = str(UUID(req["thread_id"]))
            try:
                self.handle({"action": "stop", "thread_id": thread_id})
            except RuntimeError:
                pass
            self.client.call("thread/delete", {"threadId": thread_id})
            self.client._active_turns.pop(thread_id, None)
            return {"status": "deleted", "thread_id": thread_id}

        if action == "archive":
            thread_id = str(UUID(req["thread_id"]))
            self.client.call("thread/archive", {"threadId": thread_id})
            return {"status": "archived", "thread_id": thread_id}

        raise ValueError(f"Unsupported codex bridge action: {action}")


class WorkerClient(AppServerClient):
    """One app-server per active writer. The reader never performs a blocking RPC."""

    def __init__(self):
        super().__init__()
        self.changed = threading.Event()

    def _read_loop(self):
        # Leaving stderr unread can block the server before its completion event.
        proc = self._proc

        def drain():
            for _ in iter(lambda: proc.stderr.buffer.read1(65536), b""):
                pass

        self._stderr_reader = threading.Thread(target=drain, daemon=True)
        self._stderr_reader.start()
        try:
            super()._read_loop()
        finally:
            self.changed.set()

    def _handle_notification(self, msg):
        super()._handle_notification(msg)
        if msg.get("method") in ("turn/completed", "thread/status/changed", "thread/goal/updated"):
            self.changed.set()

    def release(self, thread_id=None):
        """Close only our transport. Unsubscribe alone has an idle grace period."""
        proc = self._proc
        if proc is None:
            return
        if thread_id and proc.poll() is None:
            try:
                self._call_raw("thread/unsubscribe", {"threadId": thread_id}, timeout=2)
            except (OSError, RuntimeError):
                pass
        try:
            proc.stdin.close()
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            self.close()
            proc.wait(timeout=3)
        finally:
            self.changed.set()
            for pipe, reader in (
                (proc.stdout, self._reader),
                (proc.stderr, getattr(self, "_stderr_reader", None)),
            ):
                if reader:
                    reader.join(timeout=1)
                if not reader or not reader.is_alive():
                    pipe.close()


class SessionController:
    """Keep the socket persistent, never the writer of a finished conversation."""

    def __init__(self, reader, factory=WorkerClient):
        self.reader = BridgeController(reader)
        self.reader_lock = threading.Lock()
        self.factory = factory
        self.writers = {}
        self.guard = threading.Lock()
        self.locks = weakref.WeakValueDictionary()

    def _read(self, req):
        # Refresh an idle reader after a Desktop upgrade. Never restart a writer.
        with self.reader_lock:
            current = self.reader.client
            st = os.stat(current.codex_bin)
            if not os.path.samestat(st, current.binary_stat) or st.st_mtime_ns != current.binary_stat.st_mtime_ns:
                new = self.factory()
                try:
                    new.ensure_started()
                except Exception:
                    new.release()
                    raise
                self.reader = BridgeController(new)
                current.release()
            return self.reader.handle(req)

    def _lock(self, tid):
        with self.guard:
            return self.locks.setdefault(tid, threading.RLock())

    def _release(self, tid, client):
        # Called under the per-thread lock. A stale watcher cannot close a
        # replacement writer after a follow-up has acquired the same thread.
        if self.writers.get(tid) is client:
            del self.writers[tid]
            client.release(tid)

    def _finished(self, tid, client):
        if client._proc.poll() is not None:
            return True
        # Check authoritative state on the owning connection. Another server
        # reading the rollout while it streams can report 'interrupted'.
        params = {"threadId": tid, "includeTurns": False}
        thread = client.call("thread/read", params, timeout=5)["thread"]
        status = thread.get("status", {})
        if isinstance(status, dict):
            status = status.get("type")
        if status == "active":
            return False
        if status not in ("idle", "systemError", "notLoaded"):
            return False
        hint = client._active_turns.get(tid, {})
        if hint.get("status") in ("running", "inProgress"):
            # Lost or reordered turn/completed. Never close on a stale idle
            # notification while the most recent turn is still running.
            latest = client.call("thread/turns/list", {"threadId": tid, "limit": 1}, timeout=5)["data"]
            if not latest or latest[0]["id"] != hint["turn_id"]:
                return False
            if latest[0].get("completedAt") is None or latest[0]["status"] not in (
                "completed",
                "failed",
                "interrupted",
            ):
                # In particular "interrupted" without completedAt can be the
                # on-disk view of a turn which has not emitted turn/started yet.
                return False
            hint["status"] = latest[0]["status"]
        if hint.get("status") in ("interrupted", "failed") or status != "idle":
            return True
        goal = client.call("thread/goal/get", {"threadId": tid}, timeout=5).get("goal")
        if goal and goal.get("status") == "active":
            return False
        # Native queues can start a new turn between read and unsubscribe.
        pending = client.call("thread/queue/list", {"threadId": tid, "limit": 1}, timeout=5)
        return not pending["data"] and client._active_turns.get(tid, {}) == hint

    def _watch(self, tid, client):
        # Completion must not depend on a client polling status.
        while True:
            client.changed.wait(3)
            client.changed.clear()
            with self._lock(tid):
                if self.writers.get(tid) is not client:
                    return
                try:
                    if self._finished(tid, client):
                        self._release(tid, client)
                        return
                except (KeyError, OSError, RuntimeError) as err:
                    print("Deferred bridge release:", type(err).__name__, file=sys.stderr, flush=True)

    def _track(self, tid, client):
        self.writers[tid] = client
        threading.Thread(target=self._watch, args=(tid, client), daemon=True).start()

    def handle(self, req):
        action = req.get("action")
        if action in ("probe", "list"):
            result = self._read(req)
            if action == "probe":
                result.update(writer_lifecycle="per-session", writer_count=len(self.writers))
            return result
        if action == "start":
            client = self.factory()
            try:
                result = BridgeController(client).handle(req)
            except Exception:
                client.release()
                raise
            tid = result["thread_id"]
            with self._lock(tid):
                if result.get("turn_id"):
                    self._track(tid, client)
                else:
                    client.release(tid)
            return result

        tid = str(UUID(req["thread_id"]))
        with self._lock(tid):
            client = self.writers.get(tid)
            if client and client._proc.poll() is not None:
                self._release(tid, client)
                client = None
            mutate_goal = action == "goal" and req.get("op") != "get"
            if client is None and action in ("status", "stop", "goal") and not mutate_goal:
                if action == "stop":
                    return {"status": "idle", "thread_id": tid}
                return self._read(req)
            fresh = client is None
            if fresh:
                client = self.factory()
            try:
                if fresh and mutate_goal:
                    client.call("thread/resume", {"threadId": tid})
                result = BridgeController(client).handle(req)
            except Exception:
                if fresh:
                    client.release()
                raise
            if action in ("archive", "delete"):
                if fresh:
                    client.release()
                else:
                    self._release(tid, client)
            else:
                if fresh:
                    self._track(tid, client)
                if action == "status" and result.get("run_state") == "idle":
                    try:
                        if self._finished(tid, client):
                            self._release(tid, client)
                        elif client._active_turns.get(tid, {}).get("status") == "running":
                            result.update(run_state="running", turn_status="inProgress")
                            result.pop("response", None)
                    except (KeyError, OSError, RuntimeError):
                        client.changed.set()
                if mutate_goal or action == "stop":
                    client.changed.set()
            return result

    def close(self):
        for tid, client in list(self.writers.items()):
            with self._lock(tid):
                self._release(tid, client)
        self.reader.client.release()


def make_handler(controller):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.request.settimeout(35)
            try:
                raw = self.rfile.readline(LIMIT + 1)
                if len(raw) > LIMIT:
                    raise ValueError("Request exceeded 2 MiB.")
                if not raw:
                    return
                response = controller.handle(json.loads(raw.decode("utf-8")))
            except (KeyError, ValueError, RuntimeError, OSError) as err:
                response = {"status": "error", "error": str(err)}
            self.wfile.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))

    return Handler


class ThreadedUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def serve():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise RuntimeError("Codex desktop bridge requires a private 0700 state directory.")
    # Concurrent first requests must never orphan an older socket owner.
    pid_file = PID_FILE.open("a+", encoding="utf-8")
    try:
        fcntl.flock(pid_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        pid_file.close()
        return
    CODEX_SOCKET.unlink(missing_ok=True)
    pid_file.truncate(0)
    pid_file.write(f"{os.getpid()}\n")
    pid_file.flush()
    client = WorkerClient()
    client.ensure_started()
    controller = SessionController(client)
    try:
        with ThreadedUnixServer(str(CODEX_SOCKET), make_handler(controller)) as server:
            server.serve_forever()
    finally:
        controller.close()
        CODEX_SOCKET.unlink(missing_ok=True)
        pid_file.close()


if __name__ == "__main__":
    serve()
