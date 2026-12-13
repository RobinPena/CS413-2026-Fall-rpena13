// The end-to-end demonstration: the LAMBDA-studio flows in headless Chrome,
// using the page's own controls, against the real server.
//
//   node MySolution/tests/browser/studio_flows.mjs          (run from assigns/10/)
//
// One server process is started exactly as the README starts it
// (python -m MySolution), on a free port and a new database file in a
// temporary folder. Nothing is mocked: registration and sign-in hash and
// verify real passwords with the production work factor, the session cookie
// and CSRF token are the real ones, records go to SQLite, and every program
// runs in the real LAMBDA3 through POST /rpc.
//
// The flows, in order: guest mode; registration; sign-in; programs
// (save, reload, stale-revision conflict); test collections with an expected
// value and expected LAMBDA3 errors, run for real; a session that ends while
// work is unsaved, and recovery without losing it; a CSRF token that goes
// stale; password change; sign-out; and how errors are shown.
//
// Needs Google Chrome and MySolution/.venv; nothing is installed. Environment
// variables: PYTHON (default MySolution/.venv/bin/python), CHROME (default:
// the usual macOS location), LOOK (the look to serve; the
// flows must pass under every look), and KEEP (set it to keep the output
// folder, with its screenshots). A second "browser" is played by this script
// itself over HTTP, with its own cookies: it stands for another tab or device
// of the same user.
//
// Logs, the browser profile, the database, and screenshots go to a temporary
// folder, never into the submission. The folder is removed after a run in
// which every check passed, unless KEEP is set; after a failure it is kept
// and its path is printed.
//
// The run is bounded: every wait has a timeout, a watchdog ends the whole run
// after five minutes, and every process this script starts is stopped when it
// exits, however it exits. The exit status is 1 if any check fails.

import { spawn } from "node:child_process";
import { mkdtempSync, openSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const A10 = resolve(new URL("../../..", import.meta.url).pathname);
const PYTHON = process.env.PYTHON ?? join(A10, "MySolution/.venv/bin/python");
const CHROME = process.env.CHROME ?? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const LOOK = process.env.LOOK ?? null;
const OUT = mkdtempSync(join(tmpdir(), "studio-flows-"));
const WATCHDOG_MS = 5 * 60 * 1000;

const USERNAME = "Demo-User";                          // registered with capitals, used in lower case
const PASSWORD = "quiet river stone lamp";
const NEW_PASSWORD = "seven green bottles on a wall";
const WRONG_PASSWORD = "definitely not the password";
const FACTORIAL = "let fact : sint -> sint = fix fact(n: sint): sint => if n <= 1 then 1 else n * fact(n - 1) in fact(6) end";
const FIB_26 = "let fib : sint -> sint = fix fib(n: sint): sint => if n < 2 then n else fib(n - 1) + fib(n - 2) in fib(26) end";

const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const freePort = () => new Promise((done) => {
  const probe = createServer().listen(0, "127.0.0.1", () => {
    const { port } = probe.address();
    probe.close(() => done(port));
  });
});

// ------------------------------------------------------------------ checks

const results = [];
function expect(condition, message) {
  if (!condition) throw new Error(message);
}
function expectEqual(actual, expected, what) {
  const [a, e] = [JSON.stringify(actual), JSON.stringify(expected)];
  if (a !== e) throw new Error(`${what}: expected ${e}, got ${a}`);
}
// What must hold under every look, whatever a check just did: nothing with the
// hidden attribute is displayed, and content for signed-in users or for guests
// is displayed only in that mode.
const MISPLACED = `(() => {
  const displayed = (e) => getComputedStyle(e).display !== "none";
  const name = (e) => e.id || e.className || e.tagName;
  const mode = document.body.dataset.mode;
  return [
    ...[...document.querySelectorAll("[hidden]")].filter(displayed).map((e) => "hidden but displayed: " + name(e)),
    ...(mode === "user" ? [] : [...document.querySelectorAll(".account-only")]).filter(displayed).map((e) => "account-only in mode " + mode + ": " + name(e)),
    ...(mode === "guest" ? [] : [...document.querySelectorAll(".guest-only")]).filter(displayed).map((e) => "guest-only in mode " + mode + ": " + name(e)),
  ];
})()`;

async function check(id, label, body) {
  try {
    await body();
    expectEqual(await js(MISPLACED), [], "what the page displays");
    results.push({ id, ok: true });
    console.log(`PASS ${id} ${label}`);
  } catch (error) {
    results.push({ id, ok: false });
    console.log(`FAIL ${id} ${label}  -- ${error.message}`);
    await shot(`failed-${id}`).catch(() => {});
  }
}

// ----------------------------------------------------------------- server

const port = await freePort();
const SITE = `http://127.0.0.1:${port}`;
const API = `${SITE}/api/v1`;
const DATABASE = join(OUT, "studio.sqlite3");
const SERVER_LOG = join(OUT, "server.log");

const children = [];        // every process this script started, so that none can be left running

function startServer() {
  const log = openSync(SERVER_LOG, "a");
  const child = spawn(PYTHON, ["-B", "-m", "MySolution", "--port", String(port), "--db", DATABASE,
    ...(LOOK ? ["--look", LOOK] : [])], { cwd: A10, stdio: ["ignore", log, log] });
  children.push(child);
  return {
    child,
    async waitUntilReady() {
      for (let i = 0; i < 200; i += 1) {
        try {
          if ((await fetch(`${API}/health`)).ok) return;
        } catch { /* not up yet */ }
        await sleep(50);
      }
      throw new Error(`the server did not start; see ${SERVER_LOG}`);
    },
    async stop() {
      if (child.exitCode !== null || child.signalCode !== null) return;
      const exited = new Promise((done) => child.once("exit", done));
      child.kill("SIGTERM");
      await exited;
    },
  };
}

let server = startServer();
let chrome = null;
const killEverything = () => {
  for (const child of children) child.kill("SIGKILL");
};
const watchdog = setTimeout(() => {
  console.log(`\nFAIL watchdog: the run did not finish within ${WATCHDOG_MS / 60000} minutes; stopping everything.`);
  process.exit(1);
}, WATCHDOG_MS);
process.on("exit", killEverything);
for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => process.exit(1));
await server.waitUntilReady();

/** Stop the server, if it is still running, and start it again on the same port and database. */
async function restartServer() {
  await server.stop();
  server = startServer();
  await server.waitUntilReady();
}

/** Another browser profile of the same user, driven directly over HTTP with its own cookies and token. */
class OtherBrowser {
  constructor() {
    this.cookies = new Map();
    this.token = null;
  }

  async request(method, path, { body, ifMatch, token = this.token, origin = SITE } = {}) {
    const headers = {};
    if (this.cookies.size) headers.Cookie = [...this.cookies].map(([name, value]) => `${name}=${value}`).join("; ");
    if (!["GET", "HEAD"].includes(method)) {
      if (origin) headers.Origin = origin;
      if (token) headers["X-CSRF-Token"] = token;
    }
    if (body) headers["Content-Type"] = "application/json";
    if (ifMatch) headers["If-Match"] = ifMatch;
    const response = await fetch(API + path, { method, headers, body: body ? JSON.stringify(body) : undefined });
    for (const cookie of response.headers.getSetCookie()) {
      const [name, value] = cookie.split(";")[0].split("=");
      if (value) this.cookies.set(name, value);
      else this.cookies.delete(name);
    }
    const text = await response.text();
    return { status: response.status, etag: response.headers.get("ETag"), body: text ? JSON.parse(text) : null };
  }

