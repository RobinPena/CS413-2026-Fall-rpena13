# LAMBDA-studio with accounts and durable storage: design

This document records the requirements baseline, the architecture and the
design decisions for Assignment 10. The REST contract is in `API.md` and
`openapi.yaml`. Test evidence is in `TESTING.md`. How to run everything is in
`README.md`.

## 1. Sources

| Source | What it contributes |
| --- | --- |
| `../Assign10.md` | The assignment. It is authoritative for accounts, sessions, CSRF, ownership, durability and the routes. |
| Our Assign09 solution | The versioned REST API, its validation, revisions, snapshots and the studio. Assign10 builds on it. |
| Our Assign07 solution, in `Assig07/` | The LAMBDA3 JSON-RPC service. It is used unchanged, with `assigns/07/LAMBDA3` in place. |
| OWASP Authentication, Password Storage, Session Management and CSRF Prevention cheat sheets and NIST SP 800-63B | The password, session and CSRF rules, as the assignment's references name them. |

## 2. Requirements baseline

The identifiers below are used in `API.md`, in `TESTING.md`, and in this
document. `AI-TRANSCRIPT.md` is the student's own work and is not tracked
here.

### Kept from Assign09: contract, validation and errors

| ID | Requirement |
| --- | --- |
| CON-1 | A versioned contract (`/api/v1`) is documented in `API.md` before routes are implemented. It includes a route table, complete request and response schemas, examples, status codes and error codes. |
| CON-2 | A machine-readable description exists for all routes and bodies: `openapi.yaml`, and `api.schema.json` for the bodies. |
| CON-3 | `GET /api/v1/health` returns `200 {"status":"ok","version":"1.0"}`. |
| CON-4 | Successful reads and writes return JSON with `Content-Type: application/json`. Successful program and collection deletes return `204`. |
| CON-5 | Request bodies must be JSON. Any other media type gets `415`. |
| CON-6 | Malformed JSON and invalid fields or parameters get `400 invalid_request`. |
| CON-7 | A missing record or an unknown route gets `404 record_not_found`. |
| CON-8 | A known route called with an unsupported method gets `405`, using a documented code. |
| CON-9 | An oversized request body gets `413`, using a documented code. |
| CON-10 | A duplicate name gets `409 duplicate_name`. A stale revision gets `409 revision_conflict`. A capacity limit gets `409 capacity_limit`. |
| CON-11 | An unexpected failure gets `500 internal_error`, without leaking internal details. |
| CON-12 | Every error uses the same JSON envelope `{"error":{"code","message",...}}` with `Content-Type: application/json`. |
| VAL-1 | Unknown request fields are rejected, including server-managed fields (`id`, timestamps, `revision`, `cases`). |
| VAL-2 | A name is a required string. It is trimmed, must not be blank and the trimmed value is stored and returned. |
| VAL-3 | A source is a required, nonempty string. It is stored exactly as sent, with no trimming. |
| VAL-4 | A description is an optional string that defaults to `""`. |
| VAL-5 | `expected` is exactly one of `{"kind":"value","value":string}`, `{"kind":"error","category":"syntax"}`, or `{"kind":"error","category":"type"}`. Extra or mixed fields are rejected. |
| VAL-6 | Documented limits apply to source size, description length, page size, cases per collection and total records. Exceeding a limit returns a useful error. |
| VAL-7 | Route and query parameters (`limit`, `cursor`, IDs) are validated. |

### Kept from Assign09: data model

| ID | Requirement |
| --- | --- |
| DATA-1 | A program has these fields: `id`, `name`, `source`, `description`, `created_at`, `updated_at`, `revision`. |
| DATA-2 | A collection has these fields: `id`, `name`, `description`, `created_at`, `updated_at`, `revision` and `cases` (an ordered array). |
| DATA-3 | A case has these fields: `id` (unique within its collection), `name`, `source`, `expected`, `description`. |
| DATA-4 | The service generates opaque string IDs. Clients never supply them. |
| DATA-5 | Timestamps are UTC ISO 8601 strings. |
| DATA-6 | Programs support create, list, get, update (full replacement of name, source and description) and delete. |
| DATA-7 | Collections support create, list, get, update and delete. An update changes metadata only and leaves cases and their order unchanged. |
| DATA-8 | Adding a case appends it. Updating a case changes it in place, keeping its ID and position. Deleting a case keeps the remaining order. Every case mutation returns the parent collection. |
| DATA-9 | Trimmed names are unique among one account's programs, among one account's collections and among the cases of one collection. Equal names are allowed across those scopes and across accounts. |
| DATA-10 | Deleting a collection removes its cases. |
| DATA-11 | Updating or deleting a program never changes any test case. A case holds its own source snapshot. |
| DATA-12 | Records are stored durably in a regular database (SQLite) and survive a restart or crash of the application. The documentation and the studio both say what is kept and what is not. |
| DATA-13 | The database service never parses, type-checks, interprets, compiles or executes LAMBDA source. |

