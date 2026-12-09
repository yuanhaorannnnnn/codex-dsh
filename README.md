```text
CODEX DSH █
LOCAL DELEGATION FOR CODEX

~~~

VERSION:  0.4.3
HOST:     DSH WEB (LOCAL SOCKET)
ACTIONS:  START / SEND / STATUS / STOP

~~~
```

**START HERE**

- [Setup & Host Bridge](GUIDE.md#setup--host-bridge) · verify local DSH Host connectivity with `probe`.
- [Delegation Commands](GUIDE.md#delegation-commands) · start a session, attach by ID, check status, or stop owned turns.
- [Boundaries & Tests](GUIDE.md#boundaries--tests) · check permission presets, Web links, and local unit tests.
- [Skill Specification](skills/dsh/SKILL.md) · full dispatch, receipt, and permission rules.

DSH keeps its native model settings and permissions. New sessions default to `read-only`; pass `--preset workspace-write` explicitly when workspace edits are authorized.