  async signIn(username, password) {
    this.token = (await this.request("GET", "/auth/csrf")).body.csrf_token;
    const answer = await this.request("POST", "/auth/login", { body: { username, password } });
    if (answer.status === 200) this.token = answer.body.csrf_token;
    return answer;
  }
}
let other = new OtherBrowser();

// ------------------------------------------------------------------ Chrome

const debugPort = await freePort();
chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${debugPort}`,
  `--user-data-dir=${join(OUT, "profile")}`, "--no-first-run", "--no-default-browser-check",
  "--hide-scrollbars", "--window-size=1280,1000", "about:blank"], { stdio: "ignore" });
children.push(chrome);
let target;
for (let i = 0; i < 200 && !target; i += 1) {
  try {
    target = (await (await fetch(`http://127.0.0.1:${debugPort}/json/list`)).json()).find((t) => t.type === "page");
  } catch { /* not up yet */ }
  if (!target) await sleep(50);
}
if (!target) throw new Error("Chrome did not start");
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((done) => ws.addEventListener("open", done, { once: true }));

let nextId = 0;
const pending = new Map();
const listeners = [];
ws.addEventListener("message", (event) => {
  const message = JSON.parse(event.data);
  if (message.id && pending.has(message.id)) {
    pending.get(message.id)(message);
    pending.delete(message.id);
  } else {
    listeners.forEach((listener) => listener(message));
  }
});
const cdp = (method, params = {}) => new Promise((done, fail) => {
  nextId += 1;
  pending.set(nextId, (message) => (message.error ? fail(new Error(`${method}: ${message.error.message}`)) : done(message.result)));
  ws.send(JSON.stringify({ id: nextId, method, params }));
});
async function js(expression) {
  const reply = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (reply.exceptionDetails) throw new Error(`${expression}: ${reply.exceptionDetails.exception?.description}`);
  return reply.result.value;
}
async function shot(name) {
  const { data } = await cdp("Page.captureScreenshot", { format: "png", captureBeyondViewport: true });
  writeFileSync(join(OUT, `${name}.png`), Buffer.from(data, "base64"));
}

// Every request the page makes and the status of every answer, every dialog
// it opens (accepted, like a user clicking OK), and every uncaught error.
const requests = [];
const answers = [];
const dialogs = [];
const pageErrors = [];
listeners.push((message) => {
  if (message.method === "Network.requestWillBeSent") {
    const { url, method, headers, postData } = message.params.request;
    requests.push({ url, method, headers, body: postData ?? null });
  } else if (message.method === "Network.responseReceived") {
    const { url, status } = message.params.response;
    answers.push({ url, status });
  } else if (message.method === "Page.javascriptDialogOpening") {
    dialogs.push(message.params.message);
    cdp("Page.handleJavaScriptDialog", { accept: true });
  } else if (message.method === "Runtime.exceptionThrown") {
    pageErrors.push(message.params.exceptionDetails.exception?.description ?? message.params.exceptionDetails.text);
  }
});
await cdp("Page.enable");
await cdp("Runtime.enable");
await cdp("Network.enable");

// ---------------------------------------------------------- page helpers

const q = JSON.stringify;
const el = (id) => `document.getElementById(${q(id)})`;
const click = (id) => js(`${el(id)}.click()`);
const text = (id) => js(`${el(id)}.textContent.trim().replace(/\\s+/g, " ")`);
const value = (id) => js(`${el(id)}.value`);
const shown = (id) => js(`(() => { const e = ${el(id)}; return !e.hidden && e.offsetParent !== null; })()`);
const message = () => js(`${el("message")}.hidden ? "" : ${el("message")}.textContent`);
async function fill(id, text) {
  await js(`(() => { const e = ${el(id)}; e.value = ${q(text)};
    e.dispatchEvent(new Event("input", { bubbles: true })); e.dispatchEvent(new Event("change", { bubbles: true })); })()`);
}
/** Wait until the expression is true. While the page is navigating it cannot be evaluated; that counts as "not yet". */
async function waitFor(expression, timeout = 10_000) {
  const deadline = Date.now() + timeout;
  for (;;) {
    let result = false;
    try {
      result = await js(expression);
    } catch { /* the page is between documents */ }
    if (result) return result;
    if (Date.now() > deadline) throw new Error(`timed out waiting for ${expression}`);
    await sleep(50);
  }
}
const waitForMessage = (fragment, timeout) =>
  waitFor(`!${el("message")}.hidden && ${el("message")}.textContent.includes(${q(fragment)})`, timeout);
const STUDIO_READY = `document.body.dataset.mode !== "checking" && !${el("db-status")}.textContent.includes("checking")`;
const mode = () => js("document.body.dataset.mode");

// A mark on the current document tells it apart from the one that replaces it,
// so a wait can never be satisfied by the page that is about to go away.
const NEW_DOCUMENT = `!window.leftBehind && document.readyState === "complete"`;
const markDocument = () => js("window.leftBehind = true").catch(() => {});
async function open(path, ready) {
  await markDocument();
  await cdp("Page.navigate", { url: SITE + path });
  await waitFor(`${NEW_DOCUMENT} && location.pathname === ${q(path)} && (${ready})`);
}
async function reloadStudio() {
  await markDocument();
  await cdp("Page.reload", { ignoreCache: true });
  await waitFor(`${NEW_DOCUMENT} && ${STUDIO_READY}`);
}
const cookies = async () => (await cdp("Network.getCookies", { urls: [SITE] })).cookies;
const sessionCookie = async () => (await cookies()).find((cookie) => cookie.name === "lambda_studio_session");

const listNames = (listId) => js(`[...document.querySelectorAll("#${listId} .record-name")].map((e) => e.textContent)`);
async function openFromList(listId, name) {
  await js(`[...document.querySelectorAll("#${listId} button.record")]
    .find((b) => b.querySelector(".record-name").textContent === ${q(name)}).click()`);
}
const caseNames = () => js(`[...document.querySelectorAll("#case-list > li strong")].map((e) => e.textContent)`);
async function caseButton(name, kind) {
  await js(`[...document.querySelectorAll("#case-list > li")]
    .find((li) => li.querySelector("strong").textContent.endsWith(". " + ${q(name)}))
    .querySelector(".case-${kind}").click()`);
}
async function addCase(name, source, kind, expectedValue = "") {
  await fill("case-name", name);
  await fill("case-source", source);
  await fill("case-expected-kind", kind);
  await fill("case-expected-value", expectedValue);
  await click("case-save");
  await waitForMessage(`Added the case "${name}"`);
}
const runRows = () => js(`[...document.querySelectorAll("#run-results tr")].map((tr) => ({
  name: tr.cells[1].querySelector("div").childNodes[0].textContent,
  expected: tr.cells[2].textContent, actual: tr.cells[3].textContent, verdict: tr.cells[4].textContent,
  note: tr.querySelector(".badge")?.textContent ?? null, source: tr.querySelector("pre").textContent }))`);
// The run section is numbered per run and says when its run is over, so a
// check never mistakes an earlier run's rows for the new run's.
const runSection = el("run-section");
async function startRun() {
  const before = await js(`Number(${runSection}.dataset.run ?? 0)`);
  await click("collection-run");
  await waitFor(`Number(${runSection}.dataset.run ?? 0) > ${before}`);
  return before + 1;
}
const runFinished = (number) =>
  waitFor(`${runSection}.dataset.run === "${number}" && ${runSection}.dataset.state === "finished"`, 30_000);
