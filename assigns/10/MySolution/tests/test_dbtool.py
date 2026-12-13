"""The maintenance commands (dbtool.py): check, backup, restore, init, and the
lock that keeps one database to one process.

Most tests call the functions directly on database files in a temporary
directory. CommandLineTests runs the documented commands as real processes,
and LiveServerTests runs them against a real server with real accounts.
Every subprocess has a timeout.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from MySolution import dbtool, schema
from MySolution.auth import tokens
from MySolution.dbtool import Refused, back_up, checksum_path, examine, initialize, read_only, restore
from MySolution.limits import Limits
from MySolution.service import StudioService
from MySolution.store import DatabaseInUse, SqliteStore, exclusive_use

from .db_support import add_test_account, temp_directory
from .process_support import ASSIGN10_DIR, SiteClient, free_port, start_site
from .unit_support import case_input, collection_input, if_match, program_input

MARKER = "UNIQUE-MARKER-TEXT-IN-A-PROGRAM-SOURCE"
TABLES = ("accounts", "programs", "collections", "cases")


def run_tool(*arguments: object) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", "-m", "MySolution.dbtool", *map(str, arguments)],
                          cwd=ASSIGN10_DIR, capture_output=True, text=True, timeout=60)


def rows(path: Path) -> dict[str, list[tuple]]:
    """Every row of every table, read without changing the file."""
    connection = read_only(path)
    try:
        return {table: connection.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall() for table in TABLES}
    finally:
        connection.close()


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def names(directory: Path) -> set[str]:
    """The files of a directory, apart from the lock file and SQLite's own log files."""
    return {path.name for path in directory.iterdir()
            if not path.name.endswith((".lock", "-wal", "-shm"))}


def write_checksum(backup: Path) -> None:
    checksum_path(backup).write_text(f"{sha256(backup)}  {backup.name}\n")


class ToolTestCase(unittest.TestCase):
    """A database with one account, two programs, and a collection of two cases."""

    def setUp(self) -> None:
        self.directory = temp_directory(self) / "instance"
        self.database = self.directory / "studio.sqlite3"
        store = SqliteStore(self.database)
        self.owner = add_test_account(store)
        library = StudioService(store, Limits(), owner_id=self.owner)
        library.create_program(program_input("marked", MARKER))
        self.program = library.create_program(program_input("counter", "version 1"))
        collection = library.create_collection(collection_input("cases"))
        collection = library.add_case(collection.id, if_match(1), case_input("one"))
        self.collection = library.add_case(collection.id, if_match(2), case_input(
            "two", "1 + true", {"kind": "error", "category": "type"}))
        store.close()

    def change_the_database(self) -> None:
        """Make changes that a backup taken earlier must not contain."""
        store = SqliteStore(self.database)
        library = StudioService(store, Limits(), owner_id=self.owner)
        library.replace_program(self.program.id, if_match(1), program_input("counter", "version 2"))
        library.create_program(program_input("made after the backup", "1"))
        library.delete_collection(self.collection.id, if_match(3))
        store.close()

    def library(self) -> StudioService:
        store = SqliteStore(self.database)
        self.addCleanup(store.close)
        return StudioService(store, Limits(), owner_id=self.owner)


# ------------------------------------------------------------------ check

