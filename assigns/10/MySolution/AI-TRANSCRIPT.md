# AI Transcript

## Tools used

Claude Code (Opus 5.5)

| Stage | What was built | Check after the stage | Commit |
| --- | --- | --- | --- |
| 1. One app | The Assign09 REST API and the unchanged Assign07 LAMBDA3 service in one Flask app on one origin | The Assign09 tests and the 114 Assign07 tests pass against the merged app | `49033d0` |
| 2. Durable store | A SQLite store, the schema and owner scoping in every query | Store and HTTP tests. 15 deliberate breaks, all noticed after one test was added | `7095f29` |
| 3. Accounts | Registration, Argon2id verifiers, sessions, CSRF tokens, Origin checks and throttling | Authentication tests with a fake clock. 47 deliberate breaks, all noticed after one test was added | `d3dc325` |
| 4. Studio | The sign-in portal, the studio pages, guest mode, recovery after a session ends and the allowances in front of `/rpc` | Page-script tests and a headless-Chrome run against the real server, the real password check and the real LAMBDA3 | `8fe5cc9` |
| 5. Recovery and look | `dbtool` (init, check, backup, restore), a process lock, crash tests that kill a real writer, then the sage look | 18 deliberate breaks in backup and recovery, all noticed. Contrast computed for every text and background pair | `58e9373` |
| 6. Documents | `README.md`, `API.md`, `openapi.yaml`, `DESIGN.md` and `TESTING.md` | Tests tie the documents to the code: every example in `API.md` validates and `openapi.yaml` names exactly the served routes | `809bcfe` |
| 7. Deployment | A production server (waitress), HSTS and a Cloudflare quick tunnel | 9 of 9 bonus checks through the public address. I also used the site from my phone on a cellular network | `921695e` |
| 8. Explanation | `EXPLANATION.md`  |  Decisions and Reasonings | this commit |
| 9. Last day | Example programs on the page, a Programs tab that fits the window and one look instead of two | 647 Python tests, 61 page-script tests and 37 browser checks. The browser run resizes the window and measures the layout | `1e49b45`, `58b1ef8` |
| 10. Presentation | Private recording notes that answer each point of the assignment, and a script for the live demonstration | The demonstration's server-side steps were rehearsed against a throwaway database. I recorded and edited the video myself | none |

## Proposals

- **One process and one origin.** The Assign07 service is mounted unchanged
  at `/rpc` by a small piece of WSGI middleware. With one origin there is no
  CORS and the session cookie can be `SameSite=Strict`.
- **The owner comes from the session only.** Every method of the store takes
  the owner and every SQL statement names `owner_id`. A request that names
  an owner is refused. Another account's record is answered with the same
  `404` as a record that never existed.
- **Only a digest of the session identifier is stored.** The server keeps the
  SHA-256 digest in memory, so neither the database nor a backup ever holds
  a session.
- **A checksum beside every backup.** Claude measured that SQLite's
  `integrity_check` cannot see a changed byte inside stored text. So
  `dbtool backup` writes a SHA-256 file and `restore` verifies it.
- **One lock for the server and the tools.** The server holds a lock on the
  database for its lifetime. `restore` needs the same lock, so it refuses
  while a server is running.


## How the result was reviewed and tested

- **Tests:**
  - 647 Python tests (646 pass and 1 is skipped because it needs a file that
    is not in this folder), in about 1 minute. They include the 114 tests of
    the Assign07 service, run unchanged.
  - 61 Node tests for the page scripts.
  - 37 headless-Chrome checks against the real server, the production
    Argon2 work factor and the real LAMBDA3.

  Every HTTP response is also checked against the JSON Schema.
- **Deliberate breaks:** to see whether the tests notice real faults, we
  removed one safeguard at a time in a scratch copy of the project and ran
  the tests there. More than 130 breaks were tried across ownership,
  authentication, the storage quota, backup and recovery, the look and the
  browser run. `TESTING.md` has the table.
- **Crash tests:** a real writer process is killed at several points of a
  change. The database opened afterwards holds either the whole previous
  state or the whole new one.
- **Public checks:** 9 of 9 checks passed through the tunnel's HTTPS
  address. I registered and used the site from my phone on a cellular
  network.
- **My own review:** I ran the site myself throughout, on my own server and
  database. I asked for changes after seeing the pages: twice for the look
  and several times on the last day. I read the explanation, edited the
  slides and removed two of them. I recorded the presentation and its live
  demonstration myself.
- **What was not done:** no test cuts the power. The deliberate breaks were
  not all repeated after later changes. The layout was measured in Chrome
  only. `TESTING.md` lists these under "Not tested".

Several of Claude's mistakes were caught by these checks:

- The first deliberate-break runs for ownership and authentication proved
  nothing. The scratch copy already had a failing test, so every break
  looked noticed.. The honest results were 14 of 15 and 46 of 47.
- One deliberate break removed the guard on oversized Argon2 verifiers. The
  tests then asked the real library for 4 TiB of memory, and the run hung
  for 10 minutes and pushed my Mac into swap. 
- Guests were first limited to Evaluate and Type-check. On re-reading the
  assignment, `/rpc` must stay a public service, so all four services were
  opened to guests again with a smaller allowance.
- The `/signin` address was removed when the portal moved to `/`. The
  assignment names it, so it was restored.