async function runAll() {
  await runFinished(await startRun());
}
const requestsTo = (prefix, method) => requests.filter((r) => r.url.startsWith(prefix) && (!method || r.method === method));
const dialogOpen = (id) => js(`${el(id)}.open`);
const runStatus = async () => [await js(`${el("program-status")}.className`), await text("run-status"), await text("run-code")];

// ============================================================ guest mode

await open("/", `${el("signin-form")} !== null`);

await check("G0", "the site opens on the sign-in portal, and a guest goes on from there into the studio", async () => {
  expectEqual(await js("document.title"), "Sign in · LAMBDA-studio", "the front page");
  expect(await shown("signin-form"), "the portal should offer to sign in");
  expectEqual(await js(`document.querySelector(".guest-link").getAttribute("href")`), "/workspace", "the guest's way in");
  const tiers = await js(`document.querySelector(".tiers").textContent.replace(/\\s+/g, " ")`);
  expect(tiers.includes("As a guest") && tiers.includes("30 runs a minute") && tiers.includes("With an account")
    && tiers.includes("120 runs a minute"), `the portal should state what guests and accounts get: ${tiers}`);
  await markDocument();
  await js(`document.querySelector(".guest-link").click()`);
  await waitFor(`${NEW_DOCUMENT} && location.pathname === "/workspace" && ${STUDIO_READY}`);
  expectEqual(await mode(), "guest", "page mode");
});

await check("G1", "a guest sees the studio, with both services connected and a note that nothing is saved", async () => {
  expectEqual(await mode(), "guest", "page mode");
  expectEqual(await text("db-status"), "Database: connected", "database chip");
  expectEqual(await text("lambda-status"), "LAMBDA3: connected", "LAMBDA3 chip");
  expectEqual(await text("account-status"), "Guest: nothing is saved", "account status");
  expectEqual(await text("account-avatar"), "λ", "a guest's avatar");
  expectEqual(await text("program-size"), "0 / 65,536 bytes", "size counter of an empty editor");
  expectEqual(await runStatus(), ["statusbar idle", "Not run yet", "none"], "status line before any run");
  expect(await shown("guest-note") && !(await shown("storage-note")), "the guest note should be the one shown");
  expect((await text("guest-note")).includes("nothing is saved"), "guest note text");
  expect(await shown("open-signin") && await shown("open-register"), "sign-in and register controls");
  expect(!(await shown("sign-out")) && !(await shown("open-password")), "account controls shown to a guest");
  expect(await shown("programs-guest-note") && !(await shown("program-list")), "saved programs shown to a guest");
  expectEqual(await sessionCookie() ?? null, null, "a guest has no session cookie");
});

await check("G2", "a guest can write a program and run it in the real LAMBDA3", async () => {
  await fill("program-name", "guest work");
  await fill("program-source", "λx → 1");                       // 6 characters
  expectEqual(await text("program-size"), "9 / 65,536 bytes", "the counter counts UTF-8 bytes, as the service does");
  await fill("program-source", FACTORIAL);
  await click("program-run");
  await waitFor(`!${el("program-run")}.disabled`);
  expectEqual(await text("program-output"), "720 : sint", "Run in LAMBDA3 output");
  const calls = requestsTo(`${SITE}/rpc`, "POST");
  expectEqual(JSON.parse(calls.at(-1).body).method, "lambda.interpret", "the run went to /rpc");
  expectEqual(await text("program-size"), `${FACTORIAL.length} / 65,536 bytes`, "size counter");
  expectEqual(await runStatus(), ["statusbar ok", "OK", "none"], "status line after a run that gave a value");
  // In a window this wide the source and the output stand side by side, at one height,
  // with the status line under both.
  const { source, output, status } = await js(`(() => {
    const box = (e) => { const r = e.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom }; };
    return { source: box(${el("program-source")}.closest(".pane")), output: box(${el("program-output")}.closest(".pane")),
             status: box(${el("program-status")}) };
  })()`);
  expect(output.left >= source.right - 1, "the output pane should stand to the right of the source pane");
  expect(Math.abs(source.top - output.top) <= 1 && Math.abs(source.bottom - output.bottom) <= 1, "the two panes should have one height");
  expect(status.top >= Math.max(source.bottom, output.bottom) - 1, "the status line should be under both panes");
  // The editor follows the height of the window: taller in a taller window,
  // shorter in a shorter one, and in both the whole card is in view.
  const inWindow = async (height) => {
    await cdp("Emulation.setDeviceMetricsOverride", { width: 1280, height, deviceScaleFactor: 1, mobile: false });
    return js(`(() => { scrollTo(0, 0);
      return { pane: Math.round(${el("program-source")}.closest(".pane").getBoundingClientRect().height),
               cardBottom: Math.round(${el("program-source")}.closest(".card").getBoundingClientRect().bottom),
               noteBottom: Math.round(${el("guest-note")}.getBoundingClientRect().bottom),
               page: document.documentElement.scrollHeight, window: innerHeight }; })()`);
  };
  const tall = await inWindow(1100), low = await inWindow(860), lowest = await inWindow(740);
  await cdp("Emulation.clearDeviceMetricsOverride");
  if (process.env.MEASURE) console.log("MEASURE", JSON.stringify({ tall, low, lowest }));
  expect(tall.pane - low.pane >= 200, `the editor should follow the window's height: ${tall.pane} and ${low.pane}`);
  // Nothing is below the window in the Programs tab, down to the notes at
  // the foot, so the page itself has nowhere to scroll to.
  for (const seen of [tall, low, lowest]) {
    expect(seen.cardBottom < seen.noteBottom && seen.noteBottom < seen.window && seen.page <= seen.window,
      `everything should be in view without scrolling the page: ${JSON.stringify(seen)}`);
  }
  await shot("guest");
});

await check("G3", "a guest cannot save: Save asks for sign-in, sends nothing and the text stays", async () => {
  const before = requestsTo(API).filter((r) => r.method !== "GET").length;
  await click("program-save");
  await waitFor(`${el("signin-dialog")}.open`);
  expect((await text("signin-reason")).includes("Sign in to save this program"), "reason shown in the dialog");
  expectEqual(await js(`${el("signin-username")}.readOnly`), false, "a guest may sign in as anyone");
  await click("signin-cancel");
  expectEqual(await dialogOpen("signin-dialog"), false, "dialog closed by Not now");
  expectEqual(requestsTo(API).filter((r) => r.method !== "GET").length, before, "a save request was sent for a guest");
  expectEqual([await value("program-name"), await value("program-source")], ["guest work", FACTORIAL], "the guest's text");
  await click("tab-collections");
  expect(await shown("collections-guest"), "collections guest panel");
  expect(!(await shown("collection-create")), "the collection form is shown to a guest");
  await click("tab-programs");
});

await check("G4", "the API itself refuses a guest, whatever the page shows", async () => {
  for (const [method, path] of [["GET", "/programs"], ["GET", "/collections"], ["GET", "/auth/me"]]) {
    const answer = await other.request(method, path);
    expectEqual([answer.status, answer.body.error.code], [401, "authentication_required"], `${method} ${path}`);
  }
  const forged = await other.request("POST", "/programs", { body: { name: "x", source: "1" } });
  expectEqual(forged.status, 401, "POST /programs without a session");
});

