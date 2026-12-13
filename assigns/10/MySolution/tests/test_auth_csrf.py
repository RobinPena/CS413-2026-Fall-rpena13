"""CSRF defenses through HTTP: the token bootstrap, and proof that every
state-changing route refuses a request that could have been forged.

A forged request is one another site makes the browser send. The browser
attaches this site's cookies to it, but the other site cannot read this
site's CSRF token, cannot set the X-CSRF-Token header, and cannot choose the
Origin header. Each forgery below is missing or wrong in exactly one of those
ways and is otherwise a perfect request from a signed-in browser.
"""
from __future__ import annotations

import hashlib
import unittest

from MySolution.app import API
from MySolution.auth import tokens

from .auth_support import ORIGIN, OTHER_PASSWORD, PASSWORD, UNSAFE, AuthTestCase

CASE = {"name": "k2", "source": "1", "expected": {"kind": "value", "value": "1"}}

# (label, what is sent as token, what is sent as Origin, the check that must fail).
# "ok" stands for the correct value.
FORGERIES = [
    ("no token", None, "ok", "token"),
    ("empty token", "", "ok", "token"),
    ("malformed token", "not-a-token", "ok", "token"),
    ("a made-up token", "made-up", "ok", "token"),
    ("another session's token", "other-session", "ok", "token"),
    ("the session identifier as the token", "session-id", "ok", "token"),
    ("no Origin", "ok", None, "origin"),
    ("another site", "ok", "http://evil.example", "origin"),
    ("an opaque origin", "ok", "null", "origin"),
    ("a lookalike host", "ok", ORIGIN + ".evil.example", "origin"),
    ("another port", "ok", ORIGIN + ":8080", "origin"),
    ("another scheme", "ok", ORIGIN.replace("http://", "https://"), "origin"),
    ("the origin with a path", "ok", ORIGIN + "/", "origin"),
]


class BootstrapTests(AuthTestCase):

    def test_an_anonymous_browser_gets_a_token_and_a_context_cookie(self):
        response = self.browser.get("/auth/csrf")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json), {"csrf_token", "expires_in"})
        self.assertEqual(response.json["expires_in"], 900)
        self.assertTrue(tokens.is_well_formed(response.json["csrf_token"]))
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        cookie = self.browser.set_cookie_headers(response)["lambda_studio_csrf"]
        attributes = sorted(part.strip() for part in cookie.split(";")[1:] if "Expires" not in part)
        self.assertEqual(attributes, ["HttpOnly", "Max-Age=900", "Path=/", "SameSite=Strict"])
        context_id = self.browser.cookie("lambda_studio_csrf")
        self.assertTrue(tokens.is_well_formed(context_id))
        self.assertNotEqual(context_id, response.json["csrf_token"])       # the cookie is not the token
        self.assertNotIn(context_id, response.get_data(as_text=True))

    def test_the_token_admits_registration_and_sign_in(self):
        self.browser.fetch_token()
        self.assertEqual(self.browser.register("alice").status_code, 200)
        self.assertEqual(self.browser.sign_in("alice").status_code, 200)

    def test_asking_again_replaces_the_token_within_the_same_context(self):
        old = self.browser.fetch_token()
        context_id = self.browser.cookie("lambda_studio_csrf")
        new = self.browser.fetch_token()
        self.assertNotEqual(new, old)
        self.assertEqual(self.browser.cookie("lambda_studio_csrf"), context_id)
        body = {"username": "alice", "password": PASSWORD}
        self.assertError(self.browser.post("/auth/register", body, token=old), 403, "csrf_failed", check="token")
        self.assertEqual(self.browser.post("/auth/register", body, token=new).status_code, 200)

    def test_an_anonymous_token_lasts_fifteen_minutes(self):
        self.browser.fetch_token()
        self.clock.advance(15 * 60)
        body = {"username": "alice", "password": PASSWORD}
        self.assertError(self.browser.post("/auth/register", body), 403, "csrf_failed", check="token")
        self.browser.fetch_token()                    # what the page does when told its token is stale
        self.assertEqual(self.browser.post("/auth/register", body).status_code, 200)

    def test_a_token_works_only_with_its_own_browsers_cookie(self):
        token = self.browser.fetch_token()
        other = self.new_browser()
        other.fetch_token()
        body = {"username": "alice", "password": PASSWORD}
        self.assertError(other.post("/auth/register", body, token=token), 403, "csrf_failed", check="token")
        no_cookie = self.new_browser()
        self.assertError(no_cookie.post("/auth/register", body, token=token), 403, "csrf_failed", check="token")

    def test_a_request_naming_a_foreign_origin_gets_no_token(self):
        for origin in ("http://evil.example", "null", ORIGIN + ".evil.example"):
            with self.subTest(origin=origin):
                response = self.browser.get("/auth/csrf", origin=origin)
                self.assertError(response, 403, "csrf_failed", check="origin")
                self.assertEqual(response.headers.getlist("Set-Cookie"), [])
        self.assertEqual(self.browser.get("/auth/csrf", origin=ORIGIN).status_code, 200)
        self.assertEqual(self.browser.get("/auth/csrf").status_code, 200)     # same-origin GETs carry no Origin

    def test_with_a_session_the_token_is_bound_to_the_session(self):
        browser = self.signed_in("alice")
        sign_in_token = browser.token
        response = browser.get("/auth/csrf")
        self.assertEqual(response.json["expires_in"], 600)
        self.assertNotIn("lambda_studio_csrf", browser.set_cookie_headers(response))   # no anonymous context
        new_token = response.json["csrf_token"]
        program = {"name": "p", "source": "1"}
        self.assertError(browser.post("/programs", program, token=sign_in_token), 403, "csrf_failed", check="token")
        self.assertEqual(browser.post("/programs", program, token=new_token).status_code, 201)

    def test_the_bootstrap_takes_no_parameters(self):
        self.assertInvalid(self.browser.get("/auth/csrf?callback=steal"), "callback", "unknown_parameter")


