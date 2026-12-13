"""Test-only fixtures: a fresh database file per test, and accounts made
without registration.

temp_store() opens a real SqliteStore, with the production schema and
durability settings, on a new file in a temporary directory that is removed
when the test ends.

add_test_account() writes an account row directly. It skips registration and
password hashing, and its verifier string is not an Argon2 hash, so the
account can never sign in. Tests use it when they need an owner and are not
about authentication. The authentication tests register and sign in for real.
"""
from __future__ import annotations

import secrets
import tempfile
import unittest
from pathlib import Path

from MySolution.models import Account
from MySolution.store import SqliteStore

TEST_ONLY_VERIFIER = "test-only account: no password verifies against this"
CREATED_AT = "2026-12-07T12:00:00.000Z"


def temp_directory(test: unittest.TestCase) -> Path:
    directory = tempfile.TemporaryDirectory(prefix="lambda-studio-test-")
    test.addCleanup(directory.cleanup)
    return Path(directory.name)


def temp_store(test: unittest.TestCase, store_class: type[SqliteStore] = SqliteStore) -> SqliteStore:
    """A store on a new database file, closed and deleted after the test."""
    store = store_class(temp_directory(test) / "studio.sqlite3")
    test.addCleanup(store.close)     # cleanups run last-in, first-out: close, then delete
    return store


def add_test_account(store: SqliteStore, username: str = "alice") -> str:
    """Insert an account directly (test-only) and return its ID."""
    account_id = "usr_test_" + secrets.token_urlsafe(9)
    with store.transaction():
        added = store.add_account(Account(account_id, username, CREATED_AT, CREATED_AT),
                                  username.lower(), TEST_ONLY_VERIFIER)
    assert added, f"the test username {username!r} is already taken"
    return account_id