await check("G5", "the status line names how a run went and gives the LAMBDA3 error code", async () => {
  for (const [source, status, code, said] of [
    ["(lam (x: sint) => x)(true)", "Type error", "-32011", "LAMBDA type error (-32011)"],
    ["let x = in x end", "Syntax error", "-32010", "LAMBDA syntax error (-32010)"],
    ["1 / 0", "Runtime error", "-32013", "LAMBDA runtime error (-32013)"]]) {
    await fill("program-source", source);
    await click("program-run");
    await waitFor(`!${el("program-run")}.disabled`);
    expectEqual(await runStatus(), ["statusbar bad", status, code], `status line for ${source}`);
    expect((await text("program-output")).startsWith(said), `the output for ${source} should start with ${said}`);
  }
  // Starting another program forgets the run; the guest's own text then comes back for the checks below.
  await click("program-new");
  expectEqual(await runStatus(), ["statusbar idle", "Not run yet", "none"], "status line of a new program");
  expect(!(await shown("program-output")), "the output of the previous program is still shown");
  await fill("program-name", "guest work");
  await fill("program-source", FACTORIAL);
  await click("program-run");
  await waitFor(`!${el("program-run")}.disabled`);
  expectEqual(await runStatus(), ["statusbar ok", "OK", "none"], "status line after running the factorial again");
});

await check("G6", "a guest can also type-check the program and translate it to Python and to JavaScript", async () => {
  const run = async (button) => {
    await click(button);
    await waitFor(`!${el("program-run")}.disabled && !${el(button)}.disabled`);
    return js(`${el("program-output")}.textContent`);
  };
  expectEqual(await run("program-typecheck"), "sint", "the type of the factorial program");
  expectEqual(await runStatus(), ["statusbar ok", "Well typed", "none"], "status line after a type-check");
  const paneHeights = () => js(`(() => {
    const height = (e) => Math.round(e.getBoundingClientRect().height);
    const output = ${el("program-output")};
    return { source: height(${el("program-source")}.closest(".pane")), output: height(output.closest(".pane")),
             card: height(output.closest(".card")), scrolls: output.scrollHeight > output.clientHeight + 1,
             overflow: getComputedStyle(output).overflowY };
  })()`);
  const short = await paneHeights();
  expect(!short.scrolls, "a one-line answer should fit in the output pane");
  const python = await run("program-python");
  expect(python.includes("def ") && python.length > 500, `this is not Python: ${python.slice(0, 80)}`);
  // A long answer makes nothing taller: it scrolls inside the output pane.
  const long = await paneHeights();
  expectEqual([long.source, long.output, long.card], [short.source, short.output, short.card],
    "the panes and the card should keep their height after a long answer");
  expect(long.scrolls && long.overflow === "auto", "the long answer should scroll inside the output pane");
  expectEqual(await runStatus(), ["statusbar ok", "Translated", "none"], "status line after Emit Python");
  const javascript = await run("program-javascript");
  expect(javascript.includes("function") && javascript !== python, `this is not JavaScript: ${javascript.slice(0, 80)}`);
  const sent = requestsTo(`${SITE}/rpc`, "POST").slice(-3).map((r) => JSON.parse(r.body));
  expectEqual(sent.map((r) => [r.method, r.params.target ?? null]),
    [["lambda.typecheck", null], ["lambda.compile", "python"], ["lambda.compile", "javascript"]], "what went to /rpc");
  await shot("emit-javascript");
  await fill("program-source", "(lam (x: sint) => x)(true)");
  expect((await run("program-python")).startsWith("LAMBDA type error (-32011)"), "a type error should stop the translation");
  expectEqual(await runStatus(), ["statusbar bad", "Type error", "-32011"], "status line when the translation is refused");
  expect((await text("guest-note")).includes("An account adds saved programs"), "the guest note should say what an account adds");
  await fill("program-source", FACTORIAL);
  expectEqual(await run("program-run"), "720 : sint", "evaluating again");
});

// ========================================================== registration

await open("/register", `${el("register-form")} !== null`);

await check("R1", "registration refuses weak passwords with advice, and counts characters as the server does", async () => {
  await fill("register-username", USERNAME);
  await fill("register-password", "too short");
  expectEqual(await text("register-count"), "9 of 15 so far.", "length counter");
  await fill("register-confirm", "too short");
  await click("register-submit");
  await waitFor(`!${el("register-error")}.hidden`);
  expect((await text("register-error")).includes("at least 15 characters; this one has 9"), `error: ${await text("register-error")}`);
  await fill("register-password", "passwordpassword1");
  await fill("register-confirm", "passwordpassword1");
  await click("register-submit");
  await waitFor(`${el("register-error")}.textContent.includes("commonly used passwords")`);
  expect((await text("register-error")).includes("Choose a different one"), "the advice is shown");
  await fill("register-password", "demo-user demo-user 2026");
  await fill("register-confirm", "demo-user demo-user 2026");
  await click("register-submit");
  await waitFor(`${el("register-error")}.textContent.includes("made only from your username")`);
  await fill("register-password", PASSWORD);
  expectEqual(await text("register-count"), "22 characters: long enough.", "length counter at 22");
  await fill("register-confirm", `${PASSWORD}!`);
  await click("register-submit");
  await waitFor(`${el("register-error")}.textContent.includes("not the same")`);
  expect(!(await shown("register-done")), "nothing should be acknowledged yet");
  await click("register-show");
  expectEqual(await js(`[${el("register-password")}.type, ${el("register-confirm")}.type]`), ["text", "text"], "Show passwords");
  await click("register-show");
  expectEqual(await js(`${el("register-password")}.type`), "password", "Show passwords off");
});

await check("R2", "registering is acknowledged the same way whether or not the username was free", async () => {
  await fill("register-confirm", PASSWORD);
  await click("register-submit");
  await waitFor(`!${el("register-done")}.hidden`);
  const first = await text("register-done-text");
  expect(first.startsWith("Registration received. If that username was available"), `acknowledgement: ${first}`);
  expectEqual([await value("register-password"), await value("register-confirm")], ["", ""], "password fields cleared");
  // The same username again (in another letter case), with another password.
  await fill("register-username", USERNAME.toUpperCase());
  await fill("register-password", NEW_PASSWORD);
  await fill("register-confirm", NEW_PASSWORD);
  await js(`${el("register-done")}.hidden = true`);
  await click("register-submit");
  await waitFor(`!${el("register-done")}.hidden`);
  expectEqual(await text("register-done-text"), first, "second acknowledgement");
  expectEqual(await sessionCookie() ?? null, null, "registering must not sign in");
  // The second registration changed nothing: only the first password signs in.
  expectEqual((await new OtherBrowser().signIn(USERNAME, NEW_PASSWORD)).status, 401, "sign-in with the second password");
  await shot("registered");
});

// ================================================================ sign-in

await open("/", `${el("signin-form")} !== null`);

await check("S1", "a wrong password gets one generic error and no session", async () => {
  await fill("signin-username", USERNAME.toLowerCase());
  await fill("signin-password", WRONG_PASSWORD);
  await click("signin-submit");
  await waitFor(`!${el("signin-error")}.hidden`);
  expectEqual(await text("signin-error"), "The username or password is incorrect.", "error text");
  expectEqual(await js("location.pathname"), "/", "still on the sign-in portal");
  expectEqual(await sessionCookie() ?? null, null, "no session cookie after a failed sign-in");
  await fill("signin-username", "no-such-user");
  await js(`${el("signin-error")}.hidden = true`);
  await click("signin-submit");
  await waitFor(`!${el("signin-error")}.hidden`);
  expectEqual(await text("signin-error"), "The username or password is incorrect.", "unknown username gets the same text");
  await shot("signin");
});