### Kept from Assign09: revisions, atomic changes and lists

| ID | Requirement |
| --- | --- |
| REV-1 | A new record starts at revision 1. Each successful update increments the revision by exactly 1. Each case mutation increments the parent collection's revision by exactly 1. A delete does not create a new revision. |
| REV-2 | A strong ETag (`"<revision>"`) is sent on GET and on every mutation response, including case deletion. |
| REV-3 | Updates and deletes require `If-Match` with the exact current ETag. A missing record returns `404`, whatever its precondition. An existing record without `If-Match` returns `428`. |
| REV-4 | A stale `If-Match` returns `409 revision_conflict` with `current_revision`, and the record is left unchanged. |
| REV-5 | Mutations are atomic. A failed validation, uniqueness, capacity or revision check leaves no partial effect. |
| REV-6 | When two updates are sent concurrently with the same revision, exactly one succeeds and the other gets `409`. |
| PAGE-1 | `limit` has a documented default and maximum, and invalid values are rejected. |
| PAGE-2 | Lists use a deterministic order. |
| PAGE-3 | Cursors are opaque. The first page creates a snapshot, and every later page in its chain returns the captured representations in the same order. Records added later are excluded. Records updated or deleted later keep their captured form. |
| PAGE-4 | A malformed, unknown or expired cursor gets a documented `400` error. |
| PAGE-5 | Cursors stop working when the process stops. Snapshot storage, memory cost and lifetime are documented, valid snapshots are never evicted silently and a snapshot belongs to one account. |
| PAGE-6 | List items are full representations. Collection items include their ordered cases. |

### Accounts and passwords

| ID | Requirement |
| --- | --- |
| ACC-1 | A username is 3 to 32 characters of a small ASCII set and is unique without regard to case. |
| ACC-2 | A password is at least 15 characters, with no composition rule. It is normalized (NFC) before it is hashed or checked. A documented maximum bounds the work. |
| ACC-3 | A new password on a documented blocklist of common, context-specific or patterned passwords is refused. |
| ACC-4 | Only an Argon2id verifier from a maintained library is stored. The work factor is benchmarked and documented. Verification fails closed on malformed or unreasonable verifier data. |
| ACC-5 | Registration gives one generic acknowledgement, whether or not the username was free, and never accepts an owner ID. |
| ACC-6 | A wrong password and an unknown username produce the same error, after comparable work. |
| ACC-7 | Sign-in, registration and password change are throttled as documented and repeated unauthenticated requests cannot lock an account out for good. |
| ACC-8 | A password change verifies the current password, replaces the verifier and ends the account's sessions. |
| ACC-9 | The limits of this account system are documented: no email, no verification, no reset, no recovery, no multi-factor sign-in. |

### Sessions and CSRF

| ID | Requirement |
| --- | --- |
| SES-1 | A session identifier is random, opaque and made by the standard library. The server stores only its digest. It never appears in a URL, a body, browser storage or a log. |
| SES-2 | The cookie is `HttpOnly`, `SameSite=Strict`, `Path=/`, without `Domain`. It is `Secure` and `__Host-` prefixed whenever the site is not loopback-only. |
| SES-3 | Idle and absolute lifetimes are chosen, documented and enforced on the server. |
| SES-4 | Sign-in and password change rotate the session. |
| SES-5 | Sign-out revokes the session on the server and clears the cookie. |
| SES-6 | Sessions are kept in memory. A restart ends them all, and the documentation and the studio say so. |
| SES-7 | A missing, malformed, unknown, expired or revoked session gets `401`, the same for each. |
| CSRF-1 | Synchronizer tokens: an anonymous server-validated context before sign-in, a session-bound token after. |
| CSRF-2 | Every state-changing request needs the `X-CSRF-Token` header and an `Origin` equal to the site's. |
| CSRF-3 | A failed check gets `403`, and nothing is changed. |
| CSRF-4 | Sign-in and password change bind a fresh token to the new session. Tokens of the previous context are refused. |

