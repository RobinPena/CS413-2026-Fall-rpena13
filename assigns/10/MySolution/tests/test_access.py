"""Which routes need an account, and when that is checked.

These tests use the app's own default `authenticate`, which accepts no
request, so they show that every program, collection, and case route,
including the nested case routes, refuses a request that has not been
authenticated: a JSON 401, never a redirect, decided before the request's
body, headers, or record IDs are looked at, and with nothing changed. The
health check, the studio page, and /rpc stay public.
"""
from __future__ import annotations

import json
import re
import unittest

from MySolution.app import API, create_app, is_library_rule

from .db_support import add_test_account, temp_store
from .http_support import FACTORIAL

LIBRARY_ROUTES = [
    ("GET", "/programs"), ("POST", "/programs"),
    ("GET", "/programs/prg_x"), ("PUT", "/programs/prg_x"), ("DELETE", "/programs/prg_x"),
    ("GET", "/collections"), ("POST", "/collections"),
    ("GET", "/collections/col_x"), ("PUT", "/collections/col_x"), ("DELETE", "/collections/col_x"),
    ("POST", "/collections/col_x/cases"),
    ("PUT", "/collections/col_x/cases/case_x"), ("DELETE", "/collections/col_x/cases/case_x"),
]


class LibraryRoutesNeedAnAccountTests(unittest.TestCase):

    def setUp(self):
        self.store = temp_store(self)
        self.owner = add_test_account(self.store)
        self.app = create_app(store=self.store)          # the default: nobody is authenticated
        self.client = self.app.test_client()

    def test_the_list_covers_every_library_route_the_app_serves(self):
        served = set()
        for rule in self.app.url_map.iter_rules():
            if is_library_rule(rule.rule):
                path = re.sub(r"<(\w+)_id>", lambda m: {"program": "prg_x", "collection": "col_x",
                                                         "case": "case_x"}[m.group(1)], rule.rule)
                served |= {(method, path.removeprefix(API)) for method in rule.methods - {"HEAD", "OPTIONS"}}
        self.assertEqual(served, set(LIBRARY_ROUTES))

    def test_every_library_route_answers_401_json(self):
        for method, path in LIBRARY_ROUTES + [("HEAD", "/programs")]:
            with self.subTest(method=method, path=path):
                response = self.client.open(API + path, method=method)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["Content-Type"], "application/json")
                self.assertNotIn("Location", response.headers)
                if method != "HEAD":
                    self.assertEqual(response.json, {"error": {"code": "authentication_required",
                                                               "message": "Sign in to continue."}})

    def test_authentication_is_checked_before_anything_else(self):
        # Without an account, a bad media type, malformed JSON, an oversized
        # body, a missing If-Match, or a bad query all still get 401.
        for kwargs in ({"data": b"not json", "content_type": "application/json"},
                       {"data": b"{}", "content_type": "text/plain"},
                       {"data": b"x" * 2_000_000, "content_type": "application/json"},
                       {"query_string": "limit=abc"}):
            for method, path in LIBRARY_ROUTES:
                with self.subTest(method=method, path=path, kwargs=list(kwargs)):
                    self.assertEqual(self.client.open(API + path, method=method, **kwargs).status_code, 401)

    def test_a_refused_request_changes_nothing(self):
        body = json.dumps({"name": "p", "source": "1"})
        self.client.post(f"{API}/programs", data=body, content_type="application/json")
        self.assertEqual(self.store.program_count(self.owner), 0)

    def test_options_and_unknown_paths_are_not_library_requests(self):
        self.assertEqual(self.client.options(f"{API}/programs").status_code, 204)
        self.assertEqual(self.client.get(f"{API}/programs/x/y").status_code, 404)
        self.assertEqual(self.client.patch(f"{API}/programs").status_code, 405)


class PublicRoutesTests(unittest.TestCase):

    def setUp(self):
        self.client = create_app(store=temp_store(self)).test_client()

    def test_health_page_and_rpc_need_no_account(self):
        self.assertEqual(self.client.get(f"{API}/health").status_code, 200)
        for path in ("/", "/workspace", "/register", "/studio/js/main.js", "/studio/js/auth.js", "/studio/base.css",
                     "/studio/look.css"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                response.close()
        answer = self.client.post("/rpc", content_type="application/json", data=json.dumps(
            {"jsonrpc": "2.0", "method": "lambda.typecheck", "params": {"source": FACTORIAL}, "id": 1}))
        self.assertEqual(answer.status_code, 200)
        self.assertIn("result", answer.json)


if __name__ == "__main__":
    unittest.main()
