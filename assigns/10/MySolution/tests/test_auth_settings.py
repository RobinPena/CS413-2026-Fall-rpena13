"""Deployment settings: which origins a site accepts, when its cookies may
lack Secure, and whose word is taken for a client's network address.
"""
from __future__ import annotations

import subprocess
import sys
import unittest

from MySolution.auth.service import AuthSettings, settings_for
from MySolution.auth.throttle import Rule

from .auth_support import ORIGIN, PASSWORD, AuthTestCase
from .db_support import temp_directory
from .process_support import ASSIGN10_DIR, SiteClient, start_site

WRONG = "definitely not the password"


class SettingsForTests(unittest.TestCase):

    def test_a_local_only_site_accepts_its_loopback_origins_without_secure(self):
        settings = settings_for("127.0.0.1", 8010)
        self.assertEqual(settings.origins, {"http://127.0.0.1:8010", "http://localhost:8010"})
        self.assertFalse(settings.secure_cookies)
        self.assertEqual(settings_for("localhost", 9000).origins,
                         {"http://127.0.0.1:9000", "http://localhost:9000"})
        self.assertEqual(settings_for("::1", 9000).origins, {"http://[::1]:9000"})

    def test_a_public_site_accepts_exactly_its_https_origin_with_secure_cookies(self):
        settings = settings_for("127.0.0.1", 8010, "https://studio.example.org")
        self.assertEqual(settings.origins, {"https://studio.example.org"})
        self.assertTrue(settings.secure_cookies)
        self.assertEqual(settings_for("0.0.0.0", 443, "https://studio.example.org:8443").origins,
                         {"https://studio.example.org:8443"})

    def test_secure_is_never_off_outside_loopback(self):
        refused = [("0.0.0.0", 8010, None), ("192.168.1.20", 8010, None), ("studio.example.org", 80, None),
                   ("127.0.0.1", 8010, "http://studio.example.org"),
                   ("0.0.0.0", 8010, "http://127.0.0.1:8010"),
                   ("0.0.0.0", 8010, "http://192.168.1.20:8010")]
        for host, port, origin in refused:
            with self.subTest(host=host, origin=origin), self.assertRaises(ValueError):
                settings_for(host, port, origin)
        self.assertFalse(settings_for("127.0.0.1", 8010, "http://localhost:8010").secure_cookies)

    def test_an_origin_is_a_scheme_and_host_with_no_path(self):
        for origin in ("studio.example.org", "https://studio.example.org/", "https://studio.example.org/app",
                       "https://", "ftp://studio.example.org", "HTTPS://studio.example.org", "*",
                       "https://*.example.org/", "null"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                settings_for("127.0.0.1", 8010, origin)

    def test_the_defaults_are_the_documented_ones(self):
        settings = AuthSettings(origins=frozenset({ORIGIN}), secure_cookies=False)
        self.assertEqual((settings.idle_seconds, settings.absolute_seconds), (10 * 60, 12 * 60 * 60))
        self.assertEqual(settings.anonymous_csrf_seconds, 15 * 60)
        self.assertEqual((settings.max_accounts, settings.max_sessions_per_account), (100, 10))
        self.assertEqual(settings.signin_failures_per_account_and_client, Rule(5, 15 * 60))
        self.assertEqual(settings.signin_failures_per_account, Rule(100, 60 * 60))
        self.assertEqual(settings.signin_attempts_per_client, Rule(100, 15 * 60))
        self.assertEqual(settings.registrations_per_client, Rule(10, 60 * 60))
        self.assertEqual(settings.registrations_per_username, Rule(5, 60 * 60))
        self.assertEqual(settings.password_failures_per_account, Rule(5, 15 * 60))
        self.assertEqual(settings.password_changes_per_client, Rule(20, 15 * 60))
        self.assertIsNone(settings.client_address_header)


class CommandLineTests(unittest.TestCase):
    """python -m MySolution refuses to start in a configuration that would
    send cookies without Secure beyond this machine."""

    def run_server(self, *options: str) -> subprocess.CompletedProcess:
        database = temp_directory(self) / "studio.sqlite3"
        return subprocess.run([sys.executable, "-B", "-m", "MySolution", "--port", "0", "--db", str(database),
                               *options], cwd=ASSIGN10_DIR, capture_output=True, text=True, timeout=30)

    def test_insecure_public_configurations_do_not_start(self):
        for options in (["--host", "0.0.0.0"], ["--origin", "http://studio.example.org"],
                        ["--host", "0.0.0.0", "--origin", "http://127.0.0.1:8010"],
                        ["--origin", "https://studio.example.org/path"]):
            with self.subTest(options=options):
                result = self.run_server(*options)
                self.assertEqual(result.returncode, 2)
                self.assertIn("error:", result.stderr)
                self.assertNotIn("Running on", result.stderr + result.stdout)


class ServerProcessTests(unittest.TestCase):
    """The server as it is really started: a production HTTP server, and the
    account limit an operator chose."""

    def test_the_server_is_not_a_development_server_and_holds_only_as_many_accounts_as_allowed(self):
        site = start_site(temp_directory(self) / "studio.sqlite3", "--max-accounts", "1")
        try:
            browser = SiteClient(site.url)
            status, _body, headers = browser.request("GET", "/health")
            self.assertEqual((status, headers["Server"]), (200, "LAMBDA-studio"))
            browser.fetch_token()
            first = browser.request("POST", "/auth/register", {"username": "first", "password": PASSWORD})
            second = browser.request("POST", "/auth/register", {"username": "second", "password": PASSWORD})
            self.assertEqual(first[0], 200)
            self.assertEqual((second[0], second[1]["error"]["code"], second[1]["error"]["limit"]),
                             (409, "capacity_limit", 1))
        finally:
            output = site.stop()
        for development_sign in ("Werkzeug", "development server", "Debugger"):
            self.assertNotIn(development_sign, output)

    def test_an_account_limit_must_be_a_positive_number(self):
        for value in ("0", "-3", "many"):
            with self.subTest(value=value):
                result = subprocess.run([sys.executable, "-B", "-m", "MySolution", "--port", "0", "--db",
                                         str(temp_directory(self) / "studio.sqlite3"), "--max-accounts", value],
                                        cwd=ASSIGN10_DIR, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 2)


class ClientAddressTests(AuthTestCase):

    def lock_out(self, headers_for_attempt) -> int:
        """Fail to sign in until refused; returns how many attempts were checked."""
        self.browser.register("alice")
        self.browser.fetch_token()
        for attempt in range(1, 12):
            response = self.browser.post("/auth/login", {"username": "alice", "password": WRONG},
                                         headers=headers_for_attempt(attempt))
            if response.status_code == 429:
                return attempt - 1
        return 11

    def test_address_headers_are_ignored_unless_a_proxy_is_configured(self):
        # One client pretending to be a different one on every attempt gains nothing.
        spoofed = lambda n: {"X-Forwarded-For": f"10.0.0.{n}", "CF-Connecting-IP": f"10.0.0.{n}",
                             "X-Real-IP": f"10.0.0.{n}", "Forwarded": f"for=10.0.0.{n}"}
        self.assertEqual(self.lock_out(spoofed), 5)


class TrustedProxyTests(AuthTestCase):

    overrides = {"client_address_header": "CF-Connecting-IP"}

    def test_behind_a_configured_proxy_its_header_names_the_client(self):
        self.browser.register("alice")
        self.browser.fetch_token()
        post = lambda address, password: self.browser.post(
            "/auth/login", {"username": "alice", "password": password}, headers={"CF-Connecting-IP": address})
        for _ in range(5):
            self.assertEqual(post("203.0.113.66", WRONG).status_code, 401)
        self.assertEqual(post("203.0.113.66", PASSWORD).status_code, 429)      # that client is locked out
        self.assertEqual(post("198.51.100.77", PASSWORD).status_code, 200)     # another client is not

    def test_an_absurdly_long_header_value_is_cut_short(self):
        self.browser.fetch_token()
        response = self.browser.post("/auth/login", {"username": "alice", "password": WRONG},
                                     headers={"CF-Connecting-IP": "9" * 5000})
        self.assertEqual(response.status_code, 401)
        self.assertLessEqual(max(len(key) for key in self.auth._throttle._events), 64 + len("signin:pair:alice|"))


if __name__ == "__main__":
    unittest.main()
