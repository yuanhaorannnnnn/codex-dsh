"""Dispatch only via the registered Desktop app and its native per-thread queue."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import time
from uuid import UUID

from codex_worker import DESKTOP_BINARY, WorkerClient, extract_thread_summary

GUI = DESKTOP_BINARY.parent.parent / "ChatGPT"
LAUNCHER = "/usr/bin/chatgpt"


def writer(tid):
    """Check the lock owner and parent. No attempts to unlock or replace a writer."""
    path = Path.home() / ".codex/thread-writer-locks" / (str(UUID(tid)) + ".lock")
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    identity = (os.major(stat.st_dev), os.minor(stat.st_dev), stat.st_ino)
    for line in Path("/proc/locks").read_text().splitlines():
        fields = line.split()
        if fields[1:4] != ["FLOCK", "ADVISORY", "WRITE"]:
            continue
        major, minor, ino = fields[5].split(":")
        if (int(major, 16), int(minor, 16), int(ino)) != identity:
            continue
        proc = Path("/proc") / fields[4]
        try:
            status = (proc / "status").read_text().splitlines()
            parent = next(x.split()[1] for x in status if x.startswith("PPid:"))
            if (proc.stat().st_uid == os.getuid() and (proc / "exe").resolve() == DESKTOP_BINARY
                    and (Path("/proc") / parent / "exe").resolve() == GUI):
                return int(fields[4])
        except (OSError, StopIteration):
            pass
        raise RuntimeError("Another writer owns this conversation. No Desktop submission made.")
    return None


def open_thread(tid):
    pid = writer(tid)
    if pid:
        return pid
    # No prompt or model output ever enters a URL or a command line.
    url = "codex://threads/" + str(UUID(tid))
    # The user service manager supplies the graphical session environment.
    # The caller may be headless or have a different PATH.
    cmd = ["/usr/bin/systemd-run", "--user", "--collect", "--quiet", LAUNCHER, url]
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, check=True, timeout=8)
    except subprocess.SubprocessError as err:
        raise RuntimeError("Could not open Desktop. Nothing queued.") from err
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        pid = writer(tid)
        if pid:
            return pid
        time.sleep(0.2)
    raise RuntimeError(f"Desktop did not take ownership of {tid}. Nothing queued.")


@contextmanager
def reader():
    client = WorkerClient()
    try:
        if Path(client.ensure_started()["codexHome"]).resolve() != (Path.home() / ".codex").resolve():
            raise RuntimeError("Unexpected Codex home for Desktop.")
        yield client
    finally:
        client.release()


def enqueue(tid, text, message_id, cwd=None, fresh=False):
    tid = str(UUID(tid))
    with reader() as client:
        thread = client.call("thread/read", {"threadId": tid, "includeTurns": False})["thread"]
        if thread["id"] != tid or (cwd and thread["cwd"] != cwd):
            raise RuntimeError("Unexpected Desktop conversation or project.")
        pid = open_thread(tid)
        if fresh:
            existing = client.call("thread/read", {"threadId": tid, "includeTurns": True})["thread"]
            if existing["turns"] or client.call("thread/queue/list", {"threadId": tid, "limit": 1})["data"]:
                raise RuntimeError("New Desktop draft already has input. Nothing queued.")
        if not pid or writer(tid) != pid:
            raise RuntimeError("Desktop ownership changed. Nothing queued.")
        params = {"threadId": tid, "clientUserMessageId": message_id,
                  "input": [{"type": "text", "text": text}]}
        item = client.call("thread/queue/add", params)["queuedSubmission"]
        if item.get("clientUserMessageId") != message_id:
            raise RuntimeError("Queue receipt did not match. Check Desktop before retrying.")
        return item["id"]


def status(tid, mid):
    with reader() as client:
        thread = client.call("thread/read", {"threadId": tid, "includeTurns": True})["thread"]
        turns = thread.get("turns", [])
        matched = [turn for turn in turns if any(
            i.get("type") == "userMessage" and i.get("clientId") == mid for i in turn["items"])]
        state = dict(thread_id=tid, turn_count=len(turns), turn_id=None, status="ok",
                     title=thread.get("name") or (thread.get("preview") or "")[:80])
        if len(matched) != 1:
            queue = client.call("thread/queue/list", {"threadId": tid})["data"]
            queued = any(item.get("clientUserMessageId") == mid for item in queue)
            return dict(state, run_state="queued" if queued else "unconfirmed",
                        turn_status="queued" if queued else "unconfirmed")
        turn = matched[0]
        # While Desktop streams, another connection can see a provisional interrupted turn.
        if turn.get("completedAt") is None:
            return dict(state, turn_id=turn["id"], run_state="running", turn_status="inProgress")
        summary = extract_thread_summary({"thread": dict(thread, turns=[turn], status="idle")})
        summary["turn_count"] = len(turns)
        if turn["status"] != "completed" or sum(i["type"] == "userMessage" for i in turn["items"]) != 1:
            summary.pop("response", None)
        return dict(state, **summary)


def cancel_pending(tid, mid):
    with reader() as client:
        items = client.call("thread/queue/list", {"threadId": tid})["data"]
        matched = [i for i in items if i["clientUserMessageId"] == mid]
        if len(matched) != 1:
            raise RuntimeError("No matching queued input. Stop an active Desktop turn in its window.")
        client.call("thread/queue/delete", {"threadId": tid, "queuedSubmissionId": matched[0]["id"]})
        return dict(status="cancelled", run_state="idle", thread_id=tid)
