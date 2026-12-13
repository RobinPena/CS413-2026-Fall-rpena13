"""Rate limits on sign-in, registration, and password change, through HTTP.

The limits are the production defaults unless a class says otherwise. A
hand-moved clock crosses the windows. Each Browser has its own network
address, which is the client key.
"""
from __future__ import annotations

import unittest

from MySolution.auth.throttle import Rule

from .auth_support import OTHER_PASSWORD, PASSWORD, AuthTestCase

WRONG = "definitely not the password"
MINUTE = 60


class SignInLockTests(AuthTestCase):
    """Five failed sign-ins lock one client out of one account for at most 15 minutes."""

    def setUp(self) -> None:
        super().setUp()
        self.browser.register("alice")
        self.attacker = self.new_browser(address="203.0.113.66")

    def fail(self, browser, times: int, username: str = "alice") -> None:
        for _ in range(times):
            self.assertError(browser.sign_in(username, WRONG), 401, "invalid_credentials")

    def test_the_sixth_attempt_is_refused_even_with_the_right_password(self):
        self.fail(self.attacker, 5)
        response = self.attacker.sign_in("alice", PASSWORD)
        error = self.assertError(response, 429, "rate_limited", retry_after=900)
        self.assertEqual(response.headers["Retry-After"], "900")
        self.assertEqual(error["message"], "Too many attempts. Try again in 15 minutes.")
        self.assertIsNone(self.attacker.session_id)

    def test_a_locked_attempt_does_no_password_check(self):
        self.fail(self.attacker, 5)
        checks = []
        real_verify = self.auth._verifiers.verify
        self.auth._verifiers.verify = lambda *args: checks.append(1) or real_verify(*args)
        for _ in range(20):
            self.assertEqual(self.attacker.sign_in("alice", WRONG).status_code, 429)
        self.assertEqual(checks, [])

    def test_the_lock_ends_on_time_however_hard_it_is_hammered(self):
        self.fail(self.attacker, 5)
        for minute in range(15):
            response = self.attacker.sign_in("alice", WRONG)
            self.assertError(response, 429, "rate_limited", retry_after=900 - minute * MINUTE)
            self.clock.advance(MINUTE)
        self.assertEqual(self.attacker.sign_in("alice", PASSWORD).status_code, 200)

    def test_the_account_owner_on_another_client_is_not_locked_out(self):
        self.fail(self.attacker, 5)
        self.assertEqual(self.attacker.sign_in("alice", WRONG).status_code, 429)
        owner = self.new_browser(address="198.51.100.77")
        self.assertEqual(owner.sign_in("alice", PASSWORD).status_code, 200)
        self.assertSignedIn(owner, "alice")

    def test_the_locked_client_can_still_use_other_accounts(self):
        self.attacker.register("bob")
        self.fail(self.attacker, 5)
        self.assertEqual(self.attacker.sign_in("alice", WRONG).status_code, 429)
        self.assertEqual(self.attacker.sign_in("bob", PASSWORD).status_code, 200)

    def test_an_unknown_username_locks_in_exactly_the_same_way(self):
        answers = {}
        for username, address in (("alice", "203.0.113.1"), ("nobody", "203.0.113.2")):
            browser = self.new_browser(address=address)
            self.fail(browser, 5, username)
            response = browser.sign_in(username, WRONG)
            answers[username] = (response.status_code, sorted(response.headers.items()), response.data)
        self.assertEqual(answers["alice"][0], 429)
        self.assertEqual(answers["alice"], answers["nobody"])

    def test_successes_are_not_failures(self):
        for _ in range(20):
            self.assertEqual(self.browser.sign_in("alice", PASSWORD).status_code, 200)
        self.fail(self.browser, 4)
        self.assertEqual(self.browser.sign_in("alice", PASSWORD).status_code, 200)     # the fifth attempt, right
        self.fail(self.browser, 1)                                                     # the fifth failure
        self.assertEqual(self.browser.sign_in("alice", PASSWORD).status_code, 429)

    def test_failures_age_out_one_by_one(self):
        for _ in range(5):
            self.fail(self.attacker, 1)
            self.clock.advance(MINUTE)                 # failures at minutes 0 to 4; now minute 5
        self.assertError(self.attacker.sign_in("alice", PASSWORD), 429, "rate_limited", retry_after=600)
        self.clock.advance(10 * MINUTE)                # minute 15: the first failure has left the window
        self.fail(self.attacker, 1)
        self.assertError(self.attacker.sign_in("alice", PASSWORD), 429, "rate_limited", retry_after=60)


