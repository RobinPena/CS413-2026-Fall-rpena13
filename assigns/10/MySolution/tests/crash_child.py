"""A separate process that changes the library and is killed part-way through.

Run by test_crash.py, never by hand:

    python -B -m MySolution.tests.crash_child DATABASE OWNER_ID COLLECTION_ID PROGRAM_ID POINT

It opens the real SqliteStore on DATABASE and makes one change through the
real StudioService. The store's connection is wrapped so that the process
kills itself (SIGKILL: no cleanup, no flushing, nothing runs afterwards) at
POINT:

    after_change_1    add a case: the collection row is updated, its cases are not yet
    after_change_2    add a case: the old cases are deleted, the new ones not yet written
    half_cases        add a case: half of the new cases are written
    before_commit     add a case: every statement has run, COMMIT has not
    after_commit      add a case: COMMIT has returned, nothing else has happened
    program:after_change_1, program:before_commit, program:after_commit
                      the same for replacing a program (one statement)
    loop              add cases and replace the program for ever, until killed from outside

If the chosen point is never reached, the process exits with status 3, so a
test cannot pass by accident.
"""
from __future__ import annotations

import os
import signal
import sys

from MySolution.limits import Limits
from MySolution.service import StudioService
from MySolution.store import SqliteStore
from MySolution.validation import case_fields, parse_if_match, program_fields

# The loop adds far more cases than the documented limits allow in one collection.
LIMITS = Limits(max_cases_per_collection=10**6, max_storage_bytes=10**9)
CHANGES = ("INSERT", "UPDATE", "DELETE")


def die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


class DyingConnection:
    """The store's connection, except that the process dies at one chosen point."""

    def __init__(self, real, point: str) -> None:
        self._real = real
        self._point = point
        self._changes = 0

    @property
    def in_transaction(self) -> bool:
        return self._real.in_transaction

    def execute(self, sql: str, *parameters):
        if sql == "COMMIT":
            if self._point == "before_commit":
                die()
            result = self._real.execute(sql, *parameters)
            if self._point == "after_commit":
                die()
            return result
        result = self._real.execute(sql, *parameters)
        if sql.lstrip().upper().startswith(CHANGES):
            self._changes += 1
            if self._point == f"after_change_{self._changes}":
                die()
        return result

    def executemany(self, sql: str, rows):
        rows = list(rows)
        if self._point == "half_cases":
            self._real.executemany(sql, rows[:len(rows) // 2])
            die()
        return self._real.executemany(sql, rows)

    def close(self) -> None:
        self._real.close()


def case(number: int):
    return case_fields({"name": f"case-{number}", "source": str(number),
                        "expected": {"kind": "value", "value": str(number)}}, LIMITS)


def revision(number: int):
    return parse_if_match(f'"{number}"')


def main(database: str, owner_id: str, collection_id: str, program_id: str, point: str) -> None:
    store = SqliteStore(database)
    library = StudioService(store, LIMITS, owner_id=owner_id)
    collection = library.get_collection(collection_id)
    program = library.get_program(program_id)

    if point == "loop":
        print("ready", flush=True)
        while True:
            collection = library.add_case(collection.id, revision(collection.revision), case(len(collection.cases)))
            program = library.replace_program(program.id, revision(program.revision), program_fields(
                {"name": program.name, "source": f"version {program.revision + 1}"}, LIMITS))

    on_program = point.startswith("program:")
    store._connection = DyingConnection(store._connection, point.removeprefix("program:"))
    if on_program:
        library.replace_program(program.id, revision(program.revision), program_fields(
            {"name": program.name, "source": f"version {program.revision + 1}"}, LIMITS))
    else:
        library.add_case(collection.id, revision(collection.revision), case(len(collection.cases)))
    sys.exit(3)        # the kill point was never reached


if __name__ == "__main__":
    main(*sys.argv[1:])
