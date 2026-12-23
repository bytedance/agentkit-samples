"""Local operation confirmations with atomic reservation and no retry of unknown outcomes."""

from contextlib import contextmanager
import getpass
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import tempfile
import time

from contracts import MessagingError


PREVIEW_TTL_SECONDS = 15 * 60
DUPLICATE_WINDOW_SECONDS = 60


def default_state_directory(environment):
    """Match the domestic Skill's private, per-user temporary state directory."""
    owner = hashlib.sha256(getpass.getuser().encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / ("byteplus-messaging-{}-{}".format(environment, owner))


class ConfirmationStore:
    """Store digests and public outcomes, never recipient lists, message bodies, or credentials."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / "confirmations.sqlite3"

    @contextmanager
    def _connection(self, *, outcome_unknown=False):
        connection = None
        try:
            self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
            info = self.directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or (os.name != "nt" and (
                    info.st_uid != os.getuid() or info.st_mode & 0o077)):
                raise OSError("unsafe state directory")
            try:
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(descriptor)
            except FileExistsError:
                pass
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or (os.name != "nt" and (
                    info.st_uid != os.getuid() or info.st_mode & 0o077)):
                raise OSError("unsafe state file")
            connection = sqlite3.connect(self.path, timeout=5, isolation_level=None)
            connection.row_factory = sqlite3.Row
            connection.execute(
                "CREATE TABLE IF NOT EXISTS operations ("
                "token TEXT PRIMARY KEY, scope TEXT NOT NULL, request_hash TEXT NOT NULL, "
                "view_hash TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL, "
                "updated REAL NOT NULL, summary TEXT NOT NULL, result TEXT)")
            yield connection
        except (OSError, sqlite3.Error) as exc:
            raise MessagingError("confirmation_store_unavailable", "Local confirmation storage is unavailable; submission has stopped.",
                                 outcome_unknown=outcome_unknown) from exc
        finally:
            if connection is not None:
                connection.close()

    def check(self):
        """Check a complete write transaction before the customer opens a write form."""
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            # Rewriting the same schema version exercises journal cleanup without fake operations.
            connection.execute("PRAGMA user_version={}".format(version))
            connection.commit()

    def _check_unresolved_action(self, connection, scope, action):
        if action is None:
            return
        rows = connection.execute(
            "SELECT summary FROM operations WHERE scope=? AND state IN ('pending','unknown')",
            (scope,)).fetchall()
        if any(json.loads(row["summary"]).get("action") == action for row in rows):
            raise MessagingError("submission_outcome_unknown", "This action has an unresolved outcome for the account.",
                                 outcome_unknown=True)

    def save(self, scope, request_hash, view_hash, summary, *, exclusive_action=None):
        now = time.time()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._check_unresolved_action(connection, scope, exclusive_action)
            active = connection.execute(
                "SELECT * FROM operations WHERE scope=? AND request_hash=? "
                "AND state IN ('pending','unknown') LIMIT 1", (scope, request_hash)).fetchone()
            if active:
                raise MessagingError("submission_outcome_unknown", "An equivalent operation has an unresolved outcome; do not prepare another submission.",
                                     outcome_unknown=True)
            recent = connection.execute(
                "SELECT * FROM operations WHERE scope=? AND request_hash=? "
                "AND state='accepted' AND updated>? ORDER BY updated DESC LIMIT 1",
                (scope, request_hash, now - DUPLICATE_WINDOW_SECONDS)).fetchone()
            if recent:
                connection.commit()
                return dict(recent)
            token = secrets.token_hex(16)
            connection.execute(
                "INSERT INTO operations (token,scope,request_hash,view_hash,state,created,updated,summary) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (token, scope, request_hash, view_hash, "prepared", now, now,
                 json.dumps(summary, ensure_ascii=False)))
            connection.commit()
        return self.get(token, scope, request_hash)

    def get(self, token, scope, request_hash):
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM operations WHERE token=? AND scope=? AND request_hash=?",
                (token, scope, request_hash)).fetchone()
        if row is None:
            raise MessagingError("preview_changed", "The confirmation, identity, or request has changed. Create a new preview.")
        return dict(row)

    def reserve(self, token, scope, request_hash, view_hash, *, exclusive_action=None):
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM operations WHERE token=? AND scope=? AND request_hash=?",
                (token, scope, request_hash)).fetchone()
            if row is None or row["view_hash"] != view_hash:
                raise MessagingError("preview_changed", "The resource, identity, or request has changed. Create a new preview.")
            if row["state"] == "accepted":
                connection.commit()
                return json.loads(row["result"])
            if row["state"] in {"pending", "unknown"}:
                raise MessagingError("submission_outcome_unknown", "This operation has an unresolved outcome and cannot be submitted again.",
                                     outcome_unknown=True)
            if row["state"] != "prepared":
                raise MessagingError("confirmation_not_active", "This confirmation was cancelled or completed. Prepare a new operation.")
            self._check_unresolved_action(connection, scope, exclusive_action)
            if time.time() - row["created"] > PREVIEW_TTL_SECONDS:
                raise MessagingError("confirmation_expired", "The preview has expired. Refresh the resources and create a new preview.")
            active = connection.execute(
                "SELECT token FROM operations WHERE scope=? AND request_hash=? AND token<>? "
                "AND state IN ('pending','unknown')", (scope, request_hash, token)).fetchone()
            if active:
                raise MessagingError("submission_outcome_unknown", "An equivalent operation has an unresolved outcome.", outcome_unknown=True)
            recent = connection.execute(
                "SELECT result,updated FROM operations WHERE scope=? AND request_hash=? AND token<>? "
                "AND state='accepted' AND (updated>? OR updated>=?) ORDER BY updated DESC LIMIT 1",
                (scope, request_hash, token, time.time() - DUPLICATE_WINDOW_SECONDS, row["created"])).fetchone()
            if recent:
                connection.execute("UPDATE operations SET state='accepted',result=?,updated=? WHERE token=?",
                                   (recent["result"], recent["updated"], token))
                connection.commit()
                self._remove_preview(token)
                return json.loads(recent["result"])
            connection.execute("UPDATE operations SET state='pending',updated=? WHERE token=?",
                               (time.time(), token))
            connection.commit()
        return None

    def finish(self, token, state, result):
        if state not in {"accepted", "rejected", "unknown"}:
            raise ValueError("invalid completion state")
        with self._connection(outcome_unknown=True) as connection:
            cursor = connection.execute(
                "UPDATE operations SET state=?,result=?,updated=? WHERE token=? AND state='pending'",
                (state, json.dumps(result, ensure_ascii=False), time.time(), token))
            if cursor.rowcount != 1:
                raise MessagingError("confirmation_state_unknown", "Local submission state is inconsistent. Check the original operation.",
                                     outcome_unknown=True)
        self._remove_preview(token)

    def cancel(self, token):
        with self._connection() as connection:
            cursor = connection.execute(
                "UPDATE operations SET state='cancelled',updated=? WHERE token=? AND state='prepared'",
                (time.time(), token))
            if cursor.rowcount != 1:
                raise MessagingError("confirmation_not_active", "This confirmation does not exist or has already been submitted; it cannot be cancelled as unsent.")
        self._remove_preview(token)
        return {"status": "cancelled", "confirmation": token}

    def note(self, token, result):
        """Persist a known remote task before another write in the same operation."""
        with self._connection(outcome_unknown=True) as connection:
            cursor = connection.execute(
                "UPDATE operations SET result=?,updated=? WHERE token=? AND state='pending'",
                (json.dumps(result, ensure_ascii=False), time.time(), token))
            if cursor.rowcount != 1:
                raise MessagingError("confirmation_state_unknown", "The known task could not be recorded locally.",
                                     outcome_unknown=True)

    def status(self, token, scope):
        self.preview_path(token)
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM operations WHERE token=? AND scope=?", (token, scope)).fetchone()
        if row is None:
            raise MessagingError("confirmation_not_found", "No confirmation belongs to this identity and environment.")
        return {
            "confirmation": token,
            "status": row["state"],
            "summary": json.loads(row["summary"]),
            "result": json.loads(row["result"]) if row["result"] else None,
        }

    def preview_path(self, token):
        if len(token) != 32 or any(ch not in "0123456789abcdef" for ch in token):
            raise MessagingError("invalid_confirmation", "The confirmation ID is invalid.")
        return self.directory / (token + ".html")

    def _remove_preview(self, token):
        try:
            self.preview_path(token).unlink(missing_ok=True)
        except OSError:
            # Cleanup failure must not change the persisted operation outcome.
            pass