### Ownership

| ID | Requirement |
| --- | --- |
| OWN-1 | The owner of a record is the verified account of the session. No client-supplied owner or account ID is accepted. |
| OWN-2 | Every program, collection and case route requires a session, including the nested case routes. |
| OWN-3 | A user cannot list, read, change, delete or infer another account's records. Another account's record answers as a missing one (`404`). |
| OWN-4 | Cursors and snapshots are bound to an account and cannot be replayed by another. |
| OWN-5 | Capacity limits are per account, and the documentation says which one is global. |

### Durability

| ID | Requirement |
| --- | --- |
| DUR-1 | Library data and accounts are in a regular persistent database with documented durability settings. |
| DUR-2 | Every mutation is one transaction. An interruption leaves the previous state or the new one, never a part. |
| DUR-3 | The schema is created and changed by versioned migrations. |
| DUR-4 | Backup, restore and integrity check are commands. A restored database is verified. Backups are as private as the database. |
| DUR-5 | A storage error is never reported as a successful mutation. |
| DUR-6 | Data survives a restart and a killed process. Session behavior after restart matches the documented choice. |

### LAMBDA3 and the studio

| ID | Requirement |
| --- | --- |
| RPC-1 | `POST /rpc` is the unchanged, public Assign07 service. It has no access to accounts or saved records, and the database routes never execute LAMBDA source. |
| RPC-2 | The limits on input and execution at `/rpc` are documented, including the different allowances of guests and signed-in users. |
| STU-1 | One storage adapter holds all REST details and one authentication adapter holds all account and CSRF details. UI code holds neither. No script reads a cookie or uses browser storage. |
| STU-2 | Registration, sign-in, sign-out and password change work from the pages. |
| STU-3 | A stale-revision conflict is shown. The newer server copy is never overwritten silently, and local edits are never discarded automatically. |
| STU-4 | Programs and collections with ordered cases can be created, edited, deleted and reloaded. |
| STU-5 | Running a collection sends each saved case to the real LAMBDA3 service and shows a pass or fail per case. One failure does not stop the rest. |
| STU-6 | Unsaved edits are marked, and they survive an authentication failure: when the session ends, the page keeps what was typed and asks the same account to sign in again. |
| STU-7 | Network, HTTP, API, validation and throttling errors are shown as actionable messages. |
| STU-8 | A guest can write, evaluate, type-check and translate a program. Nothing of a guest is saved. |
| DOC-1 | `README.md` covers setup, the account and password policy, configuration, start and test commands, URLs, the database location, backup and recovery and the limits of accounts and sessions. |
| DOC-2 | `TESTING.md` maps requirements to test names and records observed results. |
| DOC-3 | An architecture diagram shows the browser, the authentication forms, the password verifier, the session and CSRF checks, the REST API, the storage adapter, the durable per-user store and LAMBDA3. |
| DOC-4 | The submission contains no virtual environments, caches, installed dependencies, database files, credentials or secrets. |

## 3. Architecture

One process serves one origin: the pages, the REST API and the LAMBDA3
service. The assignment's required target is a local single-process
application, and one origin means no CORS and `SameSite=Strict` cookies that
just work.

```mermaid
flowchart TB
  subgraph Browser
    portal["Sign-in portal and register page<br/>(authentication forms, pages.js)"]
    studio["Studio page (main.js)"]
    authjs["auth.js<br/>accounts, CSRF token in memory"]
    storagejs["storage.js<br/>REST adapter, ETags"]
    lambdajs["lambda3.js<br/>JSON-RPC client"]
    portal --> authjs
    studio --> authjs
    studio --> storagejs
    studio --> lambdajs
    storagejs -->|"every request goes through"| authjs
  end

  subgraph App["One Python process, one origin"]
    routes["auth_routes.py<br/>cookies and auth routes"]
    gate["Session and CSRF checks<br/>auth/service.py: admit_request"]
    verifier["Password verifier<br/>auth/passwords.py (Argon2id)"]
    sessions["Sessions, CSRF contexts, throttle<br/>in memory"]
    rest["REST API<br/>app.py, validation.py, service.py"]
    store["Storage adapter<br/>store.py (SqliteStore)"]
    rpcgate["rpc_gate.py<br/>allowances for /rpc"]
    rpc["Assig07 JSON-RPC service<br/>unchanged"]
  end

  db[("SQLite file<br/>accounts, and each account's<br/>programs, collections, cases")]
  worker["Worker process per call<br/>LAMBDA3 (assigns/07/LAMBDA3)"]

  authjs -->|"/api/v1/auth/*"| routes
  authjs -->|"/api/v1/programs, /collections<br/>cookie + X-CSRF-Token + Origin"| gate
  routes --> gate
  gate --> sessions
  routes --> verifier
  verifier --> store
  gate -->|"verified account ID"| rest
  rest -->|"owner_id on every call"| store
  store --> db
  lambdajs -->|"POST /rpc"| rpcgate
  rpcgate --> sessions
  rpcgate --> rpc
  rpc --> worker
```