class ContextChangeTests(AuthTestCase):
    """Signing in, signing out, and changing the password each end the token that came before."""

    def test_the_anonymous_token_stops_working_at_sign_in(self):
        anonymous_token = self.browser.fetch_token()
        self.browser.register("alice")
        response = self.browser.sign_in("alice")
        self.assertNotEqual(response.json["csrf_token"], anonymous_token)
        self.assertIn("Max-Age=0", self.browser.set_cookie_headers(response)["lambda_studio_csrf"])
        self.assertIsNone(self.browser.cookie("lambda_studio_csrf"))
        self.assertError(self.browser.post("/programs", {"name": "p", "source": "1"}, token=anonymous_token),
                         403, "csrf_failed", check="token")

    def test_the_session_token_stops_working_at_sign_out(self):
        browser = self.signed_in("alice")
        session_token = browser.token
        browser.sign_out()
        credentials = {"username": "alice", "password": PASSWORD}
        self.assertError(browser.post("/auth/login", credentials, token=session_token),
                         403, "csrf_failed", check="token")
        browser.fetch_token()
        self.assertEqual(browser.post("/auth/login", credentials).status_code, 200)

    def test_a_token_from_one_session_is_refused_in_another(self):
        alice, bob = self.signed_in("alice"), self.signed_in("bob", address="203.0.113.5")
        program = {"name": "p", "source": "1"}
        self.assertError(alice.post("/programs", program, token=bob.token), 403, "csrf_failed", check="token")
        self.assertError(bob.post("/programs", program, token=alice.token), 403, "csrf_failed", check="token")

    def test_a_signed_in_browser_may_sign_in_again_with_its_session_token(self):
        browser = self.signed_in("alice")
        first_session = browser.session_id
        self.assertEqual(browser.sign_in("alice").status_code, 200)       # sends the session-bound token
        self.assertNotEqual(browser.session_id, first_session)


