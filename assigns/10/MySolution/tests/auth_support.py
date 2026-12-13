"""Helpers for the authentication tests: an app with the real authentication
layer, and a Browser that behaves like one browser profile.

Everything a request passes through here is the production code: the routes,
the gate, the session table, the CSRF checks, the throttle, and the SQLite
store. Accounts are made through POST /auth/register and sessions through
POST /auth/login. Two things only are test-only, and both are named so:

- TEST_ONLY_VERIFIERS uses Argon2id with a tiny work factor, so hundreds of
  tests can hash passwords in milliseconds. The algorithm, the verifier
  format, and every code path are the production ones; test_auth_passwords.py
  checks the real work factor separately.
- FakeClock stands in for time.time, so expiry and lock windows can be
  crossed without waiting.
"""
from __future__ import annotations

import json
import unittest
from dataclasses import dataclass, field

from flask import Flask

from MySolution.app import API, create_app
from MySolution.auth.passwords import PasswordVerifiers
from MySolution.auth.service import AuthService, AuthSettings
from MySolution.auth_routes import CSRF_HEADER, cookie_names
from MySolution.limits import Limits

from .db_support import temp_store
from .http_support import VALIDATORS

ORIGIN = "http://studio.test"
SECURE_ORIGIN = "https://studio.test"
PASSWORD = "quiet river stone lamp"          # 22 characters, on no blocklist
OTHER_PASSWORD = "seven green bottles on a wall"
UNSAFE = ("POST", "PUT", "DELETE", "PATCH")
ABSENT = object()       # a request body that is left out entirely
CURRENT = object()      # "send what a real page would send"

TEST_ONLY_VERIFIERS = dict(memory_kib=8, time_cost=1, weak_parameters_for_tests=True)


class FakeClock:
    """A wall clock the test moves by hand."""

    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class Exchange:
    """One request and its answer, kept so tests can search everything a browser saw."""
    method: str
    path: str
    status: int
    headers: list[tuple[str, str]]
    body: bytes = field(repr=False)


class Browser:
    """One browser profile: a cookie jar, the CSRF token its page holds in
    memory, the origin its page was loaded from, and its network address.

    Like a real page, it sends Origin and X-CSRF-Token on state-changing
    requests only, and its cookies on every request. Pass token= or origin=
    to send something else (None sends nothing).
    """

    def __init__(self, app: Flask, *, origin: str = ORIGIN, address: str = "198.51.100.10") -> None:
        self.client = app.test_client()
        self.origin = origin
        self.address = address
        self.token: str | None = None
        self.exchanges: list[Exchange] = []
        self.session_cookie, self.csrf_cookie = cookie_names(origin.startswith("https://"))

    # ------------------------------------------------------------ requests

    def request(self, method: str, path: str, body: object = ABSENT, *, token: object = CURRENT,
                origin: object = CURRENT, if_match: str | None = None, raw: bytes | None = None,
                content_type: str | None = "application/json", headers: dict | None = None):
        headers = dict(headers or {})
        if origin is CURRENT:
            origin = self.origin if method in UNSAFE else None
        if origin is not None:
            headers["Origin"] = origin
        if token is CURRENT:
            token = self.token if method in UNSAFE else None
        if token is not None:
            headers[CSRF_HEADER] = token
        data = raw if raw is not None else (None if body is ABSENT else json.dumps(body).encode())
        if data is not None and content_type is not None:
            headers["Content-Type"] = content_type
        if if_match is not None:
            headers["If-Match"] = if_match
        response = self.client.open(API + path, method=method, data=data, headers=headers,
                                    base_url=self.origin, environ_base={"REMOTE_ADDR": self.address})
        self.exchanges.append(Exchange(method, path, response.status_code, list(response.headers.items()),
                                       response.data))
        if response.status_code >= 400 and method != "HEAD":
            problems = [e.message for e in VALIDATORS["ErrorResponse"].iter_errors(response.json)]
            assert not problems, f"{method} {path} -> {response.status_code}: {problems}"
        return response

    def get(self, path: str, **options):
        return self.request("GET", path, **options)

    def post(self, path: str, body: object = ABSENT, **options):
        return self.request("POST", path, body, **options)

    def put(self, path: str, body: object = ABSENT, **options):
        return self.request("PUT", path, body, **options)

    def delete(self, path: str, **options):
        return self.request("DELETE", path, **options)

    # ------------------------------------------------- what a page would do

    def fetch_token(self) -> str:
        """GET /auth/csrf and keep the token, as the page does on load."""
        response = self.get("/auth/csrf")
        assert response.status_code == 200, response.json
        self.token = response.json["csrf_token"]
        return self.token

    def submit(self, path: str, body: object):
        """POST a form the way the page does: with its token, and when the
        server says the token is stale (403 csrf_failed, check "token"), with
        a newly fetched token, once."""
        if self.token is None:
            self.fetch_token()
        response = self.post(path, body)
        if response.status_code == 403 and response.json["error"].get("check") == "token":
            self.fetch_token()
            response = self.post(path, body)
        return response

    def register(self, username: str, password: str = PASSWORD):
        return self.submit("/auth/register", {"username": username, "password": password})

    def sign_in(self, username: str, password: str = PASSWORD):
        response = self.submit("/auth/login", {"username": username, "password": password})
        if response.status_code == 200:
            self.token = response.json["csrf_token"]
        return response

    def sign_out(self):
        response = self.post("/auth/logout")
        if response.status_code == 204:
            self.token = None
        return response

    # ------------------------------------------------------------- cookies

    def cookie(self, name: str) -> str | None:
        """The value the jar holds for this site, or None."""
        cookie = self.client.get_cookie(name, domain=self.origin.split("://")[1])
        return cookie.value if cookie is not None and cookie.value else None

    @property
    def session_id(self) -> str | None:
        return self.cookie(self.session_cookie)

    def set_session_cookie(self, value: str) -> None:
        """Put a session identifier in the jar, as a thief or a stale tab would have it."""
        self.client.set_cookie(self.session_cookie, value, domain=self.origin.split("://")[1],
                               secure=self.origin.startswith("https://"))

    def set_cookie_headers(self, response) -> dict[str, str]:
        """name -> the whole Set-Cookie header value of a response."""
        return {header.split("=", 1)[0]: header for header in response.headers.getlist("Set-Cookie")}


