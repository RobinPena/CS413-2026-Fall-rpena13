// Authentication adapter tests (studio/js/auth.js). Run from assigns/10/ with:
//   node --test MySolution/tests/js/
//
// A fake fetch records every request and answers like the server, so these
// tests pin down URLs, methods, bodies, when the CSRF token is fetched, sent,
// and replaced, and how the adapter reports an ended session, all without a
// server. Nothing here is a real token or password.

import assert from "node:assert/strict";
import { test } from "node:test";

import { AuthError, createAuth } from "../../studio/js/auth.js";

const BASE = "/api/v1/auth";
const ALICE = { id: "usr_alice", username: "alice" };

function json(body, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}
const error = (status, code, extra = {}) => json({ error: { code, message: `${code} message`, ...extra } }, status);
const token = (value) => json({ csrf_token: value, expires_in: 900 });
const noContent = () => new Response(null, { status: 204 });
const signedIn = (csrfToken = "session-token") => json({ account: ALICE, csrf_token: csrfToken });

/** A fake fetch that answers each request with the next of `answers` and records the request. */
function fakeFetch(...answers) {
  const requests = [];
  const fetchFn = async (url, options = {}) => {
    requests.push({
      url, method: options.method ?? "GET", headers: options.headers ?? {},
      body: options.body === undefined ? undefined : JSON.parse(options.body),
    });
    const answer = answers.shift();
    if (answer === undefined) throw new Error(`unexpected request: ${options.method ?? "GET"} ${url}`);
    if (answer instanceof Error) throw answer;
    return answer;
  };
  return { fetchFn, requests, answers };
}
const sent = (requests) => requests.map((r) => `${r.method} ${r.url}`);

/** An adapter that has just signed in as alice, with the requests so far forgotten. */
async function signedInAdapter(...answers) {
  const ended = [];
  const fake = fakeFetch(token("anonymous-token"), signedIn(), ...answers);
  const auth = createAuth(fake.fetchFn, { onSessionEnded: (account) => ended.push(account) });
  await auth.signIn("alice", "the password");
  fake.requests.length = 0;
  return { auth, ended, ...fake };
}

test("start reports the signed-in account, or null for a guest", async () => {
  const user = fakeFetch(json({ account: ALICE }));
  const auth = createAuth(user.fetchFn);
  assert.equal(auth.account, null);
  assert.deepEqual(await auth.start(), ALICE);
  assert.deepEqual(auth.account, ALICE);
  assert.deepEqual(sent(user.requests), [`GET ${BASE}/me`]);

  const ended = [];
  const guest = fakeFetch(error(401, "authentication_required"));
  const guestAuth = createAuth(guest.fetchFn, { onSessionEnded: (account) => ended.push(account) });
  assert.equal(await guestAuth.start(), null);
  assert.deepEqual(ended, []);            // a guest's missing session is not a session that ended
});

test("signing in fetches a token, sends it, and keeps the session's token from the answer", async () => {
  const { fetchFn, requests } = fakeFetch(token("anonymous-token"), signedIn("session-token"), noContent());
  const auth = createAuth(fetchFn);
  assert.deepEqual(await auth.signIn("alice", "the password"), ALICE);
  assert.deepEqual(auth.account, ALICE);
  assert.deepEqual(sent(requests), [`GET ${BASE}/csrf`, `POST ${BASE}/login`]);
  assert.equal(requests[0].headers["X-CSRF-Token"], undefined);
  assert.equal(requests[1].headers["X-CSRF-Token"], "anonymous-token");
  assert.equal(requests[1].headers["Content-Type"], "application/json");
  assert.deepEqual(requests[1].body, { username: "alice", password: "the password" });

  // The next state-changing request uses the session's token without asking again.
  await auth.fetch("/api/v1/programs/prg_1", { method: "DELETE", headers: { "If-Match": '"1"' } });
  assert.deepEqual(sent(requests).slice(2), ["DELETE /api/v1/programs/prg_1"]);
  assert.deepEqual(requests[2].headers, { "If-Match": '"1"', "X-CSRF-Token": "session-token" });
});