class ForgeryTests(AuthTestCase):
    """Each kind of forgery, against every state-changing route the app serves."""

    def setUp(self) -> None:
        super().setUp()
        self.alice = self.signed_in("alice")
        self.bob = self.signed_in("bob", address="203.0.113.5")
        self.program = self.alice.post("/programs", {"name": "p", "source": "1 + 2"}).json["program"]
        collection = self.alice.post("/collections", {"name": "c"}).json["collection"]
        self.collection = self.alice.post(f"/collections/{collection['id']}/cases",
                                          {**CASE, "name": "k"}, if_match='"1"').json["collection"]
        p, c, k = self.program["id"], self.collection["id"], self.collection["cases"][0]["id"]
        # (method, path, body, If-Match): each is valid and would succeed.
        self.session_routes = [
            ("POST", "/programs", {"name": "p2", "source": "1"}, None),
            ("PUT", f"/programs/{p}", {"name": "p", "source": "changed"}, '"1"'),
            ("DELETE", f"/programs/{p}", None, '"1"'),
            ("POST", "/collections", {"name": "c2"}, None),
            ("PUT", f"/collections/{c}", {"name": "renamed"}, '"2"'),
            ("DELETE", f"/collections/{c}", None, '"2"'),
            ("POST", f"/collections/{c}/cases", CASE, '"2"'),
            ("PUT", f"/collections/{c}/cases/{k}", CASE, '"2"'),
            ("DELETE", f"/collections/{c}/cases/{k}", None, '"2"'),
            ("PUT", "/auth/password", {"current_password": PASSWORD, "new_password": OTHER_PASSWORD}, None),
            ("POST", "/auth/logout", None, None),
        ]
        self.pre_auth_routes = [
            ("POST", "/auth/register", {"username": "carol", "password": PASSWORD}, None),
            ("POST", "/auth/login", {"username": "alice", "password": PASSWORD}, None),
        ]

    def database_fingerprint(self) -> str:
        """A digest of every row of every table."""
        with self.store.transaction():
            rows = [repr(self.store._query(f"SELECT * FROM {table} ORDER BY 1, 2"))
                    for table in ("accounts", "programs", "collections", "cases")]
        return hashlib.sha256("\n".join(rows).encode()).hexdigest()

    def send(self, browser, route, token, origin):
        method, path, body, if_match = route
        token = {"ok": browser.token, "made-up": tokens.new_secret(), "other-session": self.bob.token,
                 "session-id": browser.session_id}.get(token, token)
        origin = ORIGIN if origin == "ok" else origin
        arguments = (method, path) + (() if body is None else (body,))
        return browser.request(*arguments, token=token, origin=origin, if_match=if_match)

    def test_the_list_covers_every_state_changing_route(self):
        served = set()
        for rule in self.app.url_map.iter_rules():
            for method in rule.methods & set(UNSAFE):
                served.add((method, rule.rule.removeprefix(API)))
        ids = {self.program["id"]: "<program_id>", self.collection["id"]: "<collection_id>",
               self.collection["cases"][0]["id"]: "<case_id>"}
        listed = set()
        for method, path, _body, _if_match in self.session_routes + self.pre_auth_routes:
            for record_id, placeholder in ids.items():
                path = path.replace(record_id, placeholder)
            listed.add((method, path))
        self.assertEqual(listed, served)
        self.assertEqual(len(served), 13)

    def test_every_forgery_is_refused_on_every_route_that_needs_a_session(self):
        before = self.database_fingerprint()
        for route in self.session_routes:
            for label, token, origin, check in FORGERIES:
                with self.subTest(route=route[:2], forgery=label):
                    response = self.send(self.alice, route, token, origin)
                    self.assertError(response, 403, "csrf_failed", check=check)
                    self.assertEqual(response.headers.getlist("Set-Cookie"), [])
        # Nothing was changed, nobody was signed out, and the password is the same.
        self.assertEqual(self.database_fingerprint(), before)
        self.assertSignedIn(self.alice, "alice")
        self.assertEqual(self.new_browser(address="203.0.113.9").sign_in("alice", PASSWORD).status_code, 200)

    def test_every_forgery_is_refused_before_sign_in_too(self):
        before = self.database_fingerprint()
        for route in self.pre_auth_routes:
            for label, token, origin, check in FORGERIES:
                if token in ("other-session", "session-id"):
                    continue                          # an anonymous browser has no session
                with self.subTest(route=route[:2], forgery=label):
                    visitor = self.new_browser(address="203.0.113.20")
                    visitor.fetch_token()
                    response = self.send(visitor, route, token, origin)
                    self.assertError(response, 403, "csrf_failed", check=check)
                    self.assertIsNone(visitor.session_id)      # a forged sign-in signs nobody in
        self.assertEqual(self.database_fingerprint(), before)

    def test_the_same_requests_succeed_when_they_come_from_the_sites_own_page(self):
        visitor = self.new_browser(address="203.0.113.20")
        visitor.fetch_token()
        for route in self.pre_auth_routes:
            with self.subTest(route=route[:2]):
                self.assertEqual(self.send(visitor, route, "ok", "ok").status_code, 200)
        # One request per record, because each success moves that record's revision on.
        for index, status in ((0, 201), (1, 200), (3, 201), (6, 201)):
            route = self.session_routes[index]
            with self.subTest(route=route[:2]):
                self.assertEqual(self.send(self.alice, route, "ok", "ok").status_code, status)
        password_change, sign_out = self.session_routes[9], self.session_routes[10]
        changed = self.send(self.alice, password_change, "ok", "ok")
        self.assertEqual(changed.status_code, 200)
        self.alice.token = changed.json["csrf_token"]
        self.assertEqual(self.send(self.alice, sign_out, "ok", "ok").status_code, 204)

    def test_a_missing_session_is_reported_before_a_missing_token(self):
        stranger = self.new_browser(address="203.0.113.30")
        for route in self.session_routes:
            with self.subTest(route=route[:2]):
                response = self.send(stranger, route, None, None)
                self.assertError(response, 401, "authentication_required")

    def test_the_forgery_check_comes_before_the_body_is_read(self):
        for raw, content_type in ((b"{not json", "application/json"), (b"a=b", "text/plain"),
                                  (b"x" * 2_000_000, "application/json")):
            with self.subTest(content_type=content_type, size=len(raw)):
                response = self.alice.post("/programs", raw=raw, content_type=content_type, token=None)
                self.assertError(response, 403, "csrf_failed", check="token")


