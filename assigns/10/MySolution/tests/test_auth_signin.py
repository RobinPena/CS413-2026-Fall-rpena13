"""Sign-in, the session cookie, GET /auth/me, sign-out, and session lifetime,
all through HTTP with real sessions.
"""
from __future__ import annotations

import unittest

from MySolution.auth import tokens

from .auth_support import ORIGIN, OTHER_PASSWORD, PASSWORD, SECURE_ORIGIN, AuthTestCase
from .db_support import add_test_account

MINUTE, HOUR = 60, 3600


class SignInTests(AuthTestCase):

    def setUp(self) -> None:
        super().setUp()
        self.browser.register("alice")

    def test_the_right_password_starts_a_session(self):
        response = self.browser.sign_in("alice")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json), {"account", "csrf_token"})
        self.assertEqual(set(response.json["account"]), {"id", "username"})
        self.assertEqual(response.json["account"]["username"], "alice")
        self.assertTrue(tokens.is_well_formed(response.json["csrf_token"]))
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertTrue(tokens.is_well_formed(self.browser.session_id))
        self.assertSignedIn(self.browser, "alice")

    def test_the_session_identifier_travels_only_in_the_cookie(self):
        response = self.browser.sign_in("alice")
        session_id = self.browser.session_id
        self.assertNotIn(session_id, response.get_data(as_text=True))
        self.assertNotEqual(session_id, response.json["csrf_token"])
        carriers = [name for name, value in response.headers.items() if session_id in value]
        self.assertEqual(carriers, ["Set-Cookie"])
        self.assertNotIn("Location", response.headers)

    def test_the_cookie_is_httponly_strict_host_only_and_lasts_ten_minutes(self):
        cookie = self.browser.set_cookie_headers(self.browser.sign_in("alice"))["lambda_studio_session"]
        attributes = [part.strip() for part in cookie.split(";")[1:] if "Expires" not in part]
        self.assertEqual(sorted(attributes), ["HttpOnly", "Max-Age=600", "Path=/", "SameSite=Strict"])
        # So: no Domain (this host only), and no Secure, because this test
        # site is plain http on a test host. SecureSiteTests covers HTTPS.

    def test_every_failure_gets_one_indistinguishable_answer(self):
        add_test_account(self.store, "mallory")       # its stored verifier is not a valid one
        attempts = {
            "wrong password": ("alice", OTHER_PASSWORD),
            "right password with a space added": ("alice", PASSWORD + " "),
            "right password in another case": ("alice", PASSWORD.upper()),
            "unknown username": ("nobody", PASSWORD),
            "username of an impossible form": ("a!", PASSWORD),
            "empty username": ("", PASSWORD),
            "empty password": ("alice", ""),
            "password longer than any password": ("alice", "x" * 300),
            "account with a malformed verifier": ("mallory", PASSWORD),
        }
        answers = {}
        with self.assertLogs("MySolution.auth.service", "ERROR") as logs:
            for number, (label, (username, password)) in enumerate(attempts.items()):
                browser = self.new_browser(address=f"203.0.113.{number}")
                response = browser.sign_in(username, password)
                answers[label] = (response.status_code, sorted(response.headers.items()), response.data)
                self.assertIsNone(browser.session_id, label)
        expected = answers["wrong password"]
        self.assertEqual(expected[0], 401)
        self.assertIn(b'"code": "invalid_credentials"', expected[2])
        self.assertIn(b"The username or password is incorrect.", expected[2])
        for label, answer in answers.items():
            self.assertEqual(answer, expected, label)
        # The broken verifier is reported to the operator, not to the client.
        self.assertEqual(len(logs.output), 1)
        self.assertIn("malformed or unsupported", logs.output[0])

    def test_an_unknown_username_costs_one_password_check_like_a_known_one(self):
        checks = []
        verifiers = self.auth._verifiers
        real_verify = verifiers.verify
        verifiers.verify = lambda verifier, password: checks.append(verifier) or real_verify(verifier, password)
        self.browser.sign_in("alice", OTHER_PASSWORD)
        self.new_browser(address="203.0.113.50").sign_in("nobody", OTHER_PASSWORD)
        self.assertEqual(len(checks), 2)
        self.assertEqual(checks[1], verifiers._decoy)          # the same work, against no account's verifier
        self.assertTrue(checks[0].startswith("$argon2id$") and checks[1].startswith("$argon2id$"))

    def test_the_body_must_be_exactly_a_username_and_a_password(self):
        self.browser.fetch_token()
        post = lambda body: self.browser.post("/auth/login", body)
        self.assertInvalid(post({"password": PASSWORD}), "username", "missing")
        self.assertInvalid(post({"username": "alice"}), "password", "missing")
        self.assertInvalid(post({"username": "alice", "password": None}), "password", "wrong_type")
        self.assertInvalid(post({"username": "alice", "password": PASSWORD, "remember_me": True}),
                           "remember_me", "unknown_field")
        self.assertInvalid(post({"username": "alice", "password": PASSWORD, "id": "usr_x"}),
                           "id", "server_managed_field")