class CheckTests(ToolTestCase):

    def test_a_sound_database_is_reported_sound_and_is_not_changed(self):
        before = (sha256(self.database), self.database.stat().st_mtime_ns)
        report = examine(self.database)
        self.assertTrue(report.sound, report.problems)
        self.assertEqual(report.schema_version, schema.CURRENT_VERSION)
        self.assertEqual(dict(report.counts), {"accounts": 1, "programs": 2, "collections": 1, "cases": 2})
        self.assertEqual(report.size_bytes, self.database.stat().st_size)
        self.assertEqual((sha256(self.database), self.database.stat().st_mtime_ns), before)

    def test_it_never_creates_a_file(self):
        missing = self.directory / "missing.sqlite3"
        report = examine(missing)
        self.assertEqual(report.problems, (f"there is no database file at {missing}",))
        self.assertFalse(missing.exists())

    def test_it_works_while_another_connection_has_the_database_open_and_is_writing(self):
        store = SqliteStore(self.database)
        self.addCleanup(store.close)
        with store.transaction():                     # a change in progress, not yet committed
            store.save_program(self.owner, self.program.__class__(
                id="prg_uncommitted", name="uncommitted", source="1", description="",
                created_at=self.program.created_at, updated_at=self.program.updated_at, revision=1))
            report = examine(self.database)
        self.assertTrue(report.sound, report.problems)
        self.assertEqual(dict(report.counts)["programs"], 2)     # it saw only what was committed

    def test_each_kind_of_damage_is_reported(self):
        def copy(name: str) -> Path:
            target = self.directory / name
            target.write_bytes(self.database.read_bytes())
            return target

        def change(path: Path, sql: str) -> Path:
            connection = sqlite3.connect(path)
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.executescript(sql)
            connection.close()
            return path

        truncated = copy("truncated.sqlite3")
        truncated.write_bytes(truncated.read_bytes()[:6000])
        zeroed = copy("zeroed.sqlite3")
        data = bytearray(zeroed.read_bytes())
        data[4096:8192] = bytes(4096)                 # the whole second page
        zeroed.write_bytes(data)
        text = self.directory / "text.sqlite3"
        text.write_text("this is not a database\n" * 400)
        empty = self.directory / "empty.sqlite3"
        empty.write_bytes(b"")
        # An index that no longer agrees with its table: one byte of a stored
        # program ID is changed inside the index page only.
        index = copy("index.sqlite3")
        connection = sqlite3.connect(index)
        root = connection.execute("SELECT rootpage FROM sqlite_schema "
                                  "WHERE name = 'sqlite_autoindex_programs_1'").fetchone()[0]
        connection.close()
        data = bytearray(index.read_bytes())
        page_size = int.from_bytes(data[16:18], "big")
        position = data.index(self.program.id.encode(), (root - 1) * page_size, root * page_size)
        data[position + 5] ^= 0x01
        index.write_bytes(data)
        cases = {
            "truncated": (truncated, "not a usable SQLite database"),
            "a zeroed page": (zeroed, "not a usable SQLite database"),
            "an index that disagrees with its table": (index, "missing from index sqlite_autoindex_programs_1"),
            "a row that breaks a table rule": (
                change(copy("rule.sqlite3"), "PRAGMA ignore_check_constraints = ON; UPDATE programs SET revision = 0;"),
                "integrity_check: CHECK constraint failed in programs"),
            "a case that is neither a value nor an error": (
                change(copy("kind.sqlite3"), "PRAGMA ignore_check_constraints = ON; "
                                             "UPDATE cases SET expected_kind = 'vblue' WHERE name = 'one';"),
                "integrity_check: CHECK constraint failed in cases"),
            "not a database": (text, "not a usable SQLite database"),
            "an empty file": (empty, "no LAMBDA-studio schema"),
            "a newer schema": (change(copy("newer.sqlite3"), "PRAGMA user_version = 99;"), "is newer than this code"),
            "a missing table": (change(copy("no-cases.sqlite3"), "DROP TABLE cases;"), "the table cases is missing"),
            "a dangling owner": (change(copy("orphan.sqlite3"),
                                        "UPDATE programs SET owner_id = 'usr_nobody' WHERE name = 'counter';"),
                                 "foreign_key_check: a row of programs refers to a missing row of accounts"),
        }
        for label, (path, expected) in cases.items():
            with self.subTest(label=label):
                report = examine(path)
                self.assertFalse(report.sound)
                self.assertTrue(any(expected in problem for problem in report.problems), report.problems)

    def test_what_sqlite_cannot_see_and_the_checksum_can(self):
        # A changed byte inside stored text is still a well-formed database.
        backup = back_up(self.database).path
        data = bytearray(backup.read_bytes())
        position = data.index(MARKER.encode())
        data[position] ^= 0x01
        backup.write_bytes(data)
        self.assertTrue(examine(backup).sound)
        with self.assertRaisesRegex(Refused, "does not match its checksum"):
            restore(backup, self.database)