The same picture in words, as layers that each know only the one below:

| Layer | Files | Knows | Does not know |
| --- | --- | --- | --- |
| Pages | `studio/*.html`, `studio/js/main.js`, `pages.js`, `forms.js` | What the user sees and does | URLs of the API, tokens, ETags |
| Browser adapters | `studio/js/auth.js`, `storage.js`, `lambda3.js` | The three server interfaces | Each other's protocol and the page |
| HTTP | `app.py`, `auth_routes.py`, `transport.py`, `rpc_gate.py` | Routes, cookies, headers, status codes | Password rules, SQL |
| Authentication | `auth/service.py`, `passwords.py`, `policy.py`, `sessions.py`, `csrf.py`, `throttle.py`, `tokens.py` | Passwords, sessions, tokens, limits | HTTP, SQL |
| Library | `service.py`, `validation.py`, `pagination.py`, `models.py` | Records, revisions, uniqueness, capacity, snapshots | HTTP, cookies, SQL |
| Storage | `store.py`, `schema.py` | SQL, transactions, migrations | Everything above |
| Maintenance | `dbtool.py` | Backup, restore, check, init | The running application |
| Execution | `Assig07/`, `assigns/07/LAMBDA3` | LAMBDA | Accounts and records |

Two requests, end to end:

- **Saving a program.** The page calls `storage.createProgram`. `storage.js`
  builds the request and hands it to `auth.fetch`, which adds
  `X-CSRF-Token`. The browser adds the cookie and `Origin`. On the server the
  route table says the route needs an account, so `admit_request` finds the
  session by the digest of the cookie, checks `Origin` and the token and
  yields the account ID. Only then is the body read and validated.
  `StudioService`, built for that one account, checks uniqueness and capacity
  among that account's records and writes through `SqliteStore` in one
  transaction. The answer is sent after the commit.
- **Running a collection.** The page freezes each case's source and
  expectation, then sends the cases one at a time to `lambda3.interpret`,
  which posts JSON-RPC to `/rpc`. The gate counts the call against the
  caller's allowance and passes it to the Assign07 service, which runs
  LAMBDA3 in a worker process with a deadline. The page compares each outcome
  with the stored expectation. The database took no part.

## 4. Decisions

