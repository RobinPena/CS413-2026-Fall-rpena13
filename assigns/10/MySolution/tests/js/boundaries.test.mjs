// Responsibility boundaries in the studio code. Run from assigns/10/ with:
//   node --test MySolution/tests/js/
//
// Each kind of detail lives in exactly one module:
//
//   auth.js      the authentication API, the CSRF token, the X-CSRF-Token header
//   storage.js   the REST API of the library: URLs, bodies, cursors, ETags, If-Match
//   lambda3.js   JSON-RPC to the LAMBDA3 service
//   main.js, pages.js, forms.js   the page: no URL, header, or protocol detail
//
// And no script anywhere keeps anything in browser storage or reads cookies:
// the session identifier is in an HttpOnly cookie that scripts cannot see, and
// the CSRF token is only ever held in a variable.

import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { test } from "node:test";

const DIRECTORY = new URL("../../studio/js/", import.meta.url);
const read = (name) => readFileSync(new URL(name, DIRECTORY), "utf8");
const withoutComments = (source) => source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");
const code = (name) => withoutComments(read(name));
const ALL = readdirSync(DIRECTORY).filter((name) => name.endsWith(".js")).sort();
const PAGE_MODULES = ["main.js", "pages.js", "forms.js"];

function assertMentionsNone(name, details) {
  for (const detail of details) {
    assert.ok(!code(name).includes(detail), `${name} mentions ${JSON.stringify(detail)}`);
  }
}

test("the modules are the ones this file knows about", () => {
  assert.deepEqual(ALL, ["auth.js", "forms.js", "lambda3.js", "main.js", "pages.js", "runner.js", "storage.js"]);
});

test("the page modules hold no REST, JSON-RPC, or HTTP details", () => {
  const details = ["/api", "/programs", "/collections", "/cases", "/rpc", "If-Match", "ETag", "cursor",
    "limit=", "jsonrpc", "lambda.interpret", "-320", "revision_conflict", "record_not_found", "status ===",
    "method:", "headers"];
  for (const name of PAGE_MODULES) assertMentionsNone(name, details);
});

test("only auth.js knows the authentication API and the CSRF token", () => {
  const mechanism = ["X-CSRF-Token", "csrf_token", "/api/v1/auth", "/auth/", "/csrf", "/login", "/logout",
    "/password", "/me\""];
  for (const name of ALL.filter((module) => module !== "auth.js")) assertMentionsNone(name, mechanism);
  for (const detail of ["X-CSRF-Token", "csrf_token", "/api/v1/auth", "/csrf", "/login", "/logout", "/register",
    "/password", "/me"]) {
    assert.ok(code("auth.js").includes(detail), `auth.js should know ${detail}`);
  }
});

test("the page modules never name an API error code: the adapters classify refusals for them", () => {
  const codes = ["authentication_required", "invalid_credentials", "csrf_failed", "rate_limited", "capacity_limit",
    "invalid_request", "internal_error"];
  for (const name of PAGE_MODULES) assertMentionsNone(name, codes);
});

test("storage.js knows nothing about how signing in works, and auth.js nothing about the library", () => {
  assertMentionsNone("storage.js", ["password", "username", "X-CSRF", "csrf_token", "account"]);
  assertMentionsNone("auth.js", ["/programs", "/collections", "/cases", "If-Match", "ETag", "cursor", "jsonrpc"]);
});

test("only storage.js sends If-Match, and only lambda3.js speaks JSON-RPC", () => {
  for (const name of ALL.filter((module) => module !== "storage.js")) assertMentionsNone(name, ["If-Match"]);
  for (const name of ALL.filter((module) => module !== "lambda3.js")) assertMentionsNone(name, ["jsonrpc"]);
});

test("the adapters and the run logic do not touch the page", () => {
  for (const name of ["auth.js", "storage.js", "lambda3.js", "runner.js"]) {
    assert.ok(!/\b(document|window)\b/.test(code(name)), name);
  }
});

test("no script keeps anything in browser storage or reads cookies", () => {
  for (const name of ALL) {
    assertMentionsNone(name, ["localStorage", "sessionStorage", "indexedDB", "document.cookie", "cookieStore",
      "caches."]);
  }
});

test("no script builds markup from text or evaluates text as code", () => {
  // Every value shown on the page is set with textContent, so nothing a user
  // typed (a program name, a source, a username) can become markup or script.
  for (const name of ALL) {
    assertMentionsNone(name, ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
      "new Function", "setAttribute(\"on"]);
  }
});

test("the page sends library requests only through the authentication adapter", () => {
  const main = code("main.js");
  assert.ok(main.includes("createStorage(auth.fetch)"));
  assert.ok(!main.includes("createStorage(browserFetch)"));
});