class SessionRotationTests(AuthTestCase):

    def setUp(self) -> None:
        super().setUp()
        self.browser.register("alice")

    def test_signing_in_again_gives_a_new_session_and_ends_the_old_one(self):
        first_token = self.browser.sign_in("alice").json["csrf_token"]
        first_session = self.browser.session_id
        second_token = self.browser.sign_in("alice").json["csrf_token"]
        self.assertNotEqual(self.browser.session_id, first_session)
        self.assertNotEqual(second_token, first_token)
        stale = self.new_browser()
        stale.set_session_cookie(first_session)
        self.assertSignedOut(stale)
        self.assertSignedIn(self.browser, "alice")

    def test_an_identifier_planted_before_sign_in_is_never_adopted(self):
        planted = tokens.new_secret()                 # chosen by an attacker who can set a cookie
        self.browser.set_session_cookie(planted)
        self.assertSignedOut(self.browser)
        self.assertEqual(self.browser.sign_in("alice").status_code, 200)
        self.assertNotEqual(self.browser.session_id, planted)
        attacker = self.new_browser()
        attacker.set_session_cookie(planted)
        self.assertSignedOut(attacker)

    def test_two_browsers_have_separate_sessions(self):
        laptop, phone = self.new_browser(), self.new_browser()
        laptop.sign_in("alice")
        phone.sign_in("alice")
        self.assertNotEqual(laptop.session_id, phone.session_id)
        self.assertEqual(laptop.sign_out().status_code, 204)
        self.assertSignedOut(laptop)
        self.assertSignedIn(phone, "alice")


class SecureSiteTests(AuthTestCase):
    """A site served over HTTPS: Secure cookies with the __Host- prefix."""

    origin = SECURE_ORIGIN

    def test_an_https_site_tells_browsers_to_keep_using_https_and_a_local_one_does_not(self):
        for path in ("/api/v1/health", "/api/v1/programs", "/"):
            with self.subTest(path=path):
                response = self.app.test_client().get(path, base_url=self.origin)
                self.assertEqual(response.headers["Strict-Transport-Security"], "max-age=31536000")
                response.close()
        local = AuthTestCase("setUp")
        local.setUp()
        self.addCleanup(local.doCleanups)
        response = local.app.test_client().get("/api/v1/health")
        self.assertNotIn("Strict-Transport-Security", response.headers)

    def test_cookies_are_secure_and_host_prefixed(self):
        bootstrap = self.browser.get("/auth/csrf")
        self.browser.token = bootstrap.json["csrf_token"]
        self.browser.register("alice")
        sign_in = self.browser.sign_in("alice")
        self.assertEqual(sign_in.status_code, 200)
        session = self.browser.set_cookie_headers(sign_in)["__Host-lambda_studio_session"]
        anonymous = self.browser.set_cookie_headers(bootstrap)["__Host-lambda_studio_csrf"]
        self.assertEqual(sorted(part.strip() for part in session.split(";")[1:] if "Expires" not in part),
                         ["HttpOnly", "Max-Age=600", "Path=/", "SameSite=Strict", "Secure"])
        self.assertEqual(sorted(part.strip() for part in anonymous.split(";")[1:] if "Expires" not in part),
                         ["HttpOnly", "Max-Age=900", "Path=/", "SameSite=Strict", "Secure"])
        self.assertSignedIn(self.browser, "alice")

    def test_the_unprefixed_cookie_name_is_not_a_session_here(self):
        self.browser.register("alice")
        self.browser.sign_in("alice")
        session_id = self.browser.session_id
        other = self.new_browser()
        other.client.set_cookie("lambda_studio_session", session_id, domain="studio.test", secure=True)
        self.assertSignedOut(other)

    def test_requests_from_the_plain_http_origin_are_foreign(self):
        self.browser.fetch_token()
        response = self.browser.post("/auth/register", {"username": "alice", "password": PASSWORD}, origin=ORIGIN)
        self.assertError(response, 403, "csrf_failed", check="origin")


