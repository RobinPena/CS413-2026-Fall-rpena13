// LAMBDA3 client tests (studio/js/lambda3.js). Run from assigns/10/ with:
//   node --test MySolution/tests/js/
//
// The answers below are the shapes the Assign07 service produces (its RPC.md
// section 7). The real service is exercised by tests/test_studio_host.py and
// the browser flows.

import assert from "node:assert/strict";
import { test } from "node:test";

import { createLambda3Client, describeOutcome, statusOf } from "../../studio/js/lambda3.js";

function json(body, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

/** A client whose fake fetch answers each call with `respond(requestBody)`. */
function clientAnswering(respond) {
  const sent = [];
  const client = createLambda3Client(async (url, options) => {
    const body = JSON.parse(options.body);
    sent.push({ url, options, body });
    return respond(body);
  });
  return { client, sent };
}

const rpcError = (code, message, data) => (request) => json({ jsonrpc: "2.0", error: { code, message, data }, id: request.id });

test("interpret sends lambda.interpret to /rpc and returns the value", async () => {
  const { client, sent } = clientAnswering((request) =>
    json({ jsonrpc: "2.0", result: { type: "sint", value: "720" }, id: request.id }));
  assert.deepEqual(await client.interpret("fact(6)"), { kind: "value", type: "sint", value: "720" });
  await client.interpret("1");
  assert.deepEqual(sent.map((s) => s.body), [
    { jsonrpc: "2.0", method: "lambda.interpret", params: { source: "fact(6)" }, id: 1 },
    { jsonrpc: "2.0", method: "lambda.interpret", params: { source: "1" }, id: 2 },
  ]);
  assert.equal(sent[0].url, "/rpc");
  assert.equal(sent[0].options.method, "POST");
  assert.equal(sent[0].options.headers["Content-Type"], "application/json");
});

test("LAMBDA3 error codes map to outcome categories", async () => {
  const cases = [
    [-32010, "LAMBDA syntax error", { diagnostic: "Expected an expression", line: 1, column: 4 }, "syntax"],
    [-32011, "LAMBDA type error", { diagnostic: "function application: expected sint, got bool" }, "type"],
    [-32012, "Execution timed out", { limit_seconds: 2.0 }, "timeout"],
    [-32013, "LAMBDA runtime error", { diagnostic: "division by zero" }, "runtime"],
    [-32602, "Invalid params", { param: "source", reason: "too_large" }, "rejected"],
    [-32603, "Internal error", { incident: "0123456789ab" }, "internal"],
    [-32600, "Invalid Request", { reason: "bad_jsonrpc" }, "protocol"],
    [-32601, "Method not found", undefined, "protocol"],
  ];
  for (const [code, message, data, category] of cases) {
    const { client } = clientAnswering(rpcError(code, message, data));
    const outcome = await client.interpret("x");
    assert.deepEqual([outcome.kind, outcome.category, outcome.code], ["error", category, code], message);
    assert.match(outcome.message, new RegExp(`\\(${code}\\)`));
  }
  const { client } = clientAnswering(rpcError(-32010, "LAMBDA syntax error",
    { diagnostic: "Expected an expression", line: 1, column: 4 }));
  assert.equal(describeOutcome(await client.interpret("if then")),
    "LAMBDA syntax error (-32010): Expected an expression at line 1, column 4");
});

test("anything other than a JSON-RPC answer is a transport outcome, never thrown", async () => {
  const cases = {
    "network failure": async () => { throw new TypeError("fetch failed"); },
    "a 502 answer": async () => new Response("502 Bad Gateway: no LAMBDA3.\n", { status: 502 }),
    "415 from LAMBDA3": async () => new Response("415 Unsupported Media Type\n", { status: 415 }),
    "204 for a call": async () => new Response(null, { status: 204 }),
    "body not JSON": async () => new Response("<html>", { status: 200 }),
    "id mismatch": async () => json({ jsonrpc: "2.0", result: { type: "sint", value: "1" }, id: 99 }),
    "null body": async () => json(null),
  };
  for (const [label, fetchFn] of Object.entries(cases)) {
    const outcome = await createLambda3Client(fetchFn).interpret("1");
    assert.equal(outcome.kind, "error", label);
    assert.equal(outcome.category, "transport", label);
    assert.match(outcome.message, /^LAMBDA3 unavailable: /, label);
  }
  const outcome = await createLambda3Client(cases["a 502 answer"]).interpret("1");
  assert.equal(outcome.message, "LAMBDA3 unavailable: HTTP 502: 502 Bad Gateway: no LAMBDA3.");
});

test("a malformed result is a protocol outcome", async () => {
  const { client } = clientAnswering((request) => json({ jsonrpc: "2.0", result: { type: "sint" }, id: request.id }));
  assert.equal((await client.interpret("1")).category, "protocol");
});

test("isAvailable reports whether service.health answers", async () => {
  const up = clientAnswering((request) => json({ jsonrpc: "2.0", result: { status: "ok", version: "1.0" }, id: request.id }));
  assert.equal(await up.client.isAvailable(), true);
  assert.equal(up.sent[0].body.method, "service.health");
  assert.equal(await createLambda3Client(async () => { throw new TypeError("down"); }).isAvailable(), false);
});

test("describeOutcome shows a value with its type", () => {
  assert.equal(describeOutcome({ kind: "value", type: "sint", value: "720" }), "720 : sint");
});

test("statusOf names a value OK, with no error code", () => {
  assert.deepEqual(statusOf({ kind: "value", type: "sint", value: "720" }), { ok: true, label: "OK", code: null });
});

test("statusOf names every kind of error and carries its JSON-RPC code", () => {
  const cases = [
    ["syntax", -32010, "Syntax error"],
    ["type", -32011, "Type error"],
    ["timeout", -32012, "Timed out"],
    ["runtime", -32013, "Runtime error"],
    ["rejected", -32602, "Request rejected"],
    ["internal", -32603, "Service error"],
    ["protocol", -32000, "Unexpected answer"],
    ["protocol", null, "Unexpected answer"],        // a result of the wrong shape has no code
    ["transport", null, "Service unreachable"],     // no JSON-RPC answer arrived at all
  ];
  for (const [category, code, label] of cases) {
    assert.deepEqual(statusOf({ kind: "error", category, code, message: "m" }), { ok: false, label, code }, category);
  }
  // An outcome it has never heard of is still an error, never OK.
  assert.deepEqual(statusOf({ kind: "error", category: "novel", message: "m" }), { ok: false, label: "Error", code: null });
});

test("the status of what the client itself returns: a real answer, end to end", async () => {
  const typeError = clientAnswering((request) => json({ jsonrpc: "2.0", id: request.id,
    error: { code: -32011, message: "LAMBDA type error", data: { diagnostic: "expected sint, got bool" } } }));
  assert.deepEqual(statusOf(await typeError.client.interpret("(lam (x: sint) => x)(true)")),
    { ok: false, label: "Type error", code: -32011 });
  const down = createLambda3Client(async () => { throw new TypeError("down"); });
  assert.deepEqual(statusOf(await down.interpret("1")), { ok: false, label: "Service unreachable", code: null });
});

test("typecheck sends lambda.typecheck and returns the type alone", async () => {
  const { client, sent } = clientAnswering((request) => json({ jsonrpc: "2.0", result: { type: "sint -> sint" }, id: request.id }));
  const outcome = await client.typecheck("lam (x: sint) => x");
  assert.deepEqual(outcome, { kind: "type", type: "sint -> sint" });
  assert.deepEqual([sent[0].body.method, sent[0].body.params], ["lambda.typecheck", { source: "lam (x: sint) => x" }]);
  assert.equal(describeOutcome(outcome), "sint -> sint");
  assert.deepEqual(statusOf(outcome), { ok: true, label: "Well typed", code: null });
});

test("compile sends the source and the target and returns the code unchanged", async () => {
  for (const target of ["python", "javascript"]) {
    const code = `// ${target}\n  indented, with \u03bb`;
    const { client, sent } = clientAnswering((request) => json({ jsonrpc: "2.0", result: { target, code }, id: request.id }));
    const outcome = await client.compile("1 + 2", target);
    assert.deepEqual(outcome, { kind: "code", target, code });
    assert.deepEqual([sent[0].body.method, sent[0].body.params], ["lambda.compile", { source: "1 + 2", target }]);
    assert.equal(describeOutcome(outcome), code);
    assert.deepEqual(statusOf(outcome), { ok: true, label: "Translated", code: null });
  }
});

test("typecheck and compile report errors, wrong shapes, and an unreachable service as interpret does", async () => {
  const failing = clientAnswering(rpcError(-32011, "LAMBDA type error", { diagnostic: "expected sint, got bool" }));
  for (const outcome of [await failing.client.typecheck("x"), await failing.client.compile("x", "python")]) {
    assert.deepEqual([outcome.kind, outcome.category, outcome.code], ["error", "type", -32011]);
  }
  const odd = clientAnswering((request) => json({ jsonrpc: "2.0", result: { target: "python", code: 7 }, id: request.id }));
  assert.equal((await odd.client.compile("1", "python")).category, "protocol");
  assert.equal((await odd.client.typecheck("1")).category, "protocol");
  // Code for another target than the one asked for is not passed off as the answer.
  const other = clientAnswering((request) => json({ jsonrpc: "2.0", result: { target: "python", code: "x" }, id: request.id }));
  assert.equal((await other.client.compile("1", "javascript")).category, "protocol");
  const down = createLambda3Client(async () => { throw new TypeError("down"); });
  assert.equal((await down.typecheck("1")).category, "transport");
  assert.equal((await down.compile("1", "python")).category, "transport");
});

test("what the site's gate refuses comes back as an outcome that says what to do", async () => {
  const limited = createLambda3Client(async () => new Response('{"error":{"code":"rate_limited"}}',
    { status: 429, headers: { "Content-Type": "application/json", "Retry-After": "42" } }));
  const tooMany = await limited.interpret("1");
  assert.deepEqual(tooMany, { kind: "error", category: "throttled", code: null,
    message: "Too many runs in a short time. Try again in 42 seconds." });
  assert.deepEqual(statusOf(tooMany), { ok: false, label: "Slow down", code: null });
  const oneSecond = createLambda3Client(async () => new Response("", { status: 429, headers: { "Retry-After": "1" } }));
  assert.equal((await oneSecond.typecheck("1")).message, "Too many runs in a short time. Try again in 1 second.");
  const noHeader = createLambda3Client(async () => new Response("", { status: 429 }));
  assert.equal((await noHeader.typecheck("1")).message, "Too many runs in a short time.");

  // A refusal is not mistaken for the service being down.
  assert.equal(await limited.isAvailable(), false);
  assert.notEqual(tooMany.category, "transport");
});
