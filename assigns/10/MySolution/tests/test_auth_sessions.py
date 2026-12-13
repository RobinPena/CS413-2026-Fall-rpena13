"""The in-memory session table (auth/sessions.py), the anonymous CSRF
contexts (auth/csrf.py), and the secrets both are built from (auth/tokens.py).
A hand-moved clock crosses the timeouts; nothing sleeps.
"""
from __future__ import annotations

import hashlib
import re
import unittest

from MySolution.auth import tokens
from MySolution.auth.csrf import AnonymousCsrfContexts
from MySolution.auth.sessions import SessionStore

from .auth_support import FakeClock

MINUTE, HOUR = 60, 3600
SECRET = re.compile(r"[A-Za-z0-9_-]{43}")


class SecretTests(unittest.TestCase):

    def test_a_secret_is_256_random_bits_from_the_operating_system(self):
        self.assertEqual(tokens.SECRET_BYTES * 8, 256)
        made = [tokens.new_secret() for _ in range(2000)]
        self.assertEqual(len(set(made)), 2000)
        for secret in made[:50]:
            self.assertRegex(secret, SECRET)
        self.assertEqual(len(set("".join(made))), 64)      # every URL-safe character turns up

    def test_only_well_formed_secrets_are_looked_up(self):
        self.assertTrue(tokens.is_well_formed(tokens.new_secret()))
        for text in (None, "", "short", "x" * 42, "x" * 44, "x" * 42 + "!", "x" * 42 + "\n", 12345,
                     b"x" * 43, "é" * 43):
            with self.subTest(text=text):
                self.assertFalse(tokens.is_well_formed(text))

    def test_the_digest_is_sha256_and_reveals_nothing_reusable(self):
        secret = tokens.new_secret()
        self.assertEqual(tokens.digest(secret), hashlib.sha256(secret.encode()).hexdigest())
        self.assertNotIn(secret, tokens.digest(secret))
        self.assertTrue(tokens.same_digest(tokens.digest(secret), tokens.digest(secret)))
        self.assertFalse(tokens.same_digest(tokens.digest(secret), tokens.digest(tokens.new_secret())))


class SessionTestCase(unittest.TestCase):

    def setUp(self) -> None:
        self.clock = FakeClock()
        self.sessions = SessionStore(idle_seconds=10 * MINUTE, absolute_seconds=12 * HOUR,
                                     max_per_account=3, clock=self.clock)


class SessionLifecycleTests(SessionTestCase):

    def test_create_returns_new_secrets_and_keeps_only_their_digests(self):
        session_id, csrf_token = self.sessions.create("usr_a")
        other_id, other_token = self.sessions.create("usr_a")
        self.assertEqual(len({session_id, csrf_token, other_id, other_token}), 4)
        for secret in (session_id, csrf_token):
            self.assertRegex(secret, SECRET)
        kept = repr(vars(self.sessions))
        self.assertNotIn(session_id, kept)
        self.assertNotIn(csrf_token, kept)
        self.assertIn(tokens.digest(session_id), kept)

    def test_the_record_holds_what_the_server_needs_to_judge_a_session(self):
        session_id, _ = self.sessions.create("usr_a")
        session = self.sessions.find(session_id)
        self.assertEqual(session.account_id, "usr_a")
        self.assertEqual(session.id_digest, tokens.digest(session_id))
        self.assertEqual((session.created_at, session.last_activity_at), (self.clock.now, self.clock.now))
        self.assertEqual(session.expires_at, self.clock.now + 12 * HOUR)
        self.assertFalse(session.revoked)

    def test_missing_malformed_and_unknown_identifiers_find_nothing(self):
        self.sessions.create("usr_a")
        for presented in (None, "", "not-a-session", "x" * 43, tokens.new_secret(), 42):
            with self.subTest(presented=presented):
                self.assertIsNone(self.sessions.find(presented))

    def test_a_session_cannot_be_found_by_its_digest(self):
        session_id, _ = self.sessions.create("usr_a")
        self.assertIsNone(self.sessions.find(tokens.digest(session_id)))


class SessionExpiryTests(SessionTestCase):

    def test_idle_timeout_ends_an_unused_session(self):
        session_id, _ = self.sessions.create("usr_a")
        self.clock.advance(10 * MINUTE - 1)
        self.assertIsNotNone(self.sessions.find(session_id))        # used: the idle timer restarts
        self.clock.advance(10 * MINUTE - 1)
        self.assertIsNotNone(self.sessions.find(session_id))
        self.clock.advance(10 * MINUTE)
        self.assertIsNone(self.sessions.find(session_id))
        self.clock.advance(-9 * MINUTE)                              # even if the clock is set back,
        self.assertIsNone(self.sessions.find(session_id))           # an ended session stays ended

    def test_absolute_lifetime_ends_a_busy_session(self):
        session_id, _ = self.sessions.create("usr_a")
        for _ in range(12 * 12 - 1):                                 # used every 5 minutes for 11 h 55 min
            self.clock.advance(5 * MINUTE)
            self.assertIsNotNone(self.sessions.find(session_id))
        self.clock.advance(5 * MINUTE)                               # 12 hours after sign-in
        self.assertIsNone(self.sessions.find(session_id))

    def test_ended_sessions_are_forgotten(self):
        for _ in range(3):
            self.sessions.create("usr_a")
        self.clock.advance(11 * MINUTE)
        self.sessions.create("usr_b")
        self.assertEqual(len(self.sessions._sessions), 1)