class AuthTestCase(unittest.TestCase):
    """A fresh database and app with the real authentication layer for every test.

    Class attributes configure it: `overrides` are AuthSettings fields,
    `origin` is the site's origin (https:// turns on Secure cookies).
    """

    limits = Limits()
    origin = ORIGIN
    overrides: dict = {}

    def setUp(self) -> None:
        self.clock = FakeClock()
        self.store = temp_store(self)
        self.auth = self.new_auth_service()
        self.app = create_app(self.limits, store=self.store, auth=self.auth)
        self.browser = self.new_browser()

    def new_auth_service(self, **verifier_parameters) -> AuthService:
        """A service on this test's store and clock, with the test-only work factor."""
        settings = AuthSettings(origins=frozenset({self.origin}),
                                secure_cookies=self.origin.startswith("https://"), **self.overrides)
        verifiers = PasswordVerifiers(**{**TEST_ONLY_VERIFIERS, **verifier_parameters})
        return AuthService(self.store, settings, verifiers=verifiers, clock=self.clock)

    def new_browser(self, address: str = "198.51.100.10") -> Browser:
        return Browser(self.app, origin=self.origin, address=address)

    def signed_in(self, username: str = "alice", password: str = PASSWORD, *,
                  address: str = "198.51.100.10") -> Browser:
        """A new browser, registered (if needed) and signed in as `username`."""
        browser = self.new_browser(address)
        browser.register(username, password)
        response = browser.sign_in(username, password)
        self.assertEqual(response.status_code, 200, response.json)
        return browser

    def stored_verifier(self, username: str) -> str:
        """The account's password verifier, read from the database (never from HTTP)."""
        with self.store.transaction():
            found = self.store.find_credentials(username.lower())
        return found[1]

    # --------------------------------------------------------- assertions

    def assertError(self, response, status: int, code: str, **members) -> dict:
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        self.assertEqual(response.headers["Content-Type"], "application/json")
        error = response.json["error"]
        self.assertEqual(error["code"], code, error)
        for name, value in members.items():
            self.assertEqual(error.get(name), value, error)
        return error

    def assertInvalid(self, response, field: str | None, reason: str, **members) -> dict:
        return self.assertError(response, 400, "invalid_request", field=field, reason=reason, **members)

    def assertSignedOut(self, browser: Browser) -> None:
        self.assertError(browser.get("/auth/me"), 401, "authentication_required")

    def assertSignedIn(self, browser: Browser, username: str) -> None:
        response = browser.get("/auth/me")
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["account"]["username"], username)
