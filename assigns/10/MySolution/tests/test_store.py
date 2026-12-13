"""The SQLite store at the persistence boundary: connection settings, schema
and migrations, data that survives closing and reopening the database,
transactions that commit completely or not at all, and owner scoping inside
the store itself.
"""
from __future__ import annotations

import os
import sqlite3
import stat
import unittest
from dataclasses import replace
from unittest import mock

from MySolution import schema
from MySolution.limits import Limits
from MySolution.models import Case, ExpectedValue, Program
from MySolution.schema import SchemaError
from MySolution.service import StudioService
from MySolution.store import SqliteStore, StorageError, connect

from .db_support import CREATED_AT, add_test_account, temp_directory, temp_store
from .unit_support import case_input, collection_input, if_match, page, program_input


def service(store: SqliteStore, owner_id: str) -> StudioService:
    return StudioService(store, Limits(), owner_id=owner_id)


def program(program_id: str = "prg_store_test", name: str = "p") -> Program:
    return Program(id=program_id, name=name, source="1 + 1", description="",
                   created_at=CREATED_AT, updated_at=CREATED_AT, revision=1)


class ConnectionSettingsTests(unittest.TestCase):

    def test_every_connection_is_durable_and_enforces_foreign_keys(self):
        path = temp_directory(self) / "settings.sqlite3"
        connection = connect(path)
        self.addCleanup(connection.close)
        pragma = lambda name: connection.execute(f"PRAGMA {name}").fetchone()[0]
        self.assertEqual(pragma("journal_mode"), "wal")
        self.assertEqual(pragma("synchronous"), 2)            # FULL
        self.assertEqual(pragma("fullfsync"), 1)
        self.assertEqual(pragma("foreign_keys"), 1)
        self.assertFalse(connection.in_transaction)           # autocommit: explicit BEGIN only

    def test_a_new_database_is_private_and_at_the_current_schema(self):
        directory = temp_directory(self) / "instance"
        store = SqliteStore(directory / "studio.sqlite3")
        self.addCleanup(store.close)
        self.assertEqual(stat.S_IMODE(os.stat(directory).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(store.path).st_mode), 0o600)
        with sqlite3.connect(store.path) as check:
            self.assertEqual(check.execute("PRAGMA user_version").fetchone()[0], schema.CURRENT_VERSION)
            tables = {row[0] for row in check.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
        self.assertEqual(tables, {"accounts", "programs", "collections", "cases"})
        self.assertEqual(store.integrity_problems(), [])


class SchemaVersionTests(unittest.TestCase):

    def test_a_newer_schema_is_refused_not_guessed_at(self):
        path = temp_directory(self) / "newer.sqlite3"
        with sqlite3.connect(path) as raw:
            raw.execute("PRAGMA user_version = 99")
        with self.assertRaises(SchemaError):
            SqliteStore(path)

    def test_an_interrupted_migration_leaves_the_previous_version(self):
        path = temp_directory(self) / "migrate.sqlite3"
        SqliteStore(path).close()                               # version 1
        broken = schema.MIGRATIONS + ("CREATE TABLE half_done (x INTEGER) STRICT; NOT VALID SQL;",)
        with mock.patch.object(schema, "MIGRATIONS", broken), \
                mock.patch.object(schema, "CURRENT_VERSION", len(broken)):
            with self.assertRaises(sqlite3.OperationalError):
                SqliteStore(path)
        with sqlite3.connect(path) as check:
            self.assertEqual(check.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(check.execute("SELECT count(*) FROM sqlite_schema "
                                           "WHERE name = 'half_done'").fetchone()[0], 0)

    def test_a_file_that_is_not_a_database_is_refused(self):
        path = temp_directory(self) / "garbage.sqlite3"
        path.write_bytes(b"this is not an SQLite database file" * 200)
        with self.assertRaises(sqlite3.DatabaseError):
            SqliteStore(path)


class ReopenTests(unittest.TestCase):
    """What a restart does to the store: close it, open the same file again."""

    def test_records_survive_closing_and_reopening(self):
        path = temp_directory(self) / "studio.sqlite3"
        store = SqliteStore(path)
        owner = add_test_account(store)
        library = service(store, owner)
        first = library.create_program(program_input("first", "1 + 2"))
        library.replace_program(first.id, if_match(1), program_input("first", "40 + 2"))
        library.create_program(program_input("second"))
        collection = library.create_collection(collection_input("smoke", description="d"))
        library.add_case(collection.id, if_match(1), case_input("value case"))
        collection = library.add_case(collection.id, if_match(2), case_input(
            "type case", "1 + true", {"kind": "error", "category": "type"}))
        before_programs = library.list_programs(page(100)).items
        store.close()

        reopened = SqliteStore(path)
        self.addCleanup(reopened.close)
        library = service(reopened, owner)
        self.assertEqual(library.list_programs(page(100)).items, before_programs)
        self.assertEqual([p.name for p in before_programs], ["first", "second"])   # creation order
        self.assertEqual(library.get_program(first.id).revision, 2)
        self.assertEqual(library.get_collection(collection.id), collection)
        self.assertEqual([c.name for c in collection.cases], ["value case", "type case"])
        self.assertEqual(reopened.get_account(owner).username, "alice")
        self.assertEqual(reopened.integrity_problems(), [])


class TransactionTests(unittest.TestCase):

    def setUp(self):
        self.store = temp_store(self)
        self.owner = add_test_account(self.store)
        self.library = service(self.store, self.owner)

    def test_an_exception_inside_a_transaction_rolls_back_every_change(self):
        kept = self.library.create_program(program_input("kept"))
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.save_program(self.owner, program("prg_rolled_back", "gone"))
                self.store.delete_program(self.owner, kept.id)
                raise RuntimeError("fails after two changes")
        self.assertEqual([p.name for p in self.library.list_programs(page(100)).items], ["kept"])

    def test_a_collection_write_that_fails_part_way_leaves_the_previous_collection(self):
        collection = self.library.create_collection(collection_input("c"))
        collection = self.library.add_case(collection.id, if_match(1), case_input("one"))
        # Two cases with one name break the cases table's UNIQUE constraint,
        # but only at the second INSERT, after the collection row was updated
        # and the old cases were deleted.
        twin = Case(id="case_twin", name="dup", source="1", expected=ExpectedValue("1"), description="")
        broken = replace(collection, revision=3, name="renamed",
                         cases=(twin, replace(twin, id="case_twin2")))
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.transaction():
                self.store.save_collection(self.owner, broken)
        self.assertEqual(self.library.get_collection(collection.id), collection)

    def test_a_failed_commit_is_not_reported_as_success(self):
        real = self.store._connection

        class CommitFails:
            """The real connection, except that COMMIT reports a disk failure."""
            in_transaction = property(lambda _self: real.in_transaction)

            def execute(self, sql, *args):
                if sql == "COMMIT":
                    raise sqlite3.OperationalError("disk I/O error")
                return real.execute(sql, *args)

            def executemany(self, *args):
                return real.executemany(*args)

        with mock.patch.object(self.store, "_connection", CommitFails()):
            with self.assertRaises(sqlite3.OperationalError):
                self.library.create_program(program_input("never saved"))
        self.assertEqual(self.store.program_count(self.owner), 0)


class OwnerScopeTests(unittest.TestCase):
    """The store itself never lets one owner's call touch another's rows."""

    def setUp(self):
        self.store = temp_store(self)
        self.alice = add_test_account(self.store, "alice")
        self.bob = add_test_account(self.store, "bob")
        with self.store.transaction():
            self.store.save_program(self.alice, program("prg_alices"))

    def test_another_owner_cannot_read_update_or_delete_a_row(self):
        with self.store.transaction():
            self.assertIsNone(self.store.get_program(self.bob, "prg_alices"))
            self.assertIsNone(self.store.find_program_by_name(self.bob, "p"))
            self.assertEqual(self.store.all_programs(self.bob), ())
        for change in (lambda: self.store.save_program(self.bob, replace(program("prg_alices"), name="taken")),
                       lambda: self.store.delete_program(self.bob, "prg_alices")):
            with self.assertRaises(StorageError):
                with self.store.transaction():
                    change()
        with self.store.transaction():
            self.assertEqual(self.store.get_program(self.alice, "prg_alices"), program("prg_alices"))

    def test_another_owner_cannot_read_update_or_delete_a_collection(self):
        library = service(self.store, self.alice)
        collection = library.create_collection(collection_input("alices cases"))
        collection = library.add_case(collection.id, if_match(1), case_input("k"))
        with self.store.transaction():
            self.assertIsNone(self.store.get_collection(self.bob, collection.id))
            self.assertIsNone(self.store.find_collection_by_name(self.bob, "alices cases"))
            self.assertEqual(self.store.all_collections(self.bob), ())
            self.assertEqual(self.store.collection_count(self.bob), 0)
        for change in (lambda: self.store.save_collection(self.bob, replace(collection, name="taken", cases=())),
                       lambda: self.store.delete_collection(self.bob, collection.id)):
            with self.assertRaises(StorageError):
                with self.store.transaction():
                    change()
        with self.store.transaction():
            self.assertEqual(self.store.get_collection(self.alice, collection.id), collection)   # its case too
            self.assertEqual(self.store.collection_count(self.alice), 1)

    def test_records_need_an_existing_owner(self):
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.transaction():
                self.store.save_program("usr_nobody", program("prg_orphan"))

    def test_quotes_in_values_are_data_not_sql(self):
        tricky = "x' OR '1'='1"
        with self.store.transaction():
            self.assertIsNone(self.store.find_program_by_name(self.bob, tricky))
            self.assertIsNone(self.store.get_program(tricky, "prg_alices"))
            self.store.save_program(self.bob, program("prg_bobs", tricky))
            self.assertEqual(self.store.find_program_by_name(self.bob, tricky).id, "prg_bobs")

    def test_removing_an_account_removes_everything_it_owns_in_one_step(self):
        library = service(self.store, self.alice)
        collection = library.create_collection(collection_input("c"))
        library.add_case(collection.id, if_match(1), case_input("k"))
        service(self.store, self.bob).create_program(program_input("bobs"))
        with self.store.transaction():
            self.store._connection.execute("DELETE FROM accounts WHERE id = ?", (self.alice,))
        counts = {table: self.store._connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                  for table in ("accounts", "programs", "collections", "cases")}
        self.assertEqual(counts, {"accounts": 1, "programs": 1, "collections": 0, "cases": 0})
        self.assertEqual(self.store.integrity_problems(), [])



if __name__ == "__main__":
    unittest.main()
