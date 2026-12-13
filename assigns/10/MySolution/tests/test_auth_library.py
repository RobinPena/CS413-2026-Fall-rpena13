"""The library routes behind real sessions: every program, collection, and
case route needs a live session, and the account it acts for is the one the
session belongs to, whatever else the request says.

test_access.py and test_ownership.py make the same points with a stand-in
for authentication; here accounts are registered and signed in for real.
"""
from __future__ import annotations

import unittest

from MySolution.auth import tokens

from .auth_support import OTHER_PASSWORD, PASSWORD, AuthTestCase
from .http_support import with_cursor
from .test_access import LIBRARY_ROUTES

CASE = {"name": "k", "source": "1", "expected": {"kind": "value", "value": "1"}}


class LibraryNeedsASessionTests(AuthTestCase):

    def assertAllRefused(self, browser) -> None:
        for method, path in LIBRARY_ROUTES:
            with self.subTest(method=method, path=path):
                body = {"name": "x", "source": "1"} if method in ("POST", "PUT") else None
                arguments = (method, path) + (() if body is None else (body,))
                response = browser.request(*arguments, if_match='"1"')
                self.assertError(response, 401, "authentication_required")
                self.assertNotIn("Location", response.headers)         # never a redirect to a sign-in page

    def test_a_browser_that_never_signed_in(self):
        self.assertAllRefused(self.browser)

    def test_an_anonymous_csrf_token_is_not_a_session(self):
        self.browser.fetch_token()                    # a valid token and Origin, but nobody signed in
        self.assertAllRefused(self.browser)

    def test_a_made_up_session_cookie(self):
        self.browser.set_session_cookie(tokens.new_secret())
        self.browser.fetch_token()
        self.assertAllRefused(self.browser)

    def test_after_signing_out(self):
        browser = self.signed_in("alice")
        stale_session, stale_token = browser.session_id, browser.token
        browser.sign_out()
        browser.set_session_cookie(stale_session)     # the old cookie and token, replayed
        browser.token = stale_token
        self.assertAllRefused(browser)

    def test_after_the_session_expired(self):
        browser = self.signed_in("alice")
        self.clock.advance(10 * 60)
        self.assertAllRefused(browser)

    def test_after_a_password_change_elsewhere(self):
        laptop, phone = self.signed_in("alice"), self.new_browser(address="203.0.113.7")
        phone.sign_in("alice")
        laptop.put("/auth/password", {"current_password": PASSWORD, "new_password": OTHER_PASSWORD})
        self.assertAllRefused(phone)

    def test_nothing_was_stored_by_any_refused_request(self):
        self.assertAllRefused(self.browser)
        with self.store.transaction():
            counts = [self.store._query(f"SELECT count(*) FROM {table}")[0][0]
                      for table in ("programs", "collections", "cases")]
        self.assertEqual(counts, [0, 0, 0])


class LibraryWithASessionTests(AuthTestCase):

    def test_a_signed_in_browser_can_use_every_library_route(self):
        browser = self.signed_in("alice")
        program = browser.post("/programs", {"name": "p", "source": "1 + 2"})
        self.assertEqual(program.status_code, 201)
        program_id = program.json["program"]["id"]
        self.assertEqual(browser.get("/programs").json["items"], [program.json["program"]])
        self.assertEqual(browser.get(f"/programs/{program_id}").headers["ETag"], '"1"')
        saved = browser.put(f"/programs/{program_id}", {"name": "p", "source": "40 + 2"}, if_match='"1"')
        self.assertEqual((saved.status_code, saved.headers["ETag"]), (200, '"2"'))
        stale = browser.put(f"/programs/{program_id}", {"name": "p", "source": "0"}, if_match='"1"')
        self.assertError(stale, 409, "revision_conflict", current_revision=2)

        collection = browser.post("/collections", {"name": "c"})
        collection_id = collection.json["collection"]["id"]
        added = browser.post(f"/collections/{collection_id}/cases", CASE, if_match='"1"')
        self.assertEqual(added.status_code, 201)
        case_id = added.json["collection"]["cases"][0]["id"]
        edited = browser.put(f"/collections/{collection_id}/cases/{case_id}", {**CASE, "source": "2"},
                             if_match='"2"')
        self.assertEqual(edited.json["collection"]["cases"][0]["source"], "2")
        self.assertEqual(browser.put(f"/collections/{collection_id}", {"name": "renamed"},
                                     if_match='"3"').status_code, 200)
        self.assertEqual(browser.get(f"/collections/{collection_id}").json["collection"]["revision"], 4)
        self.assertEqual(browser.delete(f"/collections/{collection_id}/cases/{case_id}",
                                        if_match='"4"').status_code, 200)
        self.assertEqual(browser.get("/collections").json["items"][0]["cases"], [])
        self.assertEqual(browser.delete(f"/collections/{collection_id}", if_match='"5"').status_code, 204)
        self.assertEqual(browser.delete(f"/programs/{program_id}", if_match='"2"').status_code, 204)
        self.assertEqual(browser.get("/programs").json["items"], [])

    def test_the_work_is_there_after_signing_out_and_in_again(self):
        browser = self.signed_in("alice")
        program = browser.post("/programs", {"name": "kept", "source": "1 + 2"}).json["program"]
        browser.sign_out()
        self.assertEqual(browser.sign_in("alice").status_code, 200)
        self.assertEqual(browser.get("/programs").json["items"], [program])