test("reads carry no token and fetch none", async () => {
  const { fetchFn, requests } = fakeFetch(json({ items: [] }), json({ items: [] }));
  const auth = createAuth(fetchFn);
  await auth.fetch("/api/v1/programs", { method: "GET", cache: "no-store" });
  await auth.fetch("/api/v1/collections");
  assert.deepEqual(sent(requests), ["GET /api/v1/programs", "GET /api/v1/collections"]);
  assert.ok(requests.every((request) => !("X-CSRF-Token" in request.headers)));
});

test("a stale token is replaced and the request is sent once more", async () => {
  const { auth, requests } = await signedInAdapter(
    error(403, "csrf_failed", { check: "token" }), token("fresh-token"), json({ program: {} }, 201));
  const response = await auth.fetch("/api/v1/programs", { method: "POST", body: "{}" });
  assert.equal(response.status, 201);
  assert.deepEqual(sent(requests), ["POST /api/v1/programs", `GET ${BASE}/csrf`, "POST /api/v1/programs"]);
  assert.equal(requests[0].headers["X-CSRF-Token"], "session-token");
  assert.equal(requests[2].headers["X-CSRF-Token"], "fresh-token");
});

test("a request is resent at most once, and never for a failed origin check", async () => {
  const twice = await signedInAdapter(
    error(403, "csrf_failed", { check: "token" }), token("fresh-token"), error(403, "csrf_failed", { check: "token" }));
  const refused = await twice.auth.fetch("/api/v1/programs", { method: "POST", body: "{}" });
  assert.equal(refused.status, 403);
  assert.equal(twice.requests.length, 3);
  assert.deepEqual(twice.answers, []);

  const origin = await signedInAdapter(error(403, "csrf_failed", { check: "origin" }));
  assert.equal((await origin.auth.fetch("/api/v1/programs", { method: "POST", body: "{}" })).status, 403);
  assert.deepEqual(sent(origin.requests), ["POST /api/v1/programs"]);
});

test("requests that need a token at the same moment share one token request", async () => {
  const { fetchFn, requests } = fakeFetch(token("shared-token"), noContent(), noContent(), noContent());
  const auth = createAuth(fetchFn);
  await Promise.all(["a", "b", "c"].map((id) => auth.fetch(`/api/v1/programs/${id}`, { method: "DELETE" })));
  assert.deepEqual(sent(requests).filter((line) => line.endsWith("/csrf")), [`GET ${BASE}/csrf`]);
  assert.deepEqual(requests.slice(1).map((r) => r.headers["X-CSRF-Token"]), ["shared-token", "shared-token", "shared-token"]);
});

test("an ended session is reported once, and its token is dropped", async () => {
  const { auth, ended, requests } = await signedInAdapter(
    error(401, "authentication_required"), error(401, "authentication_required"), error(401, "authentication_required"),
    token("anonymous-again"), error(401, "authentication_required"));
  const responses = await Promise.all([auth.fetch("/api/v1/programs"), auth.fetch("/api/v1/collections"),
    auth.fetch("/api/v1/programs/prg_1")]);
  assert.deepEqual(responses.map((r) => r.status), [401, 401, 401]);
  assert.deepEqual(ended, [ALICE]);       // told once, with the account that was signed in
  assert.equal(auth.account, null);
  // The caller can still read the answer it was given.
  assert.equal((await responses[0].json()).error.code, "authentication_required");
  // The old token went with the session: the next change asks for a new one.
  requests.length = 0;
  await auth.fetch("/api/v1/programs", { method: "POST", body: "{}" });
  assert.deepEqual(sent(requests), [`GET ${BASE}/csrf`, "POST /api/v1/programs"]);
  assert.equal(requests[1].headers["X-CSRF-Token"], "anonymous-again");
  assert.deepEqual(ended, [ALICE]);
});

test("a failed sign-in is not an ended session", async () => {
  const ended = [];
  const { fetchFn } = fakeFetch(token("t"), error(401, "invalid_credentials"));
  const auth = createAuth(fetchFn, { onSessionEnded: (account) => ended.push(account) });
  await assert.rejects(auth.signIn("alice", "wrong"), (failure) => failure instanceof AuthError
    && failure.kind === "credentials" && failure.status === 401 && failure.message === "invalid_credentials message");
  assert.deepEqual(ended, []);
  assert.equal(auth.account, null);
});