# ----------------------------------------------------------------- backup

class BackupTests(ToolTestCase):

    def test_a_backup_is_one_private_checked_file_with_a_checksum_beside_it(self):
        report = back_up(self.database)
        backups = self.directory / "backups"
        self.assertEqual(report.path.parent, backups)
        self.assertRegex(report.path.name, r"^studio-\d{8}T\d{6}Z\.sqlite3$")
        self.assertEqual({path.name for path in backups.iterdir()}, {report.path.name, report.path.name + ".sha256"})
        self.assertEqual(stat.S_IMODE(backups.stat().st_mode), 0o700)
        for path in backups.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path.name)
        self.assertTrue(report.sound)
        self.assertEqual(dict(report.counts), {"accounts": 1, "programs": 2, "collections": 1, "cases": 2})
        self.assertEqual(checksum_path(report.path).read_text(), f"{sha256(report.path)}  {report.path.name}\n")
        # Reading it leaves nothing beside it: it is a single self-contained file.
        self.assertEqual(rows(report.path), rows(self.database))
        self.assertEqual({path.name for path in backups.iterdir()}, {report.path.name, report.path.name + ".sha256"})

    def test_it_can_go_to_any_directory(self):
        elsewhere = temp_directory(self) / "another disk" / "studio backups"
        report = back_up(self.database, elsewhere)
        self.assertEqual(report.path.parent, elsewhere)
        self.assertEqual(rows(report.path), rows(self.database))

    def test_it_holds_what_was_committed_when_it_was_taken_and_nothing_later(self):
        at_backup = rows(self.database)
        backup = back_up(self.database).path
        self.change_the_database()
        self.assertNotEqual(rows(self.database), at_backup)
        self.assertEqual(rows(backup), at_backup)

    def test_the_live_database_is_not_changed_by_backing_it_up(self):
        before = rows(self.database)
        back_up(self.database)
        self.assertEqual(rows(self.database), before)
        library = self.library()
        self.assertEqual(library.get_program(self.program.id), self.program)

    def test_backups_never_overwrite_each_other(self):
        made = [back_up(self.database).path for _ in range(3)]       # within the same second
        self.assertEqual(len(set(made)), 3)
        for path in made:
            self.assertTrue(examine(path).sound)
            self.assertEqual(checksum_path(path).read_text().split()[0], sha256(path))

    def test_a_backup_taken_while_the_database_is_being_written_is_one_consistent_snapshot(self):
        store = SqliteStore(self.database)
        self.addCleanup(store.close)
        library = StudioService(store, Limits(max_cases_per_collection=10**6), owner_id=self.owner)
        stop = threading.Event()
        failures = []

        def keep_adding_cases():
            collection = library.get_collection(self.collection.id)
            try:
                while not stop.is_set():
                    collection = library.add_case(collection.id, if_match(collection.revision),
                                                  case_input(f"added-{collection.revision}"))
            except Exception as error:                      # reported by the main thread
                failures.append(error)

        writer = threading.Thread(target=keep_adding_cases)
        writer.start()
        try:
            backups = [back_up(self.database).path for _ in range(8)]
        finally:
            stop.set()
            writer.join(timeout=30)
        self.assertEqual(failures, [])
        sizes = []
        for backup in backups:
            connection = read_only(backup)
            revision = connection.execute("SELECT revision FROM collections").fetchone()[0]
            cases = connection.execute("SELECT count(*) FROM cases").fetchone()[0]
            connection.close()
            self.assertEqual(revision, 1 + cases, backup.name)      # never a collection without its case
            self.assertTrue(examine(backup).sound)
            sizes.append(cases)
        self.assertEqual(sizes, sorted(sizes))
        self.assertGreater(sizes[-1], 2, "the writer never ran during the backups")

    def test_a_copy_that_fails_its_own_check_is_discarded(self):
        target = temp_directory(self)
        unsound = dbtool.Report(self.database, problems=("simulated damage in the copy",))
        with mock.patch.object(dbtool, "examine", return_value=unsound):
            with self.assertRaisesRegex(Refused, "the copy failed its check and was discarded: simulated damage"):
                back_up(self.database, target)
        self.assertEqual(list(target.iterdir()), [])

    def test_a_missing_or_unusable_database_is_refused_and_nothing_is_left_behind(self):
        with self.assertRaisesRegex(Refused, "there is no database file"):
            back_up(self.directory / "missing.sqlite3")
        garbage = self.directory / "garbage.sqlite3"
        garbage.write_text("not a database\n" * 500)
        target = temp_directory(self)
        with self.assertRaisesRegex(Refused, "could not be copied|failed its check"):
            back_up(garbage, target)
        self.assertEqual(list(target.iterdir()), [])


