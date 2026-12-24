"""Dispatch and track native Codex Desktop threads from Antigravity Desktop."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from uuid import UUID, uuid4

import desktop_window

from codex_worker import CODEX_SOCKET, ROOT

WORKER_SCRIPT = Path(__file__).resolve().with_name("codex_worker.py")
TASKS_ROOT = ROOT / "codex-tasks"
CODEX_GLOBAL_STATE = Path.home() / ".codex/.codex-global-state.json"


def identifier(value):
    return str(UUID(value))


def codex_registered_projects():
    """Return registered Codex Desktop projects from .codex-global-state.json."""
    if not CODEX_GLOBAL_STATE.exists():
        return []
    try:
        data = json.loads(CODEX_GLOBAL_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    projects = []
    for pid, info in (data.get("local-projects") or {}).items():
        roots = []
        for r in info.get("rootPaths") or []:
            # Preserve aliases as registered by Desktop; canonicalize only for matching.
            if isinstance(r, str) and Path(r).is_absolute():
                roots.append(r)
        projects.append({"id": pid, "name": info.get("name") or pid, "root_paths": roots})
    return projects


def resolve_workspace(cwd_path, *, project_hint=None, standalone=False):
    """Ensure every Codex Desktop thread lands inside a registered Desktop project root."""
    if standalone:
        return str(cwd_path), [str(cwd_path)]
    projects = codex_registered_projects()
    if not projects:
        return str(cwd_path), [str(cwd_path)]
    resolved = str(cwd_path.resolve())
    if project_hint:
        matches = [p for p in projects if project_hint in (p["id"], p["name"])]
        if len(matches) != 1:
            names = ", ".join(f"{p['name']} ({p['root_paths'][0] if p['root_paths'] else '?'})" for p in projects)
            raise ValueError(f"Unknown Codex Desktop project '{project_hint}'. Registered projects: {names}")
        roots = matches[0]["root_paths"]
        if not roots:
            raise ValueError(f"Codex Desktop project '{matches[0]['name']}' has no registered rootPaths.")
        return roots[0], roots

    matches = [p for p in projects if any(str(Path(r).resolve()) == resolved for r in p["root_paths"])]
    if len(matches) == 1:
        return resolved, matches[0]["root_paths"]
    if matches:
        raise ValueError("This root belongs to several Desktop projects. Specify --project.")

    summary = "; ".join(f"{p['name']}: {p['root_paths']}" for p in projects)
    raise ValueError(
        f"Refused to create an orphaned Codex Desktop thread at unregistered cwd '{resolved}'. "
        f"Pass --cwd as a registered Codex Desktop project root (or --project <name>) and use --add-dir for isolated worktrees. "
        f"Registered projects: {summary}. Use --standalone only if an ungrouped thread is explicitly intended."
    )


def validate_codex_project_cwd(cwd_path, *, project_hint=None, standalone=False):
    return resolve_workspace(cwd_path, project_hint=project_hint, standalone=standalone)[0]


def ensure_worker_running():
    if CODEX_SOCKET.exists():
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(2.0)
                s.connect(str(CODEX_SOCKET))
                return
        except OSError:
            pass
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_path = ROOT / "codex-bridge.log"
    with log_path.open("ab") as log_f:
        subprocess.Popen(
            [sys.executable, str(WORKER_SCRIPT)],
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=log_f,
            start_new_session=True,
        )
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        if CODEX_SOCKET.exists():
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(2.0)
                    s.connect(str(CODEX_SOCKET))
                    return
            except OSError:
                pass
        time.sleep(0.15)
    raise RuntimeError("Codex Desktop bridge worker failed to start; inspect ~/.local/state/codex-antigravity-desktop/codex-bridge.log.")


def call(action, timeout=35.0, **params):
    ensure_worker_running()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(CODEX_SOCKET))
            client.sendall((json.dumps({"action": action, **params}, ensure_ascii=False) + "\n").encode("utf-8"))
            with client.makefile("rb") as stream:
                line = stream.readline()
                if not line:
                    raise RuntimeError("Empty response from Codex Desktop bridge.")
                return json.loads(line.decode("utf-8"))
    except OSError as err:
        raise RuntimeError(f"Codex Desktop bridge unavailable: {err}") from None


def atomic(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def origin_bucket(env=None):
    """Resolve trusted caller session bucket for delegating to Codex Desktop.

    Preserves bare ANTIGRAVITY_CONVERSATION_ID for backward compatibility with existing
    task receipts, namespaces DSH callers as `dsh:<session_id>`, and rejects Codex self-delegation.
    """
    env = os.environ if env is None else env
    dsh_sid = (env.get("DSH_SESSION_ID") or "").strip()
    anti_cid = (env.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    codex_tid = (env.get("CODEX_THREAD_ID") or "").strip()
    if env.get("DSH_SHELL") == "1" and dsh_sid:
        origin = f"dsh:{dsh_sid}"
    elif env.get("ANTIGRAVITY_AGENT") == "1" and anti_cid:
        origin = anti_cid
    elif anti_cid:
        origin = anti_cid
    elif dsh_sid:
        origin = f"dsh:{dsh_sid}"
    elif codex_tid:
        raise ValueError("Refusing to delegate from Codex Desktop to Codex Desktop; use native subagents instead.")
    else:
        origin = "local-coordinator"
    return origin, TASKS_ROOT / hashlib.sha256(origin.encode("utf-8")).hexdigest()


def load_record(jobs, task_id):
    rec = jobs / (task_id + ".json")
    if not rec.exists():
        raise ValueError("Codex Desktop task receipt not found in this caller session.")
    return rec, json.loads(rec.read_text(encoding="utf-8"))


def send_window(record, data, text, mid, fresh=False):
    data.update(execution="desktop", message_id=mid, turn_id=None,
                queue_id=None, run_state="unconfirmed", turn_status="unconfirmed")
    if record:
        atomic(record, data)
    qid = desktop_window.enqueue(data["thread_id"], text, mid, data.get("cwd"), fresh)
    data.update(queue_id=qid, run_state="queued", turn_status="queued")
    if record:
        atomic(record, data)
    return {**data, "status": "created" if fresh else "sent"}


def read_status(tid, data):
    if data.get("message_id"):
        return desktop_window.status(tid, data["message_id"])
    return call("status", thread_id=tid)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("probe")
    ls = sub.add_parser("list")
    ls.add_argument("--limit", type=int, default=10)

    start = sub.add_parser("start")
    start.add_argument("--request", type=identifier, required=True)
    start.add_argument("--title", default="")
    start.add_argument("--cwd", default=str(Path.cwd()))
    start.add_argument("--project", help="Registered Codex Desktop project name or ID (resolves canonical project root cwd)")
    start.add_argument("--standalone", action="store_true", help="Explicitly allow an ungrouped thread outside registered Codex Desktop projects")
    start.add_argument("--background", action="store_true", help="Use a dedicated non-window app-server")
    start.add_argument("--model")
    start.add_argument("--effort", choices=["low", "medium", "high", "xhigh"])
    start.add_argument("--sandbox", choices=["read-only", "workspace-write", "danger-full-access"])
    start.add_argument("--approval", choices=["untrusted", "on-request", "never"])
    start.add_argument("--add-dir", action="append", default=[], help="Additional writable directory for workspace-write turns")
    start.add_argument("--goal", help="Optional continuous-mode objective (only when coordinator authorizes continuous mode)")
    start.add_argument("--draft", action="store_true", help="Create an empty Codex Desktop thread without starting a turn")

    st = sub.add_parser("status")
    st_grp = st.add_mutually_exclusive_group(required=True)
    st_grp.add_argument("--task", type=identifier)
    st_grp.add_argument("--thread", type=identifier)

    fu = sub.add_parser("followup")
    fu_grp = fu.add_mutually_exclusive_group(required=True)
    fu_grp.add_argument("--task", type=identifier)
    fu_grp.add_argument("--thread", type=identifier)
    fu.add_argument("--background", action="store_true")
    fu.add_argument("--model")
    fu.add_argument("--effort", choices=["low", "medium", "high", "xhigh"])

    gl = sub.add_parser("goal")
    gl_grp = gl.add_mutually_exclusive_group(required=True)
    gl_grp.add_argument("--task", type=identifier)
    gl_grp.add_argument("--thread", type=identifier)
    gl.add_argument("--op", required=True, choices=["get", "set", "pause", "resume", "clear"])
    gl.add_argument("--objective")

    sp = sub.add_parser("stop")
    sp_grp = sp.add_mutually_exclusive_group(required=True)
    sp_grp.add_argument("--task", type=identifier)
    sp_grp.add_argument("--thread", type=identifier)

    dl = sub.add_parser("delete")
    dl_grp = dl.add_mutually_exclusive_group(required=True)
    dl_grp.add_argument("--task", type=identifier)
    dl_grp.add_argument("--thread", type=identifier)

    ar = sub.add_parser("archive")
    ar_grp = ar.add_mutually_exclusive_group(required=True)
    ar_grp.add_argument("--task", type=identifier)
    ar_grp.add_argument("--thread", type=identifier)

    args = parser.parse_args()
    if args.action == "probe":
        return {**call("probe"), "default_execution": "desktop"}
    if args.action == "list":
        return call("list", limit=args.limit)

    origin, jobs = origin_bucket()
    os.umask(0o077)
    jobs.mkdir(parents=True, exist_ok=True, mode=0o700)

    if args.action == "start":
        task = args.request
        record = jobs / (task + ".json")
        with (jobs / (task + ".lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if (args.draft and not args.title.strip()) or len(args.title.strip()) > 160:
                raise ValueError("Codex thread title must be 1–160 characters.")
            raw_cwd = Path(args.cwd).resolve(strict=True)
            if not raw_cwd.is_dir():
                raise ValueError("Workspace must be an existing directory.")
            canonical_cwd, roots = resolve_workspace(
                raw_cwd, project_hint=args.project, standalone=args.standalone
            )
            cwd = Path(canonical_cwd).resolve(strict=True)
            prompt = "" if args.draft else sys.stdin.read(128 * 1024 + 1)
            if not args.draft and (not prompt.strip() or len(prompt.encode("utf-8")) > 128 * 1024):
                raise ValueError("Provide a nonempty UTF-8 prompt of at most 128 KiB on stdin.")
            if args.add_dir and args.sandbox is None:
                # Keep --add-dir scoped to writable roots, even on a full-access host.
                args.sandbox = "workspace-write"
            window = not (args.background or args.draft)
            if window and any((args.sandbox, args.approval, args.model, args.effort, args.goal, args.add_dir)):
                raise ValueError("Window dispatch uses Desktop settings. Explicit overrides require --background.")
            digest = hashlib.sha256(
                json.dumps(
                    [origin, str(cwd), args.title, args.model, args.effort, args.sandbox, args.approval, args.goal, prompt, args.background, args.add_dir],
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()
            if record.exists():
                old = json.loads(record.read_text(encoding="utf-8"))
                if old["fingerprint"] != digest:
                    raise ValueError("This request ID is already associated with different input.")
                if old.get("thread_id") and old.get("status") != "deleted":
                    live = read_status(old["thread_id"], old)
                    return {**old, **live}
                return old

            current = {
                "task_id": task,
                "ingress": "antigravity",
                "execution": "background" if args.background else "desktop",
                "origin_conversation_id": origin,
                "cwd": str(cwd),
                "title": args.title.strip(),
                "fingerprint": digest,
                "status": "unconfirmed",
            }
            atomic(record, current)
            sent = call(
                "start",
                title=args.title.strip() or (" ".join(prompt.split())[:80] if window else ""),
                cwd=str(cwd),
                workspace_roots=roots,
                model=args.model,
                effort=args.effort,
                sandbox=args.sandbox,
                approval_policy=args.approval,
                add_dirs=[str(Path(d).resolve(strict=True)) for d in (args.add_dir or [])],
                goal=args.goal,
                prompt="" if window else prompt,
            )
            if sent.get("thread_id"):
                current.update(
                    thread_id=sent["thread_id"],
                    turn_id=sent.get("turn_id"),
                    status="created",
                    run_state=sent.get("run_state"),
                )
                atomic(record, current)
                if window:
                    return send_window(record, current, prompt, task, fresh=True)
            return {**current, **sent}

    if getattr(args, "task", None):
        with (jobs / (args.task + ".lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return existing(args, jobs)
    return existing(args, jobs)


def existing(args, jobs):
    thread_id = args.thread
    rec_path = None
    rec_data = {}
    if getattr(args, "task", None):
        rec_path, rec_data = load_record(jobs, args.task)
        thread_id = rec_data.get("thread_id")
        if not thread_id or rec_data.get("status") == "deleted":
            return rec_data

    if args.action == "status":
        live = read_status(thread_id, rec_data)
        if rec_path:
            rec_data.update({k: v for k, v in live.items() if k in ("turn_id", "turn_status", "run_state", "title")})
            atomic(rec_path, rec_data)
        return {**rec_data, **live}

    if args.action == "followup":
        prompt = sys.stdin.read(128 * 1024 + 1)
        if not prompt.strip() or len(prompt.encode("utf-8")) > 128 * 1024:
            raise ValueError("Provide a nonempty UTF-8 follow-up prompt of at most 128 KiB on stdin.")
        if not args.background and (not rec_path or rec_data.get("execution") == "desktop"):
            if args.model or args.effort:
                raise ValueError("Select model and effort in Desktop or use --background.")
            rec_data["thread_id"] = thread_id
            return send_window(rec_path, rec_data, prompt, str(uuid4()))
        sent = call("followup", thread_id=thread_id, prompt=prompt, model=args.model, effort=args.effort)
        if rec_path and sent.get("turn_id"):
            rec_data.update(turn_id=sent["turn_id"], run_state="running", execution="background")
            rec_data.pop("message_id", None)
            rec_data.pop("queue_id", None)
            atomic(rec_path, rec_data)
        return {**rec_data, **sent}

    if args.action == "goal":
        return call("goal", thread_id=thread_id, op=args.op, objective=args.objective)

    if args.action == "stop":
        if not rec_path and desktop_window.writer(thread_id):
            raise RuntimeError("Use --task to cancel a queued input. Stop active Desktop turns in their window.")
        if rec_data.get("message_id"):
            stopped = desktop_window.cancel_pending(thread_id, rec_data["message_id"])
            rec_data.pop("message_id")
        else:
            stopped = call("stop", thread_id=thread_id, turn_id=rec_data.get("turn_id"))
        if rec_path:
            rec_data.update(run_state="idle", status=stopped.get("status", "interrupted"))
            atomic(rec_path, rec_data)
        return {**rec_data, **stopped}

    if args.action == "delete":
        deleted = call("delete", thread_id=thread_id)
        if rec_path:
            rec_data.update(run_state="deleted", status="deleted")
            atomic(rec_path, rec_data)
        return {**rec_data, **deleted}

    if args.action == "archive":
        archived = call("archive", thread_id=thread_id)
        if rec_path:
            rec_data.update(run_state="archived", status="archived")
            atomic(rec_path, rec_data)
        return {**rec_data, **archived}

    raise ValueError("Unsupported action.")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        result = main()
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        result = {"status": "error", "error": str(error)}
    print(json.dumps({k: v for k, v in result.items() if k != "fingerprint"}, ensure_ascii=False))
    sys.exit(result.get("status") == "error")