await check("S2", "signing in opens the studio as that account", async () => {
  await fill("signin-username", ` ${USERNAME.toLowerCase()} `);
  await fill("signin-password", PASSWORD);
  await markDocument();
  await click("signin-submit");
  await waitFor(`${NEW_DOCUMENT} && location.pathname === "/workspace" && ${STUDIO_READY}`);
  expectEqual(await mode(), "user", "page mode");
  expectEqual(await text("account-status"), `Signed in as ${USERNAME}`, "the username as registered");
  expect(await shown("storage-note") && !(await shown("guest-note")), "the storage note should be the one shown");
  expect((await text("storage-note")).includes("survive restarts"), "storage note text");
  expect(await shown("sign-out") && await shown("open-password") && !(await shown("open-signin")), "account controls");
  expect(await shown("program-list-empty"), "empty program list not reported");
  expectEqual(await text("account-avatar"), "D", "the avatar shows the account's initial");
});

await check("S3", "the session cookie is HttpOnly, SameSite=Strict, host-only, short-lived and invisible to scripts", async () => {
  const cookie = await sessionCookie();
  expect(cookie, "no session cookie after signing in");
  expectEqual([cookie.httpOnly, cookie.sameSite, cookie.path, cookie.domain, cookie.secure, cookie.session],
    [true, "Strict", "/", "127.0.0.1", false, false], "cookie attributes (plain HTTP on loopback: no Secure)");
  const lifetime = cookie.expires - Date.now() / 1000;
  expect(lifetime > 500 && lifetime <= 600, `Max-Age should be 600 s, got ${Math.round(lifetime)}`);
  expect(/^[A-Za-z0-9_-]{43}$/.test(cookie.value), "the session identifier should be 43 URL-safe characters");
  expectEqual(await js("document.cookie"), "", "scripts can see a cookie");
  expectEqual(await js("[localStorage.length, sessionStorage.length]"), [0, 0], "something was put in browser storage");
  const leaked = requests.filter((r) => r.url.includes(cookie.value) || (r.body ?? "").includes(cookie.value));
  expectEqual(leaked.length, 0, "the session identifier appeared in a URL or request body");
  expectEqual((await cookies()).map((c) => c.name), ["lambda_studio_session"], "cookies after sign-in");
  expectEqual((await other.signIn(USERNAME, PASSWORD)).status, 200, "a second browser signs in as the same account");
});

// =============================================================== programs

let factorialId;
await check("P1", "create a program and run it. Unsaved edits are marked until saved", async () => {
  await fill("program-name", "  factorial ");
  await fill("program-source", FACTORIAL);
  expect(await shown("program-unsaved"), "no unsaved marker while editing");
  expect((await js("document.title")).startsWith("●"), "title does not show unsaved changes");
  await click("program-save");
  await waitForMessage('Saved "factorial" as revision 1');
  expect(!(await shown("program-unsaved")), "unsaved marker still shown after saving");
  expectEqual(await text("program-meta"), "revision 1", "revision shown");
  expectEqual(await listNames("program-list"), ["factorial"], "program list");
  const { body } = await other.request("GET", "/programs");
  expectEqual(body.items.map((p) => [p.name, p.source, p.revision]), [["factorial", FACTORIAL, 1]], "server copy");
  factorialId = body.items[0].id;
  await click("program-run");
  await waitFor(`!${el("program-run")}.disabled`);
  expectEqual(await text("program-output"), "720 : sint", "Run in LAMBDA3 output");
  await shot("program");
});

await check("P2", "after a browser reload the user is still signed in, and the program is listed, opens and saves", async () => {
  await reloadStudio();
  expectEqual(await text("account-status"), `Signed in as ${USERNAME}`, "account after reload");
  await waitFor(`document.querySelectorAll("#program-list button.record").length === 1`);
  expectEqual(await value("program-name"), "", "editor starts empty");
  await openFromList("program-list", "factorial");
  await waitFor(`${el("program-meta")}.textContent === "revision 1"`);
  expectEqual([await value("program-name"), await value("program-source")], ["factorial", FACTORIAL], "opened program");
  await fill("program-description", "six factorial");
  expect(await shown("program-unsaved"), "no unsaved marker");
  await click("program-save");
  await waitForMessage("as revision 2");
  const { body } = await other.request("GET", `/programs/${factorialId}`);
  expectEqual([body.program.revision, body.program.description], [2, "six factorial"], "saved on the server");
});

await check("P3", "a second program is listed after the first", async () => {
  await click("program-new");
  await fill("program-name", "square");
  await fill("program-source", "(lam (x: sint) => x * x)(7)");
  await click("program-save");
  await waitForMessage('Saved "square"');
  await waitFor(`document.querySelectorAll("#program-list button.record").length === 2`);
  expectEqual(await listNames("program-list"), ["factorial", "square"], "creation order");
  // A long list of saved programs scrolls inside the rail and leaves the page
  // where it is. Sixty stand-in entries are put in the list and taken out again.
  const longList = await js(`(() => {
    const list = ${el("program-list")}, holder = list.parentElement, first = list.firstElementChild;
    const extra = Array.from({ length: 60 }, () => list.appendChild(first.cloneNode(true)));
    const seen = { listScrolls: holder.scrollHeight > holder.clientHeight + 1,
                   overflow: getComputedStyle(holder).overflowY,
                   page: document.documentElement.scrollHeight, window: innerHeight };
    extra.forEach((item) => item.remove());
    return seen;
  })()`);
  expect(longList.listScrolls && longList.overflow === "auto" && longList.page <= longList.window,
    `a long list should scroll inside the rail, not the page: ${JSON.stringify(longList)}`);
  expectEqual(await listNames("program-list"), ["factorial", "square"], "the list after the stand-ins are removed");
  await openFromList("program-list", "factorial");
  await waitFor(`${el("program-meta")}.textContent === "revision 2"`);
});

const OTHER_TAB_SOURCE = FACTORIAL.replace("fact(6)", "fact(5)");
const MY_SOURCE = FACTORIAL.replace("fact(6)", "fact(8)");
await check("P4", "a stale save shows a conflict, keeps local edits and overwrites nothing", async () => {
  // The other browser saves revision 3 while this page still holds revision 2.
  const elsewhere = await other.request("PUT", `/programs/${factorialId}`, { ifMatch: '"2"',
    body: { name: "factorial", source: OTHER_TAB_SOURCE, description: "from the other browser" } });
  expectEqual(elsewhere.status, 200, "the other browser's save");
  await fill("program-source", MY_SOURCE);
  const putsBefore = requestsTo(API, "PUT").length;
  await click("program-save");
  await waitFor(`!${el("program-conflict")}.hidden`);
  const conflict = await text("program-conflict-text");
  expect(conflict.includes("revision 2") && conflict.includes("revision 3"), `conflict text: ${conflict}`);
  expectEqual(await value("program-source"), MY_SOURCE, "local edits kept in the editor");
  expect(await shown("program-unsaved"), "edits no longer marked unsaved");
  await sleep(300);
  expectEqual(requestsTo(API, "PUT").length - putsBefore, 1, "PUT requests for one save (no automatic retry)");
  const { body } = await other.request("GET", `/programs/${factorialId}`);
  expectEqual([body.program.revision, body.program.source], [3, OTHER_TAB_SOURCE], "server copy after the conflict");
  await shot("conflict");
});