# ---------------------------------------------------------------- restore

class RestoreTests(ToolTestCase):

    def setUp(self) -> None:
        super().setUp()
        self.at_backup = rows(self.database)
        self.backup = back_up(self.database).path
        self.change_the_database()
        self.after_changes = rows(self.database)

    def assertLiveDataUntouched(self, before: tuple) -> None:
        self.assertEqual((sha256(self.database), names(self.directory)), before)

    def live_state(self) -> tuple:
        return sha256(self.database), names(self.directory)

    def test_restore_brings_back_the_backup_and_keeps_the_previous_database(self):
        result = restore(self.backup, self.database)
        self.assertEqual(rows(self.database), self.at_backup)
        self.assertEqual(result.database, self.database)
        self.assertEqual(dict(result.report.counts), {"accounts": 1, "programs": 2, "collections": 1, "cases": 2})
        self.assertRegex(result.replaced.name, r"^studio\.sqlite3\.replaced-\d{8}T\d{6}Z$")
        self.assertEqual(rows(result.replaced), self.after_changes)     # nothing was thrown away
        for path in (self.database, result.replaced):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual([path.name for path in self.directory.iterdir() if path.name.startswith(".restore-")], [])
        self.assertEqual(rows(self.backup), self.at_backup)             # the backup itself is unchanged
        self.assertEqual(checksum_path(self.backup).read_text().split()[0], sha256(self.backup))

    def test_the_restored_database_serves_again(self):
        restore(self.backup, self.database)
        library = self.library()
        self.assertEqual(library.get_program(self.program.id), self.program)
        self.assertEqual(library.get_collection(self.collection.id), self.collection)
        saved = library.replace_program(self.program.id, if_match(1), program_input("counter", "after restore"))
        self.assertEqual(saved.revision, 2)

    def test_a_backup_that_fails_any_check_is_refused_and_live_data_is_untouched(self):
        def variant(name: str, data: bytes, *, checksum: bool) -> Path:
            path = self.directory / "backups" / name
            path.write_bytes(data)
            if checksum:
                write_checksum(path)              # as if someone recomputed it for the bad file
            return path

        good = self.backup.read_bytes()
        changed = bytearray(good)
        changed[changed.index(MARKER.encode())] ^= 0x01
        newer = self.directory / "backups" / "newer.sqlite3"
        newer.write_bytes(good)
        connection = sqlite3.connect(newer)
        connection.execute("PRAGMA user_version = 99")
        connection.close()
        write_checksum(newer)
        unowned = self.directory / "backups" / "unowned.sqlite3"
        unowned.write_bytes(good)
        connection = sqlite3.connect(unowned)
        connection.execute("UPDATE programs SET owner_id = 'usr_nobody'")
        connection.commit()
        connection.close()
        write_checksum(unowned)

        broken_rule = self.directory / "backups" / "rule.sqlite3"
        broken_rule.write_bytes(good)
        connection = sqlite3.connect(broken_rule)
        connection.executescript("PRAGMA ignore_check_constraints = ON; UPDATE cases SET expected_kind = 'vblue';")
        connection.close()
        write_checksum(broken_rule)

        changed_file = variant("changed.sqlite3", bytes(changed), checksum=False)
        checksum_path(changed_file).write_text(checksum_path(self.backup).read_text())      # the original checksum
        refused = [
            ("changed since it was made", changed_file, False, "does not match its checksum"),
            ("no checksum file", variant("bare.sqlite3", good, checksum=False), False, "cannot be verified"),
            ("truncated, checksum recomputed", variant("short.sqlite3", good[:6000], checksum=True), False,
             "failed its check"),
            ("not a database", variant("text.sqlite3", b"not a database\n" * 500, checksum=True), False,
             "failed its check"),
            ("an empty file, unverified", variant("empty.sqlite3", b"", checksum=False), True, "no LAMBDA-studio schema"),
            ("a newer schema", newer, False, "is newer than this code"),
            ("rows without an owner", unowned, False, "foreign_key_check"),
            ("a row that breaks a table rule", broken_rule, False, "CHECK constraint failed in cases"),
            ("a file that does not exist", self.directory / "backups" / "nothing.sqlite3", False, "no backup file"),
            ("the database itself", self.database, True, "the same file"),
        ]
        before = self.live_state()
        for label, path, allow_unverified, expected in refused:
            with self.subTest(label=label):
                with self.assertRaisesRegex(Refused, expected):
                    restore(path, self.database, allow_unverified=allow_unverified)
                self.assertLiveDataUntouched(before)
        self.assertEqual(rows(self.database), self.after_changes)

    def test_an_unverified_backup_is_restored_only_when_that_is_asked_for(self):
        checksum_path(self.backup).unlink()
        with self.assertRaisesRegex(Refused, "--allow-unverified"):
            restore(self.backup, self.database)
        self.assertEqual(rows(self.database), self.after_changes)
        restore(self.backup, self.database, allow_unverified=True)
        self.assertEqual(rows(self.database), self.at_backup)

    def test_it_is_refused_while_another_process_holds_the_database(self):
        before = self.live_state()
        with exclusive_use(self.database):            # what a running server holds
            with self.assertRaisesRegex(DatabaseInUse, "in use by another process"):
                restore(self.backup, self.database)
            self.assertLiveDataUntouched(before)
        restore(self.backup, self.database)           # and works once it is released
        self.assertEqual(rows(self.database), self.at_backup)

    def test_it_recovers_when_the_database_is_gone(self):
        for path in self.directory.glob("studio.sqlite3*"):
            path.unlink()
        (self.directory / "studio.sqlite3-wal").write_bytes(b"left over from the lost database")
        result = restore(self.backup, self.database)
        self.assertIsNone(result.replaced)
        self.assertFalse((self.directory / "studio.sqlite3-wal").exists())     # not left beside the new file
        self.assertEqual(rows(self.database), self.at_backup)
        self.assertTrue(examine(self.database).sound)

    def test_it_recovers_when_the_database_is_damaged(self):
        self.database.write_bytes(self.database.read_bytes()[:5000])
        self.assertFalse(examine(self.database).sound)
        result = restore(self.backup, self.database)
        self.assertEqual(rows(self.database), self.at_backup)
        self.assertEqual(result.replaced.stat().st_size, 5000)          # the damaged file is kept for inspection

    def test_changes_still_in_the_write_ahead_log_are_kept_in_the_database_that_is_set_aside(self):
        # A server that was killed leaves committed changes in the -wal file.
        writer = sqlite3.connect(self.database, autocommit=True)
        writer.execute("PRAGMA journal_mode = WAL")
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        writer.execute("UPDATE programs SET source = 'only in the log' WHERE name = 'counter'")
        log = self.directory / "studio.sqlite3-wal"
        self.assertGreater(log.stat().st_size, 0)
        killed = temp_directory(self) / "instance"
        killed.mkdir()
        for path in self.directory.glob("studio.sqlite3*"):             # the files as a kill would leave them
            if not path.name.endswith(".lock") and ".replaced-" not in path.name:
                (killed / path.name).write_bytes(path.read_bytes())
        writer.close()
        result = restore(self.backup, killed / "studio.sqlite3")
        # The old database's log did not stay beside the new file, where it could be mistaken for the new file's.
        self.assertEqual([path.name for path in killed.iterdir()
                          if path.name in ("studio.sqlite3-wal", "studio.sqlite3-shm")], [])
        # The database that was set aside is complete on its own: the log was folded into it first.
        self.assertEqual([path.name for path in killed.iterdir() if path.name.startswith(result.replaced.name)],
                         [result.replaced.name])
        self.assertEqual(rows(killed / "studio.sqlite3"), self.at_backup)
        sources = {row[4] for row in rows(result.replaced)["programs"]}
        self.assertIn("only in the log", sources)

    def test_a_backup_with_an_older_schema_is_migrated_when_it_is_restored(self):
        next_version = schema.MIGRATIONS + ("CREATE TABLE notes (text TEXT NOT NULL) STRICT;",)
        with mock.patch.object(schema, "MIGRATIONS", next_version), \
                mock.patch.object(schema, "CURRENT_VERSION", len(next_version)):
            result = restore(self.backup, self.database)                # the backup has version 1
            self.assertEqual(result.report.schema_version, 2)
            self.assertTrue(examine(self.database).sound)
        connection = read_only(self.database)
        self.assertEqual(connection.execute("SELECT count(*) FROM notes").fetchone()[0], 0)
        connection.close()
        self.assertEqual(rows(self.database), self.at_backup)
        self.assertEqual(examine(self.backup).schema_version, 1)        # the backup file was not touched