class SafeRequestTests(AuthTestCase):

    def test_reads_need_no_token_or_origin_and_change_nothing(self):
        browser = self.signed_in("alice")
        program = browser.post("/programs", {"name": "p", "source": "1 + 2"}).json["program"]
        collection = browser.post("/collections", {"name": "c"}).json["collection"]
        with self.store.transaction():
            before = [self.store._query(f"SELECT * FROM {table}") for table in
                      ("accounts", "programs", "collections", "cases")]
        for path in ("/health", "/auth/me", "/programs", "/programs?limit=1", f"/programs/{program['id']}",
                     "/collections", f"/collections/{collection['id']}"):
            for method in ("GET", "HEAD"):
                with self.subTest(method=method, path=path):
                    response = browser.request(method, path, token=None, origin=None)
                    self.assertEqual(response.status_code, 200)
        with self.store.transaction():
            after = [self.store._query(f"SELECT * FROM {table}") for table in
                     ("accounts", "programs", "collections", "cases")]
        self.assertEqual(after, before)

    def test_no_state_changing_route_answers_to_get(self):
        browser = self.signed_in("alice")
        for path in ("/auth/logout", "/auth/login", "/auth/register", "/auth/password"):
            with self.subTest(path=path):
                response = browser.get(path)
                self.assertError(response, 405, "method_not_allowed")
        self.assertSignedIn(browser, "alice")


if __name__ == "__main__":
    unittest.main()