await check("P5", "Reload server copy loads revision 3 and keeps the user's version visible", async () => {
  await click("program-conflict-reload");
  await waitFor(`${el("program-meta")}.textContent === "revision 3"`);
  expectEqual([await value("program-source"), await value("program-description")],
    [OTHER_TAB_SOURCE, "from the other browser"], "editor after reload");
  expect(!(await shown("program-conflict")), "conflict panel still shown");
  expect(!(await shown("program-unsaved")), "reloaded copy marked unsaved");
  expect((await text("program-kept-text")).includes("fact(8)"), "the user's version was not kept");
  await fill("program-source", FACTORIAL);
  await click("program-save");
  await waitForMessage("as revision 4");
});

// ============================================================ collections

let smokeId;
await check("C1", "create a collection and add cases of each expected kind", async () => {
  await click("tab-collections");
  expect(await shown("collection-create") && !(await shown("collections-guest")), "collections for a signed-in user");
  await fill("new-collection-name", "smoke tests");
  await js(`document.querySelector("#collection-create button[type=submit]").click()`);
  await waitForMessage('Created the test collection "smoke tests"');
  expectEqual(await text("collection-title"), "smoke tests", "collection title");
  await click("case-use-program");                            // copy the factorial source from the editor
  expectEqual(await value("case-source"), FACTORIAL, "copied source");
  await fill("case-name", "factorial 6");
  await fill("case-expected-value", "720");
  await click("case-save");
  await waitForMessage('Added the case "factorial 6"');
  await addCase("bad syntax", "if then", "syntax");
  await addCase("bad argument", "(lam (x: sint) => x)(true)", "type");
  await addCase("wrong on purpose", "6 * 7", "value", "41");
  await addCase("runtime error", "1 / 0", "syntax");
  await addCase("temporary", "0", "value", "0");
  expectEqual((await caseNames()).length, 6, "case count");
  smokeId = (await other.request("GET", "/collections")).body.items[0].id;
  await shot("collection");
});

await check("C2", "edit a case in place and delete another. Order is kept", async () => {
  await caseButton("bad syntax", "edit");
  expectEqual(await text("case-form-title"), "Edit case: bad syntax", "form title");
  await fill("case-source", "let x = in x end");
  expect(await shown("case-unsaved"), "case form not marked unsaved");
  await click("case-save");
  await waitForMessage('Saved the case "bad syntax"');
  await caseButton("temporary", "delete");
  await waitForMessage('Deleted the case "temporary"');
  const expected = ["1. factorial 6", "2. bad syntax", "3. bad argument", "4. wrong on purpose", "5. runtime error"];
  expectEqual(await caseNames(), expected, "cases on the page");
  const { body } = await other.request("GET", `/collections/${smokeId}`);
  expectEqual(body.collection.cases.map((c) => c.name), expected.map((n) => n.slice(3)), "cases on the server");
  expectEqual(body.collection.cases[1].source, "let x = in x end", "edited source");
  expectEqual(body.collection.revision, 9, "collection revision (1 + 6 adds + 1 edit + 1 delete)");
});

await check("C3", "the collection reloads from the server, also after a browser reload", async () => {
  await click("collection-reload");
  await waitForMessage("Loaded revision 9");
  await reloadStudio();
  await click("tab-collections");
  await waitFor(`document.querySelectorAll("#collection-list button.record").length === 1`);
  await openFromList("collection-list", "smoke tests");
  await waitFor(`document.querySelectorAll("#case-list > li").length === 5`);
  expectEqual((await caseNames())[4], "5. runtime error", "last case after reload");
});

await check("C4", "running the collection uses the real LAMBDA3: an expected value and expected errors pass, mismatches fail", async () => {
  const before = requests.length;
  await runAll();
  const rows = await runRows();
  expectEqual(rows.map((r) => [r.name, r.verdict]), [
    ["factorial 6", "PASS"], ["bad syntax", "PASS"], ["bad argument", "PASS"],
    ["wrong on purpose", "FAIL"], ["runtime error", "FAIL"]], "verdicts");
  expectEqual(rows[0].actual, "720 : sint", "factorial result");
  expect(rows[1].actual.includes("(-32010)") && rows[2].actual.includes("(-32011)"), "error categories");
  expectEqual(rows[3].actual, "42 : sint", "mismatched value");
  expect(rows[4].actual.includes("(-32013)"), "a runtime error never matches an expected syntax error");
  expectEqual(await text("run-summary"),
    "3 of 5 passed, 2 failed. Each row shows the case as it was when the run started.", "summary");
  const calls = requests.slice(before).filter((r) => r.url === `${SITE}/rpc`);
  expectEqual(calls.map((r) => JSON.parse(r.body).method), Array(5).fill("lambda.interpret"), "LAMBDA3 calls");
  expect(requests.slice(before).filter((r) => r.url.startsWith(API)).every((r) => r.method === "GET"),
    "the run changed something in the database");
  expect(calls.every((r) => !("X-CSRF-Token" in r.headers)), "the CSRF token was sent to /rpc");
  await shot("run");
});

await check("C5", "a run uses the cases saved on the server, not a stale page or unsaved form text", async () => {
  // The other browser fixes "wrong on purpose" (revision 9 -> 10); this page still shows revision 9.
  const { body } = await other.request("GET", `/collections/${smokeId}`);
  const wrong = body.collection.cases[3];
  const fix = await other.request("PUT", `/collections/${smokeId}/cases/${wrong.id}`, { ifMatch: '"9"',
    body: { name: wrong.name, source: "6 * 7", expected: { kind: "value", value: "42" }, description: "" } });
  expectEqual(fix.status, 200, "the other browser's fix");
  // This page starts editing "factorial 6" but does not save.
  await caseButton("factorial 6", "edit");
  await fill("case-source", "1 / 0");
  await runAll();
  const rows = await runRows();
  expectEqual(rows.map((r) => r.verdict), ["PASS", "PASS", "PASS", "PASS", "FAIL"], "verdicts");
  expectEqual([rows[0].source, rows[3].expected], [FACTORIAL, 'value "42"'], "what ran");
  expectEqual(await value("case-source"), "1 / 0", "unsaved form text kept");
  await click("case-cancel");                          // discard it (the confirmation is accepted)
});

await check("C6", "editing a case during a run cannot mislabel its result", async () => {
  await fill("new-collection-name", "identity");
  await js(`document.querySelector("#collection-create button[type=submit]").click()`);
  await waitForMessage('Created the test collection "identity"');
  await addCase("slow", FIB_26, "syntax");             // times out after LAMBDA3's 2-second deadline
  await addCase("answer", "6 * 7", "value", "42");
  const run = await startRun();
  await waitFor(`document.querySelector("#run-results tr")?.cells[3].textContent === "running…"`);
  // While "slow" is still running, edit "answer" through the page.
  await caseButton("answer", "edit");
  await fill("case-source", "1 + 1");
  await fill("case-expected-value", "2");
  await click("case-save");
  await waitForMessage('Saved the case "answer"');
  expect(await js(`${runSection}.dataset.state === "running"`), "the run ended before the edit");
  await runFinished(run);
  const rows = await runRows();
  expectEqual(rows.map((r) => [r.name, r.verdict, r.expected, r.source, r.note]), [
    ["slow", "FAIL", "syntax error", FIB_26, null],
    ["answer", "PASS", 'value "42"', "6 * 7", "edited since this run"]], "results after the edit");
  expect(rows[0].actual.includes("(-32012)"), "a timeout never matches an expected error");
  expectEqual(rows[1].actual, "42 : sint", "answer's result");
  const { body } = await other.request("GET", "/collections");
  const identity = body.items.find((c) => c.name === "identity");
  expectEqual([identity.cases[1].source, identity.cases[1].expected.value], ["1 + 1", "2"], "the edit was saved");
});