# ------------------------------------------------------- init and the lock

class InitAndLockTests(unittest.TestCase):

    def setUp(self) -> None:
        self.database = temp_directory(self) / "instance" / "studio.sqlite3"

    def test_init_creates_a_private_database_at_the_current_schema_and_is_repeatable(self):
        report = initialize(self.database)
        self.assertTrue(report.sound)
        self.assertEqual(report.schema_version, schema.CURRENT_VERSION)
        self.assertEqual(dict(report.counts), {"accounts": 0, "programs": 0, "collections": 0, "cases": 0})
        self.assertEqual(stat.S_IMODE(self.database.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.database.parent.stat().st_mode), 0o700)
        store = SqliteStore(self.database)
        add_test_account(store)
        store.close()
        self.assertEqual(dict(initialize(self.database).counts)["accounts"], 1)      # nothing is reset

    def test_only_one_process_holds_a_database_at_a_time(self):
        with exclusive_use(self.database):
            lock = self.database.with_name("studio.sqlite3.lock")
            self.assertEqual(lock.read_text().strip(), str(os.getpid()))
            self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)
            with self.assertRaisesRegex(DatabaseInUse, f"pid {os.getpid()}"):
                with exclusive_use(self.database):
                    self.fail("a second holder got in")
            with self.assertRaises(DatabaseInUse):
                initialize(self.database)
        with exclusive_use(self.database):            # released at the end of the block
            pass

    def test_databases_in_different_files_do_not_block_each_other(self):
        other = self.database.with_name("other.sqlite3")
        with exclusive_use(self.database), exclusive_use(other):
            pass


