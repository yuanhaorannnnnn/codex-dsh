"""Local sidecar for the Antigravity App's ConversationService."""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socketserver
from urllib.parse import urlsplit
from uuid import UUID

ROOT = Path.home() / ".local/state/codex-antigravity-desktop"
SOCKET = ROOT / "desktop.sock"
APP = Path.home() / ".gemini/antigravity"
CONFIG = APP.parent / "config/config.json"
LIMIT = 1024 * 1024


def rpc(method, body):
    address = urlsplit("http://" + os.environ["ANTIGRAVITY_LS_ADDRESS"])
    if address.hostname not in ("127.0.0.1", "::1", "localhost") or not address.port:
        raise ValueError("Antigravity Desktop server must be on loopback.")
    http = HTTPConnection(address.hostname, address.port, timeout=12)
    try:
        http.request("POST", "/product.v1.ConversationService/" + method, json.dumps(body), {
            "Content-Type": "application/json", "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": os.environ["ANTIGRAVITY_CSRF_TOKEN"],
        })
        response = http.getresponse()
        data = response.read(LIMIT + 1)
        if response.status != 200:
            raise RuntimeError(f"Desktop {method} returned HTTP {response.status}.")
        if len(data) > LIMIT:
            raise RuntimeError("Desktop response exceeded 1 MiB.")
        return json.loads(data)
    finally:
        http.close()


def result_text(conversation, after):
    latest = after
    final = None
    path = APP / "brain" / conversation / ".system_generated/logs/transcript.jsonl"
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                index = event.get("step_index", -1)
                latest = max(index, latest)
                if index <= after:
                    continue
                final = None
                if (event.get("type") == "PLANNER_RESPONSE" and event.get("status") == "DONE"
                        and not event.get("tool_calls") and isinstance(event.get("content"), str)):
                    final = event["content"]
    except FileNotFoundError:
        pass
    return latest, final


def summarize(item):
    state = item.get("state", {})
    meta = item.get("metadata", {})
    return {
        "conversation_id": str(UUID(item["id"])),
        "title": item.get("annotations", {}).get("title") or state.get("summary"),
        "project_id": meta.get("projectId") or None,
        "run_state": state.get("runState", "RUN_STATE_UNSPECIFIED"),
    }


def included_quota_only():
    settings = json.loads(CONFIG.read_text(encoding="utf-8")).get("userSettings", {})
    return settings.get("useAiCredits") is False


def handle(request):
    action = request["action"]
    if action == "probe":
        rpc("ListConversations", {"pageSize": 1})
        return {"status": "available", "backend": "antigravity-desktop",
                "included_quota_only": included_quota_only()}
    if action == "recover":
        tag = str(UUID(request["tag"]))
        items = rpc("ListConversations", {"pageSize": 2, "tags": [tag],
                                         "includeArchived": True}).get("conversations", [])
        if len(items) != 1:
            return {"status": "unconfirmed"}
        return summarize(items[0])
    if action == "status":
        cid = str(UUID(request["conversation_id"]))
        data = rpc("GetConversation", {"conversationId": cid})
        item = summarize(data.get("conversation", data))
        if item["run_state"] == "RUN_STATE_IDLE":
            _, answer = result_text(cid, request.get("after", -1))
            if answer is not None:
                item["response"] = answer
        return item
    if action != "start":
        raise ValueError("Unsupported desktop action.")
    title = request["title"].strip()
    if not title or len(title) > 160:
        raise ValueError("Desktop title must be 1–160 characters.")
    prompt = request.get("prompt", "")
    body = {"title": title, "tags": [str(UUID(request["tag"]))]}
    if request.get("project_id"):
        body["projectId"] = request["project_id"]
    if request.get("model"):
        body["model"] = request["model"]
    if prompt:
        if not included_quota_only():
            raise ValueError("Desktop AI Credit Overages is enabled or unverified. Switch it to Never before dispatch.")
        body["prompt"] = [{"text": prompt}]
    return summarize(rpc("CreateConversation", body)["conversation"])


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(15)
        try:
            data = self.rfile.readline(LIMIT + 1)
            if len(data) > LIMIT:
                raise ValueError("Request exceeded 1 MiB.")
            response = handle(json.loads(data))
        except (KeyError, ValueError, RuntimeError, OSError) as error:
            response = {"status": "error", "error": str(error)}
        self.wfile.write((json.dumps(response, ensure_ascii=False) + "\n").encode())


def serve():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise RuntimeError("Desktop socket requires a private state directory.")
    if not os.getenv("ANTIGRAVITY_LS_ADDRESS") or not os.getenv("ANTIGRAVITY_CSRF_TOKEN"):
        raise RuntimeError("Start this sidecar through Antigravity Desktop.")
    SOCKET.unlink(missing_ok=True)
    with socketserver.UnixStreamServer(str(SOCKET), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    serve()
