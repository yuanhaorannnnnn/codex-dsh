"""Dispatch and track tasks in the Antigravity desktop app."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
from uuid import UUID

from desktop import ROOT, SOCKET


def identifier(value):
    return str(UUID(value))


def call(action, **params):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(17)
            client.connect(str(SOCKET))
            client.sendall((json.dumps({"action": action, **params}) + "\n").encode())
            with client.makefile("rb") as stream:
                return json.loads(stream.readline())
    except (FileNotFoundError, ConnectionRefusedError):
        raise ValueError("Antigravity Desktop connection is unavailable. Open Antigravity Desktop.") from None


def atomic(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def project_for(cwd):
    def strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from strings(item)
        elif isinstance(value, list):
            for item in value:
                yield from strings(item)

    projects = Path.home() / ".gemini/config/projects"
    matches = []
    available = []
    for file in sorted(projects.glob("*.json")):
        spec = json.loads(file.read_text(encoding="utf-8"))
        res = list(strings(spec.get("projectResources", [])))
        available.append(f"{spec.get('name') or spec['id']} ({spec['id']})")
        if {str(cwd), cwd.as_uri()}.intersection(res):
            matches.append(spec["id"])
    if len(matches) != 1:
        listed = "; ".join(available) if available else "none found"
        raise ValueError(
            f"Refused to create an ungrouped Antigravity Desktop conversation for '{cwd}'. "
            f"Specify a registered project directory, pass --project-id, or pass --standalone explicitly. "
            f"Registered Antigravity projects: {listed}."
        )
    return matches[0]


def status(path):
    current = json.loads(path.read_text(encoding="utf-8"))
    cid = current.get("conversation_id")
    if not cid:
        found = call("recover", tag=current["task_id"])
        if not found.get("conversation_id"):
            return {**current, **found}
        current.update(found)
        atomic(path, current)
        cid = current["conversation_id"]
    found = call("status", conversation_id=cid)
    return {**current, **found}


def resolve_owner(env=None):
    """Resolve trusted caller session ID for delegating to Antigravity Desktop.

    Preserves bare CODEX_THREAD_ID for backward compatibility with existing task records,
    namespaces DSH callers as `dsh:<session_id>`, and rejects Antigravity self-delegation.
    """
    env = os.environ if env is None else env
    dsh_sid = (env.get("DSH_SESSION_ID") or "").strip()
    codex_tid = (env.get("CODEX_THREAD_ID") or "").strip()
    anti_cid = (env.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    if env.get("DSH_SHELL") == "1" and dsh_sid:
        return f"dsh:{dsh_sid}"
    if env.get("ANTIGRAVITY_AGENT") == "1" and anti_cid and not codex_tid:
        raise ValueError("Refusing to delegate from Antigravity to Antigravity; use native subagents instead.")
    if codex_tid:
        return codex_tid
    if dsh_sid:
        return f"dsh:{dsh_sid}"
    if anti_cid:
        raise ValueError("Refusing to delegate from Antigravity to Antigravity; use native subagents instead.")
    raise ValueError("Run from a supported caller chat with CODEX_THREAD_ID or DSH_SESSION_ID set.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("probe")
    start = sub.add_parser("start")
    start.add_argument("--request", type=identifier, required=True)
    start.add_argument("--title", required=True)
    start.add_argument("--cwd", default=str(Path.cwd()))
    start.add_argument("--model")
    start.add_argument("--draft", action="store_true", help="Create an empty desktop conversation")
    mode = start.add_mutually_exclusive_group()
    mode.add_argument("--project-id", type=identifier)
    mode.add_argument("--standalone", action="store_true")
    sub.add_parser("status").add_argument("--task", type=identifier, required=True)
    args = parser.parse_args()
    if args.action == "probe":
        return call("probe")
    owner = resolve_owner()
    jobs = ROOT / "tasks" / hashlib.sha256(owner.encode()).hexdigest()
    jobs.mkdir(parents=True, exist_ok=True, mode=0o700)
    task = args.request if args.action == "start" else args.task
    record = jobs / (task + ".json")
    with (jobs / (task + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == "status":
            if not record.exists():
                raise ValueError("Desktop task not found in this caller session.")
            return status(record)
        if not args.title.strip() or len(args.title.strip()) > 160:
            raise ValueError("Desktop title must be 1–160 characters.")
        cwd = Path(args.cwd).resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError("Workspace must be a directory.")
        project = None if args.standalone else (args.project_id or project_for(cwd))
        prompt = "" if args.draft else sys.stdin.read(128 * 1024 + 1)
        if not args.draft and (not prompt.strip() or len(prompt.encode()) > 128 * 1024):
            raise ValueError("Provide a nonempty UTF-8 prompt of at most 128 KiB on stdin.")
        digest = hashlib.sha256(json.dumps(
            [str(cwd), project, args.title, args.model, prompt], ensure_ascii=False
        ).encode()).hexdigest()
        if record.exists():
            old = json.loads(record.read_text(encoding="utf-8"))
            if old["fingerprint"] != digest:
                raise ValueError("This request ID is already associated with different input.")
            return status(record)
        available = call("probe")
        if available.get("status") != "available":
            return available
        if prompt and not available.get("included_quota_only"):
            raise ValueError("Desktop AI Credit Overages is enabled or unverified. Set it to Never to send a prompt.")
        current = {"task_id": task, "cwd": str(cwd), "fingerprint": digest, "status": "unconfirmed"}
        atomic(record, current)
        sent = call("start", title=args.title, prompt=prompt, project_id=project, model=args.model, tag=task)
        if sent.get("conversation_id"):
            current.update(sent, status="created")
            atomic(record, current)
        return {**current, **sent}


if __name__ == "__main__":
    os.umask(0o077)
    try:
        result = main()
    except (OSError, ValueError, KeyError) as error:
        result = {"status": "error", "error": str(error)}
    print(json.dumps({key: value for key, value in result.items() if key != "fingerprint"},
                     ensure_ascii=False))
    sys.exit(result.get("status") == "error")
