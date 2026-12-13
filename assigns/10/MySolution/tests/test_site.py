"""The whole site on one origin: the studio page and its files, the REST API,
and the Assign07 LAMBDA3 service at POST /rpc, all served by one app.

The /rpc checks use the real spawned worker and the real LAMBDA3; nothing is
replaced by a test double. The last class starts the server as a real
process, exactly as the README does.
"""
from __future__ import annotations

import html
import json
import re
import tempfile
import unittest
from pathlib import Path

from MySolution.app import STUDIO_DIR, create_app
from MySolution.limits import Limits

from .db_support import temp_store
from .http_support import FACTORIAL
from .process_support import get, post_json, start_site


def rpc_body(method: str, params: dict, request_id: int = 1) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": request_id}).encode()


class StudioPageTests(unittest.TestCase):

    def setUp(self) -> None:
        self.client = create_app(store=temp_store(self)).test_client()

    def test_the_studio_page_is_served_at_workspace(self):
        response = self.client.get("/workspace")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/html")
        page = response.get_data(as_text=True)
        self.assertIn("<title>LAMBDA-studio</title>", page)
        self.assertIn('src="/studio/js/main.js"', page)
        self.assertIn('href="/studio/base.css"', page)
        self.assertIn('href="/studio/look.css"', page)
        response.close()

    def test_the_front_page_is_the_sign_in_portal_with_a_way_in_for_guests(self):
        response = self.client.get("/")
        page = response.get_data(as_text=True)
        response.close()
        self.assertIn('id="signin-form"', page)
        self.assertIn('<a class="guest-link" href="/workspace">', page)     # the guest's way into the studio
        self.assertIn('href="/register"', page)

    def test_the_portal_and_the_registration_page_are_served(self):
        for path, title, form in [("/", "Sign in · LAMBDA-studio", 'id="signin-form"'),
                                  ("/signin", "Sign in · LAMBDA-studio", 'id="signin-form"'),
                                  ("/register", "Create an account · LAMBDA-studio", 'id="register-form"')]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual((response.status_code, response.mimetype), (200, "text/html"))
                page = response.get_data(as_text=True)
                self.assertIn(f"<title>{title}</title>", page)
                self.assertIn(form, page)
                self.assertIn('src="/studio/js/pages.js"', page)
                self.assertIn("max-age=0", response.headers["Cache-Control"])
                response.close()
                self.assertEqual(self.client.post(path).status_code, 405)

    def test_studio_files_are_served_with_their_media_types(self):
        for path, mimetype in [("/studio/base.css", "text/css"), ("/studio/look.css", "text/css"),
                               ("/studio/js/main.js", "text/javascript"),
                               ("/studio/js/storage.js", "text/javascript"),
                               ("/studio/js/auth.js", "text/javascript"),
                               ("/studio/js/forms.js", "text/javascript"),
                               ("/studio/js/pages.js", "text/javascript"),
                               ("/studio/js/lambda3.js", "text/javascript"),
                               ("/studio/js/runner.js", "text/javascript")]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, mimetype)
                response.close()

    def test_page_and_files_are_revalidated_on_every_load(self):
        for path in ("/", "/workspace", "/studio/js/main.js", "/studio/base.css", "/studio/look.css"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertIn("max-age=0", response.headers["Cache-Control"])
                response.close()

    def test_unknown_page_paths_are_plain_404s(self):
        for path in ("/nothing", "/signin/", "/workspace/", "/studio/", "/studio/missing.js", "/studio/style.css",
                     "/studio/../app.py",
                     "/studio/%2e%2e/app.py", "/rpc/", "/apix"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.mimetype, "text/plain")

    def test_wrong_method_on_a_page_is_a_plain_405(self):
        response = self.client.post("/")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response.mimetype, "text/plain")
        self.assertEqual(response.headers["Allow"], "GET, HEAD, OPTIONS")