class SessionRevocationTests(SessionTestCase):

    def test_is_live_reports_without_counting_as_use(self):
        session_id, _ = self.sessions.create("usr_a")
        session = self.sessions.find(session_id)
        self.clock.advance(6 * MINUTE)
        self.assertTrue(self.sessions.is_live(session))              # looked at, not used
        self.clock.advance(4 * MINUTE)
        self.assertFalse(self.sessions.is_live(session))             # 10 idle minutes: looking did not help
        self.assertIsNone(self.sessions.find(session_id))

    def test_revoke_ends_one_session(self):
        first, _ = self.sessions.create("usr_a")
        second, _ = self.sessions.create("usr_a")
        self.sessions.revoke(self.sessions.find(first))
        self.assertIsNone(self.sessions.find(first))
        self.assertIsNotNone(self.sessions.find(second))

    def test_revoke_account_ends_every_session_of_that_account_only(self):
        mine = [self.sessions.create("usr_a")[0] for _ in range(3)]
        theirs, _ = self.sessions.create("usr_b")
        self.assertEqual(self.sessions.revoke_account("usr_a"), 3)
        self.assertEqual([self.sessions.find(session_id) for session_id in mine], [None, None, None])
        self.assertIsNotNone(self.sessions.find(theirs))
        self.assertEqual(self.sessions.live_count(), 1)

    def test_an_account_keeps_a_bounded_number_of_sessions(self):
        made = []
        for _ in range(5):
            made.append(self.sessions.create("usr_a")[0])
            self.clock.advance(1)
        live = [self.sessions.find(session_id) is not None for session_id in made]
        self.assertEqual(live, [False, False, True, True, True])     # the oldest gave way
        self.assertEqual(self.sessions.live_count("usr_a"), 3)


class SessionCsrfTokenTests(SessionTestCase):

    def test_the_token_is_bound_to_its_session(self):
        first_id, first_token = self.sessions.create("usr_a")
        second_id, second_token = self.sessions.create("usr_a")
        first, second = self.sessions.find(first_id), self.sessions.find(second_id)
        self.assertTrue(self.sessions.csrf_token_matches(first, first_token))
        self.assertFalse(self.sessions.csrf_token_matches(first, second_token))
        self.assertFalse(self.sessions.csrf_token_matches(second, first_token))
        self.assertFalse(self.sessions.csrf_token_matches(first, first_id))      # the session ID is not a token

    def test_a_new_token_replaces_the_old_one(self):
        session_id, old = self.sessions.create("usr_a")
        session = self.sessions.find(session_id)
        new = self.sessions.new_csrf_token(session)
        self.assertNotEqual(new, old)
        self.assertTrue(self.sessions.csrf_token_matches(session, new))
        self.assertFalse(self.sessions.csrf_token_matches(session, old))


class AnonymousContextTests(unittest.TestCase):

    def setUp(self) -> None:
        self.clock = FakeClock()
        self.contexts = AnonymousCsrfContexts(lifetime_seconds=15 * MINUTE, max_contexts=3, clock=self.clock)

    def test_issue_starts_a_context_and_keeps_only_digests(self):
        context_id, token = self.contexts.issue(None)
        self.assertRegex(context_id, SECRET)
        self.assertRegex(token, SECRET)
        self.assertNotEqual(context_id, token)
        self.assertTrue(self.contexts.matches(context_id, token))
        kept = repr(vars(self.contexts))
        self.assertNotIn(context_id, kept)
        self.assertNotIn(token, kept)

    def test_only_the_matching_pair_passes(self):
        context_id, token = self.contexts.issue(None)
        other_id, other_token = self.contexts.issue(None)
        self.assertFalse(self.contexts.matches(context_id, other_token))
        self.assertFalse(self.contexts.matches(other_id, token))
        self.assertFalse(self.contexts.matches(None, token))
        self.assertFalse(self.contexts.matches("not a context", token))
        self.assertFalse(self.contexts.matches(token, token))

    def test_asking_again_keeps_the_context_and_replaces_its_token(self):
        context_id, old = self.contexts.issue(None)
        same_id, new = self.contexts.issue(context_id)
        self.assertEqual(same_id, context_id)
        self.assertTrue(self.contexts.matches(context_id, new))
        self.assertFalse(self.contexts.matches(context_id, old))

    def test_an_unknown_context_id_is_never_adopted(self):
        planted = tokens.new_secret()                    # a value an attacker chose and put in the cookie
        context_id, token = self.contexts.issue(planted)
        self.assertNotEqual(context_id, planted)
        self.assertFalse(self.contexts.matches(planted, token))

    def test_a_context_lasts_fifteen_minutes(self):
        context_id, token = self.contexts.issue(None)
        self.clock.advance(15 * MINUTE - 1)
        self.assertTrue(self.contexts.matches(context_id, token))
        self.clock.advance(1)
        self.assertFalse(self.contexts.matches(context_id, token))
        new_id, _ = self.contexts.issue(context_id)      # expired: a new context, not a revival
        self.assertNotEqual(new_id, context_id)

    def test_discard_ends_a_context(self):
        context_id, token = self.contexts.issue(None)
        self.contexts.discard(context_id)
        self.assertFalse(self.contexts.matches(context_id, token))
        self.contexts.discard(None)                      # nothing to discard is not an error
        self.contexts.discard("garbage")

    def test_the_number_of_contexts_is_bounded(self):
        made = [self.contexts.issue(None) for _ in range(5)]
        self.assertEqual(self.contexts.count(), 3)
        self.assertEqual([self.contexts.matches(*pair) for pair in made], [False, False, True, True, True])


if __name__ == "__main__":
    unittest.main()