test("register sends the credentials and resolves to the server's acknowledgement", async () => {
  const { fetchFn, requests } = fakeFetch(token("t"), json({ status: "received", message: "Registration received." }));
  const auth = createAuth(fetchFn);
  assert.equal(await auth.register("alice", "the password"), "Registration received.");
  assert.deepEqual(sent(requests), [`GET ${BASE}/csrf`, `POST ${BASE}/register`]);
  assert.deepEqual(requests[1].body, { username: "alice", password: "the password" });
  assert.equal(auth.account, null);       // registering does not sign in
});

test("changing the password sends both passwords and adopts the new session's token", async () => {
  const { auth, requests } = await signedInAdapter(signedIn("token-after-change"), noContent());
  assert.deepEqual(await auth.changePassword("old one", "new one"), ALICE);
  assert.deepEqual(sent(requests), [`PUT ${BASE}/password`]);
  assert.deepEqual(requests[0].body, { current_password: "old one", new_password: "new one" });
  assert.equal(requests[0].headers["X-CSRF-Token"], "session-token");
  await auth.fetch("/api/v1/programs/prg_1", { method: "DELETE" });
  assert.equal(requests[1].headers["X-CSRF-Token"], "token-after-change");
});

test("signing out ends the session and forgets the account and token", async () => {
  const { auth, ended, requests } = await signedInAdapter(noContent(), token("anonymous-again"), noContent());
  await auth.signOut();
  assert.deepEqual(sent(requests), [`POST ${BASE}/logout`]);
  assert.equal(requests[0].headers["X-CSRF-Token"], "session-token");
  assert.equal(auth.account, null);
  assert.deepEqual(ended, []);            // the user left on purpose: nothing to report
  await auth.fetch("/api/v1/programs/prg_1", { method: "DELETE" });
  assert.equal(requests[2].headers["X-CSRF-Token"], "anonymous-again");
});

test("signing out of a session that already ended counts as signed out, without a report", async () => {
  const { auth, ended } = await signedInAdapter(error(401, "authentication_required"));
  await auth.signOut();
  assert.equal(auth.account, null);
  assert.deepEqual(ended, []);
});

test("a sign-out that cannot reach the server leaves the account signed in", async () => {
  const { auth } = await signedInAdapter(new TypeError("Failed to fetch"));
  await assert.rejects(auth.signOut(), (failure) => failure.kind === "network");
  assert.deepEqual(auth.account, ALICE);
});

test("each kind of refusal becomes an AuthError that says what happened", async () => {
  const cases = [
    [error(400, "invalid_request", { field: "password", reason: "too_short", limit: 15 }),
      { kind: "validation", status: 400, field: "password", reason: "too_short" }],
    [error(401, "invalid_credentials"), { kind: "credentials", status: 401 }],
    [error(429, "rate_limited", { retry_after: 900 }), { kind: "throttled", status: 429, retryAfter: 900 }],
    [error(403, "csrf_failed", { check: "origin" }), { kind: "forbidden", status: 403 }],
    [error(409, "capacity_limit", { resource: "accounts", limit: 100 }), { kind: "capacity", status: 409 }],
    [error(500, "internal_error"), { kind: "api", status: 500, code: "internal_error" }],
    [new Response("<html>502 Bad Gateway</html>", { status: 502 }), { kind: "http", status: 502 }],
    [new TypeError("Failed to fetch"), { kind: "network" }],
  ];
  for (const [answer, expected] of cases) {
    const { fetchFn } = fakeFetch(token("t"), answer);
    const failure = await createAuth(fetchFn).signIn("alice", "pw").then(() => null, (caught) => caught);
    assert.ok(failure instanceof AuthError, JSON.stringify(expected));
    for (const [key, value] of Object.entries(expected)) assert.equal(failure[key], value, `${expected.kind}: ${key}`);
    assert.ok(failure.message.length > 0);
  }
});

test("when no token can be fetched the request is not sent at all", async () => {
  const { fetchFn, requests } = fakeFetch(error(403, "csrf_failed", { check: "origin" }));
  const auth = createAuth(fetchFn);
  await assert.rejects(auth.signIn("alice", "pw"), (failure) => failure.kind === "network");
  assert.deepEqual(sent(requests), [`GET ${BASE}/csrf`]);     // the password never left the page
});