class SignOutTests(AuthTestCase):

    def test_sign_out_ends_the_session_on_the_server_and_clears_the_cookie(self):
        browser = self.signed_in("alice")
        session_id = browser.session_id
        response = browser.sign_out()
        self.assertEqual((response.status_code, response.data), (204, b""))
        cleared = browser.set_cookie_headers(response)["lambda_studio_session"]
        self.assertIn("Max-Age=0", cleared)
        self.assertIsNone(browser.session_id)
        # The identifier itself is dead, not merely forgotten by this browser.
        thief = self.new_browser()
        thief.set_session_cookie(session_id)
        self.assertSignedOut(thief)

    def test_sign_out_needs_a_session(self):
        self.browser.fetch_token()
        self.assertError(self.browser.post("/auth/logout"), 401, "authentication_required")

    def test_signing_in_works_again_after_signing_out(self):
        browser = self.signed_in("alice")
        browser.sign_out()
        self.assertEqual(browser.sign_in("alice").status_code, 200)
        self.assertSignedIn(browser, "alice")


class SessionLifetimeTests(AuthTestCase):

    def setUp(self) -> None:
        super().setUp()
        self.browser = self.signed_in("alice")

    def test_ten_idle_minutes_end_a_session(self):
        self.clock.advance(10 * MINUTE - 1)
        self.assertSignedIn(self.browser, "alice")           # used: the idle timer restarts
        self.clock.advance(10 * MINUTE - 1)
        self.assertSignedIn(self.browser, "alice")
        self.clock.advance(10 * MINUTE)
        self.assertSignedOut(self.browser)

    def test_library_requests_count_as_use(self):
        for _ in range(6):
            self.clock.advance(8 * MINUTE)
            self.assertEqual(self.browser.get("/programs").status_code, 200)
        self.assertSignedIn(self.browser, "alice")

    def test_twelve_hours_end_even_a_busy_session(self):
        for _ in range(12 * 12 - 1):                         # used every 5 minutes for 11 h 55 min
            self.clock.advance(5 * MINUTE)
            self.assertSignedIn(self.browser, "alice")
        self.clock.advance(5 * MINUTE)
        self.assertSignedOut(self.browser)

    def test_a_cookie_that_remains_in_the_browser_is_not_a_session(self):
        session_id = self.browser.session_id
        self.clock.advance(11 * MINUTE)
        self.assertEqual(self.browser.session_id, session_id)      # the browser still sends it
        self.assertSignedOut(self.browser)
        self.assertError(self.browser.get("/programs"), 401, "authentication_required")
        self.clock.advance(-11 * MINUTE)                           # and the clock cannot bring it back
        self.assertSignedOut(self.browser)

    def test_malformed_and_unknown_session_cookies_are_refused_alike(self):
        real = self.browser.session_id
        answers = set()
        for value in ("x", "x" * 43, real[:-1], real + "x", real[::-1], tokens.digest(real),
                      tokens.new_secret(), "null", "undefined", "../../etc/passwd"):
            with self.subTest(value=value):
                other = self.new_browser()
                other.set_session_cookie(value)
                response = other.get("/auth/me")
                self.assertEqual(response.status_code, 401)
                answers.add(response.data)
        self.assertEqual(len(answers), 1)

    def test_me_shows_only_the_public_account(self):
        response = self.browser.get("/auth/me")
        self.assertEqual(set(response.json), {"account"})
        self.assertEqual(set(response.json["account"]), {"id", "username"})
        self.assertInvalid(self.browser.get("/auth/me?fields=password_hash"), "fields", "unknown_parameter")


