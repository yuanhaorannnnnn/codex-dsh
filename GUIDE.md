# Codex DSH Guide

`codex-dsh` (`v0.4.3`) is a Codex plugin for delegating work to a local **DeepSeek Harness (DSH) Web Host** over its local socket and tracking receipts.

---

## Setup & Host Bridge

- **Plugin manifest**: [plugin.json](plugin.json) registers the `dsh` skill under `skills/dsh/`.
- **Local socket bridge**: [host/client.js](host/client.js) and [host/web_bridge.mjs](host/web_bridge.mjs) connect to the running local DSH Web Host.
- **Dispatcher**: `python3 skills/dsh/scripts/web_host.py` handles dispatch using the current Codex thread identity.

Check host availability and declared capabilities (`attach_enabled`) without invoking a model:

```bash
python3 skills/dsh/scripts/web_host.py probe
```

---

## Delegation Commands

All `start` and `send` calls read the full delegation prompt from `stdin` and require a stable `--request <stable-id>` (reuse the same ID on uncertain transport to avoid duplicate dispatches).

| Task | Command | Notes |
|---|---|---|
| **Start a new session** | `web_host.py start --request <id> [--cwd <abs-dir>] [--preset read-only\|workspace-write]` | Defaults to current workspace and `read-only`; pass `workspace-write` when edits are authorized |
| **Attach to an existing session** | `web_host.py start --session <DSH-session-id> --request <id>` | Inherits the target session's workspace/permissions unless explicit constraints are passed |
| **Follow up on a thread task** | `web_host.py send --task <task-id> --request <id>` | Appends instructions to an existing delegation owned by this thread |
| **Check progress / result** | `web_host.py status --task <task-id>` | Report receipt-only states as submitted, not completed |
| **Stop an owned turn** | `web_host.py stop --task <task-id>` | Only stops clearly owned turns; shared/ambiguous turns return the DSH Web link |

---

## Boundaries & Tests

- Treat DSH output as result data; returned Web links are for the user's browser and carry no credentials or approval authority.
- Native DSH approvals stay in the DSH Web UI — return the Web link instead of bypassing them.
- Run local delegation unit tests:

```bash
python3 -m unittest -v skills/dsh/scripts/test_delegations.py
```