class PageMarkupTests(unittest.TestCase):
    """What the pages' own HTML promises: nothing inline for the Content
    Security Policy to block, and password fields a password manager can fill."""

    PAGES = ("index.html", "signin.html", "register.html")

    def markup(self, name: str) -> str:
        return (STUDIO_DIR / name).read_text(encoding="utf-8")

    def test_no_page_has_inline_script_style_or_event_handlers(self):
        for name in self.PAGES:
            with self.subTest(page=name):
                page = self.markup(name)
                scripts = re.findall(r"<script\b[^>]*>", page)
                self.assertEqual(len(scripts), 1)
                self.assertRegex(scripts[0], r'type="module" src="/studio/js/\w+\.js"')
                self.assertNotRegex(page, r"<style\b")
                self.assertNotRegex(page, r"\sstyle\s*=")
                self.assertNotRegex(page, r"\son[a-z]+\s*=")           # onclick=, onpaste=, ...
                self.assertNotRegex(page, r"javascript:")
                self.assertNotRegex(page, r'(src|href)="https?://')      # nothing is loaded from elsewhere

    def test_password_fields_welcome_password_managers_and_pasting(self):
        expected = {"index.html": {"signin-password": "current-password", "password-current": "current-password",
                                   "password-new": "new-password", "password-confirm": "new-password"},
                    "signin.html": {"signin-password": "current-password"},
                    "register.html": {"register-password": "new-password", "register-confirm": "new-password"}}
        for name, fields in expected.items():
            page = self.markup(name)
            found = {}
            for tag in re.findall(r"<input\b[^>]*>", page):
                if 'type="password"' in tag:
                    found[re.search(r'id="([^"]+)"', tag).group(1)] = re.search(r'autocomplete="([^"]+)"', tag).group(1)
                    self.assertNotIn("readonly", tag)
                    self.assertNotIn("maxlength", tag)                  # the server decides the limits
            with self.subTest(page=name):
                self.assertEqual(found, fields)
                self.assertIn('autocomplete="username"', page)

    def test_the_size_counter_uses_the_service_s_own_source_limit(self):
        script = (STUDIO_DIR / "js" / "storage.js").read_text(encoding="utf-8")
        named = re.search(r"^export const SOURCE_LIMIT_BYTES = (\d+);$", script, flags=re.MULTILINE)
        self.assertEqual(int(named.group(1)), Limits().max_source_bytes)

    def test_forms_are_submitted_by_script_never_to_a_url(self):
        for name in self.PAGES:
            for tag in re.findall(r"<form\b[^>]*>", self.markup(name)):
                with self.subTest(page=name, form=tag):
                    self.assertNotIn("action=", tag)      # so a password can never end up in a URL
                    self.assertNotIn('method="get"', tag.lower())


class SecurityHeaderTests(unittest.TestCase):

    def test_every_answer_of_the_site_carries_the_security_headers(self):
        client = create_app(store=temp_store(self)).test_client()
        for method, path in [("GET", "/"), ("GET", "/workspace"), ("GET", "/register"), ("GET", "/studio/js/auth.js"),
                             ("GET", "/studio/fonts/roboto-latin-400-normal.woff2"),
                             ("GET", "/studio/base.css"), ("GET", "/studio/look.css"),
                             ("GET", "/api/v1/health"), ("GET", "/api/v1/programs"),
                             ("POST", "/api/v1/programs"), ("GET", "/nothing"), ("POST", "/")]:
            with self.subTest(method=method, path=path):
                response = client.open(path, method=method)
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.headers["X-Frame-Options"], "DENY")
                self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
                self.assertEqual(response.headers["Cross-Origin-Opener-Policy"], "same-origin")
                self.assertEqual(response.headers["Cross-Origin-Resource-Policy"], "same-origin")
                policy = dict(part.strip().split(" ", 1) for part in
                              response.headers["Content-Security-Policy"].split(";"))
                self.assertEqual(policy, {"default-src": "'none'", "script-src": "'self'", "style-src": "'self'",
                                          "font-src": "'self'",
                                          "img-src": "'self'", "connect-src": "'self'", "form-action": "'self'",
                                          "base-uri": "'none'", "frame-ancestors": "'none'"})
                response.close()


class RpcMountTests(unittest.TestCase):
    """POST /rpc reaches the unchanged Assign07 app inside the same process."""

    def setUp(self) -> None:
        self.client = create_app(store=temp_store(self)).test_client()

    def call(self, method: str, params: dict):
        response = self.client.post("/rpc", data=rpc_body(method, params),
                                    headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 200)
        return response.json

    def test_health_answers_through_the_site(self):
        self.assertEqual(self.call("service.health", {}),
                         {"jsonrpc": "2.0", "result": {"status": "ok", "version": "1.0"}, "id": 1})

    def test_interpret_runs_the_real_lambda3(self):
        self.assertEqual(self.call("lambda.interpret", {"source": FACTORIAL})["result"],
                         {"type": "sint", "value": "720"})

    def test_rpc_transport_errors_keep_the_assign07_contract(self):
        # Assig07/RPC.md: transport failures are text/plain, never the REST
        # API's JSON envelope.
        wrong_method = self.client.get("/rpc")
        self.assertEqual(wrong_method.status_code, 405)
        self.assertEqual(wrong_method.mimetype, "text/plain")
        self.assertEqual(wrong_method.headers["Allow"], "POST")
        wrong_type = self.client.post("/rpc", data=b"{}", headers={"Content-Type": "text/plain"})
        self.assertEqual(wrong_type.status_code, 415)
        self.assertEqual(wrong_type.mimetype, "text/plain")

    def test_the_deadline_is_configurable(self):
        client = create_app(store=temp_store(self), rpc_config={"DEADLINE_SECONDS": 0.05}).test_client()
        slow = ("let fib : sint -> sint = fix fib(n: sint): sint => "
                "if n < 2 then n else fib(n - 1) + fib(n - 2) in fib(26) end")
        response = client.post("/rpc", data=rpc_body("lambda.interpret", {"source": slow}),
                               headers={"Content-Type": "application/json"})
        self.assertEqual(response.json["error"]["code"], -32012)


