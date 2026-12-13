"""Database maintenance: set up, check, back up, and restore.

    python -m MySolution.dbtool init    [--db PATH]
    python -m MySolution.dbtool check   [--db PATH]
    python -m MySolution.dbtool backup  [--db PATH] [--to DIRECTORY]
    python -m MySolution.dbtool restore --from BACKUP [--db PATH] [--allow-unverified]

Run from assigns/10/. --db defaults to the server's database
($LAMBDA_STUDIO_DB, else MySolution/instance/studio.sqlite3). Each command
exits 0 when it did what it says, and 1 with the reason on standard error
when it found a problem or refused.

init
    Create the database, or bring an older one to the current schema
    (schema.py). The server does the same when it starts. Refused while a
    server is using the database.

check
    Examine the database without changing it: SQLite's integrity_check and
    foreign_key_check, the schema version, and the four tables. It is safe
    while the server runs. It never creates a file, never changes a row, and
    never folds a write-ahead log into the database file; on a database that
    is not in use it may leave SQLite's own, empty, -wal and -shm files
    beside it, which belong to the database.

    What SQLite can see: damaged structure (pages, indexes, row format) and
    rows that break a table's own rules (NOT NULL, CHECK, column types). What
    it cannot see: a changed byte inside stored text, which is still valid
    structure. That is why every backup carries a checksum.

backup
    Copy the live database into a new file "studio-<UTC time>.sqlite3" in
    the backup directory (default: backups/ beside the database), using
    SQLite's online backup API. The copy is one consistent snapshot: every
    transaction that had committed is in it whole, and none that had not.
    It is safe while the server runs, and the server keeps working. The
    copy is checked like `check`, and a SHA-256 checksum is written beside
    it ("<name>.sha256", in the format `shasum -a 256 -c` reads).

    A backup holds what the database holds: account records with their
    password verifiers (Argon2id hashes), and the saved programs and
    collections. It holds no password, and no session or CSRF token, because
    those are never written to the database. The file and its directory are
    readable by this user only. Keep backups private, and keep a copy on
    another disk: a backup beside the database does not survive the loss of
    that disk.

restore
    Replace the database with a backup. Nothing live is touched until the
    backup has passed every check, in this order: its checksum matches; a
    private copy of it passes `check`; and that copy opens with this code
    (an older schema is migrated). Only then is the current database moved
    aside, as "<name>.replaced-<UTC time>", and the checked copy moved into
    its place. A backup that fails any check is refused, and the current
    database stays exactly as it was.

    The server must be stopped first; restore refuses while a server holds
    the database. Sessions live only in the server's memory, so none
    survives: after a restore everyone signs in again, with the password
    they had when the backup was made. --allow-unverified restores a backup
    that has no checksum file; the other checks still apply.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from . import schema
from .store import DatabaseInUse, SqliteStore, create_private_directory, default_database, exclusive_use

TABLES = ("accounts", "programs", "collections", "cases")
CHECKSUM_SUFFIX = ".sha256"


class Refused(Exception):
    """The command did not do what was asked; the message says why."""


@dataclass(frozen=True)
class Report:
    """What a read-only examination of one database file found."""
    path: Path
    size_bytes: int = 0
    schema_version: int | None = None
    counts: tuple[tuple[str, int], ...] = ()
    problems: tuple[str, ...] = ()

    @property
    def sound(self) -> bool:
        return not self.problems

    def summary(self) -> str:
        records = ", ".join(f"{count} {table}" for table, count in self.counts)
        return f"schema version {self.schema_version}; integrity ok; {records}"


@dataclass(frozen=True)
class Restored:
    database: Path
    replaced: Path | None         # where the previous database was kept, if there was one
    report: Report


# ------------------------------------------------------------------ check

def read_only(path: Path) -> sqlite3.Connection:
    """A connection that can neither change the file nor create it."""
    return sqlite3.connect(f"file:{quote(str(path.resolve()))}?mode=ro", uri=True)


def checking_connection(path: Path) -> sqlite3.Connection:
    """A connection for examining a file, which it cannot create or change.

    It is not opened with SQLite's read-only mode, because integrity_check on
    a read-only connection skips the tables' CHECK rules. Instead the file
    must already exist (mode=rw), every statement that would change data is
    refused (query_only), and closing does not copy a write-ahead log into
    the database file (NO_CKPT_ON_CLOSE).
    """
    connection = sqlite3.connect(f"file:{quote(str(path.resolve()))}?mode=rw", uri=True, autocommit=True)
    try:
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        connection.execute("PRAGMA query_only = ON")
    except BaseException:
        connection.close()
        raise
    return connection


def examine(path: str | os.PathLike) -> Report:
    """Examine a database file without changing it. Never raises for a bad file."""
    path = Path(path)
    if not path.is_file():
        return Report(path, problems=(f"there is no database file at {path}",))
    size = path.stat().st_size
    problems: list[str] = []
    version, counts = None, []
    try:
        connection = checking_connection(path)
        try:
            found = [row[0] for row in connection.execute("PRAGMA integrity_check")]
            if found != ["ok"]:
                problems += [f"integrity_check: {line}" for line in found]
            problems += [f"foreign_key_check: a row of {row[0]} refers to a missing row of {row[2]}"
                         for row in connection.execute("PRAGMA foreign_key_check")]
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                problems.append("it has no LAMBDA-studio schema (schema version 0)")
            elif version > schema.CURRENT_VERSION:
                problems.append(f"its schema version {version} is newer than this code, "
                                f"which knows versions up to {schema.CURRENT_VERSION}")
            present = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
            for table in TABLES:
                if table in present:
                    counts.append((table, connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]))
                elif version:
                    problems.append(f"the table {table} is missing")
        finally:
            connection.close()
    except sqlite3.Error as error:
        problems.append(f"it is not a usable SQLite database ({error})")
    return Report(path, size, version, tuple(counts), tuple(problems))


# ----------------------------------------------------------------- backup

def checksum_path(backup: Path) -> Path:
    return backup.with_name(backup.name + CHECKSUM_SUFFIX)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_durably(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(descriptor, data)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_directory(directory: Path) -> None:
    """Make a rename or a new file in `directory` durable."""
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def back_up(database: str | os.PathLike, directory: str | os.PathLike | None = None) -> Report:
    """Write a checked, checksummed snapshot of `database` into `directory`; return its report."""
    database = Path(database)
    if not database.is_file():
        raise Refused(f"there is no database file at {database}")
    directory = Path(directory) if directory is not None else database.parent / "backups"
    create_private_directory(directory)

    stamp, number = _utc_stamp(), 1
    target = directory / f"studio-{stamp}.sqlite3"
    while target.exists() or checksum_path(target).exists():      # never overwrite an earlier backup
        number += 1
        target = directory / f"studio-{stamp}-{number}.sqlite3"
    partial = target.with_name(target.name + ".partial")
    os.close(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))      # private from its first byte
    try:
        try:
            source = read_only(database)
            try:
                destination = sqlite3.connect(partial)
                try:
                    # One call copies every page under SQLite's own read lock:
                    # a single consistent snapshot, even while the server writes.
                    source.backup(destination)
                    # Leave the copy as one self-contained file (no -wal beside it).
                    destination.execute("PRAGMA journal_mode = DELETE")
                finally:
                    destination.close()
            finally:
                source.close()
        except sqlite3.Error as error:
            raise Refused(f"the database at {database} could not be copied ({error})") from None
        report = examine(partial)
        if not report.sound:
            raise Refused("the copy failed its check and was discarded: " + "; ".join(report.problems))
        with open(partial, "rb") as file:
            os.fsync(file.fileno())
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    _write_durably(checksum_path(target), f"{sha256_of(target)}  {target.name}\n".encode())
    _sync_directory(directory)
    return replace(report, path=target)


# ---------------------------------------------------------------- restore

def _verify_checksum(copy: Path, backup: Path, allow_unverified: bool) -> None:
    """Refuse unless `copy`, the private copy of `backup`, matches the backup's checksum file.

    The copy is what gets checked and what goes live, so nothing that happens
    to the backup file after it was copied can slip past the checks.
    """
    recorded = checksum_path(backup)
    if not recorded.is_file():
        if allow_unverified:
            return
        raise Refused(f"{recorded.name} is missing, so the backup cannot be verified. "
                      "Use --allow-unverified to restore it anyway")
    expected = recorded.read_text(encoding="utf-8", errors="replace").split()
    if not expected or sha256_of(copy) != expected[0].lower():
        raise Refused(f"the backup does not match its checksum in {recorded.name}: "
                      "it has changed since it was made")


def _set_aside(database: Path) -> Path:
    """Move the current database out of the way, whole, and return where it went."""
    aside = database.with_name(f"{database.name}.replaced-{_utc_stamp()}")
    number = 1
    while aside.exists():
        number += 1
        aside = database.with_name(f"{database.name}.replaced-{_utc_stamp()}-{number}")
    try:
        # Fold the write-ahead log into the main file, so the kept copy is complete on its own.
        connection = sqlite3.connect(database)
        try:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            connection.close()
    except sqlite3.Error:
        pass        # a damaged database is kept as it is, with its files together
    os.replace(database, aside)
    for beside in _log_files(database):
        os.replace(beside, aside.with_name(aside.name + beside.name[len(database.name):]))
    return aside


def _log_files(database: Path) -> list[Path]:
    """The write-ahead log and its index, if they exist. They belong to one
    database file and must never be left beside a different one."""
    candidates = [database.with_name(database.name + suffix) for suffix in ("-wal", "-shm")]
    return [path for path in candidates if path.exists()]


def restore(backup: str | os.PathLike, database: str | os.PathLike, *, allow_unverified: bool = False) -> Restored:
    """Replace `database` with `backup`, after the backup has passed every check."""
    backup, database = Path(backup), Path(database)
    if not backup.is_file():
        raise Refused(f"there is no backup file at {backup}")
    if backup.resolve() == database.resolve():
        raise Refused("the backup and the database are the same file")
    with exclusive_use(database):                     # raises DatabaseInUse while a server runs
        staging = Path(tempfile.mkdtemp(prefix=".restore-", dir=database.parent))
        try:
            staged = staging / database.name
            shutil.copyfile(backup, staged)
            os.chmod(staged, 0o600)
            _verify_checksum(staged, backup, allow_unverified)
            report = examine(staged)
            if not report.sound:
                raise Refused("the backup failed its check: " + "; ".join(report.problems))
            try:
                SqliteStore(staged).close()           # opens with this code; migrates an older schema
            except Exception as error:
                raise Refused(f"the backup could not be opened by this version ({error})") from None
            report = replace(examine(staged), path=database)
            # Every check has passed. Only now is anything live touched.
            replaced = _set_aside(database) if database.exists() else None
            for orphan in _log_files(database):       # logs of a database file that is gone
                orphan.unlink()
            os.replace(staged, database)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        _sync_directory(database.parent)
    return Restored(database, replaced, report)


# ------------------------------------------------------------------- init

def initialize(database: str | os.PathLike) -> Report:
    """Create the database, or migrate it to the current schema."""
    database = Path(database)
    with exclusive_use(database):
        SqliteStore(database).close()
    return examine(database)


# -------------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m MySolution.dbtool",
                                     description="Set up, check, back up, and restore the LAMBDA-studio database.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, summary: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=summary, description=summary)
        sub.add_argument("--db", type=Path, default=default_database(),
                         help="the database file (default: %(default)s)")
        return sub

    command("init", "Create the database, or migrate it to the current schema.")
    command("check", "Examine the database without changing it.")
    backup = command("backup", "Copy the live database into a new, checked backup file.")
    backup.add_argument("--to", type=Path, metavar="DIRECTORY", dest="directory",
                        help="where to put the backup (default: backups/ beside the database)")
    restoring = command("restore", "Replace the database with a backup, after checking the backup.")
    restoring.add_argument("--from", type=Path, required=True, metavar="BACKUP", dest="backup",
                           help="the backup file to restore")
    restoring.add_argument("--allow-unverified", action="store_true",
                           help="restore a backup that has no checksum file")
    args = parser.parse_args(argv)

    try:
        if args.command == "init":
            report = initialize(args.db)
            print(f"Database ready: {report.path}\n{_describe(report)}")
        elif args.command == "check":
            report = examine(args.db)
            if not report.sound:
                print(f"Database: {report.path}", file=sys.stderr)
                for problem in report.problems:
                    print(f"PROBLEM: {problem}", file=sys.stderr)
                return 1
            print(f"Database: {report.path} ({report.size_bytes:,} bytes)\n{_describe(report)}")
        elif args.command == "backup":
            report = back_up(args.db, args.directory)
            print(f"Backup written: {report.path} ({report.size_bytes:,} bytes)\n"
                  f"Checksum file:  {checksum_path(report.path)}\n"
                  f"Checked:        {report.summary()}\n"
                  "It holds account records with their password verifiers, and no password or session.\n"
                  "Keep it private, and keep a copy on another disk.")
        else:
            result = restore(args.backup, args.db, allow_unverified=args.allow_unverified)
            print(f"Checked the backup: {result.report.summary()}\nRestored: {result.database}")
            if result.replaced is not None:
                print(f"The previous database was kept as {result.replaced}")
            print("Start the server again. Everyone signs in again, with the password they had when the "
                  "backup was made.")
    except (Refused, DatabaseInUse) as refusal:
        print(f"{args.command} refused: {refusal}.", file=sys.stderr)
        return 1
    return 0


def _describe(report: Report) -> str:
    current = ("current" if report.schema_version == schema.CURRENT_VERSION
               else f"this code uses {schema.CURRENT_VERSION}")
    records = ", ".join(f"{count} {table}" for table, count in report.counts)
    return (f"Schema version: {report.schema_version} ({current})\n"
            "Integrity: ok (SQLite's integrity_check and foreign_key_check found nothing wrong)\n"
            f"Records: {records}")


if __name__ == "__main__":
    sys.exit(main())
