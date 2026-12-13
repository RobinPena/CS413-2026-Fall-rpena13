"""Crash safety: a process killed in the middle of a change leaves either the
whole previous state or the whole new state, never a part of one, and the
database stays sound.

Each test runs crash_child.py as a real, separate process on a database file,
lets it die by SIGKILL at a chosen point (or kills it from outside at a random
moment), and then opens the file again, as a restarted server would. SQLite's
write-ahead log is what makes this work: a transaction's pages become visible
only when its commit record is in the log, and recovery on the next open
ignores a log that ends without one.

What this shows and what it cannot: a killed process loses nothing that the
operating system already holds, so these tests prove atomicity and recovery.
Surviving a power cut also needs the commit to be on the disk itself; that is
what synchronous=FULL and fullfsync are for (store.py), and no test here can
cut the power.

Every child process is bounded by a timeout, and none outlives its test.
"""
from __future__ import annotations

import random
import signal
import subprocess
import sys
import time
import unittest

from MySolution.limits import Limits
from MySolution.models import ExpectedValue
from MySolution.service import StudioService
from MySolution.store import SqliteStore

from .db_support import add_test_account, temp_directory
from .process_support import ASSIGN10_DIR
from .unit_support import case_input, collection_input, if_match, program_input

BEFORE_COMMIT = ("after_change_1", "after_change_2", "half_cases", "before_commit")
CHILD_TIMEOUT = 30


class CrashTestCase(unittest.TestCase):
    """A database holding one program (revision 1) and one collection with three cases (revision 4)."""

    def setUp(self) -> None:
        self.database = temp_directory(self) / "studio.sqlite3"
        store = SqliteStore(self.database)
        self.owner = add_test_account(store)
        library = StudioService(store, Limits(), owner_id=self.owner)
        self.program = library.create_program(program_input("counter", "version 1"))
        collection = library.create_collection(collection_input("cases"))
        for number in range(3):
            collection = library.add_case(collection.id, if_match(collection.revision), case_input(
                f"case-{number}", str(number), {"kind": "value", "value": str(number)}))
        self.collection = collection
        store.close()

    def child_command(self, point: str) -> list[str]:
        return [sys.executable, "-B", "-m", "MySolution.tests.crash_child", str(self.database), self.owner,
                self.collection.id, self.program.id, point]

    def crash_at(self, point: str) -> None:
        """Run the child until it kills itself at `point`."""
        result = subprocess.run(self.child_command(point), cwd=ASSIGN10_DIR, capture_output=True, text=True,
                                timeout=CHILD_TIMEOUT)
        self.assertEqual(result.returncode, -signal.SIGKILL,
                         f"the child did not die at {point}: status {result.returncode}\n{result.stderr}")

    def after_restart(self) -> tuple[SqliteStore, StudioService]:
        """Open the file again, as a restarted server does (migrations, then an integrity check)."""
        store = SqliteStore(self.database)
        self.addCleanup(store.close)
        self.assertEqual(store.integrity_problems(), [])
        return store, StudioService(store, Limits(), owner_id=self.owner)

    def assertWellFormed(self, library: StudioService) -> tuple[int, int]:
        """The invariants every committed state has; returns (cases, program revision)."""
        collection = library.get_collection(self.collection.id)
        program = library.get_program(self.program.id)
        count = len(collection.cases)
        self.assertEqual(collection.revision, 1 + count)             # one revision per case added
        self.assertEqual([case.name for case in collection.cases], [f"case-{n}" for n in range(count)])
        self.assertEqual([case.source for case in collection.cases], [str(n) for n in range(count)])
        self.assertEqual([case.expected for case in collection.cases], [ExpectedValue(str(n)) for n in range(count)])
        self.assertEqual(program.source, f"version {program.revision}")
        return count, program.revision


