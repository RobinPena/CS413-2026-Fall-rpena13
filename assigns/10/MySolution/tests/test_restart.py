"""Restarting the real server: accounts and library records survive, and
sessions do not.

The server is started exactly as the README starts it (python -m MySolution),
with the production password work factor, on a database file in a temporary
directory. Nothing is mocked: registration, sign-in, cookies, CSRF tokens,
and SQLite are all real. The same browser profile (cookie jar) is used before
and after the restart.
"""
from __future__ import annotations

import unittest

from MySolution.store import SqliteStore

from .db_support import temp_directory
from .process_support import SiteClient, start_site

USERNAME = "restart-test-user"
PASSWORD = "a long passphrase for the restart test"
FACTORIAL = ("let fact : sint -> sint = fix fact(n: sint): sint => "
             "if n <= 1 then 1 else n * fact(n - 1) in fact(6) end")


class RestartTests(unittest.TestCase):

    def setUp(self) -> None:
        self.database = temp_directory(self) / "studio.sqlite3"
        self.site = start_site(self.database)
        self.addCleanup(lambda: self.site.stop())
        self.browser = SiteClient(self.site.url)

    def save_some_work(self) -> dict:
        """Register, sign in, and save a program and a collection; return what the server holds."""
        browser = self.browser
        browser.fetch_token()
        status, _body, _headers = browser.request("POST", "/auth/register",
                                                  {"username": USERNAME, "password": PASSWORD})
        self.assertEqual(status, 200)
        self.assertEqual(browser.sign_in(USERNAME, PASSWORD)[0], 200)
        status, body, _headers = browser.request("POST", "/programs", {"name": "factorial", "source": "1"})
        self.assertEqual(status, 201)
        program_id = body["program"]["id"]
        status, _body, headers = browser.request("PUT", f"/programs/{program_id}",
                                                 {"name": "factorial", "source": FACTORIAL}, if_match='"1"')
        self.assertEqual((status, headers["ETag"]), (200, '"2"'))
        browser.request("POST", "/programs", {"name": "second", "source": "1 + 2"})
        status, body, _headers = browser.request("POST", "/collections", {"name": "smoke"})
        collection_id = body["collection"]["id"]
        for revision, case in enumerate([
                {"name": "value", "source": FACTORIAL, "expected": {"kind": "value", "value": "720"}},
                {"name": "type error", "source": "1 + true", "expected": {"kind": "error", "category": "type"}}], 1):
            status, _body, _headers = browser.request("POST", f"/collections/{collection_id}/cases", case,
                                                      if_match=f'"{revision}"')
            self.assertEqual(status, 201)
        return self.what_the_server_holds()

    def what_the_server_holds(self) -> dict:
        held = {}
        for path in ("/auth/me", "/programs", "/collections"):
            status, body, _headers = self.browser.request("GET", path)
            self.assertEqual(status, 200, body)
            held[path] = body
        return held

    def restart(self, *, kill: bool = False) -> str:
        """Stop the server, start it again on the same port and database; return the first run's log."""
        log = self.site.stop(kill=kill)
        self.site = start_site(self.database, port=self.site.port)
        return log

    def test_records_survive_a_restart_and_sessions_do_not(self):
        before = self.save_some_work()
        session_id, token = self.browser.cookie("lambda_studio_session"), self.browser.token
        first_log = self.restart()
        self.assertIn("LAMBDA-studio stopped; the database is closed.", first_log)

        # The browser still sends its cookie, but the server no longer knows the session.
        self.assertEqual(self.browser.cookie("lambda_studio_session"), session_id)
        for path in ("/auth/me", "/programs", "/collections"):
            status, body, _headers = self.browser.request("GET", path)
            self.assertEqual((status, body["error"]["code"]), (401, "authentication_required"), path)
        status, body, _headers = self.browser.request("POST", "/programs", {"name": "third", "source": "1"})
        self.assertEqual(status, 401)

        # Signing in again reaches exactly the records that were saved.
        self.assertEqual(self.browser.sign_in(USERNAME, PASSWORD)[0], 200)
        self.assertNotEqual(self.browser.cookie("lambda_studio_session"), session_id)
        self.assertEqual(self.what_the_server_holds(), before)
        self.assertEqual([p["name"] for p in before["/programs"]["items"]], ["factorial", "second"])
        self.assertEqual(before["/programs"]["items"][0]["revision"], 2)
        self.assertEqual([c["name"] for c in before["/collections"]["items"][0]["cases"]], ["value", "type error"])

        # Neither run logged a secret, request lines included.
        second_log = self.site.stop()
        logs = first_log + second_log
        self.assertIn("Sessions are kept in memory", logs)
        self.assertIn('"POST /api/v1/auth/login HTTP/1.1" 200', logs)
        for secret in (PASSWORD, session_id, token, self.browser.cookie("lambda_studio_session"),
                       self.browser.token, "$argon2"):
            self.assertNotIn(secret, logs)

        store = SqliteStore(self.database)
        self.addCleanup(store.close)
        self.assertEqual(store.integrity_problems(), [])
        with store.transaction():
            _account, verifier = store.find_credentials(USERNAME)
        self.assertTrue(verifier.startswith("$argon2id$v=19$m=65536,t=3,p=1$"))     # the production work factor

    def test_committed_records_survive_the_process_being_killed(self):
        before = self.save_some_work()
        self.restart(kill=True)                       # SIGKILL: no shutdown code runs at all
        self.assertEqual(self.browser.request("GET", "/auth/me")[0], 401)
        self.assertEqual(self.browser.sign_in(USERNAME, PASSWORD)[0], 200)
        self.assertEqual(self.what_the_server_holds(), before)
        self.site.stop()
        store = SqliteStore(self.database)
        self.addCleanup(store.close)
        self.assertEqual(store.integrity_problems(), [])


if __name__ == "__main__":
    unittest.main()