# ------------------------------------------------------- the real commands

class CommandLineTests(ToolTestCase):

    def test_check_exits_0_for_a_sound_database_and_1_with_the_problem_otherwise(self):
        sound = run_tool("check", "--db", self.database)
        self.assertEqual(sound.returncode, 0, sound.stderr)
        self.assertIn("Schema version: 1 (current)", sound.stdout)
        self.assertIn("Integrity: ok", sound.stdout)
        self.assertIn("Records: 1 accounts, 2 programs, 1 collections, 2 cases", sound.stdout)
        self.database.write_bytes(self.database.read_bytes()[:5000])
        damaged = run_tool("check", "--db", self.database)
        self.assertEqual(damaged.returncode, 1)
        self.assertIn("PROBLEM: it is not a usable SQLite database", damaged.stderr)
        missing = run_tool("check", "--db", self.directory / "none.sqlite3")
        self.assertEqual(missing.returncode, 1)
        self.assertIn("PROBLEM: there is no database file", missing.stderr)
        self.assertFalse((self.directory / "none.sqlite3").exists())

    def test_backup_then_restore_through_the_commands(self):
        at_backup = rows(self.database)
        made = run_tool("backup", "--db", self.database)
        self.assertEqual(made.returncode, 0, made.stderr)
        backup = Path(made.stdout.splitlines()[0].split(": ", 1)[1].rsplit(" (", 1)[0])
        self.assertTrue(backup.is_file(), made.stdout)
        self.assertIn("Checked:        schema version 1; integrity ok; 1 accounts, 2 programs", made.stdout)
        self.assertIn("no password or session", made.stdout)
        verified = subprocess.run(["shasum", "-a", "256", "-c", backup.name + ".sha256"], cwd=backup.parent,
                                  capture_output=True, text=True, timeout=30)
        self.assertEqual((verified.returncode, verified.stdout.strip()), (0, f"{backup.name}: OK"))

        self.change_the_database()
        restored = run_tool("restore", "--db", self.database, "--from", backup)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertIn(f"Restored: {self.database}", restored.stdout)
        self.assertIn("The previous database was kept as", restored.stdout)
        self.assertIn("Everyone signs in again", restored.stdout)
        self.assertEqual(rows(self.database), at_backup)

    def test_refusals_exit_1_and_say_why(self):
        backup = back_up(self.database).path
        data = bytearray(backup.read_bytes())
        data[-1] ^= 0xFF
        backup.write_bytes(data)
        before = sha256(self.database)
        refused = run_tool("restore", "--db", self.database, "--from", backup)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("restore refused: the backup does not match its checksum", refused.stderr)
        self.assertEqual(refused.stdout, "")
        self.assertEqual(sha256(self.database), before)
        nothing = run_tool("backup", "--db", self.directory / "none.sqlite3")
        self.assertEqual((nothing.returncode, nothing.stdout), (1, ""))
        self.assertIn("backup refused: there is no database file", nothing.stderr)
        self.assertEqual(run_tool("restore", "--db", self.database).returncode, 2)       # --from is required

    def test_init_through_the_command(self):
        fresh = temp_directory(self) / "new" / "studio.sqlite3"
        made = run_tool("init", "--db", fresh)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertIn(f"Database ready: {fresh}", made.stdout)
        self.assertIn("Records: 0 accounts, 0 programs, 0 collections, 0 cases", made.stdout)


