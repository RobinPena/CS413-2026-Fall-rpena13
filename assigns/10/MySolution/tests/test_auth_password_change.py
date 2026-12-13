"""PUT /api/v1/auth/password through HTTP: the current password is verified,
the verifier is replaced, every session of the account ends, and this browser
gets a new session and CSRF token. Also: verifiers are upgraded at sign-in.
"""
from __future__ import annotations

import unittest

from argon2 import extract_parameters

from MySolution.app import create_app

from .auth_support import OTHER_PASSWORD, PASSWORD, AuthTestCase, Browser

THIRD_PASSWORD = "nine quick yellow kites aloft"


def change(browser: Browser, current: str = PASSWORD, new: str = OTHER_PASSWORD):
    return browser.put("/auth/password", {"current_password": current, "new_password": new})


class PasswordChangeTests(AuthTestCase):

    def setUp(self) -> None:
        super().setUp()
        self.browser = self.signed_in("alice")

    def test_the_new_password_replaces_the_old_one(self):
        before = self.stored_verifier("alice")
        response = change(self.browser)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json), {"account", "csrf_token"})
        after = self.stored_verifier("alice")
        self.assertNotEqual(after, before)
        self.assertTrue(after.startswith("$argon2id$"))
        self.assertError(self.new_browser(address="203.0.113.1").sign_in("alice", PASSWORD),
                         401, "invalid_credentials")
        self.assertEqual(self.new_browser(address="203.0.113.2").sign_in("alice", OTHER_PASSWORD).status_code, 200)

    def test_the_account_keeps_its_id_and_username(self):
        before = self.browser.get("/auth/me").json["account"]
        self.assertEqual(change(self.browser).json["account"], before)
        self.assertEqual(self.browser.get("/auth/me").json["account"], before)

    def test_this_browser_gets_a_new_session_and_the_old_identifier_dies(self):
        old_session = self.browser.session_id
        response = change(self.browser)
        new_session = self.browser.session_id
        self.assertNotEqual(new_session, old_session)
        self.assertIn("lambda_studio_session", self.browser.set_cookie_headers(response))
        self.assertSignedIn(self.browser, "alice")
        thief = self.new_browser()
        thief.set_session_cookie(old_session)
        self.assertSignedOut(thief)

    def test_every_other_session_of_the_account_ends(self):
        phone = self.new_browser(address="203.0.113.7")
        tablet = self.new_browser(address="203.0.113.8")
        for other in (phone, tablet):
            self.assertEqual(other.sign_in("alice").status_code, 200)
        bob = self.signed_in("bob", address="203.0.113.9")
        self.assertEqual(change(self.browser).status_code, 200)
        self.assertSignedOut(phone)
        self.assertSignedOut(tablet)
        self.assertError(phone.get("/programs"), 401, "authentication_required")
        self.assertSignedIn(self.browser, "alice")
        self.assertSignedIn(bob, "bob")                        # another account is untouched

    def test_the_old_csrf_token_dies_and_the_new_one_works(self):
        old_token = self.browser.token
        new_token = change(self.browser).json["csrf_token"]
        self.assertNotEqual(new_token, old_token)
        program = {"name": "p", "source": "1 + 2"}
        self.assertError(self.browser.post("/programs", program, token=old_token), 403, "csrf_failed", check="token")
        self.assertEqual(self.browser.post("/programs", program, token=new_token).status_code, 201)

    def test_a_wrong_current_password_changes_nothing(self):
        before = self.stored_verifier("alice")
        session = self.browser.session_id
        for wrong in (OTHER_PASSWORD, PASSWORD + " ", "", "x" * 300):
            with self.subTest(wrong=wrong):
                error = self.assertInvalid(change(self.browser, current=wrong), "current_password",
                                           "incorrect_password")
                self.assertEqual(error["message"], "The current password is incorrect.")
        self.assertEqual(self.stored_verifier("alice"), before)
        self.assertEqual(self.browser.session_id, session)
        self.assertSignedIn(self.browser, "alice")
        self.assertEqual(self.new_browser(address="203.0.113.1").sign_in("alice", PASSWORD).status_code, 200)

    def test_the_new_password_must_meet_the_policy(self):
        before = self.stored_verifier("alice")
        self.assertInvalid(change(self.browser, new="too short"), "new_password", "too_short", limit=15)
        self.assertInvalid(change(self.browser, new="x" * 257), "new_password", "too_long", limit=256)
        self.assertInvalid(change(self.browser, new="passwordpassword1"), "new_password", "blocklisted")
        username_based = self.assertInvalid(change(self.browser, new="Alice alice ALICE 2026"),
                                            "new_password", "blocklisted")
        self.assertIn("your username", username_based["message"])
        self.assertEqual(self.stored_verifier("alice"), before)
        self.assertSignedIn(self.browser, "alice")

    def test_the_body_must_be_exactly_the_two_passwords(self):
        put = lambda body: self.browser.put("/auth/password", body)
        self.assertInvalid(put({"new_password": OTHER_PASSWORD}), "current_password", "missing")
        self.assertInvalid(put({"current_password": PASSWORD}), "new_password", "missing")
        self.assertInvalid(put({"current_password": PASSWORD, "new_password": 123}), "new_password", "wrong_type")
        self.assertInvalid(put({"current_password": PASSWORD, "new_password": OTHER_PASSWORD,
                                "username": "bob"}), "username", "unknown_field")
        self.assertInvalid(put({"current_password": PASSWORD, "new_password": OTHER_PASSWORD,
                                "id": "usr_someone_else"}), "id", "server_managed_field")

    def test_it_needs_a_session(self):
        stranger = self.new_browser()
        stranger.fetch_token()
        self.assertError(change(stranger), 401, "authentication_required")

    def test_the_password_can_be_changed_again_with_the_new_session(self):
        self.browser.token = change(self.browser).json["csrf_token"]
        self.browser.token = change(self.browser, current=OTHER_PASSWORD, new=THIRD_PASSWORD).json["csrf_token"]
        self.assertEqual(self.new_browser(address="203.0.113.3").sign_in("alice", THIRD_PASSWORD).status_code, 200)


class VerifierUpgradeTests(AuthTestCase):
    """A verifier records its own parameters, so it can be replaced by a
    stronger one at the next successful sign-in."""

    def test_sign_in_upgrades_a_verifier_made_with_older_parameters(self):
        self.browser.register("alice")
        old = self.stored_verifier("alice")
        self.assertEqual(extract_parameters(old).memory_cost, 8)

        # The same database, served by a deployment with a higher work factor.
        stronger = create_app(store=self.store, auth=self.new_auth_service(memory_kib=32, time_cost=2))
        failed = Browser(stronger, address="203.0.113.1")
        self.assertError(failed.sign_in("alice", OTHER_PASSWORD), 401, "invalid_credentials")
        self.assertEqual(self.stored_verifier("alice"), old)           # a failed sign-in upgrades nothing

        with self.assertLogs("MySolution.auth.service", "INFO") as logs:
            self.assertEqual(Browser(stronger).sign_in("alice").status_code, 200)
        self.assertTrue(any("upgraded to the current parameters" in line for line in logs.output))
        new = self.stored_verifier("alice")
        parameters = extract_parameters(new)
        self.assertEqual((parameters.memory_cost, parameters.time_cost), (32, 2))
        self.assertEqual(Browser(stronger, address="203.0.113.2").sign_in("alice").status_code, 200)
        self.assertEqual(self.stored_verifier("alice"), new)           # already current: left alone


if __name__ == "__main__":
    unittest.main()
