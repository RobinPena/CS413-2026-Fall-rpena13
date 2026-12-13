"""No password, password verifier, session identifier, or CSRF secret leaves
the server where it should not: not in any response, and not in any log line.

One long scenario exercises every route and every kind of failure in two
browsers while all logging, at every level, is captured. Then every secret
that existed during the scenario is searched for in everything the browsers
received and everything the server logged.
"""
from __future__ import annotations

import json
import logging
import unittest

from MySolution.auth.service import Presented, SignedIn
from MySolution.validation import credentials_fields, password_change_fields

from .auth_support import OTHER_PASSWORD, PASSWORD, AuthTestCase
from .db_support import add_test_account

WRONG = "definitely not the password"
TYPED_INTO_THE_WRONG_BOX = "MyRealPassword-typed-as-username"       # a valid username form, 32 characters


class SecretsTestCase(AuthTestCase):

    def run_scenario(self) -> None:
        """Every route, with successes and each kind of failure."""
        self.alice, self.phone = self.new_browser(), self.new_browser(address="203.0.113.7")
        self.browsers = [self.alice, self.phone]
        self.secrets: dict[str, set[str]] = {"password": {PASSWORD, OTHER_PASSWORD, WRONG},
                                             "session identifier": set(), "CSRF token": set(),
                                             "CSRF context identifier": set(), "verifier": set()}

        def note() -> None:
            for browser in self.browsers:
                for kind, value in (("session identifier", browser.session_id), ("CSRF token", browser.token),
                                    ("CSRF context identifier", browser.cookie(browser.csrf_cookie))):
                    if value:
                        self.secrets[kind].add(value)

        alice, phone = self.alice, self.phone
        alice.fetch_token()
        note()
        alice.register("alice", "too short")                                   # validation failure
        alice.register("alice", PASSWORD)
        alice.register("alice", OTHER_PASSWORD)                                # taken username
        self.secrets["verifier"].add(self.stored_verifier("alice"))
        alice.sign_in("alice", WRONG)                                          # wrong password
        alice.sign_in("nobody", PASSWORD)                                      # unknown username
        alice.sign_in(TYPED_INTO_THE_WRONG_BOX, WRONG)                         # a password typed as the username
        add_test_account(self.store, "mallory")
        alice.sign_in("mallory", PASSWORD)                                     # malformed stored verifier
        alice.sign_in("alice", PASSWORD)
        phone.sign_in("alice", PASSWORD)
        note()
        alice.get("/auth/me")
        alice.fetch_token()                                                    # token refresh
        note()
        program = alice.post("/programs", {"name": "p", "source": "1 + 2"}).json["program"]
        alice.get("/programs")
        alice.get(f"/programs/{program['id']}")
        alice.post("/programs", {"name": "q", "source": "1"}, token=None)      # CSRF failure
        alice.post("/programs", {"name": "q", "source": "1"}, origin="http://evil.example")
        alice.put(f"/programs/{program['id']}", {"name": "p", "source": "2"}, if_match='"9"')   # stale revision
        alice.put("/auth/password", {"current_password": WRONG, "new_password": OTHER_PASSWORD})
        changed = alice.put("/auth/password", {"current_password": PASSWORD, "new_password": OTHER_PASSWORD})
        alice.token = changed.json["csrf_token"]
        note()
        self.secrets["verifier"].add(self.stored_verifier("alice"))
        phone.get("/auth/me")                                                  # its session was revoked
        for _ in range(6):
            phone.sign_in("alice", WRONG)                                      # into the rate limit
        self.store_fails_once()
        alice.get("/programs")                                                 # an internal error, with a traceback
        alice.sign_out()
        alice.sign_in("alice", OTHER_PASSWORD)
        note()

    def store_fails_once(self) -> None:
        real = self.store.all_programs

        def failing(owner_id):
            self.store.all_programs = real
            raise RuntimeError("simulated storage failure")

        self.store.all_programs = failing