class LiveServerTests(unittest.TestCase):
    """The commands against a running server, with a real account and the production password work factor."""

    USERNAME = "backup-test-user"
    FIRST_PASSWORD = "the password when the backup was made"
    SECOND_PASSWORD = "a password chosen after the backup"

    def setUp(self) -> None:
        self.database = temp_directory(self) / "instance" / "studio.sqlite3"
        self.site = start_site(self.database)
        self.addCleanup(lambda: self.site.stop())
        self.browser = SiteClient(self.site.url)
        self.browser.fetch_token()
        self.assertEqual(self.browser.request("POST", "/auth/register", {
            "username": self.USERNAME, "password": self.FIRST_PASSWORD})[0], 200)
        self.assertEqual(self.browser.sign_in(self.USERNAME, self.FIRST_PASSWORD)[0], 200)
        self.assertEqual(self.browser.request("POST", "/programs", {"name": "before", "source": "1 + 2"})[0], 201)

    def program_names(self) -> list[str]:
        status, body, _headers = self.browser.request("GET", "/programs")
        self.assertEqual(status, 200, body)
        return [program["name"] for program in body["items"]]

    def test_a_second_server_on_the_same_database_refuses_to_start(self):
        second = subprocess.run([sys.executable, "-B", "-m", "MySolution", "--port", str(free_port()),
                                 "--db", str(self.database)], cwd=ASSIGN10_DIR, capture_output=True, text=True,
                                timeout=60)
        self.assertEqual(second.returncode, 1)
        self.assertIn(f"in use by another process (pid {self.site.process.pid})", second.stderr)
        self.assertNotIn("Running on", second.stderr)
        self.assertEqual(self.program_names(), ["before"])            # the first server is undisturbed
        refused = run_tool("init", "--db", self.database)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("init refused", refused.stderr)

    def test_the_lock_dies_with_the_server_that_held_it(self):
        self.site.stop(kill=True)                                     # no shutdown code runs
        self.site = start_site(self.database, port=self.site.port)
        self.assertEqual(self.browser.sign_in(self.USERNAME, self.FIRST_PASSWORD)[0], 200)
        self.assertEqual(self.program_names(), ["before"])

    def test_backup_while_serving_then_restore_after_stopping(self):
        session_id, token = self.browser.cookie("lambda_studio_session"), self.browser.token

        made = run_tool("backup", "--db", self.database)
        self.assertEqual(made.returncode, 0, made.stderr)
        backup = Path(made.stdout.splitlines()[0].split(": ", 1)[1].rsplit(" (", 1)[0])
        self.assertEqual(run_tool("check", "--db", self.database).returncode, 0)
        self.assertEqual(self.program_names(), ["before"])            # the server never stopped serving

        # The backup holds the verifier, and no password, session, or token in any form.
        stored = backup.read_bytes()
        self.assertIn(b"$argon2id$v=19$m=65536,t=3,p=1$", stored)
        for secret in (self.FIRST_PASSWORD, session_id, token, tokens.digest(session_id), tokens.digest(token)):
            self.assertNotIn(secret.encode(), stored)
        connection = read_only(backup)
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
        connection.close()
        self.assertEqual(tables, {"accounts", "programs", "collections", "cases"})        # no table of sessions

        # After the backup: a new program, and a new password.
        self.assertEqual(self.browser.request("POST", "/programs", {"name": "after", "source": "3"})[0], 201)
        status, body, _headers = self.browser.request("PUT", "/auth/password", {
            "current_password": self.FIRST_PASSWORD, "new_password": self.SECOND_PASSWORD})
        self.assertEqual(status, 200, body)
        self.browser.token = body["csrf_token"]

        # A restore is refused while the server runs, and changes nothing.
        refused = run_tool("restore", "--db", self.database, "--from", backup)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("restore refused: the database", refused.stderr)
        self.assertIn("is in use by another process", refused.stderr)
        self.assertEqual(self.program_names(), ["before", "after"])

        self.site.stop()
        restored = run_tool("restore", "--db", self.database, "--from", backup)
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.site = start_site(self.database, port=self.site.port)

        # No session survived, and the account is as it was when the backup was made.
        self.assertEqual(self.browser.request("GET", "/auth/me")[0], 401)
        self.assertEqual(self.browser.sign_in(self.USERNAME, self.SECOND_PASSWORD)[0], 401)
        self.assertEqual(self.browser.sign_in(self.USERNAME, self.FIRST_PASSWORD)[0], 200)
        self.assertEqual(self.program_names(), ["before"])
        self.assertEqual(run_tool("check", "--db", self.database).returncode, 0)


if __name__ == "__main__":
    unittest.main()