| # | Decision | Why |
| --- | --- | --- |
| D1 | Build on our own Assign09, merged into one Flask application on one origin. | The assignment's target is one local process. One origin removes CORS and makes cookie security simple. |
| D2 | SQLite through the standard library, one connection behind a lock, explicit `BEGIN IMMEDIATE` transactions, WAL, `synchronous=FULL`, `fullfsync`. | A regular, transactional, durable database with no server to run. One writer at a time is exactly the Assign09 atomicity model. |
| D3 | Every store method takes `owner_id`, and every SQL statement that touches a record names it. | Ownership cannot be forgotten by a caller: there is no way to ask the store for a record without saying whose. |
| D4 | Another account's record is `404`, the same as a missing one. | The assignment requires it, and it means nothing can be inferred. |
| D5 | Sessions in memory, not in the database. | The assignment allows either. In memory is simpler and leaves no session material in backups. The cost is stated: a restart signs everyone out. |
| D6 | Only the SHA-256 digest of a session identifier and of a CSRF token is kept. | A copy of the server's memory or a log line does not yield a usable identifier. |
| D7 | Synchronizer CSRF tokens plus an exact `Origin` check, on top of `SameSite=Strict`. | Three independent defences. Each is checked by its own tests. |
| D8 | Argon2id at 64 MiB, 3 passes, 1 lane. | Above OWASP's minimum, and measured at about 0.1 s on the target machine (`README.md`). |
| D9 | One generic registration answer and one generic sign-in failure, each after the same hashing work. | Neither route reveals who has an account. |
| D10 | Throttling counts failures per account and address together, and never counts a refused attempt. | An attacker cannot lock the real owner out, and cannot extend a lock by hammering. |
| D11 | Authentication is a layer with no HTTP and no SQL in it (`auth/`). | The assignment asks for the separation, and it lets the rules be tested without a server. |
| D12 | The Assign07 service is mounted unchanged. Allowances for guests and users sit in a gate in front of two instances of it. | The execution boundary stays exactly as specified, and `/rpc` stays public. |
| D13 | The authentication checks run before the body is read. | A caller without a session cannot make the server parse anything. |
| D14 | Backups are made with SQLite's online backup, switched out of WAL mode, checked and given a SHA-256 file. Restore verifies before it replaces, and keeps the replaced file. | `integrity_check` cannot see a changed byte inside stored text, so the checksum is what proves a backup is the one that was made. |
| D15 | A lock file is held for the server's lifetime, and restore needs the same lock. | A database cannot be replaced under a running server. |
| D16 | The look is a stylesheet chosen at startup (`--look`), and what is shown or hidden is decided in `base.css`, which no look can overrule. | Appearance can change without touching behaviour. One look, `sage`, is shipped. An earlier plain look was removed on 2026-12-13 so that a single layout is kept and tested. |
| D18 | The server is waitress, not Flask's development server, and it stays on the loopback address even when public. A tunnel is the only way in. | The assignment forbids exposing a development server. Binding to loopback means the proxy's address header can be trusted. |
| D17 | No script uses browser storage or reads a cookie. The CSRF token lives in a script variable. | The assignment forbids credentials in application-owned storage, and a strict Content Security Policy backs it up. |

## 5. File layout

```text
MySolution/
├── README.md  API.md  openapi.yaml  api.schema.json  DESIGN.md  TESTING.md
├── requirements.txt
├── __main__.py          python -m MySolution: options, the lock, the server
├── app.py               the Flask application: pages, library routes, wiring
├── auth_routes.py       the /api/v1/auth routes and the cookies
├── rpc_gate.py          guests' and users' allowances in front of /rpc
├── transport.py  errors.py  validation.py  limits.py  models.py
├── service.py           the library rules for one account
├── pagination.py        list snapshots and cursors, per account
├── store.py  schema.py  SQLite: connection settings, transactions, migrations
├── dbtool.py            init, check, backup, restore
├── auth/                passwords, policy, sessions, csrf, throttle, tokens, service
├── Assig07/             the LAMBDA3 JSON-RPC service, unchanged, with its RPC.md
├── studio/
│   ├── signin.html  register.html  index.html
│   ├── base.css  looks/sage.css  fonts/
│   └── js/              auth, storage, lambda3, runner, forms, pages, main
└── tests/               Python (unittest), js/ (node --test), browser/ (headless Chrome)
```

Not submitted, and ignored by `.gitignore`: `.venv/`, `__pycache__/`,
`instance/` (the database), `backups/` and every `*.sqlite3*` file.

## 6. What is and is not protected

Claims made here are each backed by tests named in `TESTING.md`.

- A stolen database or backup holds Argon2id verifiers, not passwords, and
  no session material.
- A page of another site cannot act for a signed-in user: the cookie is
  `SameSite=Strict`, and a state change also needs a token that page cannot
  read and an `Origin` it cannot forge.
- A script injected into a page could not read the session cookie
  (`HttpOnly`), and the Content Security Policy allows no inline script and
  no script from elsewhere. The pages build everything with `textContent`,
  never `innerHTML`.
- A signed-in user cannot reach another account's records by guessing IDs,
  replaying cursors or naming an owner.

Not protected, by design or by scope:

- **Local HTTP.** Without `--origin` the site is plain HTTP on a loopback
  address. Anyone who can read this machine's loopback traffic can read
  everything. A public site must be HTTPS, and the server refuses to start
  otherwise.
- **The machine itself.** Whoever can read the database file or the server's
  memory has the data. The file is mode `0600`, which is all the application
  can do about it.
- **Account recovery.** There is none. No email, no reset, no second factor.
- **Availability.** One process and in-memory counters: a restart forgets
  the throttle counters, and a flood from many addresses can still slow the
  site. The limits bound the cost of one caller, not of many.
- **A classroom account is not a production identity system**, and nothing
  here claims it is.
