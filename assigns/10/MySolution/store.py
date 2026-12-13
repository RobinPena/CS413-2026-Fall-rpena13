"""Storage: the small interface the business rules need, and its durable
SQLite backend.

    store = SqliteStore(path)          opens (and migrates) the database file
    with store.transaction():          one complete operation, committed or not at all
        store.get_program(owner_id, program_id)
    store.close()

The interface only keeps and finds records. It knows nothing about
revisions, names being unique, capacities, or HTTP; those are the business
rules in service.py. What storage does own is atomicity and durability:

- The service holds `transaction()` for the whole of each check-then-change
  operation (API.md section 7). It is SQLite's BEGIN IMMEDIATE ... COMMIT,
  under a lock that admits one operation at a time. Any exception inside it
  rolls everything back. When `transaction()` returns normally the COMMIT
  has completed, so a success response always means committed data.
- The connection uses WAL journaling with synchronous=FULL and fullfsync,
  so a committed transaction is on stable storage before COMMIT returns,
  even across a power cut. Foreign keys are enforced.

Every record method takes the owner's account ID, and every query filters on
it. A record owned by someone else is simply not found. The only exceptions
are `program_id_exists` and `collection_id_exists`, which the service uses to
keep newly generated IDs unique and never shows to a client.

All SQL uses ? parameters; no value is ever formatted into a statement.

One process at a time serves a database. The server holds `exclusive_use`
of it for as long as it runs, so a second server, or a restore, cannot
start on the same file by mistake (dbtool.py).
"""
from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Protocol

try:
    import fcntl
except ImportError:          # not a POSIX system: there are no advisory file locks to take
    fcntl = None

from .models import Account, Case, Collection, ExpectedError, ExpectedValue, Program
from .schema import migrate

DEFAULT_DATABASE = Path(__file__).resolve().parent / "instance" / "studio.sqlite3"


def default_database() -> Path:
    """The database the server and the maintenance commands use when none is named."""
    return Path(os.environ.get("LAMBDA_STUDIO_DB") or DEFAULT_DATABASE)


class StorageError(Exception):
    """The database refused or failed an operation; reported as internal_error."""


class DatabaseInUse(StorageError):
    """Another process holds the database: a running server, or a restore."""


class Storage(Protocol):
    """What the business rules require from a storage backend."""

    def transaction(self) -> AbstractContextManager:
        """Exclusive access for one complete operation. Not reentrant."""

    # Accounts. The password verifier is stored beside the account but is
    # not part of Account; only the two methods that name it hand it out.
    def add_account(self, account: Account, username_key: str, password_hash: str) -> bool:
        """Insert the account unless its username key is taken; say whether it was inserted."""
    def get_account(self, account_id: str) -> Account | None: ...
    def account_count(self) -> int: ...
    def find_credentials(self, username_key: str) -> tuple[Account, str] | None:
        """The account with this username key and its password verifier."""
    def password_hash_of(self, account_id: str) -> str | None: ...
    def set_password_hash(self, account_id: str, password_hash: str, updated_at: str) -> None: ...

    # Programs, all scoped to one owner
    def get_program(self, owner_id: str, program_id: str) -> Program | None: ...
    def save_program(self, owner_id: str, program: Program) -> None:
        """Insert a new program, or replace one in place (same creation position)."""
    def delete_program(self, owner_id: str, program_id: str) -> None: ...
    def all_programs(self, owner_id: str) -> tuple[Program, ...]:
        """Every program of this owner, oldest first (creation order)."""
    def find_program_by_name(self, owner_id: str, name: str) -> Program | None: ...
    def program_count(self, owner_id: str) -> int: ...
    def program_id_exists(self, program_id: str) -> bool:
        """Whether any owner has a program with this ID (for fresh IDs only)."""

    # Collections, all scoped to one owner; each carries its ordered cases
    def get_collection(self, owner_id: str, collection_id: str) -> Collection | None: ...
    def save_collection(self, owner_id: str, collection: Collection) -> None: ...
    def delete_collection(self, owner_id: str, collection_id: str) -> None: ...
    def all_collections(self, owner_id: str) -> tuple[Collection, ...]: ...
    def find_collection_by_name(self, owner_id: str, name: str) -> Collection | None: ...
    def collection_count(self, owner_id: str) -> int: ...
    def collection_id_exists(self, collection_id: str) -> bool: ...

    def storage_bytes(self, owner_id: str) -> int:
        """The UTF-8 size of all text this owner has saved: the names,
        descriptions, sources, and expected values of its programs,
        collections, and cases (models.py: program_bytes, collection_bytes)."""