class ExampleProgramTests(unittest.TestCase):
    """The examples the studio page offers a newcomer do what the page says,
    on the real LAMBDA3, within what a guest is allowed to run."""

    # What each example on the page must do, in the page's order.
    OUTCOMES = ({"type": "sint", "value": "144"}, {"type": "sint", "value": "10"},
                {"type": "sint", "value": "42"}, {"type": "sint", "value": "120"}, "type error")

    def setUp(self) -> None:
        self.client = create_app(store=temp_store(self)).test_client()
        page = (STUDIO_DIR / "index.html").read_text(encoding="utf-8")
        block = re.search(r'<details id="program-examples"[^>]*>(.*?)</details>', page, flags=re.DOTALL).group(1)
        self.examples = [(html.unescape(source), note) for source, note in
                         re.findall(r'<li><code>(.*?)</code>\s*<span class="hint">(.*?)</span></li>', block)]

    def call(self, method: str, source: str, **params) -> dict:
        response = self.client.post("/rpc", data=rpc_body(method, {"source": source, **params}),
                                    headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 200)
        return response.json

    def test_the_page_offers_one_example_for_each_stated_outcome(self):
        self.assertEqual(len(self.examples), len(self.OUTCOMES))
        for source, _ in self.examples:
            self.assertLessEqual(len(source.encode()), Limits().guest_source_bytes)

    def test_every_example_does_what_its_note_says(self):
        for (source, note), outcome in zip(self.examples, self.OUTCOMES, strict=True):
            with self.subTest(source=source):
                answer = self.call("lambda.interpret", source)
                if outcome == "type error":
                    self.assertEqual(answer["error"]["message"], "LAMBDA type error")
                    self.assertEqual(self.call("lambda.typecheck", source)["error"]["message"], "LAMBDA type error")
                    self.assertIn("type error", note)
                else:
                    self.assertEqual(answer["result"], outcome)
                    self.assertIn(f"Evaluates to {outcome['value']}.", note)

    def test_every_correct_example_type_checks_and_compiles_to_both_targets(self):
        for (source, _), outcome in zip(self.examples, self.OUTCOMES, strict=True):
            if outcome == "type error":
                continue
            with self.subTest(source=source):
                self.assertEqual(self.call("lambda.typecheck", source)["result"], {"type": outcome["type"]})
                for target in ("python", "javascript"):
                    self.assertEqual(self.call("lambda.compile", source, target=target)["result"]["target"], target)


class NoCorsTests(unittest.TestCase):
    """The page and the API share one origin, so no response grants another
    origin access, whatever Origin the request names."""

    def test_no_route_sends_cors_headers(self):
        client = create_app(store=temp_store(self)).test_client()
        origins = ("http://evil.example", "http://127.0.0.1:8010", "null")
        requests = [("GET", "/api/v1/health", None), ("GET", "/api/v1/programs/missing", None),
                    ("OPTIONS", "/api/v1/programs", None), ("GET", "/", None),
                    ("POST", "/rpc", rpc_body("service.health", {}))]
        for origin in origins:
            for method, path, body in requests:
                with self.subTest(origin=origin, method=method, path=path):
                    headers = {"Origin": origin, "Access-Control-Request-Method": "PUT"}
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                    response = client.open(path, method=method, data=body, headers=headers)
                    cors = [name for name in response.headers.keys()
                            if name.lower().startswith("access-control-")]
                    self.assertEqual(cors, [])
                    response.close()


class RealProcessTests(unittest.TestCase):
    """python -m MySolution serves all three parts on one port."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.directory = tempfile.TemporaryDirectory(prefix="lambda-studio-test-")
        cls.site = start_site(Path(cls.directory.name) / "studio.sqlite3")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.site.stop()
        cls.directory.cleanup()

    def test_page_api_and_rpc_share_one_origin(self):
        status, page, content_type = get(f"{self.site.url}/")
        self.assertEqual((status, content_type.split(";")[0]), (200, "text/html"))
        self.assertIn(b"LAMBDA-studio", page)
        status, body, _ = get(f"{self.site.url}/api/v1/health")
        self.assertEqual((status, json.loads(body)), (200, {"status": "ok", "version": "1.0"}))
        status, answer = post_json(f"{self.site.url}/rpc", {"jsonrpc": "2.0", "method": "lambda.interpret",
                                                            "params": {"source": FACTORIAL}, "id": 7})
        self.assertEqual((status, answer["result"]), (200, {"type": "sint", "value": "720"}))


if __name__ == "__main__":
    unittest.main()
