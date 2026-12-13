"""How much a guest may ask of LAMBDA3 and how much a signed-in user may
(rpc_gate.py): how large and how long one run, and how often. Every method of
the service stays open to both.

The calls go through the whole site to the real Assign07 service and the real
LAMBDA3. The limits on how often are set low here, and most counted calls are
ones the service refuses before it starts a worker, so the tests stay light.
"""
from __future__ import annotations

import json

from MySolution.app import STUDIO_DIR, create_app
from MySolution.auth.service import AuthSettings
from MySolution.auth.throttle import Rule
from MySolution.limits import Limits

from .auth_support import ORIGIN, AuthTestCase, Browser
from .http_support import FACTORIAL

SLOW = ("let fib : sint -> sint = fix fib(n: sint): sint => "
        "if n < 2 then n else fib(n - 1) + fib(n - 2) in fib(26) end")


def rpc(browser: Browser, method: str, params: dict | None = None, *, body: object = None):
    """POST /rpc as this browser: its cookies, its network address, the site's origin."""
    payload = body if body is not None else {"jsonrpc": "2.0", "method": method, "params": params or {}, "id": 1}
    return browser.client.post("/rpc", data=json.dumps(payload), headers={"Content-Type": "application/json"},
                               base_url=browser.origin, environ_base={"REMOTE_ADDR": browser.address})


def cheap(browser: Browser):
    """A counted call that costs nothing: the service refuses it before starting a worker."""
    return rpc(browser, "lambda.typecheck", {})


class GateTestCase(AuthTestCase):
    overrides = {"runs_per_guest_client": Rule(3, 60), "runs_per_account": Rule(5, 60)}


class ServicesTests(GateTestCase):

    def test_the_service_is_public_a_guest_can_use_every_method(self):
        guest = self.new_browser()
        self.assertEqual(rpc(guest, "lambda.interpret", {"source": FACTORIAL}).json["result"],
                         {"type": "sint", "value": "720"})
        self.assertEqual(rpc(guest, "lambda.typecheck", {"source": FACTORIAL}).json["result"], {"type": "sint"})
        another = self.new_browser("198.51.100.60")                   # this class allows a guest three calls a minute
        for target, marker in (("python", "def "), ("javascript", "function")):
            with self.subTest(target=target):
                answer = rpc(another, "lambda.compile", {"source": "1 + 2", "target": target})
                self.assertEqual(answer.status_code, 200)
                self.assertEqual(answer.json["result"]["target"], target)
                self.assertIn(marker, answer.json["result"]["code"])

    def test_a_user_gets_the_same_answers(self):
        user = self.signed_in()
        self.assertEqual(rpc(user, "lambda.interpret", {"source": FACTORIAL}).json["result"],
                         {"type": "sint", "value": "720"})
        self.assertEqual(rpc(user, "lambda.compile", {"source": "1 + 2", "target": "python"}).json["result"]["target"],
                         "python")

    def test_an_ended_session_or_a_made_up_cookie_is_a_guest(self):
        over_guest_limit = "1" + " " * Limits().guest_source_bytes
        user = self.signed_in()
        self.assertIn("result", rpc(user, "lambda.typecheck", {"source": over_guest_limit}).json)
        self.clock.advance(self.auth.settings.idle_seconds)            # the session has now been idle too long
        self.assertEqual(rpc(user, "lambda.typecheck", {"source": over_guest_limit}).json["error"]["code"], -32602)
        self.assertEqual(rpc(user, "lambda.interpret", {"source": "1 + 2"}).json["result"]["value"], "3")
        stranger = self.new_browser("198.51.100.50")
        stranger.set_session_cookie("A" * 43)
        self.assertEqual(rpc(stranger, "lambda.typecheck", {"source": over_guest_limit}).json["error"]["code"], -32602)

    def test_what_is_not_a_post_goes_to_the_service_as_before(self):
        guest = self.new_browser()
        self.assertEqual(guest.client.get("/rpc").status_code, 405)
        wrong_type = guest.client.post("/rpc", data=b"{}", headers={"Content-Type": "text/plain"})
        self.assertEqual(wrong_type.status_code, 415)
        not_json = guest.client.post("/rpc", data=b"{nope", headers={"Content-Type": "application/json"})
        self.assertEqual(not_json.json["error"]["code"], -32700)