await check("C7", "unsaved collection and case edits are marked, and leaving warns", async () => {
  await fill("case-name", "half typed");
  expect(await shown("case-unsaved"), "case form not marked unsaved");
  await js(`document.getElementById("collection-details-box").open = true`);
  await fill("collection-name", "identity renamed");
  expect(await shown("collection-unsaved"), "collection details not marked unsaved");
  expect((await js("document.title")).startsWith("●"), "title does not show unsaved changes");
  const warned = await js(`(() => { const e = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(e); return e.defaultPrevented; })()`);
  expect(warned, "leaving the page does not warn about unsaved edits");
  await click("collection-reload");                   // reloading keeps what was typed
  await waitForMessage("Loaded revision");
  expectEqual([await value("case-name"), await value("collection-name")], ["half typed", "identity renamed"],
    "typed text after reload");
  await click("case-cancel");                          // discards the case text (confirmed)
  await fill("collection-name", "identity");
});

await check("V1", "validation and duplicate-name errors are shown and nothing is saved", async () => {
  await click("tab-programs");
  await click("program-new");
  await fill("program-name", "   ");
  await fill("program-source", "1");
  await click("program-save");
  await waitForMessage("Not saved: name must contain a non-whitespace character.");
  await fill("program-name", "factorial ");
  await click("program-save");
  await waitForMessage("Not saved: Another program is already named 'factorial'.");
  expectEqual((await other.request("GET", "/programs")).body.items.length, 2, "programs on the server");
});

await check("V2", "when LAMBDA3 cannot be reached, every case fails as a transport failure and the run continues", async () => {
  await cdp("Network.setBlockedURLs", { urls: ["*/rpc"] });
  try {
    await click("tab-collections");
    await openFromList("collection-list", "smoke tests");
    await waitFor(`${el("collection-title")}.textContent === "smoke tests"`);
    await runAll();
    const rows = await runRows();
    expect(rows.every((r) => r.verdict === "FAIL" && r.actual.startsWith("LAMBDA3 unavailable:")),
      `rows: ${JSON.stringify(rows.map((r) => r.actual))}`);
    await waitForMessage("Run finished: 0 of 5 cases passed, 5 failed.");
  } finally {
    await cdp("Network.setBlockedURLs", { urls: [] });
  }
  await click("tab-programs");
});

// ====================================================== the stale token

await check("T1", "a CSRF token that went stale is replaced without the user noticing", async () => {
  // Another tab of this browser asks for a token, which replaces this page's.
  await js(`fetch("/api/v1/auth/csrf", { cache: "no-store" }).then((r) => r.status)`);
  await click("program-new");
  await fill("program-name", "after a stale token");
  await fill("program-source", "1 + 2");
  const before = answers.length;
  await click("program-save");
  await waitForMessage('Saved "after a stale token" as revision 1');
  const seen = answers.slice(before).filter((a) => a.url.startsWith(API)).map((a) => `${a.status} ${a.url.slice(API.length)}`);
  expectEqual(seen.slice(0, 3), ["403 /programs", "200 /auth/csrf", "201 /programs"], "refused, token fetched, sent again");
  expectEqual((await other.request("GET", "/programs")).body.items.filter((p) => p.name === "after a stale token").length, 1,
    "the program was created exactly once");
});

// ================================================== the session that ends

const UNSAVED_SOURCE = `${FACTORIAL} (* edited just before the session ended *)`;
await check("E1", "with the server stopped, a save reports a network error and the edits stay", async () => {
  await openFromList("program-list", "factorial");
  await waitFor(`${el("program-meta")}.textContent === "revision 4"`);
  await fill("program-source", UNSAVED_SOURCE);
  await fill("program-description", "unsaved description");
  await server.stop();
  await click("program-save");
  await waitForMessage("Not saved: Cannot reach the database service");
  expectEqual([await value("program-source"), await value("program-description")], [UNSAVED_SOURCE, "unsaved description"],
    "editor text while the server is down");
  expect(await shown("program-unsaved"), "edits no longer marked unsaved");
});

await check("E2", "after a restart the session is gone: the save is refused, a sign-in dialog opens and the edits stay", async () => {
  await restartServer();
  expect(await sessionCookie(), "the browser should still hold its old cookie");
  await click("program-save");
  await waitFor(`${el("signin-dialog")}.open`);
  expect((await text("signin-reason")).includes(`Your session has ended. Sign in again as ${USERNAME}`), "reason in the dialog");
  expectEqual([await value("signin-username"), await js(`${el("signin-username")}.readOnly`)], [USERNAME, true],
    "the dialog is for the account whose work is on the page");
  expectEqual(await text("account-status"), `Session ended for ${USERNAME}`, "account status");
  expectEqual(await mode(), "user", "the account's records stay on the page");
  expectEqual([await value("program-source"), await value("program-description")], [UNSAVED_SOURCE, "unsaved description"],
    "editor text after the session ended");
  expect(await shown("program-unsaved"), "edits no longer marked unsaved");
  const stored = (await new OtherBrowser().request("GET", "/health")).status;
  expectEqual(stored, 200, "server health after restart");
  await shot("session-ended");
});

await check("E3", "a wrong password in the dialog changes nothing. The right one signs in again and keeps every edit", async () => {
  await fill("signin-password", WRONG_PASSWORD);
  await click("signin-submit");
  await waitFor(`!${el("signin-error")}.hidden`);
  expectEqual(await text("signin-error"), "The username or password is incorrect.", "error in the dialog");
  expectEqual(await dialogOpen("signin-dialog"), true, "the dialog stays open");
  expectEqual(await value("program-source"), UNSAVED_SOURCE, "editor text after a failed sign-in");
  await fill("signin-password", PASSWORD);
  await click("signin-submit");
  await waitFor(`!${el("signin-dialog")}.open`);
  await waitForMessage(`Signed in again as ${USERNAME}. Your edits are still here`);
  expectEqual(await text("account-status"), `Signed in as ${USERNAME}`, "account status");
  expectEqual([await value("program-source"), await value("program-description")], [UNSAVED_SOURCE, "unsaved description"],
    "editor text after signing in again");
  expect(await shown("program-unsaved"), "edits no longer marked unsaved");
});

await check("E4", "the save then succeeds, and everything saved before the restart is still there", async () => {
  await click("program-save");
  await waitForMessage('Saved "factorial" as revision 5');
  other = new OtherBrowser();
  expectEqual((await other.signIn(USERNAME, PASSWORD)).status, 200, "the other browser signs in again after the restart");
  const programs = (await other.request("GET", "/programs")).body.items;
  expectEqual(programs.map((p) => [p.name, p.revision]), [["factorial", 5], ["square", 1], ["after a stale token", 1]],
    "programs after the restart");
  expectEqual(programs[0].source, UNSAVED_SOURCE, "the edit made before the session ended");
  const collections = (await other.request("GET", "/collections")).body.items;
  expectEqual(collections.map((c) => [c.name, c.cases.length]), [["smoke tests", 5], ["identity", 2]], "collections after the restart");
  expectEqual(await listNames("program-list"), ["factorial", "square", "after a stale token"], "the page's list");
});

