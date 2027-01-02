"""The link tables, on the :class:`~waypoint.storage.Storage` connection and lock.

A key is hashed on the side it opens and stored plain on the side that sends it.
"""

import hashlib
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from pydantic import SecretStr

from waypoint.links.records import (
    Attempt,
    Incoming,
    Invite,
    Link,
    Outgoing,
    PendingEnd,
)

# Marks a link key apart from a sign-in token.
KEY_PREFIX = "wpl_"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS links (
    server_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    in_key_hash TEXT UNIQUE,
    in_read INTEGER,
    in_reopen INTEGER,
    in_since TEXT,
    in_used_at TEXT,
    out_address TEXT,
    out_key TEXT,
    out_read INTEGER,
    out_reopen INTEGER,
    out_since TEXT,
    out_used_at TEXT,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS link_invites (
    key_hash TEXT PRIMARY KEY,
    server_id TEXT NOT NULL,
    name TEXT NOT NULL,
    read INTEGER NOT NULL,
    reopen INTEGER NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS link_attempts (
    server_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    address TEXT NOT NULL,
    key TEXT NOT NULL,
    invite_hash TEXT,
    since TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS link_ends (
    server_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    address TEXT NOT NULL,
    key TEXT NOT NULL,
    ours INTEGER NOT NULL,
    theirs INTEGER NOT NULL,
    since TEXT NOT NULL,
    hidden INTEGER NOT NULL DEFAULT 0
);

-- Each message a link handed in: its outcome is NULL while the message is in hand.
CREATE TABLE IF NOT EXISTS link_messages (
    server_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    outcome TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (server_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_link_messages_created
    ON link_messages(server_id, created_at);

-- The hashes of keys this server ended, so their holder is told and forgets them.
CREATE TABLE IF NOT EXISTS link_ended_keys (
    key_hash TEXT PRIMARY KEY,
    server_id TEXT NOT NULL,
    ended_at TEXT NOT NULL
);
"""


def new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _at(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


class LinkStore:
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock) -> None:
        self._conn = conn
        self._lock = lock
        # How many ``transaction`` blocks are open, under the lock.
        self._depth = 0

    def init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Several writes that land together or not at all. Nothing inside may
        commit."""
        with self._lock:
            self._depth += 1
            try:
                yield
            except BaseException:
                if self._depth == 1:
                    self._conn.rollback()
                raise
            else:
                if self._depth == 1:
                    self._conn.commit()
            finally:
                self._depth -= 1

    # Links

    def get(self, server_id: str) -> Link | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM links WHERE server_id = ?", (server_id,)
            ).fetchone()
        return None if row is None else _link(row)

    def all(self) -> list[Link]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM links ORDER BY name, server_id"
            ).fetchall()
        return [_link(row) for row in rows]

    def by_incoming_hash(self, key_hash: str) -> Link | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM links WHERE in_key_hash = ?", (key_hash,)
            ).fetchone()
        return None if row is None else _link(row)

    def save(self, link: Link) -> None:
        """Insert or replace ``link``. Commits unless inside ``transaction``."""
        incoming, outgoing = link.incoming, link.outgoing
        with self._writing():
            self._conn.execute(
                "INSERT OR REPLACE INTO links (server_id, name, in_key_hash, in_read, "
                "in_reopen, in_since, in_used_at, out_address, out_key, out_read, "
                "out_reopen, out_since, out_used_at, ended_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    link.server_id,
                    link.name,
                    incoming.key_hash if incoming else None,
                    incoming.read if incoming else None,
                    incoming.reopen if incoming else None,
                    _iso(incoming.since) if incoming else None,
                    _iso(incoming.used_at) if incoming else None,
                    outgoing.address if outgoing else None,
                    outgoing.key.get_secret_value() if outgoing else None,
                    outgoing.read if outgoing else None,
                    outgoing.reopen if outgoing else None,
                    _iso(outgoing.since) if outgoing else None,
                    _iso(outgoing.used_at) if outgoing else None,
                    _iso(link.ended_at),
                ),
            )

    def rename(self, server_id: str, name: str) -> None:
        """Only the name, so that nothing else read earlier is written back."""
        with self._writing():
            self._conn.execute(
                "UPDATE links SET name = ? WHERE server_id = ?", (name, server_id)
            )

    def delete(self, server_id: str) -> None:
        with self._writing():
            self._conn.execute("DELETE FROM links WHERE server_id = ?", (server_id,))

    def used_incoming(self, server_id: str, at: datetime) -> None:
        with self._writing():
            self._conn.execute(
                "UPDATE links SET in_used_at = ? WHERE server_id = ?",
                (at.isoformat(), server_id),
            )

    def used_outgoing(self, server_id: str, at: datetime) -> None:
        with self._writing():
            self._conn.execute(
                "UPDATE links SET out_used_at = ? WHERE server_id = ?",
                (at.isoformat(), server_id),
            )

    # Keys this server ended

    def remember_ended_key(self, key_hash: str, server_id: str, at: datetime) -> None:
        with self._writing():
            self._conn.execute(
                "INSERT OR REPLACE INTO link_ended_keys (key_hash, server_id, ended_at) "
                "VALUES (?, ?, ?)",
                (key_hash, server_id, at.isoformat()),
            )

    def is_ended_key(self, key_hash: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM link_ended_keys WHERE key_hash = ?", (key_hash,)
            ).fetchone()
        return row is not None

    # Invites

    def add_invite(self, invite: Invite) -> None:
        with self._writing():
            self._conn.execute(
                "INSERT INTO link_invites (key_hash, server_id, name, read, reopen, "
                "expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    invite.key_hash,
                    invite.server_id,
                    invite.name,
                    invite.read,
                    invite.reopen,
                    invite.expires_at.isoformat(),
                ),
            )

    def invite(self, key_hash: str, now: datetime) -> Invite | None:
        """The invite for a key, unless it ran out. One a linking under way still
        counts on does not run out."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM link_invites WHERE key_hash = ? AND (expires_at > ? OR "
                "key_hash IN (SELECT invite_hash FROM link_attempts))",
                (key_hash, now.isoformat()),
            ).fetchone()
        if row is None:
            return None
        return Invite(
            key_hash=row["key_hash"],
            server_id=row["server_id"],
            name=row["name"],
            read=bool(row["read"]),
            reopen=bool(row["reopen"]),
            expires_at=datetime.fromisoformat(row["expires_at"]),
        )

    def delete_invite(self, key_hash: str) -> None:
        with self._writing():
            self._conn.execute(
                "DELETE FROM link_invites WHERE key_hash = ?", (key_hash,)
            )

    def delete_invites_for(self, server_id: str) -> None:
        with self._writing():
            self._conn.execute(
                "DELETE FROM link_invites WHERE server_id = ?", (server_id,)
            )

    def purge_invites(self, now: datetime) -> None:
        with self._writing():
            self._conn.execute(
                "DELETE FROM link_invites WHERE expires_at <= ? AND key_hash NOT IN "
                "(SELECT invite_hash FROM link_attempts WHERE invite_hash IS NOT NULL)",
                (now.isoformat(),),
            )

    # Attempts

    def save_attempt(self, attempt: Attempt) -> None:
        with self._writing():
            self._conn.execute(
                "INSERT OR REPLACE INTO link_attempts "
                "(server_id, name, address, key, invite_hash, since) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    attempt.server_id,
                    attempt.name,
                    attempt.address,
                    attempt.key.get_secret_value(),
                    attempt.invite_hash,
                    attempt.since.isoformat(),
                ),
            )

    def attempts(self) -> list[Attempt]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM link_attempts ORDER BY since"
            ).fetchall()
        return [_attempt(row) for row in rows]

    def attempt(self, server_id: str) -> Attempt | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM link_attempts WHERE server_id = ?", (server_id,)
            ).fetchone()
        return None if row is None else _attempt(row)

    def delete_attempt(self, server_id: str) -> None:
        with self._writing():
            self._conn.execute(
                "DELETE FROM link_attempts WHERE server_id = ?", (server_id,)
            )

    # Endings the other server has not heard

    def save_end(self, end: PendingEnd) -> None:
        with self._writing():
            self._conn.execute(
                "INSERT OR REPLACE INTO link_ends "
                "(server_id, name, address, key, ours, theirs, since) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    end.server_id,
                    end.name,
                    end.address,
                    end.key.get_secret_value(),
                    end.ours,
                    end.theirs,
                    end.since.isoformat(),
                ),
            )

    def ends(self) -> list[PendingEnd]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM link_ends ORDER BY since"
            ).fetchall()
        return [_end(row) for row in rows]

    def end(self, server_id: str) -> PendingEnd | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM link_ends WHERE server_id = ?", (server_id,)
            ).fetchone()
        return None if row is None else _end(row)

    def hide_end(self, server_id: str) -> None:
        """Off the list; the other server is still to be told."""
        with self._writing():
            self._conn.execute(
                "UPDATE link_ends SET hidden = 1 WHERE server_id = ?", (server_id,)
            )

    def delete_end(self, server_id: str) -> None:
        with self._writing():
            self._conn.execute(
                "DELETE FROM link_ends WHERE server_id = ?", (server_id,)
            )

    # Messages

    def message(self, server_id: str, message_id: str) -> tuple[str, str | None] | None:
        """The fingerprint and outcome of a message already taken in."""
        with self._lock:
            row = self._conn.execute(
                "SELECT fingerprint, outcome FROM link_messages "
                "WHERE server_id = ? AND message_id = ?",
                (server_id, message_id),
            ).fetchone()
        return None if row is None else (row["fingerprint"], row["outcome"])

    def reserve_message(
        self,
        server_id: str,
        message_id: str,
        fingerprint: str,
        now: datetime,
        forget_before: datetime,
    ) -> None:
        with self._writing():
            self._conn.execute(
                "DELETE FROM link_messages WHERE server_id = ? AND created_at < ?",
                (server_id, forget_before.isoformat()),
            )
            self._conn.execute(
                "INSERT INTO link_messages "
                "(server_id, message_id, fingerprint, created_at) VALUES (?, ?, ?, ?)",
                (server_id, message_id, fingerprint, now.isoformat()),
            )

    def release_message(self, server_id: str, message_id: str) -> None:
        """Forget a reserved message that reached nothing."""
        with self._writing():
            self._conn.execute(
                "DELETE FROM link_messages "
                "WHERE server_id = ? AND message_id = ? AND outcome IS NULL",
                (server_id, message_id),
            )

    def settle_message(self, server_id: str, message_id: str, outcome: str) -> None:
        """Keep the outcome of a reserved message. Commits unless inside
        ``transaction``."""
        with self._writing():
            self._conn.execute(
                "UPDATE link_messages SET outcome = ? "
                "WHERE server_id = ? AND message_id = ?",
                (outcome, server_id, message_id),
            )

    def messages_since(self, server_id: str, since: datetime) -> list[datetime]:
        """When each message of the link taken in after ``since`` came."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT created_at FROM link_messages "
                "WHERE server_id = ? AND created_at > ? ORDER BY created_at",
                (server_id, since.isoformat()),
            ).fetchall()
        return [datetime.fromisoformat(row["created_at"]) for row in rows]

    @contextmanager
    def _writing(self) -> Iterator[None]:
        """Commit a write, unless a ``transaction`` around it will."""
        with self.transaction():
            yield