class RunSizeTests(GateTestCase):

    def test_a_guest_s_source_may_be_16_kib_and_a_user_s_64(self):
        at_guest_limit = "1" + " " * (Limits().guest_source_bytes - 1)
        over_guest_limit = at_guest_limit + " "
        guest, user = self.new_browser(), self.signed_in()
        self.assertEqual(rpc(guest, "lambda.typecheck", {"source": at_guest_limit}).json["result"], {"type": "sint"})
        refused = rpc(guest, "lambda.typecheck", {"source": over_guest_limit}).json["error"]
        self.assertEqual(refused["code"], -32602)
        self.assertEqual(rpc(user, "lambda.typecheck", {"source": over_guest_limit}).json["result"], {"type": "sint"})
        over_user_limit = "1" + " " * Limits().max_source_bytes
        self.assertEqual(rpc(user, "lambda.typecheck", {"source": over_user_limit}).json["error"]["code"], -32602)

    def test_a_guest_s_run_is_stopped_sooner_than_a_user_s(self):
        # Scaled down to keep the test short: a guest gets 0.1 s here and a user 0.4 s.
        app = create_app(Limits(guest_run_seconds=0.1), store=self.store, auth=self.auth,
                         rpc_config={"DEADLINE_SECONDS": 0.4})
        guest = Browser(app, origin=ORIGIN, address="198.51.100.20")
        user = Browser(app, origin=ORIGIN, address="198.51.100.21")
        user.register("bob")
        self.assertEqual(user.sign_in("bob").status_code, 200)
        for browser, seconds in ((guest, 0.1), (user, 0.4)):
            error = rpc(browser, "lambda.interpret", {"source": SLOW}).json["error"]
            self.assertEqual((error["code"], error["data"]), (-32012, {"limit_seconds": seconds}))

    def test_the_default_allowances_are_the_ones_the_pages_state(self):
        limits, settings = Limits(), AuthSettings(origins=frozenset({ORIGIN}), secure_cookies=False)
        self.assertEqual((limits.guest_run_seconds, limits.guest_source_bytes), (1.0, 16 * 1024))
        self.assertEqual(settings.runs_per_guest_client, Rule(30, 60))
        self.assertEqual(settings.runs_per_account, Rule(120, 60))
        portal = " ".join((STUDIO_DIR / "signin.html").read_text(encoding="utf-8").split())
        studio = " ".join((STUDIO_DIR / "index.html").read_text(encoding="utf-8").split())
        for stated in ("Evaluate, type-check, and translate programs", "30 runs a minute, each up to 1 second and 16 KB",
                       "120 runs a minute, each up to 2 seconds and 64 KB",
                       "Saved programs and test collections, up to 10 MB"):
            self.assertIn(stated, portal)
        for stated in ("up to 30 runs a minute, each up to 1 second and 16 KB of source",
                       "120 runs a minute, 2 seconds, 64 KB"):
            self.assertIn(stated, studio)


class HowOftenTests(GateTestCase):

    def test_a_guest_is_stopped_at_the_limit_and_told_how_long_to_wait(self):
        guest = self.new_browser()
        for _ in range(3):
            self.assertEqual(cheap(guest).status_code, 200)
        refused = rpc(guest, "lambda.interpret", {"source": "1 + 2"})
        self.assertEqual((refused.status_code, refused.headers["Retry-After"]), (429, "60"))
        self.assertEqual(refused.json["error"]["code"], "rate_limited")
        self.assertEqual(refused.json["error"]["retry_after"], 60)
        self.clock.advance(59)
        self.assertEqual(cheap(guest).status_code, 429)
        self.clock.advance(1)
        self.assertEqual(rpc(guest, "lambda.interpret", {"source": "1 + 2"}).json["result"]["value"], "3")

    def test_guests_are_counted_by_network_address(self):
        here, there = self.new_browser("198.51.100.10"), self.new_browser("198.51.100.99")
        same_address = self.new_browser("198.51.100.10")
        for _ in range(3):
            cheap(here)
        self.assertEqual(cheap(same_address).status_code, 429)        # another browser, the same address
        self.assertEqual(cheap(there).status_code, 200)

    def test_a_user_has_the_account_s_allowance_wherever_they_sign_in(self):
        guest = self.new_browser("198.51.100.10")
        for _ in range(3):
            cheap(guest)
        first = self.signed_in("alice", address="198.51.100.10")      # the address whose guest allowance is spent
        second = self.signed_in("alice", address="198.51.100.77")
        for browser in (first, second, first, second, first):
            self.assertEqual(cheap(browser).status_code, 200)
        self.assertEqual(cheap(second).status_code, 429)              # five for the account, on any machine
        other = self.signed_in("bob", address="198.51.100.77")
        self.assertEqual(cheap(other).status_code, 200)

    def test_every_call_of_a_batch_counts(self):
        guest = self.new_browser()
        call = {"jsonrpc": "2.0", "method": "lambda.typecheck", "params": {}, "id": 1}
        self.assertEqual(rpc(guest, "", body=[call, call]).status_code, 200)
        self.assertEqual(rpc(guest, "", body=[call, call]).status_code, 429)      # the fourth call is one too many

    def test_health_checks_are_free(self):
        guest = self.new_browser()
        for _ in range(10):
            self.assertEqual(rpc(guest, "service.health").json["result"]["status"], "ok")
        self.assertEqual(cheap(guest).status_code, 200)


class SessionCookieTests(GateTestCase):

    def test_running_programs_keeps_a_user_s_session_cookie_fresh(self):
        user = self.signed_in()
        cookie = user.set_cookie_headers(cheap(user))[user.session_cookie]
        self.assertIn(f"{user.session_cookie}={user.session_id};", cookie)
        for attribute in ("Max-Age=600", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(attribute, cookie)
        self.assertNotIn("Domain", cookie)

    def test_a_guest_is_given_no_cookie(self):
        guest = self.new_browser()
        self.assertEqual(cheap(guest).headers.getlist("Set-Cookie"), [])
        for _ in range(3):
            refused = cheap(guest)
        self.assertEqual((refused.status_code, refused.headers.getlist("Set-Cookie")), (429, []))
        self.assertEqual(refused.headers["Cache-Control"], "no-store")
