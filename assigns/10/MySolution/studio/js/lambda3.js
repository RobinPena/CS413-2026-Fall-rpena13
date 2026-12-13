// JSON-RPC 2.0 client for the Assign07 LAMBDA3 service at POST /rpc, on the
// same origin as the page.
//
//   const lambda3 = createLambda3Client(fetch);
//   const outcome = await lambda3.interpret(source);          // its value
//   const outcome = await lambda3.typecheck(source);          // its type only
//   const outcome = await lambda3.compile(source, "python");  // or "javascript"
//
// None of them ever rejects. Every result, including a failure to reach the
// service, comes back as an outcome value, so a collection run can record it
// and carry on:
//
//   { kind: "value", type, value }          from interpret
//   { kind: "type", type }                  from typecheck
//   { kind: "code", target, code }          from compile
//   { kind: "error", category, code, message }
//
// category is "syntax" (-32010) or "type" (-32011) for the two LAMBDA3
// errors a test case may expect; "timeout" (-32012), "runtime" (-32013),
// "rejected" (-32602), "internal" (-32603), or "protocol" (any other JSON-RPC
// error) for the other answers; "transport" when no JSON-RPC answer
// arrived at all; and "throttled" when the site's gate in front of the
// service refused the call because too many came in a short time.

const CATEGORY_FOR_CODE = new Map([
  [-32010, "syntax"],
  [-32011, "type"],
  [-32012, "timeout"],
  [-32013, "runtime"],
  [-32602, "rejected"],
  [-32603, "internal"],
]);

class TransportFailure extends Error {}

/** The gate in front of the service refused the call: an outcome, not a failure of transport. */
class Refused extends Error {
  constructor(outcome) {
    super(outcome.message);
    this.outcome = outcome;
  }
}

function refusalOutcome(response) {
  const seconds = Number.parseInt(response.headers.get("Retry-After") ?? "", 10);
  const wait = Number.isFinite(seconds) && seconds > 0 ? ` Try again in ${seconds} second${seconds === 1 ? "" : "s"}.` : "";
  return { kind: "error", category: "throttled", code: null, message: `Too many runs in a short time.${wait}` };
}

export function createLambda3Client(fetchFn, url = "/rpc") {
  let nextId = 1;

  /** One call. Resolves to the response object, or throws TransportFailure. */
  async function call(method, params) {
    const id = nextId;
    nextId += 1;
    let response;
    try {
      response = await fetchFn(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ jsonrpc: "2.0", method, params, id }),
      });
    } catch (error) {
      throw new TransportFailure(`the LAMBDA3 service could not be reached (${error.message})`);
    }
    if (response.status === 429) throw new Refused(refusalOutcome(response));
    if (response.status !== 200) {
      const text = (await response.text().catch(() => "")).trim();
      throw new TransportFailure(`HTTP ${response.status}${text ? `: ${text}` : ""}`);
    }
    let answer;
    try {
      answer = await response.json();
    } catch {
      throw new TransportFailure("the answer was not JSON");
    }
    if (answer === null || typeof answer !== "object" || answer.id !== id) {
      throw new TransportFailure("the answer did not match the request");
    }
    return answer;
  }

  /** One call as an outcome. `read` turns a result into an outcome, or null if it has the wrong shape. */
  async function ask(method, params, read) {
    let answer;
    try {
      answer = await call(method, params);
    } catch (error) {
      if (error instanceof Refused) return error.outcome;
      if (!(error instanceof TransportFailure)) throw error;
      return { kind: "error", category: "transport", code: null, message: `LAMBDA3 unavailable: ${error.message}` };
    }
    if (answer.error) return errorOutcome(answer.error);
    return read(answer.result ?? {})
      ?? { kind: "error", category: "protocol", code: null, message: "LAMBDA3 sent a malformed result" };
  }
  const isText = (value) => typeof value === "string";

  return {
    interpret: (source) => ask("lambda.interpret", { source },
      ({ type, value }) => (isText(type) && isText(value) ? { kind: "value", type, value } : null)),

    /** The program's type, without running it. */
    typecheck: (source) => ask("lambda.typecheck", { source },
      ({ type }) => (isText(type) ? { kind: "type", type } : null)),

    /** The program translated to `target`: "python" or "javascript". */
    compile: (source, target) => ask("lambda.compile", { source, target },
      (result) => (result.target === target && isText(result.code) ? { kind: "code", target, code: result.code } : null)),

    /** True when LAMBDA3 answers service.health. */
    async isAvailable() {
      try {
        return (await call("service.health", {})).result?.status === "ok";
      } catch {
        return false;
      }
    },
  };
}

function errorOutcome({ code, message, data }) {
  const category = CATEGORY_FOR_CODE.get(code) ?? "protocol";
  let text = `${message ?? "JSON-RPC error"} (${code})`;
  if (data?.diagnostic) text += `: ${data.diagnostic}`;
  if (data?.line !== undefined) text += ` at line ${data.line}, column ${data.column}`;
  if (data?.limit_seconds !== undefined) text += `: no answer within ${data.limit_seconds} s`;
  return { kind: "error", category, code, message: text };
}

/** A one-line description of an outcome, for display. */
export function describeOutcome(outcome) {
  if (outcome.kind === "value") return `${outcome.value} : ${outcome.type}`;
  if (outcome.kind === "type") return outcome.type;
  if (outcome.kind === "code") return outcome.code;
  return outcome.message;
}

const STATUS_FOR_CATEGORY = new Map([
  ["syntax", "Syntax error"],
  ["type", "Type error"],
  ["timeout", "Timed out"],
  ["runtime", "Runtime error"],
  ["rejected", "Request rejected"],
  ["internal", "Service error"],
  ["protocol", "Unexpected answer"],
  ["transport", "Service unreachable"],
  ["throttled", "Slow down"],
]);

/**
 * An outcome in two words, for a status line: whether it succeeded, a short
 * name for what happened, and the JSON-RPC error code (null when the call
 * succeeded or no JSON-RPC answer arrived).
 */
export function statusOf(outcome) {
  if (outcome.kind === "value") return { ok: true, label: "OK", code: null };
  if (outcome.kind === "type") return { ok: true, label: "Well typed", code: null };
  if (outcome.kind === "code") return { ok: true, label: "Translated", code: null };
  return { ok: false, label: STATUS_FOR_CATEGORY.get(outcome.category) ?? "Error", code: outcome.code ?? null };
}