class NothingLeaksTests(SecretsTestCase):

    def setUp(self) -> None:
        super().setUp()
        self.records: list[logging.LogRecord] = []
        handler = logging.Handler(level=logging.DEBUG)
        handler.emit = self.records.append
        root = logging.getLogger()
        previous = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, previous)
        self.addCleanup(root.removeHandler, handler)
        self.run_scenario()
        formatter = logging.Formatter("%(levelname)s %(name)s %(message)s")
        self.log = "\n".join(formatter.format(record) for record in self.records)

    def test_the_scenario_reached_every_case(self):
        statuses = {exchange.status for browser in self.browsers for exchange in browser.exchanges}
        self.assertTrue({200, 201, 204, 400, 401, 403, 409, 429, 500} <= statuses, statuses)
        for kind, values in self.secrets.items():
            self.assertTrue(values, kind)
        self.assertGreaterEqual(len(self.secrets["session identifier"]), 4)
        for expected in ("registered", "signed in", "signed out", "sign-in attempt", "changed its password",
                         "malformed or unsupported", "Throttled", "Unexpected failure", "Traceback"):
            self.assertIn(expected, self.log)

    def test_no_log_line_holds_a_secret(self):
        for kind, values in self.secrets.items():
            for value in values:
                self.assertNotIn(value, self.log, f"a {kind} was logged")

    def test_a_username_that_failed_to_sign_in_is_not_logged(self):
        # People type passwords into the username box; such text must not be kept.
        self.assertNotIn(TYPED_INTO_THE_WRONG_BOX, self.log)
        self.assertNotIn(TYPED_INTO_THE_WRONG_BOX.lower(), self.log.lower())
        self.assertNotIn("nobody", self.log)

    def test_no_response_holds_a_password_or_a_verifier(self):
        for browser in self.browsers:
            for exchange in browser.exchanges:
                received = exchange.body.decode() + repr(exchange.headers)
                for kind in ("password", "verifier"):
                    for value in self.secrets[kind]:
                        self.assertNotIn(value, received, f"{exchange.method} {exchange.path}: a {kind}")
                self.assertNotIn("$argon2", received)
                self.assertNotIn("password_hash", received)

    def test_session_and_context_identifiers_appear_only_in_set_cookie(self):
        identifiers = self.secrets["session identifier"] | self.secrets["CSRF context identifier"]
        for browser in self.browsers:
            for exchange in browser.exchanges:
                body = exchange.body.decode()
                for name, value in exchange.headers:
                    for identifier in identifiers:
                        self.assertNotIn(identifier, body, f"{exchange.method} {exchange.path}")
                        if name != "Set-Cookie":
                            self.assertNotIn(identifier, value, f"{exchange.method} {exchange.path}: {name}")

    def test_csrf_tokens_appear_only_in_the_bodies_that_issue_them(self):
        issuing = {("GET", "/auth/csrf"), ("POST", "/auth/login"), ("PUT", "/auth/password")}
        for browser in self.browsers:
            for exchange in browser.exchanges:
                for token in self.secrets["CSRF token"]:
                    self.assertNotIn(token, repr(exchange.headers), f"{exchange.method} {exchange.path}")
                    if token in exchange.body.decode():
                        self.assertIn((exchange.method, exchange.path), issuing)
                        self.assertEqual(json.loads(exchange.body)["csrf_token"], token)

    def test_me_and_error_bodies_hold_no_internal_detail(self):
        for browser in self.browsers:
            for exchange in browser.exchanges:
                body = exchange.body.decode()
                for internal in ("Traceback", "RuntimeError", "simulated storage failure", "sqlite", ".py",
                                 str(self.store.path), "id_digest", "csrf_token_digest", "expires_at"):
                    self.assertNotIn(internal, body, f"{exchange.method} {exchange.path}")
                if exchange.path == "/auth/me" and exchange.status == 200:
                    self.assertEqual(set(json.loads(body)["account"]), {"id", "username"})

    def test_values_that_describe_requests_hide_their_secrets(self):
        shown = [repr(Presented(method="POST", client="c", session_id="SESSION", csrf_context_id="CONTEXT",
                                csrf_token="TOKEN")),
                 repr(SignedIn(account=None, session_id="SESSION", csrf_token="TOKEN")),
                 repr(credentials_fields({"username": "alice", "password": "PASSWORD"}, None)),
                 repr(password_change_fields({"current_password": "PASSWORD", "new_password": "PASSWORD"}, None))]
        for text in shown:
            for secret in ("SESSION", "CONTEXT", "TOKEN", "PASSWORD"):
                self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
