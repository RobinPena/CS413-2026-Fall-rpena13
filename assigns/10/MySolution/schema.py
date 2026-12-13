"""The database schema and its migrations.

    migrate(connection) -> int      the schema version the database now has

MIGRATIONS[n] turns a version-n database into version n + 1. The version is
SQLite's `PRAGMA user_version`, which a new file starts at 0. Each migration
runs in one transaction together with its version bump, so a database is
always at exactly one version: an interrupted migration leaves the previous
version, never half of the next one. A database whose version is newer than
this code knows is refused rather than guessed at.

Every table is STRICT, so a value of the wrong type is an error instead of
being stored as something else. Every record belongs to exactly one account:
programs and collections carry `owner_id`, and cases belong to their
collection. Names are unique per owner, case IDs and names per collection.
`seq` is each row's creation order, which list pages follow: SQLite assigns
max(seq) + 1 to a new row and never renumbers an INTEGER PRIMARY KEY, even in
VACUUM.

Sessions and list snapshots are not stored here. They live only in the
server process (DESIGN.md), so a restart or a backup can never revive them.
"""
from __future__ import annotations

import sqlite3

SCHEMA_V1 = """
CREATE TABLE accounts (
    seq           INTEGER PRIMARY KEY,
    id            TEXT NOT NULL UNIQUE,
    username      TEXT NOT NULL,
    username_key  TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
) STRICT;

CREATE TABLE programs (
    seq         INTEGER PRIMARY KEY,
    id          TEXT NOT NULL UNIQUE,
    owner_id    TEXT NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    source      TEXT NOT NULL,
    description TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    revision    INTEGER NOT NULL CHECK (revision >= 1),
    UNIQUE (owner_id, name)
) STRICT;

CREATE TABLE collections (
    seq         INTEGER PRIMARY KEY,
    id          TEXT NOT NULL UNIQUE,
    owner_id    TEXT NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    description TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    revision    INTEGER NOT NULL CHECK (revision >= 1),
    UNIQUE (owner_id, name)
) STRICT;

CREATE TABLE cases (
    collection_id     TEXT NOT NULL REFERENCES collections (id) ON DELETE CASCADE,
    position          INTEGER NOT NULL CHECK (position >= 0),
    id                TEXT NOT NULL,
    name              TEXT NOT NULL,
    source            TEXT NOT NULL,
    expected_kind     TEXT NOT NULL,
    expected_value    TEXT,
    expected_category TEXT,
    description       TEXT NOT NULL,
    PRIMARY KEY (collection_id, position),
    UNIQUE (collection_id, id),
    UNIQUE (collection_id, name),
    CHECK ((expected_kind = 'value' AND expected_value IS NOT NULL AND expected_category IS NULL)
        OR (expected_kind = 'error' AND expected_value IS NULL
            AND expected_category IN ('syntax', 'type')))
) STRICT, WITHOUT ROWID;

CREATE INDEX programs_by_owner ON programs (owner_id, seq);
CREATE INDEX collections_by_owner ON collections (owner_id, seq);
"""

MIGRATIONS: tuple[str, ...] = (SCHEMA_V1,)
CURRENT_VERSION = len(MIGRATIONS)


class SchemaError(Exception):
    """The database's schema version is one this code cannot use."""


def schema_version(connection: sqlite3.Connection) -> int:
    return connection.execute("PRAGMA user_version").fetchone()[0]


def migrate(connection: sqlite3.Connection) -> int:
    """Apply every pending migration, each in its own transaction.

    The connection must be in autocommit mode (no transaction open).
    """
    version = schema_version(connection)
    if version > CURRENT_VERSION:
        raise SchemaError(f"the database has schema version {version}, but this code "
                          f"knows versions up to {CURRENT_VERSION}")
    while version < CURRENT_VERSION:
        script = MIGRATIONS[version]
        try:
            # executescript runs the statements as written; the transaction
            # and the version bump are part of the script.
            connection.executescript(f"BEGIN IMMEDIATE;\n{script}\n"
                                     f"PRAGMA user_version = {version + 1};\nCOMMIT;")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        version = schema_version(connection)
    return version