def _link(row: sqlite3.Row) -> Link:
    incoming = outgoing = None
    if row["in_key_hash"] is not None:
        incoming = Incoming(
            key_hash=row["in_key_hash"],
            read=bool(row["in_read"]),
            reopen=bool(row["in_reopen"]),
            since=datetime.fromisoformat(row["in_since"]),
            used_at=_at(row["in_used_at"]),
        )
    if row["out_key"] is not None:
        outgoing = Outgoing(
            address=row["out_address"],
            key=SecretStr(row["out_key"]),
            read=bool(row["out_read"]),
            reopen=bool(row["out_reopen"]),
            since=datetime.fromisoformat(row["out_since"]),
            used_at=_at(row["out_used_at"]),
        )
    return Link(
        server_id=row["server_id"],
        name=row["name"],
        incoming=incoming,
        outgoing=outgoing,
        ended_at=_at(row["ended_at"]),
    )


def _attempt(row: sqlite3.Row) -> Attempt:
    return Attempt(
        server_id=row["server_id"],
        name=row["name"],
        address=row["address"],
        key=SecretStr(row["key"]),
        invite_hash=row["invite_hash"],
        since=datetime.fromisoformat(row["since"]),
    )


def _end(row: sqlite3.Row) -> PendingEnd:
    return PendingEnd(
        hidden=bool(row["hidden"]),
        server_id=row["server_id"],
        name=row["name"],
        address=row["address"],
        key=SecretStr(row["key"]),
        ours=bool(row["ours"]),
        theirs=bool(row["theirs"]),
        since=datetime.fromisoformat(row["since"]),
    )
