"""API keys: generated once, shown once, stored only as a SHA-256 hash in `platform.api_keys`.

A key is `mrh_` + 43 random URL-safe characters (256 bits), so a plain SHA-256 is enough: there is nothing to
guess, unlike a password. A key may be limited to some projects (`projects`); `None` allows all projects.
"""

import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg import sql

KEY_PREFIX = "mrh_"
NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
TABLE = sql.SQL("platform.api_keys")


@dataclass(frozen=True)
class ApiKey:
    """A valid (not revoked) key: its name and the projects it may read (`None` = all)."""

    name: str
    projects: tuple[str, ...] | None

    def allows(self, project: str) -> bool:
        return self.projects is None or project in self.projects


@dataclass(frozen=True)
class KeyRecord:
    """A row of `platform.api_keys`, without the hash (for `api-key list`)."""

    name: str
    projects: tuple[str, ...] | None
    created_at: datetime
    revoked_at: datetime | None


def hash_key(key: str) -> str:
    """Hex SHA-256 of a key, as stored in the database."""
    return hashlib.sha256(key.encode()).hexdigest()


def generate_key() -> str:
    """A new random key."""
    return KEY_PREFIX + secrets.token_urlsafe(32)


def check_name(name: str) -> str:
    if not NAME_PATTERN.match(name):
        raise ValueError(f"key name '{name}': letters, digits, '.', '_' and '-' only (at most 64)")
    return name


def create_key(conn: psycopg.Connection, name: str, projects: list[str] | None) -> str:
    """Store a new key and return it (the only time it is visible).

    Raises:
        ValueError: invalid name, or a key with this name exists (revoked keys keep their name).
    """
    key = generate_key()
    try:
        conn.execute(
            sql.SQL("INSERT INTO {} (name, key_hash, projects) VALUES (%s, %s, %s)").format(TABLE),
            (check_name(name), hash_key(key), projects or None),
        )
    except psycopg.errors.UniqueViolation as error:
        raise ValueError(f"a key named '{name}' exists already") from error
    return key


def list_keys(conn: psycopg.Connection) -> list[KeyRecord]:
    rows = conn.execute(
        sql.SQL("SELECT name, projects, created_at, revoked_at FROM {} ORDER BY name").format(TABLE)
    ).fetchall()
    return [KeyRecord(name, tuple(projects) if projects else None, created, revoked)
            for name, projects, created, revoked in rows]  # fmt: skip


def revoke_key(conn: psycopg.Connection, name: str) -> bool:
    """Revoke a key; False when no active key has this name."""
    cur = conn.execute(
        sql.SQL("UPDATE {} SET revoked_at = now() WHERE name = %s AND revoked_at IS NULL").format(TABLE), (name,)
    )
    return cur.rowcount == 1
