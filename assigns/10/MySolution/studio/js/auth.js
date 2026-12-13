// Authentication adapter: the only browser code that knows the authentication
// API (API.md): its URLs, its error codes, the CSRF token, and the
// X-CSRF-Token header.
//
//   const auth = createAuth(fetch, { onSessionEnded });
//   const account = await auth.start();          // { id, username }, or null for a guest
//   await auth.register(username, password);     // resolves to the server's acknowledgement
//   await auth.signIn(username, password);       // resolves to the account
//   await auth.changePassword(current, next);
//   await auth.signOut();
//   const storage = createStorage(auth.fetch);   // the storage adapter sends its requests through here
//
// What this code holds, and what it never sees:
//
// - The session is a cookie that the browser keeps and sends by itself. The
//   cookie is HttpOnly, so no script on the page, this one included, can read
//   the session identifier.
// - The CSRF token is held in a variable of this module: in memory only. It
//   is never written to a cookie, localStorage, sessionStorage, or a URL, and
//   a reload simply asks the server for a new one.
//
// auth.fetch adds the token to every state-changing request. When the server
// says the token is stale (403 csrf_failed, check "token"), it gets a fresh
// token and sends the request once more; the server made no change the first
// time. When the server says there is no session (401 authentication_required)
// while the page believed it was signed in, onSessionEnded(account) is called
// once, so the page can ask the user to sign in again.
//
// Methods reject with AuthError. Nothing here touches the page.

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const CSRF_HEADER = "X-CSRF-Token";

export class AuthError extends Error {
  // kind: "network"      no answer from the server
  //       "credentials"  sign-in failed (the server does not say why)
  //       "validation"   a field was refused; `field` and `reason` say which and why
  //       "throttled"    too many attempts; `retryAfter` is the wait in seconds
  //       "session"      there is no live session
  //       "forbidden"    the request failed the forgery check
  //       "capacity"     the service holds its maximum number of accounts
  //       "api"          another documented error
  //       "http"         an answer that is not the API's
  constructor(kind, message, { status = null, code = null, field = null, reason = null, retryAfter = null } = {}) {
    super(message);
    this.name = "AuthError";
    this.kind = kind;
    this.status = status;
    this.code = code;
    this.field = field;
    this.reason = reason;
    this.retryAfter = retryAfter;
  }
}

const KIND_FOR_CODE = new Map([
  ["invalid_credentials", "credentials"],
  ["invalid_request", "validation"],
  ["rate_limited", "throttled"],
  ["authentication_required", "session"],
  ["csrf_failed", "forbidden"],
  ["capacity_limit", "capacity"],
]);

function decodeError(status, data) {
  const error = data?.error;
  if (error && typeof error.code === "string" && typeof error.message === "string") {
    return new AuthError(KIND_FOR_CODE.get(error.code) ?? "api", error.message, {
      status, code: error.code, field: error.field ?? null, reason: error.reason ?? null,
      retryAfter: error.retry_after ?? null,
    });
  }
  return new AuthError("http", `The server answered with HTTP ${status}.`, { status });
}

/** The error member of a JSON error answer, read from a copy so the caller can still read the answer. */
async function errorOf(response) {
  try {
    return (await response.clone().json())?.error ?? null;
  } catch {
    return null;
  }
}

export function createAuth(fetchFn, { baseUrl = "/api/v1/auth", onSessionEnded = () => {} } = {}) {
  let csrfToken = null;   // in memory only
  let account = null;     // the signed-in account as last learned from the server, or null
  let tokenRequest = null;

  /** Ask the server for a token. Requests that need one at the same moment share a single answer,
   *  because each answer replaces the token before it. */
  function fetchToken() {
    tokenRequest ??= (async () => {
      const response = await fetchFn(`${baseUrl}/csrf`, { method: "GET", cache: "no-store" });
      const data = response.ok ? await response.json().catch(() => null) : null;
      if (typeof data?.csrf_token !== "string") throw new Error("no CSRF token");
      csrfToken = data.csrf_token;
    })().finally(() => { tokenRequest = null; });
    return tokenRequest;
  }

  function sessionEnded() {
    const previous = account;
    account = null;
    csrfToken = null;       // it belonged to the session that ended
    if (previous !== null) onSessionEnded(previous);
  }

  /** fetch for this origin's API, with the CSRF token on every state-changing request. */
  async function authorizedFetch(url, options = {}) {
    const unsafe = !SAFE_METHODS.has((options.method ?? "GET").toUpperCase());
    const send = async () => {
      if (!unsafe) return fetchFn(url, options);
      if (csrfToken === null) await fetchToken();
      return fetchFn(url, { ...options, headers: { ...options.headers, [CSRF_HEADER]: csrfToken } });
    };
    let response = await send();
    if (unsafe && response.status === 403 && (await errorOf(response))?.check === "token") {
      csrfToken = null;     // stale: ask for a new one and send once more
      response = await send();
    }
    if (response.status === 401 && (await errorOf(response))?.code === "authentication_required") {
      sessionEnded();
    }
    return response;
  }

  /** One request to the authentication API. Resolves to the decoded body (null for 204). */
  async function call(method, path, body) {
    let response;
    try {
      response = await authorizedFetch(baseUrl + path, {
        method, cache: "no-store",
        headers: body === undefined ? {} : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch {
      throw new AuthError("network", "Cannot reach the LAMBDA-studio server. Check that it is running, then try again.");
    }
    if (response.status === 204) return null;
    let data = null;
    try {
      data = await response.json();
    } catch {
      // not JSON: reported below
    }
    if (!response.ok) throw decodeError(response.status, data);
    if (data === null || typeof data !== "object") throw new AuthError("http", "The server sent an unreadable answer.");
    return data;
  }

  return {
    /** The signed-in account, or null. Call start() first. */
    get account() { return account; },

    /** Ask the server who is signed in. Resolves to the account, or null for a guest. */
    async start() {
      try {
        account = (await call("GET", "/me")).account;
      } catch (error) {
        if (error.kind !== "session") throw error;
        account = null;
      }
      return account;
    },

    /** Resolves to the server's acknowledgement, which is the same whether or not the username was free. */
    async register(username, password) {
      return (await call("POST", "/register", { username, password })).message;
    },

    async signIn(username, password) {
      const data = await call("POST", "/login", { username, password });
      csrfToken = data.csrf_token;    // the token bound to the new session
      account = data.account;
      return account;
    },

    /** End the session. A session that had already ended counts as signed out. */
    async signOut() {
      const leaving = account;
      account = null;       // the user is leaving, so an already-ended session is no surprise to report
      try {
        await call("POST", "/logout");
      } catch (error) {
        if (error.kind !== "session") {
          account = leaving;
          throw error;
        }
      }
      csrfToken = null;
    },

    /** Change the password. The server ends every session of the account and starts a new one here. */
    async changePassword(currentPassword, newPassword) {
      const data = await call("PUT", "/password", { current_password: currentPassword, new_password: newPassword });
      csrfToken = data.csrf_token;
      account = data.account;
      return account;
    },

    fetch: authorizedFetch,
  };
}