class SessionCookieRenewalTests(AuthTestCase):
    """The browser's copy of the session cookie gets a fresh ten minutes
    whenever the session is used, and only then. Renewal never changes the
    identifier, and it never puts back a session that has ended."""

    def setUp(self) -> None:
        super().setUp()
        self.browser = self.signed_in("alice")
        self.session_id = self.browser.session_id

    def session_cookies(self, response) -> list[str]:
        return [header for header in response.headers.getlist("Set-Cookie")
                if header.startswith("lambda_studio_session=")]

    def test_every_answer_to_a_request_that_used_the_session_renews_the_cookie(self):
        created = self.browser.post("/programs", {"name": "p", "source": "1"})
        answers = {"me": self.browser.get("/auth/me"), "list": self.browser.get("/programs"), "create": created,
                   "not found": self.browser.get("/programs/prg_missing"),
                   "duplicate name": self.browser.post("/programs", {"name": "p", "source": "1"}),
                   "invalid body": self.browser.post("/programs", {"name": ""}),
                   "token refresh": self.browser.get("/auth/csrf")}
        self.assertEqual([r.status_code for r in answers.values()], [200, 200, 201, 404, 409, 400, 200])
        for label, response in answers.items():
            with self.subTest(label=label):
                cookies = self.session_cookies(response)
                self.assertEqual(len(cookies), 1)
                self.assertTrue(cookies[0].startswith(f"lambda_studio_session={self.session_id};"))
                attributes = sorted(part.strip() for part in cookies[0].split(";")[1:] if "Expires" not in part)
                self.assertEqual(attributes, ["HttpOnly", "Max-Age=600", "Path=/", "SameSite=Strict"])
        self.assertEqual(self.browser.session_id, self.session_id)       # renewed, not rotated

    def test_requests_that_used_no_session_get_no_session_cookie(self):
        # A public route, even when the browser sends its cookie along.
        self.assertEqual(self.session_cookies(self.browser.get("/health")), [])
        page = self.browser.client.get("/", base_url=self.origin)
        self.assertEqual(page.headers.getlist("Set-Cookie"), [])
        page.close()
        # A request the forgery check refused.
        forged = self.browser.post("/programs", {"name": "q", "source": "1"}, token=None)
        self.assertEqual((forged.status_code, self.session_cookies(forged)), (403, []))
        # A browser with no session at all.
        stranger = self.new_browser(address="203.0.113.9")
        for response in (stranger.get("/auth/me"), stranger.get("/programs"), stranger.get("/auth/csrf")):
            self.assertEqual(self.session_cookies(response), [])

    def test_an_ended_session_is_never_renewed(self):
        self.clock.advance(10 * MINUTE)
        expired = self.browser.get("/auth/me")
        self.assertEqual((expired.status_code, self.session_cookies(expired)), (401, []))

    def test_sign_out_clears_the_cookie_and_does_not_renew_it(self):
        cookies = self.session_cookies(self.browser.sign_out())
        self.assertEqual(len(cookies), 1)
        self.assertTrue(cookies[0].startswith("lambda_studio_session=;"))
        self.assertIn("Max-Age=0", cookies[0])

    def test_a_new_session_is_the_only_cookie_sent_when_the_old_one_ends(self):
        again = self.browser.sign_in("alice")
        changed = self.browser.put("/auth/password", {"current_password": PASSWORD,
                                                      "new_password": OTHER_PASSWORD})
        for label, response in (("sign-in", again), ("password change", changed)):
            with self.subTest(label=label):
                self.assertEqual(response.status_code, 200)
                cookies = self.session_cookies(response)
                self.assertEqual(len(cookies), 1)
                self.assertNotIn(self.session_id, cookies[0])
                self.assertIn("Max-Age=600", cookies[0])
        self.assertTrue(self.session_cookies(changed)[0].startswith(
            f"lambda_studio_session={self.browser.session_id};"))

    def test_working_keeps_a_session_going_and_stopping_ends_it(self):
        for _ in range(30):                                  # four hours of work, a request every 8 minutes
            self.clock.advance(8 * MINUTE)
            self.assertEqual(len(self.session_cookies(self.browser.get("/programs"))), 1)
        self.clock.advance(10 * MINUTE)                      # then a pause of ten minutes
        self.assertSignedOut(self.browser)


if __name__ == "__main__":
    unittest.main()