class KilledBeforeCommitTests(CrashTestCase):

    def test_a_collection_change_killed_before_its_commit_leaves_the_previous_collection(self):
        for point in BEFORE_COMMIT:
            with self.subTest(killed=point):
                self.crash_at(point)
                store, library = self.after_restart()
                self.assertEqual(library.get_collection(self.collection.id), self.collection)
                self.assertEqual(library.get_program(self.program.id), self.program)
                store.close()

    def test_a_program_change_killed_before_its_commit_leaves_the_previous_program(self):
        for point in ("program:after_change_1", "program:before_commit"):
            with self.subTest(killed=point):
                self.crash_at(point)
                store, library = self.after_restart()
                self.assertEqual(library.get_program(self.program.id), self.program)
                self.assertEqual(library.get_collection(self.collection.id), self.collection)
                store.close()

    def test_the_database_still_works_after_many_such_crashes(self):
        for point in BEFORE_COMMIT * 3:
            self.crash_at(point)
        _store, library = self.after_restart()
        self.assertEqual(library.get_collection(self.collection.id), self.collection)
        added = library.add_case(self.collection.id, if_match(4), case_input("case-3", "3", {"kind": "value", "value": "3"}))
        self.assertEqual((added.revision, len(added.cases)), (5, 4))
        self.assertEqual(self.assertWellFormed(library), (4, 1))


class KilledAfterCommitTests(CrashTestCase):

    def test_a_collection_change_killed_right_after_its_commit_is_there_whole(self):
        self.crash_at("after_commit")
        _store, library = self.after_restart()
        collection = library.get_collection(self.collection.id)
        self.assertEqual((collection.revision, len(collection.cases)), (5, 4))
        self.assertEqual(collection.cases[:3], self.collection.cases)          # the old cases, unchanged
        self.assertEqual((collection.cases[3].name, collection.cases[3].source), ("case-3", "3"))
        self.assertGreater(collection.updated_at, self.collection.updated_at)
        self.assertEqual(self.assertWellFormed(library), (4, 1))

    def test_a_program_change_killed_right_after_its_commit_is_there_whole(self):
        self.crash_at("program:after_commit")
        _store, library = self.after_restart()
        program = library.get_program(self.program.id)
        self.assertEqual((program.revision, program.source), (2, "version 2"))
        self.assertEqual(library.get_collection(self.collection.id), self.collection)

    def test_a_child_that_never_reaches_its_kill_point_is_noticed(self):
        result = subprocess.run(self.child_command("no_such_point"), cwd=ASSIGN10_DIR, capture_output=True,
                                text=True, timeout=CHILD_TIMEOUT)
        self.assertEqual(result.returncode, 3)       # so the tests above cannot pass without a real kill


class KilledAtRandomTests(CrashTestCase):

    ROUNDS = 10

    def test_a_writer_killed_at_random_moments_never_leaves_a_partial_change(self):
        moments = random.Random(413)                 # the same moments on every run
        progress = [(3, 1)]
        for round_number in range(self.ROUNDS):
            child = subprocess.Popen(self.child_command("loop"), cwd=ASSIGN10_DIR, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
            try:
                self.assertEqual(child.stdout.readline().strip(), "ready", child.stderr.read() if child.poll() else "")
                time.sleep(moments.uniform(0.01, 0.12))          # it is now writing as fast as it can
            finally:
                child.kill()
                child.wait(timeout=CHILD_TIMEOUT)
                child.stdout.close()
                child.stderr.close()
            self.assertEqual(child.returncode, -signal.SIGKILL)
            with self.subTest(round=round_number):
                store, library = self.after_restart()
                state = self.assertWellFormed(library)
                # Nothing that was committed before is ever lost.
                self.assertGreaterEqual(state[0], progress[-1][0])
                self.assertGreaterEqual(state[1], progress[-1][1])
                progress.append(state)
                store.close()
        self.assertGreater(progress[-1][0], 3 + self.ROUNDS, f"the writer made too little progress: {progress}")


if __name__ == "__main__":
    unittest.main()
