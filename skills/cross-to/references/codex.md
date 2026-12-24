# Target: Codex Desktop (`cross_to.py codex ...`)

Use `python3 <skill-dir>/scripts/cross_to.py codex`. It connects to a private local worker hosting the installed Codex Desktop app's bundled `codex app-server` (`~/.codex`), so every created thread is a persistent native Codex Desktop thread visible and controllable in Codex Desktop.

## Commands

- `probe`: verify the Desktop binary, engine version, home, and active writer count.
- `list [--limit N]`: list recent native Codex Desktop threads.
- `start --request UUID (--project NAME_OR_ID | --cwd REGISTERED_ROOT) [--title TITLE] [--background]`: create a native Codex Desktop thread and send the task read from stdin. Use `--draft --title TITLE` to create an empty named thread without invoking a model turn.
- `status --task UUID` (or `--thread UUID`): read thread state (`running` / `idle`), latest turn answer, and goal status.
- `followup --task UUID` (or `--thread UUID`): send a follow-up prompt read from stdin to the same native thread.
- `goal --task UUID --op get|set|pause|resume|clear [--objective TEXT]`: inspect or control continuous mode on the native thread.
- `stop --task UUID` (or `--thread UUID`): cancel pending window input or interrupt an active background turn.

## Dispatch Rules

- Default dispatch opens a persistent draft by ID in the Desktop window if needed. Desktop owns execution via its native queue (this may switch the visible chat).
- A queued receipt only acknowledges submission. Check `status --task UUID` for the matching completed turn. Never repeat an uncertain delivery. Cancel a pending submission with `stop --task UUID`; stop a running window turn in Desktop.
- Use `--background` only when requested for a dedicated `app-server`, including explicit `--goal OBJECTIVE`, model, or permission overrides. The background path releases writers when idle. Do not fall back automatically if Desktop is unavailable.
- Follow-ups by task keep the selected path. Use the registered Desktop project's workspace roots.
- Leave model, effort, sandbox, and approval unset to inherit the current Desktop configuration. Pass `--model`, `--effort`, `--sandbox`, or `--approval` only for explicit overrides.
- Use a title when requested; otherwise the draft uses a preview of the prompt. Forward user-supplied text verbatim on stdin, including line breaks.