_PROGRAM_COLUMNS = "id, name, source, description, created_at, updated_at, revision"
_COLLECTION_COLUMNS = "id, name, description, created_at, updated_at, revision"
_CASE_COLUMNS = "id, name, source, expected_kind, expected_value, expected_category, description"


def connect(path: str | os.PathLike) -> sqlite3.Connection:
    """A connection with the durability settings every connection must use.

    The connection is in autocommit mode: transactions are opened and closed
    explicitly with BEGIN IMMEDIATE / COMMIT / ROLLBACK.
    """
    connection = sqlite3.connect(path, autocommit=True, check_same_thread=False)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if mode.lower() != "wal":
            raise StorageError(f"the database could not switch to WAL journaling (it uses {mode})")
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute("PRAGMA fullfsync = ON")
        connection.execute("PRAGMA trusted_schema = OFF")
    except BaseException:
        connection.close()
        raise
    return connection


def create_private_directory(path: Path) -> None:
    """Make the database's directory, readable by this user only."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


@contextmanager
def exclusive_use(database: str | os.PathLike) -> Iterator[None]:
    """Hold the database for this process until the block ends, or raise DatabaseInUse.

    The hold is an advisory lock (flock) on the file "<database>.lock", taken
    without waiting. The operating system drops it when the process ends,
    however it ends, so a crash or a kill never leaves the database locked.
    The file records the holder's process ID, for the error message only.
    """
    path = Path(database)
    create_private_directory(path.parent)
    descriptor = os.open(path.with_name(path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if fcntl is not None:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                holder = os.pread(descriptor, 32, 0).decode(errors="replace").strip() or "unknown"
                raise DatabaseInUse(f"the database {path} is in use by another process (pid {holder}); "
                                    "stop that process first") from None
        os.ftruncate(descriptor, 0)
        os.pwrite(descriptor, f"{os.getpid()}\n".encode(), 0)
        yield
    finally:
        os.close(descriptor)          # closing the file releases the lock


class SqliteStore:
    """Records in one SQLite database file, used through one connection.

    The lock admits one operation at a time, in this process, so operations
    never interleave; SQLite's own locking keeps other processes (such as the
    backup command) consistent with it.
    """

    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)
        create_private_directory(self.path.parent)
        new_file = not self.path.exists()
        self._connection = connect(self.path)
        if new_file:
            os.chmod(self.path, 0o600)       # account records and password verifiers
        self._lock = threading.Lock()
        try:
            migrate(self._connection)
            problems = self.integrity_problems(quick=True)
            if problems:
                raise StorageError(f"the database at {self.path} failed its integrity check: {problems}")
        except BaseException:
            self._connection.close()          # refuse to open, and leave nothing open
            raise

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                # SQLite may already have rolled back after some errors.
                if self._connection.in_transaction:
                    self._connection.execute("ROLLBACK")
                raise
            self._commit()

    def _commit(self) -> None:
        """COMMIT, or roll back and raise: a failed COMMIT never reports success."""
        try:
            self._connection.execute("COMMIT")
        except BaseException:
            if self._connection.in_transaction:
                self._connection.execute("ROLLBACK")
            raise

    def integrity_problems(self, *, quick: bool = False) -> list[str]:
        """Messages from SQLite's integrity and foreign-key checks; empty when sound."""
        with self._lock:
            pragma = "quick_check" if quick else "integrity_check"
            rows = [row[0] for row in self._connection.execute(f"PRAGMA {pragma}")]
            problems = [] if rows == ["ok"] else rows
            problems += [f"foreign key violation in {row[0]}"
                         for row in self._connection.execute("PRAGMA foreign_key_check")]
            return problems

    def _query(self, sql: str, parameters: tuple = ()) -> list[tuple]:
        return self._connection.execute(sql, parameters).fetchall()

    def _change(self, sql: str, parameters: tuple, expected_rows: int = 1) -> None:
        """Run one INSERT/UPDATE/DELETE that must touch exactly `expected_rows` rows."""
        count = self._connection.execute(sql, parameters).rowcount
        if count != expected_rows:
            raise StorageError(f"a change touched {count} rows instead of {expected_rows}")

    # ------------------------------------------------------------ accounts

    def add_account(self, account: Account, username_key: str, password_hash: str) -> bool:
        # The UNIQUE constraint on username_key decides, inside the
        # transaction, so two registrations of one name cannot both succeed.
        cursor = self._connection.execute(
            "INSERT INTO accounts (id, username, username_key, password_hash, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (username_key) DO NOTHING",
            (account.id, account.username, username_key, password_hash,
             account.created_at, account.updated_at))
        return cursor.rowcount == 1

    def get_account(self, account_id: str) -> Account | None:
        rows = self._query("SELECT id, username, created_at, updated_at FROM accounts WHERE id = ?",
                           (account_id,))
        return Account(*rows[0]) if rows else None

    def account_count(self) -> int:
        return self._query("SELECT count(*) FROM accounts")[0][0]

    def find_credentials(self, username_key: str) -> tuple[Account, str] | None:
        rows = self._query("SELECT id, username, created_at, updated_at, password_hash FROM accounts "
                           "WHERE username_key = ?", (username_key,))
        return (Account(*rows[0][:4]), rows[0][4]) if rows else None

    def password_hash_of(self, account_id: str) -> str | None:
        rows = self._query("SELECT password_hash FROM accounts WHERE id = ?", (account_id,))
        return rows[0][0] if rows else None

    def set_password_hash(self, account_id: str, password_hash: str, updated_at: str) -> None:
        self._change("UPDATE accounts SET password_hash = ?, updated_at = ? WHERE id = ?",
                     (password_hash, updated_at, account_id))

    # ------------------------------------------------------------ programs

    def get_program(self, owner_id: str, program_id: str) -> Program | None:
        rows = self._query(f"SELECT {_PROGRAM_COLUMNS} FROM programs WHERE owner_id = ? AND id = ?",
                           (owner_id, program_id))
        return Program(*rows[0]) if rows else None

    def save_program(self, owner_id: str, program: Program) -> None:
        # ON CONFLICT updates in place, keeping seq (the creation position).
        # The WHERE clause makes an update of another owner's row touch
        # nothing, which _change then reports as an error.
        self._change(
            "INSERT INTO programs (owner_id, id, name, source, description, created_at, updated_at, "
            "revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (id) DO UPDATE SET name = excluded.name, source = excluded.source, "
            "description = excluded.description, updated_at = excluded.updated_at, "
            "revision = excluded.revision WHERE programs.owner_id = excluded.owner_id",
            (owner_id, program.id, program.name, program.source, program.description,
             program.created_at, program.updated_at, program.revision))

    def delete_program(self, owner_id: str, program_id: str) -> None:
        self._change("DELETE FROM programs WHERE owner_id = ? AND id = ?", (owner_id, program_id))

    def all_programs(self, owner_id: str) -> tuple[Program, ...]:
        rows = self._query(f"SELECT {_PROGRAM_COLUMNS} FROM programs WHERE owner_id = ? ORDER BY seq",
                           (owner_id,))
        return tuple(Program(*row) for row in rows)

    def find_program_by_name(self, owner_id: str, name: str) -> Program | None:
        rows = self._query(f"SELECT {_PROGRAM_COLUMNS} FROM programs WHERE owner_id = ? AND name = ?",
                           (owner_id, name))
        return Program(*rows[0]) if rows else None

    def program_count(self, owner_id: str) -> int:
        return self._query("SELECT count(*) FROM programs WHERE owner_id = ?", (owner_id,))[0][0]

    def program_id_exists(self, program_id: str) -> bool:
        return bool(self._query("SELECT 1 FROM programs WHERE id = ?", (program_id,)))

    # --------------------------------------------------------- collections

    def get_collection(self, owner_id: str, collection_id: str) -> Collection | None:
        rows = self._query(f"SELECT {_COLLECTION_COLUMNS} FROM collections "
                           "WHERE owner_id = ? AND id = ?", (owner_id, collection_id))
        return self._with_cases(rows[0]) if rows else None

    def save_collection(self, owner_id: str, collection: Collection) -> None:
        """Write the collection row, then replace its cases with the new ordered list."""
        self._change(
            "INSERT INTO collections (owner_id, id, name, description, created_at, updated_at, "
            "revision) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (id) DO UPDATE SET name = excluded.name, "
            "description = excluded.description, updated_at = excluded.updated_at, "
            "revision = excluded.revision WHERE collections.owner_id = excluded.owner_id",
            (owner_id, collection.id, collection.name, collection.description,
             collection.created_at, collection.updated_at, collection.revision))
        self._connection.execute("DELETE FROM cases WHERE collection_id = ?", (collection.id,))
        self._connection.executemany(
            f"INSERT INTO cases (collection_id, position, {_CASE_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(collection.id, position, *_case_row(case)) for position, case in enumerate(collection.cases)])

    def delete_collection(self, owner_id: str, collection_id: str) -> None:
        # The foreign key's ON DELETE CASCADE removes the cases in the same statement.
        self._change("DELETE FROM collections WHERE owner_id = ? AND id = ?", (owner_id, collection_id))

    def all_collections(self, owner_id: str) -> tuple[Collection, ...]:
        rows = self._query(f"SELECT {_COLLECTION_COLUMNS} FROM collections WHERE owner_id = ? "
                           "ORDER BY seq", (owner_id,))
        return tuple(self._with_cases(row) for row in rows)

    def find_collection_by_name(self, owner_id: str, name: str) -> Collection | None:
        rows = self._query(f"SELECT {_COLLECTION_COLUMNS} FROM collections "
                           "WHERE owner_id = ? AND name = ?", (owner_id, name))
        return self._with_cases(rows[0]) if rows else None

    def collection_count(self, owner_id: str) -> int:
        return self._query("SELECT count(*) FROM collections WHERE owner_id = ?", (owner_id,))[0][0]

    def collection_id_exists(self, collection_id: str) -> bool:
        return bool(self._query("SELECT 1 FROM collections WHERE id = ?", (collection_id,)))

    def storage_bytes(self, owner_id: str) -> int:
        # length() of a BLOB is its size in bytes, and the database stores
        # text as UTF-8, so this is the same count models.text_bytes makes.
        size = "length(CAST({} AS BLOB))"
        row = self._query(
            "SELECT "
            f"(SELECT coalesce(sum({size.format('name')} + {size.format('source')} + "
            f"{size.format('description')}), 0) FROM programs WHERE owner_id = ?) + "
            f"(SELECT coalesce(sum({size.format('name')} + {size.format('description')}), 0) "
            "FROM collections WHERE owner_id = ?) + "
            f"(SELECT coalesce(sum({size.format('cases.name')} + {size.format('cases.source')} + "
            f"{size.format('coalesce(cases.expected_value, \'\')')} + {size.format('cases.description')}), 0) "
            "FROM cases JOIN collections ON collections.id = cases.collection_id "
            "WHERE collections.owner_id = ?)",
            (owner_id, owner_id, owner_id))
        return row[0][0]

    def _with_cases(self, row: tuple) -> Collection:
        cases = self._query(f"SELECT {_CASE_COLUMNS} FROM cases WHERE collection_id = ? "
                            "ORDER BY position", (row[0],))
        return Collection(*row, cases=tuple(_case_from_row(case) for case in cases))


def _case_row(case: Case) -> tuple:
    if isinstance(case.expected, ExpectedValue):
        expected = ("value", case.expected.value, None)
    else:
        expected = ("error", None, case.expected.category)
    return (case.id, case.name, case.source, *expected, case.description)


def _case_from_row(row: tuple) -> Case:
    case_id, name, source, kind, value, category, description = row
    expected = ExpectedValue(value) if kind == "value" else ExpectedError(category)
    return Case(id=case_id, name=name, source=source, expected=expected, description=description)