class AccountWideLockTests(AuthTestCase):
    """Failures from many clients against one account add up, so spreading
    guesses over many addresses is limited too. That lock also always ends."""

    overrides = {"signin_failures_per_account": Rule(12, 3600)}

    def test_many_clients_together_reach_the_account_limit_and_it_expires(self):
        self.browser.register("alice")
        for client in range(3):
            browser = self.new_browser(address=f"203.0.113.{client}")
            for _ in range(4):                         # 4 each: under the per-client limit of 5
                self.assertError(browser.sign_in("alice", WRONG), 401, "invalid_credentials")
        owner = self.new_browser(address="198.51.100.77")
        response = owner.sign_in("alice", PASSWORD)
        self.assertError(response, 429, "rate_limited", retry_after=3600)
        for _ in range(59):                            # hammering from yet more addresses changes nothing
            self.clock.advance(MINUTE)
            self.assertEqual(self.new_browser(address="203.0.113.200").sign_in("alice", WRONG).status_code, 429)
        self.clock.advance(MINUTE)
        self.assertEqual(owner.sign_in("alice", PASSWORD).status_code, 200)

    def test_one_client_alone_cannot_reach_the_account_limit(self):
        self.browser.register("alice")
        attacker = self.new_browser(address="203.0.113.66")
        admitted = 0
        for _ in range(4 * 15):                        # an hour of trying, one attempt a minute
            admitted += attacker.sign_in("alice", WRONG).status_code == 401
            self.clock.advance(MINUTE)
        self.assertLessEqual(admitted, 5 * 4)          # 5 per 15 minutes
        self.assertEqual(self.new_browser(address="198.51.100.77").sign_in("alice", PASSWORD).status_code, 200)


class SignInAttemptLimitTests(AuthTestCase):

    overrides = {"signin_attempts_per_client": Rule(8, 900)}

    def test_every_attempt_counts_toward_the_per_client_limit(self):
        self.browser.register("alice")
        for _ in range(8):
            self.assertEqual(self.browser.sign_in("alice", PASSWORD).status_code, 200)
        self.assertError(self.browser.sign_in("alice", PASSWORD), 429, "rate_limited", retry_after=900)
        self.assertEqual(self.new_browser(address="203.0.113.9").sign_in("alice", PASSWORD).status_code, 200)
        self.clock.advance(15 * MINUTE)
        self.assertEqual(self.browser.sign_in("alice", PASSWORD).status_code, 200)


class RegistrationLimitTests(AuthTestCase):

    overrides = {"registrations_per_client": Rule(3, 3600), "registrations_per_username": Rule(2, 3600)}

    def test_registrations_per_client(self):
        for number in range(3):
            self.assertEqual(self.browser.register(f"user{number}").status_code, 200)
        response = self.browser.register("user3")
        self.assertError(response, 429, "rate_limited", retry_after=3600)
        self.assertEqual(response.headers["Retry-After"], "3600")
        with self.store.transaction():
            self.assertEqual(self.store.account_count(), 3)
        self.assertEqual(self.new_browser(address="203.0.113.9").register("user3").status_code, 200)
        self.clock.advance(3600)
        self.assertEqual(self.browser.register("user4").status_code, 200)

    def test_registrations_per_username_whether_or_not_it_exists(self):
        for address in ("203.0.113.1", "203.0.113.2"):
            self.assertEqual(self.new_browser(address=address).register("alice").status_code, 200)
        self.assertError(self.new_browser(address="203.0.113.3").register("Alice", OTHER_PASSWORD),
                         429, "rate_limited")
        self.assertEqual(self.new_browser(address="203.0.113.3").register("bob").status_code, 200)

    def test_refused_and_invalid_registrations_are_not_counted(self):
        for _ in range(10):
            self.assertInvalid(self.browser.register("alice", "too short"), "password", "too_short")
            self.assertInvalid(self.browser.register("a!", PASSWORD), "username", "invalid_value")
        for number in range(3):
            self.assertEqual(self.browser.register(f"user{number}").status_code, 200)


class PasswordChangeLimitTests(AuthTestCase):

    def change(self, browser, current: str):
        return browser.put("/auth/password", {"current_password": current, "new_password": OTHER_PASSWORD})

    def test_five_wrong_current_passwords_lock_password_change_only(self):
        browser = self.signed_in("alice")
        for _ in range(5):
            self.assertInvalid(self.change(browser, WRONG), "current_password", "incorrect_password")
        self.assertError(self.change(browser, PASSWORD), 429, "rate_limited", retry_after=900)
        # The session, and signing in, are unaffected; and the lock ends on time.
        self.assertSignedIn(browser, "alice")
        self.assertEqual(self.new_browser(address="203.0.113.9").sign_in("alice", PASSWORD).status_code, 200)
        for _ in range(14):                            # the user keeps working, so the session stays live
            self.clock.advance(MINUTE)
            self.assertSignedIn(browser, "alice")
        self.assertEqual(self.change(browser, PASSWORD).status_code, 429)
        self.clock.advance(MINUTE)
        self.assertEqual(self.change(browser, PASSWORD).status_code, 200)

    def test_another_accounts_failures_do_not_count(self):
        alice, bob = self.signed_in("alice"), self.signed_in("bob", address="203.0.113.5")
        for _ in range(5):
            self.change(bob, WRONG)
        self.assertEqual(self.change(alice, PASSWORD).status_code, 200)


if __name__ == "__main__":
    unittest.main()
