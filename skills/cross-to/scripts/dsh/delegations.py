"""Durable identifiers for delegated work, not a second execution state machine.

Use a connection to a database in the plugin's private state directory. The
adapter must derive owner from trusted host/thread metadata, not from a prompt.
"""
from contextlib import closing
from dataclasses import dataclass
import json
from sqlite3 import Connection
from uuid import uuid4


@dataclass(frozen=True)
class Delegation:
    task_id: str
    workspace: str
    preset: str
    session_id: str | None
    attached: bool = False
    review: dict | None = None
    request_id: str | None = None


class Delegations:
    def __init__(self, db: Connection):
        self.db = db
        with closing(db.execute('''CREATE TABLE IF NOT EXISTS delegation (
            owner TEXT NOT NULL,
            request_id TEXT NOT NULL,
            task_id TEXT PRIMARY KEY NOT NULL,
            workspace TEXT NOT NULL,
            preset TEXT NOT NULL,
            session_id TEXT UNIQUE,
            fingerprint TEXT,
            UNIQUE(owner, request_id)
        )''')):
            pass

        # Multiple explicit handoffs may target one native conversation. Keep
        # those routes separate from the unique bindings for bridge-created sessions.
        db.execute('''CREATE TABLE IF NOT EXISTS attached_target (
            task_id TEXT PRIMARY KEY NOT NULL REFERENCES delegation(task_id),
            session_id TEXT NOT NULL
        )''').close()
        db.execute('''CREATE TABLE IF NOT EXISTS review_selection (
            task_id TEXT PRIMARY KEY NOT NULL REFERENCES delegation(task_id),
            selection TEXT NOT NULL
        )''').close()

    def begin(self, owner: str, request_id: str, workspace: str, preset: str,
              fingerprint: str | None = None, target_session: str | None = None,
              *, preset_is_default: bool = False, review: dict | None = None) -> tuple[Delegation, bool]:
        """Commit before calling DSH. Only the caller given True may submit.

        An existing unbound record means submission is uncertain. Reconcile it
        with the original request ID instead of attempting another submission.
        """
        if not all((owner, request_id, workspace, preset)):
            raise ValueError('Missing delegation identity or scope')
        with self.db:
            with closing(self.db.execute('''INSERT INTO delegation
                (owner, request_id, task_id, workspace, preset, fingerprint) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner, request_id) DO NOTHING''',
                (owner, request_id, uuid4().hex, workspace, preset, fingerprint))) as inserted:
                is_new = inserted.rowcount == 1
            with closing(self.db.execute('''SELECT task_id, fingerprint
                FROM delegation WHERE owner = ? AND request_id = ?''', (owner, request_id))) as rows:
                task_id, saved_fingerprint = rows.fetchone()
            if is_new and target_session is not None:
                self.db.execute('INSERT INTO attached_target VALUES (?, ?)',
                                (task_id, target_session)).close()
            if is_new and review is not None:
                self.db.execute('INSERT INTO review_selection VALUES (?, ?)',
                                (task_id, json.dumps(review))).close()
            record = self.get(owner, task_id)
            if (record.session_id if record.attached else None) != target_session:
                raise ValueError('Request ID cannot change target session')
            if (record.workspace != workspace or (not preset_is_default and record.preset != preset)
                    or record.review != review):
                raise ValueError('Request ID cannot change delegation scope')
            if saved_fingerprint != fingerprint:
                raise ValueError('Request ID cannot change delegation prompt')
            return record, is_new

    def get(self, owner: str, task_id: str) -> Delegation:
        with closing(self.db.execute('''SELECT d.task_id, d.workspace, d.preset,
            COALESCE(a.session_id, d.session_id), a.task_id IS NOT NULL, r.selection, d.request_id
            FROM delegation d LEFT JOIN attached_target a ON a.task_id = d.task_id
            LEFT JOIN review_selection r ON r.task_id = d.task_id
            WHERE d.owner = ? AND d.task_id = ?''', (owner, task_id))) as rows:
            row = rows.fetchone()
        if row is None:
            raise LookupError('Unknown delegation')
        return Delegation(*row[:5], json.loads(row[5]) if row[5] else None, row[6])

    def by_request(self, owner: str, request_id: str) -> Delegation:
        with closing(self.db.execute('SELECT task_id FROM delegation WHERE owner = ? AND request_id = ?',
                                     (owner, request_id))) as rows:
            row = rows.fetchone()
        if row is None:
            raise LookupError('Unknown delegation')
        return self.get(owner, row[0])

    def bind(self, owner: str, task_id: str, session_id: str) -> None:
        """Record a session confirmed by DSH. A binding cannot be reassigned."""
        if not session_id:
            raise ValueError('Missing DSH session ID')
        with self.db:
            with closing(self.db.execute('''UPDATE delegation SET session_id = ?
                WHERE owner = ? AND task_id = ? AND (session_id IS NULL OR session_id = ?)''',
                (session_id, owner, task_id, session_id))) as updated:
                if updated.rowcount != 1:
                    raise LookupError('Unknown delegation or conflicting session')
