# LAMBDA-studio with accounts and durable storage (Assign10)

LAMBDA-studio is a small web application for writing typed LAMBDA programs,
running them and keeping them. This version adds what Assignment 10 asks
for:

- **Accounts kept by the application itself.** A user registers with a
  username and a password. The server stores an Argon2id verifier, checks the
  password at sign-in and keeps the session. No outside sign-in service is
  involved.
- **Per-user data.** Every saved program, test collection and test case
  belongs to the account that created it. The server decides the owner from
  the session. Nobody can list, read, change, delete or detect another
  account's records.
- **Durable storage.** Accounts and records are in a SQLite database that
  survives a restart or a crash, with commands to back it up, restore it and
  check it.

Everything runs in one Python process on one origin: the pages, the REST API
at `/api/v1` and the LAMBDA3 service from Assign07 at `POST /rpc`.

| Document | What it holds |
| --- | --- |
| `README.md` | Setup, policy, configuration, commands, recovery (this file) |
| [`API.md`](API.md), [`openapi.yaml`](openapi.yaml), [`api.schema.json`](api.schema.json) | The REST contract |
| [`Assig07/RPC.md`](Assig07/RPC.md) | The LAMBDA3 JSON-RPC contract at `/rpc` |
| [`DESIGN.md`](DESIGN.md) | Requirements, architecture diagram, decisions |
| [`TESTING.md`](TESTING.md) | Requirements mapped to tests, with observed results |
| [`EXPLANATION.md`](EXPLANATION.md) | The project explanation report: how it works and why, with evidence |
| `LAMBDA-studio-slides.pptx` | The slides for the recorded presentation, with speaker notes |
| [Recorded presentation](https://youtu.be/SJ58zBMvuBA) | The video walkthrough of the project |
| [`AI-TRANSCRIPT.md`](AI-TRANSCRIPT.md) | How AI assistance was used and how its work was reviewed |

## Contents

- [Requirements](#requirements)
- [Setup](#setup)
- [Starting the application](#starting-the-application)
- [Using the studio](#using-the-studio)
- [Accounts](#accounts)
- [Sessions and browser security](#sessions-and-browser-security)
- [Guests and signed-in users](#guests-and-signed-in-users)
- [The database](#the-database)
- [Backup and recovery](#backup-and-recovery)
- [Public deployment](#public-deployment)
- [Running the tests](#running-the-tests)
- [Limits](#limits)
- [Files](#files)
- [Troubleshooting](#troubleshooting)

## Requirements

- **Python 3.12 or later.** Developed with Python 3.14.10 and last tested
  with 3.14.11 on macOS (Apple M1 Pro).
- The packages in `requirements.txt`: Flask 3.1.3 (the HTTP framework),
  waitress 3.0.2 (the HTTP server), argon2-cffi 25.1.0 (password hashing),
  and jsonschema 4.26.0 (tests only).
  The file pins every transitive dependency as installed and tested.
- **The course repository layout.** The LAMBDA3 interpreter is used in place
  from `assigns/07/LAMBDA3`, so `MySolution/` must stay at
  `assigns/10/MySolution`. Our Assign07 service code is included here in
  `Assig07/`.
- For the page tests only: Node.js 20 or later. For the browser
  demonstration only: Google Chrome. Neither is needed to run the
  application.

## Setup

All commands are run from `assigns/10/`.

```sh
python3 -m venv MySolution/.venv
MySolution/.venv/bin/python -m pip install -r MySolution/requirements.txt
```

Nothing else is installed or configured. The database is created on first
start.

## Starting the application

```sh
MySolution/.venv/bin/python -m MySolution
```

Then open <http://127.0.0.1:8010/>. Stop it with Ctrl-C.

| URL | What is there |
| --- | --- |
| `http://127.0.0.1:8010/` (also `/signin`) | The sign-in portal: sign in, or continue as a guest |
| `http://127.0.0.1:8010/register` | Create an account |
| `http://127.0.0.1:8010/workspace` | The studio |
| `http://127.0.0.1:8010/api/v1/...` | The REST API (`API.md`) |
| `http://127.0.0.1:8010/api/v1/health` | Health check |
| `http://127.0.0.1:8010/rpc` | The LAMBDA3 JSON-RPC service (`Assig07/RPC.md`) |

### Options and environment

| Option | Default | Meaning |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Interface to bind |
| `--port` | `8010` | TCP port |
| `--db PATH` | `$LAMBDA_STUDIO_DB`, else `MySolution/instance/studio.sqlite3` | The database file |
| `--origin URL` | `http://HOST:PORT` | The site's exact public origin. Required, and must be `https://`, unless the site is local-only |
| `--client-address-header NAME` | none | The header in which a trusted reverse proxy passes the visitor's address, for the limits per address |
| `--max-accounts N` | `100` | How many accounts may exist. Registration is refused beyond it |
| `--look sage` | `sage` | The stylesheet the pages wear, from `studio/looks/`. `sage` is the only one shipped |
| `--deadline SECONDS` | `2.0` | Time allowed for one LAMBDA3 call of a signed-in user |
| `--max-source-bytes N` | `65536` | Largest LAMBDA3 source of a signed-in user |

The only environment variable is `LAMBDA_STUDIO_DB`, the database path for
the server and for the database commands. **There are no secrets to
configure**: the application has no signing key, no API key and no password
of its own. Session identifiers and CSRF tokens are random values made at
run time and kept in memory.

**Local-only by default.** Without `--origin` the server must listen on a
loopback address and accepts requests only from `http://127.0.0.1:PORT` and
`http://localhost:PORT`. This is the one configuration in which the session
cookie is sent without `Secure`, because the browser and the server are the
same machine. Any other configuration must name an `https://` origin, and
the cookies are then `Secure` and `__Host-` prefixed. The server refuses to
start otherwise:

```console
$ MySolution/.venv/bin/python -m MySolution --host 0.0.0.0
python -m MySolution: error: serving on 0.0.0.0 is not local-only: name the site's https:// origin
```

One server runs on a database at a time. A second one on the same file
stops with "Not started". The server is waitress, a production WSGI server.
Flask's development server and its debugger are not used. Each request is
logged as one line with its method, path and status and nothing else.

## Using the studio

1. **Open the portal** at `/`. Choose "Create one" to register, sign in or
   "Continue as guest".
2. **Register** with a username and a password of at least 15 characters.
   The page answers the same whether or not the name was free (see
   [Accounts](#accounts)), so sign in next to find out.
3. **Write a program** in the Source pane, for example:

   ```text
   let fact : sint -> sint = fix fact(n: sint): sint => if n <= 1 then 1 else n * fact(n - 1) in fact(6) end
   ```

   Under the panes, "New to LAMBDA3? Examples to copy into Source" opens five
   short programs with what each one does. Four evaluate and one is a
   deliberate type error. Click an example to select it, then copy and paste
   it into Source.

4. **Run it** with the buttons at the right: Evaluate (`720 : sint`),
   Type-check (`sint`), Emit Python or Emit JavaScript. The answer appears
   in the output pane beside the source. A long answer, such as emitted
   Python, scrolls inside that pane and makes nothing taller. The Programs
   tab is laid out to fit the window, so the page itself does not scroll
   there: the editor grows and shrinks with the window and a long list of
   saved programs scrolls inside the rail. A window under 901 by 720 pixels
   goes back to an ordinary scrolling page. The status line
   under both names the outcome and LAMBDA3's error code, such as
   `Type error` and `-32011`.
5. **Save it** with a name (at the top of the left rail). It appears in the
   list of saved programs. "Unsaved changes" is shown until an edit is saved.
6. **Test collections** (second tab): create a collection, add cases with an
   expected value or an expected error (syntax or type) and choose "Run all
   cases". Each case is sent to LAMBDA3 and marked PASS or FAIL.
7. **Conflicts.** If the program was changed elsewhere since it was opened,
   Save is refused, the server's copy is not overwritten and your text
   stays. "Reload server copy" loads the newer one and keeps yours below it.
8. **When the session ends** (10 minutes idle, or a restart), the next save
   is refused, everything typed stays on the page and a dialog asks the same
   account to sign in again. After that, save again.
9. **Change password** and **Sign out** are in the header. Signing out
   returns to the portal.

The end-to-end demonstration the assignment describes is automated:
`tests/browser/studio_flows.mjs` drives a real browser through all of the
above against the real password check and the real LAMBDA3
([Running the tests](#running-the-tests)).

## Accounts

| Rule | Value |
| --- | --- |
| Username | 3 to 32 characters: letters, digits, `_`, `-`, starting with a letter or digit. `Alice` and `alice` are the same account |
| Password length | 15 to 256 characters, every character counted, spaces included |
| Password composition | No rule. No required digits, capitals or symbols |
| Normalization | Unicode NFC, before hashing and before checking |
| Blocklist | About 300 common passwords in `auth/password_blocklist.txt`, plus passwords built only from the username and the words `lambda`, `studio` and `cs413`, one short pattern repeated and plain runs such as `abcdefghijklmnop` |
| Stored | An Argon2id verifier only. Never the password |
| Accounts | At most 100 |

**Password hashing.** Argon2id from the maintained `argon2-cffi` library,
with 64 MiB of memory, 3 passes and 1 lane. Measured on the development
machine (Apple M1 Pro, 16 GB):

| Memory | Passes | One hash |
| --- | --- | --- |
| 19 MiB | 2 | 17 ms (OWASP's minimum) |
| 46 MiB | 1 | 22 ms |
| 64 MiB | 2 | 65 ms |
| **64 MiB** | **3** | **96 ms (chosen)** |
| 128 MiB | 3 | 208 ms |
| 256 MiB | 3 | 433 ms |

The chosen setting is well above the minimum, costs a signing-in user a
tenth of a second and leaves room: with at most a few sign-ins in flight,
memory stays in the hundreds of megabytes. A verifier made with other
parameters is replaced at the next successful sign-in. The server refuses to
use a work factor below 19 MiB and 2 passes.

**Why registration does not say whether a name is taken.** It answers the
same either way, after the same work, so the page cannot be used to list who
has an account. A wrong password and an unknown username likewise get one
answer: "The username or password is incorrect."

**Throttling.** Five failed sign-ins for one account from one address lock
that pair for up to 15 minutes. The account's owner at another address is
not locked out, and refused attempts are not counted, so the lock cannot be
extended by hammering. The full table is in `API.md` §11.

**What this account system does not do.** It is a classroom account system,
not a production identity service:

- No email address and no email verification. Anyone can register any free
  username.
- **No password reset and no account recovery.** A forgotten password means
  the account's data can no longer be reached by its user.
- No multi-factor sign-in.
- No self-service account deletion or export.
- Sessions do not survive a restart.

**Deleting an account, and data retention.** Records are kept until their
owner deletes them. Nothing expires. An operator removes an account, with
every program, collection and case it owns, in one statement. Stop the
server first, and take a backup:

```sh
MySolution/.venv/bin/python -m MySolution.dbtool backup
sqlite3 MySolution/instance/studio.sqlite3 \
  "PRAGMA foreign_keys = ON; DELETE FROM accounts WHERE username_key = 'alice';"
```

`username_key` is the username in lower case. The same statement is how a
forgotten account is removed so that its name can be registered again.

## Sessions and browser security

| Property | Value |
| --- | --- |
| Session identifier | 256 random bits (`secrets.token_urlsafe`). The server keeps only its SHA-256 digest, in memory |
| Cookie | `lambda_studio_session`: `HttpOnly`, `SameSite=Strict`, `Path=/`, no `Domain`, `Max-Age=600`. Over HTTPS also `Secure`, and named `__Host-lambda_studio_session` |
| Idle lifetime | 10 minutes without a request |
| Absolute lifetime | 12 hours after sign-in |
| Rotation | A new session at every sign-in and every password change |
| Sign-out | Ends the session on the server and clears the cookie |
| Password change | Ends every session of the account |
| Restart | **Ends every session.** Sessions are kept in memory by choice. Saved data is unaffected |
| Sessions per account | At most 10. One more ends the oldest |

- **CSRF.** Every request that changes something must carry an `Origin`
  equal to the site's and an `X-CSRF-Token` header with the caller's current
  token. Tokens are issued by `GET /api/v1/auth/csrf`, kept by the page in a
  script variable only and replaced at sign-in and password change.
- **The scripts never read a cookie and never use browser storage.** The
  session identifier is not in any URL, response body or log.
- **A strict Content Security Policy** allows only this site's own scripts,
  styles and fonts and no inline script.
- **The logs** name accounts by ID and never contain a password, a session
  identifier, a token or a verifier.

## Guests and signed-in users

Running a program needs no account. Saving does.

| | Guest | Signed-in user |
| --- | --- | --- |
| Evaluate, Type-check, Emit Python, Emit JavaScript | Yes | Yes |
| Runs | 30 a minute, counted per network address | 120 a minute, counted per account |
| One run | Up to 1 second and 16 KB of source | Up to 2 seconds and 64 KB |
| Saved programs | None | Up to 500 |
| Test collections | None | Up to 100, of up to 100 cases each |
| Saved text | None | Up to 10 MB |

The LAMBDA3 service at `/rpc` stays public, as the assignment specifies, and
has no access to accounts or saved records. The site only applies these
allowances in front of it (`rpc_gate.py`, `API.md` §13).

## The database

- **Location:** `MySolution/instance/studio.sqlite3` by default, or `--db`
  or `$LAMBDA_STUDIO_DB`. Beside it SQLite keeps `-wal` and `-shm` files
  while the server runs, and the server keeps a `.lock` file.
- **Private:** the file is created with mode `0600` in a folder of mode
  `0700`. It holds password verifiers. It is ignored by git and must not be
  submitted or shared.
- **Durability settings:** write-ahead log, `synchronous=FULL` and
  `fullfsync`, so a commit is on the disk before the request is answered. A
  commit takes about 4 ms on the development machine. Foreign keys are
  enforced, and tables are `STRICT`.
- **Schema:** four tables (`accounts`, `programs`, `collections`, `cases`),
  created and changed by numbered migrations in `schema.py`, applied on
  start and by `dbtool init`. The version is stored in the file
  (`PRAGMA user_version`). A file from a newer version of the application is
  refused, not guessed at.
- **What is stored:** accounts with their verifiers, and each account's
  programs, collections and ordered cases, with revisions and timestamps.
- **What is not:** sessions, CSRF tokens, sign-in counters and list
  cursors. They live in memory.

**After a restart or a crash:** start the application again. SQLite recovers
by itself. Every change that was answered with success is there, and a
change that was interrupted is absent as a whole, never partly applied.
Everyone signs in again.

## Backup and recovery

All four commands take `--db PATH` and otherwise use the default database.

```sh
MySolution/.venv/bin/python -m MySolution.dbtool init      # create or migrate the database
MySolution/.venv/bin/python -m MySolution.dbtool check     # examine it, change nothing
MySolution/.venv/bin/python -m MySolution.dbtool backup    # copy it into backups/
MySolution/.venv/bin/python -m MySolution.dbtool restore --from MySolution/instance/backups/studio-<time>.sqlite3
```

- **`backup`** can run while the server is running. It copies the live
  database with SQLite's online backup, checks the copy and writes
  `backups/studio-<UTC time>.sqlite3` with a `.sha256` file beside it. A copy
  that fails its check is discarded. `--to DIRECTORY` puts it elsewhere.
- **`check`** reports the schema version, the number of accounts and
  records and any problem found by SQLite's integrity and foreign-key
  checks. It exits with status 1 if there is one.
- **`restore`** needs the server to be stopped: it takes the same lock, and
  refuses while a server holds it. It verifies the backup's checksum, checks
  the copy and only then replaces the database. The replaced file is kept
  beside it as `studio.sqlite3.replaced-<UTC time>`, so a mistaken restore
  can be undone. A backup without its `.sha256` file is refused unless
  `--allow-unverified` is given.
- **Backups are as private as the database.** They hold password verifiers.
  They are written with mode `0600`, ignored by git and must not be put
  anywhere public. They hold no session material, because sessions are not
  in the database.

**Recovering from a damaged or lost database:**

1. Stop the server.
2. `dbtool check` to see what is wrong.
3. `dbtool restore --from <the newest good backup>`.
4. `dbtool check` again, then start the server. Users sign in again.

Changes made after that backup are lost. Take backups as often as that loss
would matter. Nothing schedules them automatically.

## Public deployment

The application can be put on the internet through a Cloudflare Tunnel. The
application itself keeps listening on the loopback address only. The tunnel
is the one way in, and Cloudflare provides the HTTPS.

**Public URL:** <https://biotechnology-faced-expanding-improvements.trycloudflare.com>               
(started on 2026-12-13). The address comes from a quick tunnel. It works only
while the tunnel that gave it is running and it changes if the tunnel
restarts.

How the public site is started (`ADDRESS` is the `https://` address the
tunnel gives):

```sh
cloudflared tunnel --url http://127.0.0.1:8010          # prints the public https:// address
MySolution/.venv/bin/python -m MySolution \
    --origin https://ADDRESS \
    --client-address-header CF-Connecting-IP \
    --max-accounts 25
```

What changes when `--origin` is an `https://` address, with no other
configuration:

- The session cookie is `Secure` and named `__Host-lambda_studio_session`.
  The anonymous CSRF cookie likewise.
- Only that exact origin is accepted on requests that change something.
- Every answer carries `Strict-Transport-Security`.
- `--client-address-header CF-Connecting-IP` makes the limits per network
  address count each visitor, not the tunnel. It must be set only behind the
  tunnel, which overwrites that header. A server reachable directly would let
  a visitor forge it.

The password check, the sessions, the CSRF checks, the throttling and the
ownership rules are the same code as locally. Nothing is switched off.

- **Who may register:** anyone who has the address, up to `--max-accounts`.
  There is no email check, so use a password made for this site alone.
- **The database** stays on this machine's disk, at the path of
  [The database](#the-database), and survives restarts of the application and
  of the tunnel. Back it up with `dbtool backup` before and after the review
  window.
- **Availability:** the site is up while this machine is on, awake and
  online and both commands are running. It is one process on one laptop.
- **No secrets are deployed.** There is no key or password in the source,
  the pages, the URL or the logs. Backups hold password verifiers and are
  never published.

## Running the tests

From `assigns/10/`:

```sh
# Python: HTTP, authentication, persistence, crash recovery (about 50 seconds)
MySolution/.venv/bin/python -B -m unittest discover -s MySolution -t .

# The page's scripts (Node.js)
node --test MySolution/tests/js/

# The end-to-end demonstration in a real browser (Google Chrome, about 100 seconds)
node MySolution/tests/browser/studio_flows.mjs
```

The tests never touch the default database. Each uses its own temporary
file, account names and free port. Some tests use two test-only helpers,
named as such in the code: a tiny Argon2 work factor
(`TEST_ONLY_VERIFIERS`), so that hundreds of sign-ins stay fast, and, in the
library tests carried over from Assign09, a hook that stands in for a signed-in
account (`authenticate_as_test_account`). The authentication tests, the
restart and crash tests and the browser demonstration use neither a
stand-in account nor a mocked LAMBDA3. `TESTING.md` says which is which and
records the results.

## Limits

| Limit | Value |
| --- | --- |
| Accounts | 100 |
| Programs per account | 500 |
| Collections per account | 100 |
| Cases per collection | 100 |
| Saved text per account | 10 MiB |
| Program or case source | 65,536 bytes |
| Name | 100 characters |
| Description | 1,000 characters |
| Request body | 1 MiB |
| Page size of a list | 1 to 100, default 50 |
| Open list snapshots per account | 100, each ending 600 seconds after its last use |
| Sessions per account | 10 |

Every capacity is counted per account, except the number of accounts. The
exact rules and error answers are in `API.md` §4.

## Files

| Path | Contents |
| --- | --- |
| `__main__.py` | `python -m MySolution`: options, the database lock, the server |
| `app.py`, `transport.py`, `errors.py`, `validation.py`, `limits.py`, `models.py` | The Flask application and the library routes |
| `auth_routes.py` | The authentication routes and the cookies |
| `auth/` | The authentication layer: `passwords.py`, `policy.py`, `sessions.py`, `csrf.py`, `throttle.py`, `tokens.py`, `service.py`, and the blocklist |
| `service.py`, `pagination.py` | The library rules for one account, and list snapshots |
| `store.py`, `schema.py` | The SQLite store and its migrations |
| `dbtool.py` | `init`, `check`, `backup`, `restore` |
| `rpc_gate.py` | The allowances of guests and users in front of `/rpc` |
| `Assig07/` | The LAMBDA3 JSON-RPC service from Assign07, unchanged, with `RPC.md` |
| `studio/` | The pages, their scripts (`js/`), the looks (`looks/`) and the fonts (`fonts/`, Roboto and Roboto Mono under the Apache License 2.0) |
| `tests/` | Python tests, `js/` page-script tests and `browser/` the end-to-end demonstration |

## Troubleshooting

- **"Not started: ... is in use".** Another server is running on the same
  database. Stop it, or pass another `--db`.
- **Signed out unexpectedly.** Sessions end after 10 minutes without a
  request and whenever the application restarts. Sign in again. What was
  typed stays on the page.
- **"Too many attempts".** Wait the time shown. Restarting the application
  also clears the counters, which live in memory.
- **A forgotten password.** It cannot be recovered. See
  [Deleting an account](#accounts).
- **LAMBDA3: unavailable** in the status strip. The interpreter is expected
  at `assigns/07/LAMBDA3`. Keep `MySolution/` inside `assigns/10/` of the
  course repository.
- **Port 8010 is taken.** Start with `--port` and another number.