// ======================================================== password change

await check("W1", "the password dialog refuses a wrong current password and mismatched new passwords", async () => {
  await click("open-password");
  expectEqual(await dialogOpen("password-dialog"), true, "password dialog");
  await fill("password-current", WRONG_PASSWORD);
  await fill("password-new", NEW_PASSWORD);
  expectEqual(await text("password-count"), "29 characters: long enough.", "length counter");
  await fill("password-confirm", `${NEW_PASSWORD} `);
  await click("password-submit");
  await waitFor(`${el("password-error")}.textContent.includes("not the same")`);
  await fill("password-confirm", NEW_PASSWORD);
  await click("password-submit");
  await waitFor(`${el("password-error")}.textContent.includes("The current password is incorrect.")`);
  expectEqual(await dialogOpen("password-dialog"), true, "the dialog stays open");
  await shot("password-dialog");
  expectEqual((await other.request("GET", "/auth/me")).status, 200, "the other browser is still signed in");
});

await check("W2", "changing the password signs out the other browser, keeps this page signed in and retires the old password", async () => {
  const before = (await sessionCookie()).value;
  await fill("password-current", PASSWORD);
  await click("password-submit");
  await waitFor(`!${el("password-dialog")}.open`);
  await waitForMessage("Password changed. Every other browser");
  expect((await sessionCookie()).value !== before, "the session identifier was not replaced");
  expectEqual((await other.request("GET", "/auth/me")).status, 401, "the other browser's session");
  // This page keeps working with its new session and token.
  await click("program-new");
  await fill("program-name", "after the password change");
  await fill("program-source", "2 + 2");
  await click("program-save");
  await waitForMessage('Saved "after the password change" as revision 1');
  expectEqual((await new OtherBrowser().signIn(USERNAME, PASSWORD)).status, 401, "the old password");
  other = new OtherBrowser();
  expectEqual((await other.signIn(USERNAME, NEW_PASSWORD)).status, 200, "the new password");
});

// ============================================= forged requests, and sign-out

await check("F1", "every change the page made carried the CSRF token. A request without it, or from elsewhere, is refused", async () => {
  const changes = requestsTo(API).filter((r) => r.method !== "GET");
  expect(changes.length >= 30, `only ${changes.length} state-changing requests recorded`);
  expect(changes.every((r) => /^[A-Za-z0-9_-]{43}$/.test(r.headers["X-CSRF-Token"] ?? "")), "a change without X-CSRF-Token");
  expect(requestsTo(API, "GET").every((r) => !("X-CSRF-Token" in r.headers)), "a read carried the token");
  const body = { name: "forged", source: "1" };
  const noToken = await other.request("POST", "/programs", { body, token: null });
  expectEqual([noToken.status, noToken.body.error.code, noToken.body.error.check], [403, "csrf_failed", "token"], "no token");
  const elsewhere = await other.request("POST", "/programs", { body, origin: "http://evil.example" });
  expectEqual([elsewhere.status, elsewhere.body.error.check], [403, "origin"], "foreign Origin");
  const noOrigin = await other.request("POST", "/programs", { body, origin: null });
  expectEqual([noOrigin.status, noOrigin.body.error.check], [403, "origin"], "no Origin");
  expect((await other.request("GET", "/programs")).body.items.every((p) => p.name !== "forged"), "a forged program exists");
});

await check("O1", "signing out ends the session on the server and goes back to the portal", async () => {
  const cookie = await sessionCookie();
  await markDocument();
  await click("sign-out");
  await waitFor(`${NEW_DOCUMENT} && location.pathname === "/" && ${el("signin-form")} !== null`);
  expectEqual(await sessionCookie() ?? null, null, "the cookie should be gone");
  expect(!(await shown("signin-already")), "the portal still says someone is signed in");
  await open("/workspace", `${STUDIO_READY} && document.body.dataset.mode === "guest"`);
  expectEqual(await text("account-status"), "Guest: nothing is saved", "account status");
  expectEqual(await value("program-source"), "", "nothing of the account's work stays on the page");
  // The identifier itself is dead, not merely forgotten by this browser.
  const replay = await fetch(`${API}/auth/me`, { headers: { Cookie: `lambda_studio_session=${cookie.value}` } });
  expectEqual(replay.status, 401, "the old session identifier, replayed");
});

await check("L1", "too many failed sign-ins are refused with a clear wait, without saying whether the account exists", async () => {
  await open("/", `${el("signin-form")} !== null`);
  await fill("signin-username", "nobody-here");
  await fill("signin-password", WRONG_PASSWORD);
  for (let attempt = 1; attempt <= 5; attempt += 1) {
    await js(`${el("signin-error")}.hidden = true`);
    await click("signin-submit");
    await waitFor(`!${el("signin-error")}.hidden`);
    expectEqual(await text("signin-error"), "The username or password is incorrect.", `attempt ${attempt}`);
  }
  await js(`${el("signin-error")}.hidden = true`);
  await click("signin-submit");
  await waitFor(`!${el("signin-error")}.hidden`);
  expectEqual(await text("signin-error"), "Too many attempts. Try again in 15 minutes.", "the sixth attempt");
  await shot("rate-limited");
});

await check("Z1", "every update and delete carried If-Match. Nothing but the library went to the API. No page errors", async () => {
  // Updates, deletes, and case additions need If-Match; creating a program or collection does not.
  const library = requestsTo(API).filter((r) => !r.url.startsWith(`${API}/auth/`));
  const changes = library.filter((r) => ["PUT", "DELETE"].includes(r.method) || (r.method === "POST" && r.url.endsWith("/cases")));
  expect(changes.length >= 14, `only ${changes.length} changes recorded`);
  expect(changes.every((r) => /^"\d+"$/.test(r.headers["If-Match"] ?? "")), "a change without If-Match");
  expect(requestsTo(API).every((r) => !(r.body ?? "").includes("jsonrpc")), "a JSON-RPC body was sent to the API");
  expect(requests.every((r) => !/[?&](password|token|session)=/i.test(r.url)), "a secret was put in a URL");
  expectEqual(pageErrors, [], "uncaught page errors");
  const log = readFileSync(SERVER_LOG, "utf8");
  for (const secret of [PASSWORD, NEW_PASSWORD, WRONG_PASSWORD]) expect(!log.includes(secret), "a password is in the server log");
  expect(log.includes("LAMBDA-studio stopped; the database is closed."), "the first server run did not shut down cleanly");
});

// ---------------------------------------------------------------- finish

clearTimeout(watchdog);
ws.close();
const chromeExited = chrome.exitCode !== null || chrome.signalCode !== null
  ? Promise.resolve() : new Promise((done) => chrome.once("exit", done));
chrome.kill();
await Promise.all([chromeExited, server.stop()]);
const failed = results.filter((r) => !r.ok);
const keep = failed.length > 0 || Boolean(process.env.KEEP);
console.log(`\n${results.length - failed.length}/${results.length} checks passed. Dialogs accepted: ${dialogs.length}.`
  + (keep ? ` Logs, database, and screenshots: ${OUT}` : ""));
// Chrome's helper processes may still be closing profile files just after it
// exits. The profile is always removed; the rest only after a clean run.
rmSync(keep ? join(OUT, "profile") : OUT, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
process.exit(failed.length ? 1 : 0);
