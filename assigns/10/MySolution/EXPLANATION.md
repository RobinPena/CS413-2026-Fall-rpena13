# LAMBDA-studio: project explanation

This report explains how the Assignment 10 version of LAMBDA-studio is built
and why. Every claim points at something that can be checked: a file and
function, a request and its answer, a database statement or a named test.
`README.md` says how to run everything. `API.md` is the contract. `DESIGN.md`
holds the requirements and the decisions. `TESTING.md` holds the test results.

The recorded presentation of this report, with a live demonstration, is at
<https://youtu.be/SJ58zBMvuBA>. Its slides are `LAMBDA-studio-slides.pptx`.

Contents:

1. [Architecture and design](#1-architecture-and-design)
2. [Authentication, sessions and authorization](#2-authentication-sessions-and-authorization)
3. [REST API and durable storage](#3-rest-api-and-durable-storage)
4. [LAMBDA3 implementation walkthrough](#4-lambda3-implementation-walkthrough)
5. [Integration, evidence and limitations](#5-integration-evidence-and-limitations)

## 1. Architecture and design

### How the parts fit together

One Python process serves one origin. It holds three things: the pages of the
studio, the REST API under `/api/v1` and the LAMBDA3 JSON-RPC service at
`POST /rpc`. The diagram is in `DESIGN.md` §3. In words:

```text
Browser                               One Python process (waitress + Flask)
  portal and register pages  ─┐
  studio page                 ├─ auth.js ──► /api/v1/auth/*  ─► auth_routes.py ─► auth/ (passwords, sessions, CSRF, throttle)
                              │                                                        │ verified account ID
                              ├─ storage.js ─► /api/v1/programs, /collections ─► app.py ─► service.py ─► store.py ─► SQLite file
                              │   (every request goes through auth.js)
                              └─ lambda3.js ─► POST /rpc ─► rpc_gate.py ─► Assig07 service ─► worker process ─► LAMBDA3
```

### Responsibilities and boundaries

| Component | Its job | What it must not know |
| --- | --- | --- |
| Pages (`studio/*.html`, `main.js`, `pages.js`) | What the user sees and does | URLs of the API, tokens and ETags |
| `auth.js` | Accounts and the CSRF token | The library's routes |
| `storage.js` | The REST routes, ETags, `If-Match` and cursors | Tokens and cookies |
| `lambda3.js` | JSON-RPC to LAMBDA3 | Everything else |
| `app.py`, `auth_routes.py`, `transport.py` | HTTP: routes, cookies, headers and status codes | Password rules and SQL |
| `auth/` | Passwords, sessions, CSRF tokens and throttling | HTTP and SQL |
| `service.py`, `validation.py`, `pagination.py` | The library rules for one account | HTTP, cookies and SQL |
| `store.py`, `schema.py` | SQL, transactions and migrations | Everything above it |
| `rpc_gate.py` | The allowances of guests and users at `/rpc` | Saved records |
| `Assig07/` and `assigns/07/LAMBDA3` | Running LAMBDA | Accounts and saved records |

Two of these boundaries are enforced by tests and not only by convention.
`tests/js/boundaries.test.mjs` fails if a page script names an API route, if
any script other than `storage.js` sends `If-Match` or if any script touches
`document.cookie`, `localStorage` or `sessionStorage`. The `auth/` package
imports neither Flask nor `sqlite3`, which is why its rules can be tested
without a server.

### One action traced end to end: saving a program

A signed-in user presses Save.

1. `main.js` calls `storage.createProgram({name, source, description})`.
2. `storage.js` builds `POST /api/v1/programs` with a JSON body and hands it to
   `auth.fetch`. `auth.js` adds `X-CSRF-Token`. The browser adds the session
   cookie and the `Origin` header by itself.
3. Flask finds the route. `_require_accounts` in `app.py` sees that it is a
   library route and calls `AuthService.admit_request` before anything else is
   read from the request.
4. `admit_request` looks up the SHA-256 digest of the cookie in the session
   store, checks idle and absolute expiry, then checks `Origin` and the token.
   It returns the session, which carries the account ID.
5. Only now is the body read. `validation.py` checks the media type, the size,
   the JSON and each field.
6. `StudioService`, built for that one account, opens a transaction and checks
   name uniqueness, the 500-program limit and the 10 MiB quota among that
   account's rows only.
7. `SqliteStore.save_program(owner_id, program)` inserts the row. The
   transaction commits with `synchronous=FULL`, so the row is on the disk.
8. The answer is `201` with the program, `ETag: "1"` and a renewed cookie.

If step 4 fails the answer is `401` or `403` and nothing below it ran. If the
commit in step 7 fails the answer is `500` and nothing was stored. The whole
exchange is shown in `API.md` §14.9.

### Rationale and tradeoffs

| Choice | Why | What it costs |
| --- | --- | --- |
| One process on one origin | The assignment's target is a local single process. One origin needs no CORS and lets the cookie be `SameSite=Strict` | It does not scale past one machine |
| SQLite with WAL, `synchronous=FULL` and `fullfsync` | A real transactional database with no server to run. A commit is on the disk before the answer leaves | About 4 ms a commit on this machine. One writer at a time |
| Sessions in memory | Simple and no session material ever reaches a backup | A restart signs everyone out. The pages and the documents say so |
| Argon2id at 64 MiB, 3 passes, 1 lane | Measured at 96 ms here. OWASP's minimum (19 MiB, 2 passes) took 17 ms | Each sign-in in flight holds 64 MiB |
| Failed sign-ins counted per account and address together | An attacker locks out only their own address and not the account's owner | A distributed attacker gets 100 tries an hour per account before the account-wide limit |
| Refused attempts are not counted | Hammering on a locked account cannot extend the lock | None found |
| waitress bound to loopback, public only through a tunnel | The assignment forbids exposing a development server. Binding to loopback means the proxy's address header can be trusted | The site is up only while this machine is |

## 2. Authentication, sessions and authorization

### The five account operations

| Operation | Route | What the server does |
| --- | --- | --- |
| Register | `POST /auth/register` | Normalizes the username, checks the password policy, counts the attempt, hashes the password, then inserts the account unless the name is taken. Answers the same either way |
| Sign in | `POST /auth/login` | Counts a failure in advance, looks the account up, verifies the password, takes the failure back on success, ends the old session and starts a new one |
| Sign out | `POST /auth/logout` | Marks the session revoked and clears the cookie |
| Current user | `GET /auth/me` | Returns the account's ID and username and nothing else |
| Change password | `PUT /auth/password` | Verifies the current password, applies the policy to the new one, stores the new verifier, ends every session of the account and starts a fresh one |

All five are in `auth/service.py`. The routes in `auth_routes.py` only move
values between HTTP and that service.

### Usernames and generic answers

A username is 3 to 32 characters from letters, digits, `_` and `-`. It is
stored twice: as typed, for display, and in lower case as `username_key`,
which has a `UNIQUE` constraint. So `Alice` and `alice` are one account, and
the database itself refuses a duplicate even if two registrations race.

Registration returns one answer for a free name and a taken one:

```http
HTTP/1.1 200 OK

{"status": "received", "message": "Registration received. If that username was available, the account now exists and you can sign in. ..."}
```

The password is hashed in both cases, so the two take the same time. The
insert is `INSERT ... ON CONFLICT DO NOTHING`, so a taken name changes
nothing. A second registration can therefore never replace the first one's
password. Test: `RegistrationOutcomeTests` in `test_auth_registration.py`.

Sign-in likewise has one failure: `401 invalid_credentials` with "The
username or password is incorrect." For an unknown username the server still
runs one Argon2 verification against a decoy verifier (`verify_decoy` in
`auth/passwords.py`), so response time does not reveal which names exist.
Test: `SignInTests` in `test_auth_signin.py`.

### Password policy, normalization and hashing

- **Length:** 15 to 256 characters. No composition rule.
- **Normalization:** NFC, applied before the length check, before hashing and
  before verifying. A password typed as `é` in one form and as `e` plus a
  combining accent in another is the same password. Test: `PasswordFormTests`.
- **Blocklist:** `auth/password_blocklist.txt` plus passwords made only of the
  username and the words `lambda`, `studio` and `cs413`, one short pattern
  repeated and plain runs. Test: `BlocklistTests`.
- **Hashing:** `argon2-cffi`, Argon2id. The verifier string carries its own
  parameters and salt. `needs_upgrade` replaces an older verifier at the next
  successful sign-in.
- **Failing closed:** before a stored verifier reaches the library,
  `is_supported` checks that it is Argon2id with parameters in a sane range.
  A malformed verifier, or one asking for 4 TiB of memory, is treated as a
  wrong password and never executed. Test: `FailClosedTests`, which spies on
  the library to prove it was not called.

### Rate limiting

`auth/throttle.py` keeps sliding windows in memory. `admit` checks and counts
in one step under a lock, so requests sent together cannot all pass. The
limits are in `API.md` §11. Two properties matter most:

- A refused request is not counted. The lock on an account ends at the latest
  one window after the last counted attempt, whatever arrives in between.
  Test: `LockCannotBeExtendedTests` hammers a locked key for the whole window
  and then gets in.
- The 5-in-15-minutes rule is keyed by account and address together. Test:
  `SignInLockTests` shows the owner signing in from another address while the
  attacker's address is locked.

### Sessions

| Step | Where | What happens |
| --- | --- | --- |
| Generation | `auth/tokens.py` | `secrets.token_urlsafe(32)`: 256 bits from the operating system, 43 characters |
| Storage | `auth/sessions.py` | A dictionary in memory keyed by the SHA-256 digest of the identifier. The identifier itself is never kept |
| Validation | `SessionStore.find` | Digest lookup, then revoked, idle and absolute checks, on every protected request |
| Expiry | same | 10 minutes idle, 12 hours absolute. An expired session is forgotten for good |
| Rotation | `AuthService.sign_in`, `change_password` | A new identifier every time. The one the request carried is revoked |
| Revocation | `sign_out`, `change_password` | Sign-out revokes one session. A password change revokes all of the account's |
| Cookie | `auth_routes.py` | `HttpOnly`, `SameSite=Strict`, `Path=/`, no `Domain`, `Max-Age=600`. Over HTTPS also `Secure` and the `__Host-` prefix |
| Restart | by design | The dictionary is gone, so every session is gone. Saved data is untouched |

Why digests: a copy of the server's memory, or a log line, does not yield a
usable identifier. Why rotation at sign-in: an identifier planted in the
browser before sign-in is never adopted, which defeats session fixation.
Tests: `SessionRotationTests`, `SessionLifetimeTests`, `SecretTests` and
`RestartTests`.

### CSRF bootstrap and Origin validation

1. Before sign-in the page calls `GET /auth/csrf`. The server creates an
   anonymous context, names it in the `HttpOnly` cookie `lambda_studio_csrf`
   and returns a random token. It keeps only the token's digest.
2. Registration and sign-in must carry that token in `X-CSRF-Token` and an
   `Origin` equal to the site's. Otherwise `403 csrf_failed`.
3. Sign-in returns a new token bound to the new session. The anonymous token
   stops working. A password change does the same.
4. Every later `POST`, `PUT` and `DELETE` is checked the same way, before its
   body is read.

So three independent things protect a signed-in user from a hostile page: the
cookie is not sent cross-site at all (`SameSite=Strict`), the page cannot read
the token, and it cannot forge `Origin`. Tests: `ForgeryTests`,
`ContextChangeTests` and `BootstrapTests` in `test_auth_csrf.py`.

**Values that are never logged and never stored in the browser:** passwords,
session identifiers, CSRF tokens and password verifiers. The page keeps the
token in a script variable only. `NothingLeaksTests` in `test_auth_secrets.py`
runs the whole account flow, captures every response and every log line and
searches them for those values. The access log holds only the method, the path
and the status of each request.

### From session to owner

The account ID comes from exactly one place: the session found by the cookie's
digest. `app.py` builds a `StudioService(store, limits, owner_id=g.account_id)`
for each request, and every method of the store takes `owner_id`:

```python
def get_program(self, owner_id: str, program_id: str) -> Program | None:
    rows = self._query("SELECT ... FROM programs WHERE owner_id = ? AND id = ?", (owner_id, program_id))
```

There is no way to ask the store for a record without saying whose. That one
rule scopes everything the assignment lists:

| Scoped thing | How |
| --- | --- |
| Programs, collections and cases | Every statement names `owner_id`. Cases are reached only through their owner's collection |
| Uniqueness | `UNIQUE (owner_id, name)`. Two accounts may both have `factorial` |
| Revisions and ETags | They belong to the row, and the row is found only for its owner |
| Capacity | The counts and the byte sum are `WHERE owner_id = ?` |
| Cursors and snapshots | `SnapshotRegistry` files each snapshot under its owner and looks it up with the caller's ID |

A request body cannot name an owner. `validation.py` accepts only the listed
members and rejects `owner_id`, `account_id` and `id` as server-managed.
Test: `OwnerComesOnlyFromTheServerTests`.

### Another account's record

Ada owns program `prg_5d0f…`. Bob is signed in and asks for it:

```http
GET /api/v1/programs/prg_5d0f6a31c2b94e77
Cookie: lambda_studio_session=<Bob's session>

HTTP/1.1 404 Not Found
{"error": {"code": "record_not_found", "message": "No program has ID 'prg_5d0f6a31c2b94e77'."}}
```

It is the same answer as for an ID that never existed, for `GET`, `PUT` and
`DELETE`, with or without `If-Match`. Bob cannot tell "not mine" from "not
there". His lists show only his own records, and Ada's cursor is
`unknown_cursor` in his hands. Tests: `CrossAccountRecordTests` and
`CursorOwnershipTests` in `test_ownership.py`, and `OwnerScopeTests` in
`test_store.py`, which calls the store directly as the wrong owner.

**What could go wrong without it.** If the store looked records up by ID
alone, any signed-in user could read or delete anyone's program by guessing
or leaking an ID. When that guard was removed on purpose in a scratch copy,
the ownership tests failed, which is the evidence that they check it.

## 3. REST API and durable storage

### Routes, validation and errors

Twenty routes: health, six for accounts and thirteen for the library. The
library routes are the Assign09 ones, unchanged in shape: `POST` and `GET` on
`/programs` and `/collections`, `GET`, `PUT` and `DELETE` on one record, and
three case routes that always return the whole parent collection.

Every error is one JSON envelope:

```json
{"error": {"code": "invalid_request", "message": "name must contain a non-whitespace character.", "field": "name", "reason": "blank"}}
```

Checks run in a fixed order (`API.md` §9): path, method, session, CSRF, media
type, size, JSON, fields, existence, `If-Match`, revision, uniqueness,
capacity, then the change. The first failure decides the answer.

### Revisions, ETags and If-Match

A record starts at revision 1 and each successful update adds exactly 1. The
revision is the ETag. An update or delete must send the current one:

```http
PUT /api/v1/programs/prg_… HTTP/1.1
If-Match: "2"

HTTP/1.1 409 Conflict
{"error": {"code": "revision_conflict", "message": "If-Match \"2\" is stale; the program is at revision 3.", "current_revision": 3}}
```

The stale write changes nothing. The studio then shows the conflict, keeps the
user's text and offers to load the server's copy. Two updates sent together
with the same revision are serialized by the transaction: one wins and the
other gets `409`. Test: `SameRevisionRaceTests`.

### Pagination snapshots

The first page of a list reads the account's records in one transaction and
keeps that snapshot in memory under a random key. `next_cursor` names the key
and a position. Later pages come from the snapshot, so records added or
changed meanwhile do not shift the pages. A snapshot belongs to one account,
ends 600 seconds after its last use and does not survive a restart. An
account may hold 100 at once and a valid one is never evicted to make room.

### The schema

Four tables (`schema.py`, shown whole there):

```sql
CREATE TABLE accounts (
    seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE,
    username TEXT NOT NULL, username_key TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE programs (
    seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE,
    owner_id TEXT NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    name TEXT NOT NULL, source TEXT NOT NULL, description TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    UNIQUE (owner_id, name)
) STRICT;
```

`collections` has the same shape as `programs` without `source`. `cases` is
keyed by `(collection_id, position)`, so order is data and not an accident of
insertion.

| Concept | Representation |
| --- | --- |
| Account | A row of `accounts`. `id` is random and public. `username_key` is the lower-case name |
| Password verifier | `accounts.password_hash`, an Argon2id string. No method returns it except the two that verify |
| Session | Not in the database at all. In memory, by digest |
| Owner | `owner_id` on `programs` and `collections`, a foreign key. Cases inherit it from their collection |
| Revision | An integer column with `CHECK (revision >= 1)` |
| Creation order | `seq`, an integer primary key. Lists are `ORDER BY seq` |
| Expected outcome | `expected_kind` with either `expected_value` or `expected_category`. A `CHECK` allows exactly the three legal shapes |

`ON DELETE CASCADE` means removing an account removes everything it owns in
one statement. Test: `test_removing_an_account_removes_everything_it_owns_in_one_step`.

### Transactions and durability

Every library operation runs inside one transaction (`store.py`):

```python
def transaction(self):
    with self._lock:
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            if self._connection.in_transaction:
                self._connection.execute("ROLLBACK")
            raise
        self._commit()          # a failed COMMIT rolls back and raises
```

The lookup, the precondition, the uniqueness check, the capacity check and the
write are all inside it. Any failure rolls everything back. A case mutation
rewrites the collection's row and all its cases in that one transaction, so a
collection is never seen with half its cases.

Connection settings, checked by `ConnectionSettingsTests`:
`journal_mode=WAL`, `synchronous=FULL`, `fullfsync=ON`, `foreign_keys=ON`.
The answer to a write is sent only after `COMMIT` returns. If `COMMIT` fails
the answer is `500`. Test: `test_a_failed_commit_is_not_reported_as_success`.

**Interrupted operations.** `test_crash.py` runs a real writer process and
kills it with `SIGKILL` at chosen points:

| Killed | State found when the file is opened again |
| --- | --- |
| After the first statement of a change | The whole previous state |
| Halfway through rewriting a collection's cases | The whole previous state |
| Just before `COMMIT` | The whole previous state |
| Just after `COMMIT` | The whole new state |
| At ten random moments while writing as fast as it can | Never a partial change. Never a lost commit |

SQLite's write-ahead log is what makes this work. A transaction's pages count
only once its commit record is in the log, and recovery on the next open
ignores a log that ends without one.

### Restart, backup and restore

- **Restart.** `test_restart.py` starts the server as the README does, saves
  records over HTTP, stops it, starts it again and reads them back. The
  session from before the restart gets `401`. In the browser run (checks E2
  to E4) the page keeps the user's unsaved text, asks them to sign in again
  and then saves.
- **Backup.** `dbtool backup` uses SQLite's online backup while the server
  runs, switches the copy out of WAL mode so it is one file, checks it and
  writes a SHA-256 file beside it. The checksum matters because SQLite's
  `integrity_check` cannot see a changed byte inside stored text. That was
  measured, and `test_what_sqlite_cannot_see_and_the_checksum_can` pins it.
- **Restore.** `dbtool restore` takes the same lock the server holds, so it
  refuses while a server runs. It verifies the checksum, checks the copy and
  only then swaps it in. The replaced file is kept beside it.
- **Sessions during recovery.** A restore needs the server stopped, so every
  session is gone when it starts again. A backup never held sessions, so
  nothing stale can come back with it.

## 4. LAMBDA3 implementation walkthrough

LAMBDA3 is the instructor's interpreter, `assigns/07/LAMBDA3/lambda3.py`. It is
used in place and unchanged. Our Assign07 code in `Assig07/` wraps it in a
JSON-RPC service. This section follows the code in the order a program passes
through it.

The language is a typed lambda calculus with integers, booleans, tuples,
`lam`, `fix`, `if` and `let`, plus lists, options, arrays, lazy values and
streams as built-in operations.

### Scanning

`_tokens(source)` walks the text with one regular expression that has a named
group for each kind of token:

```python
_TOKEN_PATTERN = re.compile(
    r'(?P<space>\s+)|(?P<comment>\#[^\n]*)|'
    r'(?P<int>[0-9]+)|(?P<name>[A-Za-z_][A-Za-z_0-9]*)|'
    r'(?P<symbol>=>|->|<=|>=|==|!=|[()+*/%<>=,.;:-]|\[|\])')
```

Spaces and `#` comments are dropped. A name that is in the keyword set
(`lam`, `fix`, `if`, `let`, `list_cons` and so on) becomes a token of its own
kind, and so does each symbol. Each token records its offset in the source.
A character that matches nothing raises `LambdaSyntaxError` with the line and
column computed from that offset. The scanner is a generator, so the parser
pulls tokens one at a time.

### Parsing

`_Parser` is a hand-written recursive-descent parser with one token of
lookahead. Each precedence level is one method, from loosest to tightest:

```text
expression      lam | fix | if | let | comparison
comparison      additive [ (< > <= >= == !=) additive ]      not chainable
additive        multiplicative { (+ -) multiplicative }      left associative
multiplicative  unary { (* / %) unary }                      left associative
unary           - unary | + unary | postfix
postfix         atom { (argument) | .index }                 application and projection
atom            integer | true | false | name | (…) | built-in operation
```

The methods build the expression representation directly. It is a set of
dataclasses whose names start with `D0E`:

| Node | Meaning | Fields |
| --- | --- | --- |
| `D0Eint`, `D0Ebtf` | Integer and boolean literals | the value |
| `D0Evar` | A variable | its name |
| `D0Elam` | `lam (x: T) => body` | parameter, body, optional type |
| `D0Efix` | `fix f(x: T): U => body` | function name, parameter, body, optional types |
| `D0Eapp` | `f(a)` | function, argument |
| `D0Eif0` | `if c then a else b` | condition and two branches |
| `D0Elets` | `let x = e; ... in body end` | a list of declarations and the body |
| `D0Eop0` to `D0Eop3` | Built-in operations by number of operands | the operator's name and operands |
| `D0Etupl`, `D0Eproj` | A tuple and `t.0` | components, or tuple and index |
| `D0Eanno` | `(e : T)` | expression and type |

Three details are worth noticing. Unary minus has no node of its own: `-e`
is parsed as `0 - e`. A comparison cannot be chained: `a < b < c` is a syntax
error that says parentheses are required. Functions take one argument, so
several are passed as one tuple or by currying.

Type annotations are parsed by `type_expression` into the type
representation: `TSint`, `TBool`, `TTuple`, `TFun` (right associative, so
`sint -> sint -> sint` is a function returning a function), `TList` and the
other containers.

### Type checking

`d0exp_typecheck` returns the type of an expression or raises
`TypeCheckError`. It works by unification:

- `_TypeSolver.fresh()` makes a new unknown, a `TMeta` with a number.
- `unify(left, right, where)` makes two types equal. If one is an unknown it
  is bound to the other, after an occurs check that rejects infinite types.
  If both are functions, tuples or the same container, their parts are
  unified. Anything else is an error: `"{where}: expected {left}, got
  {right}"`.
- `check(expr, env, expected)` walks the tree. `env` maps each variable in
  scope to its type.

The rule for each node:

| Node | Rule |
| --- | --- |
| Literal | `sint` or `bool` |
| Variable | Its type in `env`. Not there: `unbound variable 'x'` |
| `lam` | The parameter gets its annotation or a fresh unknown. The body is checked with the parameter in scope. Result: `parameter -> body` |
| `fix` | Like `lam`, but the function's own name is also in scope, at type `parameter -> result`, so it can call itself |
| Application | Check the function and the argument, make a fresh unknown `r` and unify the function's type with `argument -> r`. Result: `r` |
| `if` | The condition unifies with `bool`. The two branches unify with each other |
| `let` | Each declaration is checked in turn and added to the scope of the next |
| Arithmetic | Both operands unify with `sint`. Result `sint`, or `bool` for a comparison |

Polymorphism is explicit: a declaration such as `id[T] : T -> T = ...` names
its type parameters, the checker generalizes over them, and each use gets
fresh unknowns (`instantiate`).

**How errors are reported.** A syntax error carries a message, a line and a
column. A type error carries a message. The worker (`Assig07/worker.py`,
`execute`) turns them into JSON-RPC errors `-32010` and `-32011` with the
message in `data.diagnostic`. Because parsing and type checking always run
first, a program that fails either is never evaluated.

### Evaluation

`d0exp_evaluate(dexp, denv)` is a closure-based, call-by-value interpreter.

- **Values** are dataclasses whose names start with `D0V`: `D0Vint`,
  `D0Vbtf`, `D0Vtupl`, the containers and two kinds of function value.
- **Functions** are closures. Evaluating a `lam` does not run its body. It
  returns `D0Vlam(denv, lam)`: the expression together with the environment
  it was created in. `D0Vfix` is the same for `fix`.
- **Environments** are immutable linked lists: `ENVcns(name, value, rest)`
  ending in `ENVnil()`. Binding a variable makes a new cell in front and
  never changes the old list, so a closure's captured environment stays
  what it was.
- **Lookup** (`d0env_search`) walks the list from the front, so the innermost
  binding of a name wins. That gives lexical scoping.
- **Strategy:** call by value, left to right. An application evaluates the
  function, then the argument, then calls `_d0val_apply`. A `let` evaluates
  the bound expression before the body. Only `if` is lazy in its branches.

Application is where closures pay off:

```python
def _d0val_apply(dfun, darg):
    if isinstance(dfun, D0Vlam):
        lam = dfun.arg2
        return d0exp_evaluate(lam.arg2, ENVcns(lam.arg1, darg, dfun.arg1))
    if isinstance(dfun, D0Vfix):
        fix = dfun.arg2
        env1 = ENVcns(fix.arg1, dfun, dfun.arg1)             # the function sees itself
        return d0exp_evaluate(fix.arg3, ENVcns(fix.arg2, darg, env1))
```

The body runs in the closure's own environment, extended with the argument,
and not in the caller's. For `fix` the function value is bound to its own
name first, which is how recursion works without any mutation.

The evaluator still checks the shape of values as it goes and raises
`TypeError` on a mismatch. A well-typed program never triggers those checks.
What it can still do is fail at run time in ways types do not rule out:
division by zero, an index out of range or recursion deeper than Python
allows. The worker reports those as `-32013`.

### Compilation

`d0exp_compile` and `d0exp_compile_js` translate an expression into a
complete Python or JavaScript program. One compiler class serves both
targets. It lowers the tree to a small instruction form first:

| Instruction | Meaning |
| --- | --- |
| `_PyAssign(target, value)` | `target = value` |
| `_PyDef(name, argument, body, result)` | A nested function that runs `body` and returns `result` |
| `_PyIf(test, result, then…, else…)` | A conditional that stores either branch's value in `result` |

`compile(exp, env)` returns the instructions to run and the name of the
variable that then holds the value. Every intermediate result gets its own
variable (`_v1`, `_v2` and so on), so the evaluation order is visible in the
output. `env` maps LAMBDA names to those variables. `lam` and `fix` become
nested functions, and the target language's own closures capture what they
need. Two small emitters then print the instructions, one with Python's
indentation and one with JavaScript's braces and `let`. A fixed runtime of
helper functions for lists, arrays, options and streams is placed in front.

### One program, traced

Source:

```text
(lam (x: sint) => x * x)(12)
```

**Tokens** (kind, text):

```text
( lam ( name:x : name:sint ) => name:x * name:x ) ( int:12 ) EOF
```

**Expression tree:**

```python
D0Eapp(
    arg1=D0Elam(arg1='x',
                arg2=D0Eop2(name='*', arg1=D0Evar('x'), arg2=D0Evar('x')),
                ann=TSint()),
    arg2=D0Eint(12))
```

**Type checking:**

1. `check(D0Eapp)` first checks the function.
2. `check(D0Elam)`: the parameter `x` is annotated `sint`. The body is
   checked with `{x: sint}`.
3. `check(D0Eop2 '*')`: both operands are `x`, found in the environment as
   `sint`. Each unifies with `sint`. The result is `sint`.
4. So the `lam` has type `TFun(TSint(), TSint())`, printed `sint -> sint`.
5. The argument `12` has type `sint`.
6. A fresh unknown `?0` is made and `sint -> sint` is unified with
   `sint -> ?0`. That binds `?0` to `sint`.
7. The type of the whole program is `TSint()`, printed `sint`.

**Evaluation**, starting in the empty environment `ENVnil()`:

1. `D0Eapp`: evaluate the function. A `lam` evaluates to the closure
   `D0Vlam(ENVnil(), lam)`.
2. Evaluate the argument: `D0Vint(12)`.
3. `_d0val_apply`: evaluate the body `x * x` in
   `ENVcns('x', D0Vint(12), ENVnil())`.
4. `D0Eop2 '*'`: each `D0Evar('x')` is looked up and gives `D0Vint(12)`. The
   result is `D0Vint(144)`.

`d0val_format` prints it as `144`, and the service answers:

```json
{"jsonrpc": "2.0", "result": {"type": "sint", "value": "144"}, "id": 1}
```

The studio shows `144 : sint`.

**Compiled to Python** (after the runtime helpers):

```python
def _lambda_main():
    def _v1(_a1):
        _v2 = (_a1 * _a1)
        return _v2
    _v3 = 12
    _v4 = _v1(_v3)
    return _v4

_lambda_result = _lambda_main()
```

**Compiled to JavaScript:**

```javascript
function _lambda_main() {
  function _v1(_a1) {
    let _v2 = (_a1 * _a1);
    return _v2;
  }
  let _v3 = 12;
  let _v4 = _v1(_v3);
  return _v4;
}
const _lambda_result = _lambda_main();
```

The same shape appears in both: the `lam` became `_v1`, its parameter `_a1`,
the literal `_v3` and the application `_v4`.

**The same program with one mistake,** `(lam (x: sint) => x)(true)`: parsing
succeeds. In step 6 the checker unifies `sint -> sint` with `bool -> ?0`,
which requires `sint = bool`, and raises `function application: expected
sint, got bool`. Nothing is evaluated. The studio's status line shows `Type
error` and `-32011`.

### How the JSON-RPC service connects the studio to LAMBDA3

1. `lambda3.js` posts `{"jsonrpc": "2.0", "method": "lambda.interpret",
   "params": {"source": "..."}, "id": n}` to `/rpc`.
2. `rpc_gate.py` counts the call against the caller's allowance and picks the
   guest or the user instance of the service.
3. `Assig07/rpc.py` validates the envelope: valid JSON, version `2.0`, a
   known method, an acceptable `id`. Failures are the standard codes `-32700`,
   `-32600` and `-32601`.
4. `Assig07/service.py` validates the parameters: `source` must be a string
   within the byte limit and `target` must be `python` or `javascript`.
   Failure is `-32602`.
5. `Assig07/worker.py` starts a fresh process that imports LAMBDA3, parses
   and type-checks, then evaluates, formats the type or compiles. The parent
   waits up to the deadline, then terminates the worker and answers `-32012`.
   So an endless loop costs one process for at most the deadline and never
   blocks the server.
6. The result, or the language error with its diagnostic, goes back as the
   JSON-RPC answer. A worker that dies for an unexplained reason is `-32603`
   with an incident number, and the details go to the server log only.

| Method | Runs | Result |
| --- | --- | --- |
| `lambda.typecheck` | parse, type-check | `{"type": "sint"}` |
| `lambda.interpret` | parse, type-check, evaluate | `{"type": "sint", "value": "144"}` |
| `lambda.compile` | parse, type-check, compile | `{"target": "python", "code": "..."}` |

### Tests for LAMBDA3 and its service

The 114 tests in `Assig07/tests/` run against the real interpreter:

- `test_methods.py`: representative programs through each method, including
  recursion, closures, tuples and both compile targets.
- `test_language_errors.py`: syntax errors with their line and column, type
  errors, division by zero and programs nested too deeply to parse or check.
- `test_failures.py`: a slow program stopped at the deadline, a worker that
  hangs and a worker that crashes.
- `test_params.py`, `test_envelope.py`, `test_batches.py`, `test_transport.py`:
  every way a request can be malformed.
- `test_examples.py`: every example in `RPC.md` is replayed and compared.

The browser run adds the studio's side: check C4 runs a saved collection in
which one case expects a value, one expects a syntax error and one expects a
type error, and G5 shows a type error, a syntax error and a runtime error
each with its code in the status line.

## 5. Integration, evidence and limitations

### How saved cases reach LAMBDA3

1. The page loads the collection from the REST API.
2. `runner.js` freezes every case: its ID, name, source and expectation
   (`snapshotCases`). The copies are deep and frozen.
3. The cases are sent to `lambda3.interpret` one at a time, in order.
4. Each outcome is compared with the frozen expectation (`matches`). A value
   expectation matches only a successful run with exactly that formatted
   value. `syntax` and `type` match only that LAMBDA3 error. A timeout, a
   runtime error or an unreachable service never matches.
5. Each result is stored with the snapshot it ran. Editing a case during the
   run cannot change what a result says it ran, and the page marks a result
   whose case has since been edited or deleted. One failing case does not
   stop the rest.

Tests: `tests/js/runner.test.mjs` and browser checks C4, C5, C6 and V2.

### Why the database does not execute LAMBDA

The REST service stores source and expectations as opaque text. It never
parses or runs them. Three reasons:

- **Safety.** Saving a program must not be able to run an endless loop inside
  the process that holds the database lock.
- **A clear boundary.** Execution has its own service with its own limits: a
  separate process for each call, a deadline and a size limit. The database
  has none of those and needs none.
- **Honest results.** A result always comes from the real LAMBDA3 at the
  moment of the run. Nothing stored can drift from what the interpreter does.

Evidence: `RpcMountTests` in `test_site.py` shows `/rpc` is the unchanged
Assign07 application, and no module under `service.py` or `store.py` imports
LAMBDA3.

### Test strategy and evidence

Four layers, from narrow to wide:

| Layer | Tool | What it shows |
| --- | --- | --- |
| Rules without a server | `unittest` on `auth/`, `service.py`, `validation.py`, `pagination.py` | Each rule in isolation, with a fake clock where time matters |
| HTTP | Flask's test client | Status codes, headers, cookies and bodies, each validated against `api.schema.json` |
| Real processes and files | The server started as the README starts it, real SQLite files, `SIGKILL` | Restart, crash safety, backup and restore, the lock |
| A real browser | Headless Chrome driven through the pages | The whole flow as a user meets it, with the real password check and the real LAMBDA3 |

**Checks that were run, with results** (2026-12-13, and 2026-12-08 for the public deployment, `TESTING.md`):

| Suite | Result |
| --- | --- |
| Python, 647 tests | 646 pass. 1 skipped: it needs `Assign09.md`, which is not in this folder |
| Page scripts, 61 tests | All pass |
| Browser demonstration, 37 checks | All pass, against the production server |
| Public deployment through a tunnel | Every check the bonus lists passed through the public address, and the site was used from a phone on a cellular network |

**Representative tests and what each one shows:**

| Area | Test | What it demonstrates |
| --- | --- | --- |
| Authentication | `SignInTests` | A wrong password and an unknown username are indistinguishable |
| Authentication | `FailClosedTests` | A corrupt stored verifier refuses sign-in and never reaches the hashing library |
| Sessions | `SessionRotationTests` | An identifier set before sign-in is not the one in use after it |
| CSRF | `ForgeryTests` | A request with a valid session but no token, a wrong token or a foreign origin changes nothing |
| Authorization | `CrossAccountRecordTests` | Another account's record is `404` for read, update and delete |
| API | `SameRevisionRaceTests` | Of two updates with the same revision exactly one succeeds |
| Persistence | `KilledBeforeCommitTests` | A writer killed before its commit leaves the previous state whole |
| Recovery | `RestoreTests` | A backup that fails its checksum is refused and live data is untouched |
| LAMBDA3 | `TimeoutTests` | A slow program is stopped at the deadline and reported as `-32012` |
| Integration | Browser E2 to E4 | After a restart the save is refused, the text stays, the user signs in again and the save succeeds |

**Testing the tests.** Safeguards were removed one at a time from a scratch
copy to see whether the tests notice. This found two real gaps, both in the
tests and not in the code, and each got a test. It also exposed a mistake of
method: the first runs for two areas were made in a copy where one test
already failed, so every break looked noticed. They were run again against a
copy that passes. `TESTING.md` gives the numbers before and after.

**What was not run, or not tested:**

- No test cuts the power. The crash tests kill the process, which proves
  atomicity. Surviving a power failure also depends on `synchronous=FULL` and
  `fullfsync`, which are set and checked but not exercised.
- The sensitivity checks were not repeated after later changes, and none was
  made for the allowances at `/rpc`. Those have ordinary tests only.
- From the phone, the cross-account lookup, the CSRF refusals and the restart
  were not repeated. They were checked through the public address from the
  host machine.
- Only Google Chrome was used. There is no load test.

### Limitations

- **No password reset, no account recovery, no email and no second factor.**
  A forgotten password means the account's data can only be removed by an
  operator.
- **Sessions do not survive a restart.** This was chosen, and is stated in
  the pages and the documents.
- **One process on one machine.** The throttle counters are in memory, so a
  restart clears them, and the limits bound one caller and not many.
- **Local HTTP is plain HTTP.** It is accepted only on a loopback address.
- **Backups are manual.** Nothing schedules them.
- **The public address is temporary.** It comes from a quick tunnel and
  changes whenever the tunnel restarts.

### What could go wrong if a control were missing

| Missing control | Consequence |
| --- | --- |
| Hashing | A stolen database or backup would hand over every password |
| Session rotation at sign-in | An attacker who planted a cookie before sign-in would share the session after it |
| CSRF token and Origin check | A hostile page could act for a user on any browser that sends cookies cross-site |
| `owner_id` in a store query | Any signed-in user could read or delete records by ID |
| The transaction around a case change | A crash could leave a collection with half its cases |
| Answering only after `COMMIT` | The page would show "Saved" for work that a crash then loses |
| The worker's deadline | One endless loop would hold a server thread forever |
| Type checking before evaluation | Ill-typed programs would fail somewhere inside the evaluator with a Python error instead of a clear message |

### The improvement I would make next

Scheduled, off-machine backups with a tested restore drill. The data is now
the valuable part of the system, the backup and restore commands exist and
are tested, but they run only when someone remembers. A daily `dbtool backup`
copied to another disk, with a weekly automatic restore into a scratch file
and a `dbtool check` on it, would turn "we can recover" from something shown
once into something shown every week. It is also the one improvement that
does not depend on adding accounts features the assignment rules out.