class OwnerComesFromTheSessionTests(AuthTestCase):

    def setUp(self) -> None:
        super().setUp()
        self.alice = self.signed_in("alice")
        self.bob = self.signed_in("bob", address="203.0.113.5")
        self.alice_id = self.alice.get("/auth/me").json["account"]["id"]
        self.program = self.alice.post("/programs", {"name": "alices", "source": "1 + 2"}).json["program"]

    def test_each_session_sees_only_its_own_accounts_records(self):
        self.assertEqual(self.alice.get("/programs").json["items"], [self.program])
        self.assertEqual(self.bob.get("/programs").json["items"], [])
        missing = self.bob.get(f"/programs/{self.program['id']}")
        unknown = self.bob.get("/programs/prg_ZZZZZZZZZZZZZZZZ")
        self.assertError(missing, 404, "record_not_found")
        self.assertEqual(missing.data.replace(self.program["id"].encode(), b"<id>"),
                         unknown.data.replace(b"prg_ZZZZZZZZZZZZZZZZ", b"<id>"))

    def test_naming_another_account_in_the_request_changes_nothing(self):
        impersonations = [{"headers": {"X-Account-Id": self.alice_id}},
                          {"headers": {"X-Owner-Id": self.alice_id, "X-User-Id": self.alice_id}},
                          {"headers": {"Authorization": f"Bearer {self.alice_id}"}},
                          {"headers": {"Cookie": f"account_id={self.alice_id}; owner_id={self.alice_id}"}}]
        for extra in impersonations:
            with self.subTest(extra=extra):
                self.assertEqual(self.bob.get("/programs", **extra).json["items"], [])
                self.assertError(self.bob.get(f"/programs/{self.program['id']}", **extra), 404, "record_not_found")
        self.assertInvalid(self.bob.get(f"/programs?owner_id={self.alice_id}"), "owner_id", "unknown_parameter")
        self.assertInvalid(self.bob.post("/programs", {"name": "x", "source": "1", "owner_id": self.alice_id}),
                           "owner_id", "unknown_field")
        created = self.bob.post("/programs", {"name": "bobs", "source": "1"}).json["program"]
        self.assertEqual([p["name"] for p in self.bob.get("/programs").json["items"]], ["bobs"])
        self.assertEqual([p["name"] for p in self.alice.get("/programs").json["items"]], ["alices"])
        self.assertNotIn("owner_id", created)

    def test_a_session_cannot_change_or_delete_another_accounts_record(self):
        program_id = self.program["id"]
        self.assertError(self.bob.put(f"/programs/{program_id}", {"name": "stolen", "source": "0"},
                                      if_match='"1"'), 404, "record_not_found")
        self.assertError(self.bob.delete(f"/programs/{program_id}", if_match='"1"'), 404, "record_not_found")
        self.assertEqual(self.alice.get(f"/programs/{program_id}").json["program"], self.program)

    def test_a_list_cursor_belongs_to_the_session_that_opened_it(self):
        for name in ("second", "third"):
            self.alice.post("/programs", {"name": name, "source": "1"})
        cursor = self.alice.get("/programs?limit=1").json["next_cursor"]
        self.assertInvalid(self.bob.get(with_cursor("/programs", cursor)), "cursor", "unknown_cursor")
        self.assertEqual([p["name"] for p in self.alice.get(with_cursor("/programs", cursor)).json["items"]],
                         ["second", "third"])


if __name__ == "__main__":
    unittest.main()
