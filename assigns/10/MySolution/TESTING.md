# Testing

This document maps the requirements of Assignment 10 to the tests that check
them, and records what was observed. Requirement IDs such as [OWN-3] are
defined in `DESIGN.md` §2.

## How to run

From `assigns/10/`, after the setup in `README.md`:

```sh
MySolution/.venv/bin/python -B -m unittest discover -s MySolution -t .   # Python
node --test MySolution/tests/js/                                          # the page's scripts
node MySolution/tests/browser/studio_flows.mjs                            # a real browser, end to end
```

The browser run needs Google Chrome. `KEEP=1` keeps its screenshots and
server log. Every test uses its
own temporary database, its own accounts and a free port. None touches the
default database or needs a running server.

## Environment of the recorded runs

| | |
| --- | --- |
| Date | 2026-12-13 (the public deployment checks: 2026-12-08) |
| Machine | Apple M1 Pro, 16 GB, macOS |
| Python | 3.14.11, with the packages pinned in `requirements.txt` |
| SQLite | 3.54.1 (the one in that Python) |
| Node.js | 26.15.0 |
| Browser | Google Chrome, headless |

## Results

| Suite | Tests | Result | Time |
| --- | --- | --- | --- |
| Python (`unittest`) | 647 | 646 pass, 1 skipped | about 1 minute |
| Page scripts (`node --test`) | 61 | 61 pass | under 1 s |
| Browser demonstration | 37 checks | 37 pass | about 100 s |

The one skipped test compares the route table with `Assign09.md`, which is
not in this folder. The Python run prints one `ResourceWarning` about
`/dev/null`: it comes from the unchanged Assign07 worker and is harmless.

The 647 Python tests include the 114 tests of the Assign07 service
(`Assig07/tests/`), which run unchanged against the service as it is mounted
here.

## Which tests use test-only helpers

The assignment asks that this be clear.

| Helper | What it replaces | Used by |
| --- | --- | --- |
| `TEST_ONLY_VERIFIERS` (`tests/auth_support.py`) | The Argon2id work factor: 8 KiB and 1 pass instead of 64 MiB and 3, so that hundreds of sign-ins take seconds. The algorithm, the library and every code path are the real ones | Every `test_auth_*.py`, `test_rpc_gate.py`, and the document tests that build the full application |
| `authenticate_as_test_account` (`tests/http_support.py`) | The session check: the request is treated as coming from one test account, inserted directly into the database | The library tests carried over from Assign09: `test_programs`, `test_collections`, `test_cases`, `test_revisions`, `test_pagination`, `test_validation`, `test_transport`, `test_capacity`, `test_failures`, `test_storage_quota` and parts of `test_ownership` |
| `FakeClock` | The wall clock of sessions and throttles, moved by hand, so no test sleeps for 10 minutes | The authentication tests |

**No stand-in is used** for the password check, the session, CSRF or
LAMBDA3 in: `test_auth_library.py` (the library through real sessions),
`test_restart.py`, `test_dbtool.py`, and `test_crash.py` (real server
processes and real files), `ProductionWorkFactorTests` (the real 64 MiB
work factor) and the browser demonstration, which registers, signs in with
the production work factor and runs programs in the real LAMBDA3.

## The assignment's eleven test items

| # | Item | Tests |
| --- | --- | --- |
| 1 | Registration validation, duplicate usernames, password length and blocklist, normalization, password change | `test_auth_registration` (`RegistrationValidationTests`, `RegistrationOutcomeTests`, `RegistrationAnswerTests`), `test_auth_policy` (`UsernameTests`, `NewPasswordLengthTests`, `BlocklistTests`, `BlocklistFileTests`, `PasswordFormTests` for NFC), `test_auth_password_change` (`PasswordChangeTests`) |
| 2 | Correct password succeeds. Wrong password and unknown username are equivalent. Malformed verifier data fails closed | `test_auth_signin` (`SignInTests`), `test_auth_passwords` (`VerifierTests`, `FailClosedTests`) |
| 3 | Session creation and cookie flags, rotation at sign-in, expiry, logout revocation, password-change revocation, restart behavior | `test_auth_signin` (`SignInTests`, `SecureSiteTests`, `SessionRotationTests`, `SessionLifetimeTests`, `SessionCookieRenewalTests`, `SignOutTests`), `test_auth_sessions` (`SessionLifecycleTests`, `SessionExpiryTests`, `SessionRevocationTests`), `test_auth_password_change`, `test_restart` (`RestartTests`), browser E2 |
| 4 | Missing, malformed, expired and revoked sessions are rejected. Nothing secret in responses or logs | `test_auth_library` (`LibraryNeedsASessionTests`), `test_auth_sessions` (`SecretTests`), `test_auth_secrets` (`NothingLeaksTests`) |
| 5 | CSRF and origin validation on registration, sign-in, sign-out, password change and every state-changing library request. Safe reads do not mutate | `test_auth_csrf` (`BootstrapTests`, `ForgeryTests`, `ContextChangeTests`, `SafeRequestTests`), `test_auth_library`, browser F1 and T1 |
| 6 | Every database route, including nested case routes, requires authentication | `test_access` (`LibraryRoutesNeedAnAccountTests`, which walks the application's own route table), `test_auth_library` (`LibraryNeedsASessionTests`), browser G4 |
| 7 | A user cannot list, get, update, delete or infer another user's records. Cursors and snapshots are isolated | `test_ownership` (`CrossAccountRecordTests`, `CursorOwnershipTests`, `OwnerComesOnlyFromTheServerTests`), `test_auth_library` (`OwnerComesFromTheSessionTests`), `test_store` (`OwnerScopeTests`) |
| 8 | Assign09 validation, duplicate names, revisions, stale conflicts, pagination, atomicity and case snapshots stay correct per account | `test_validation`, `test_unit_validation`, `test_revisions`, `test_concurrency`, `test_unit_concurrency`, `test_pagination`, `test_unit_pagination`, `test_cases`, `test_programs`, `test_collections`, `test_unit_service`, `test_ownership` (`PerAccountRuleTests`, `PerAccountCapacityTests`) |
| 9 | Login throttling is enforced and cannot lock an account out for good | `test_auth_throttling` (`SignInLockTests`, `AccountWideLockTests`, `SignInAttemptLimitTests`, `RegistrationLimitTests`, `PasswordChangeLimitTests`), `test_auth_throttle` (`LockCannotBeExtendedTests`, `WindowTests`, `ParallelTests`), browser L1 |
| 10 | Data survives restart. An interrupted transaction leaves consistent data. Backup, restore and integrity checks work as documented | `test_restart`, `test_store` (`ReopenTests`, `TransactionTests`), `test_crash` (`KilledBeforeCommitTests`, `KilledAfterCommitTests`, `KilledAtRandomTests`), `test_dbtool` (`BackupTests`, `RestoreTests`, `CheckTests`, `InitAndLockTests`, `LiveServerTests`, `CommandLineTests`), browser E4 |
| 11 | The studio demonstration completes the password-authenticated, LAMBDA3-backed flow, including unsaved edits surviving an authentication failure | `tests/browser/studio_flows.mjs`, all 37 checks. The edits surviving are E2, E3 and E4 |

## Requirements → tests

| Requirement | Tests |
| --- | --- |
| CON-1, CON-2 | `test_schema` (`SchemaDocumentTests`, `ExampleTests`, `RouteTableTests`, `OpenApiTests`, `ErrorTableTests`, `CrossReferenceTests`): every example in `API.md` validates, `openapi.yaml` names exactly the served routes, and codes agree across the documents and the code |
| CON-3 to CON-12 | `test_transport` (`HealthTests`, `RouteTests`, `MediaTypeTests`, `BodySizeTests`, `MalformedJsonTests`, `ResponseFormatTests`), `test_failures` (`InternalErrorTests`) |
| VAL-1 to VAL-7 | `test_validation`, `test_unit_validation`, `test_capacity`, `test_storage_quota`, `test_pagination` (`PageSizeTests`), `test_transport` (`QueryParameterTests`) |
| DATA-1 to DATA-11, DATA-13 | `test_programs`, `test_collections`, `test_cases`, `test_unit_service`, `test_validation` (`NameUniquenessTests`). DATA-13 also by `test_site` (`RpcMountTests`) |
| DATA-12, DUR-1, DUR-6 | `test_store` (`ConnectionSettingsTests`, `ReopenTests`), `test_restart`, `test_crash` |
| REV-1 to REV-6 | `test_revisions`, `test_concurrency`, `test_unit_concurrency` |
| PAGE-1 to PAGE-6 | `test_pagination`, `test_unit_pagination`, `test_capacity` (`SnapshotCapacityTests`) |
| ACC-1 | `test_auth_policy` (`UsernameTests`), `test_auth_registration` |
| ACC-2 | `test_auth_policy` (`NewPasswordLengthTests`, `PasswordFormTests`) |
| ACC-3 | `test_auth_policy` (`BlocklistTests`, `BlocklistFileTests`) |
| ACC-4 | `test_auth_passwords` (`VerifierTests`, `FailClosedTests`, `ProductionWorkFactorTests`), `test_auth_password_change` (`VerifierUpgradeTests`) |
| ACC-5 | `test_auth_registration` (`RegistrationAnswerTests`, `RegistrationOutcomeTests`), browser R2 |
| ACC-6 | `test_auth_signin` (`SignInTests`), browser S1 |
| ACC-7 | `test_auth_throttling`, `test_auth_throttle`, browser L1 |
| ACC-8 | `test_auth_password_change`, browser W1 and W2 |
| ACC-9 | Documentation: `README.md` "Accounts", `API.md` §11. The pages say it too (`signin.html`, `register.html`) |
| SES-1 | `test_auth_sessions` (`SecretTests`), `test_auth_secrets` |
| SES-2 | `test_auth_signin` (`SignInTests`, `SecureSiteTests`), `test_auth_settings` (`SettingsForTests`, `CommandLineTests`, `ServerProcessTests`), browser S3 |
| SES-3 | `test_auth_signin` (`SessionLifetimeTests`, `SessionCookieRenewalTests`), `test_auth_sessions` (`SessionExpiryTests`) |
| SES-4 | `test_auth_signin` (`SessionRotationTests`), `test_auth_password_change` |
| SES-5 | `test_auth_signin` (`SignOutTests`), browser O1 |
| SES-6 | `test_restart` (`RestartTests`), browser E2 |
| SES-7 | `test_auth_library` (`LibraryNeedsASessionTests`) |
| CSRF-1 to CSRF-4 | `test_auth_csrf`, `test_auth_sessions` (`AnonymousContextTests`, `SessionCsrfTokenTests`), browser F1 and T1 |
| OWN-1 | `test_auth_library` (`OwnerComesFromTheSessionTests`), `test_ownership` (`OwnerComesOnlyFromTheServerTests`) |
| OWN-2 | `test_access`, `test_auth_library` |
| OWN-3 | `test_ownership` (`CrossAccountRecordTests`), `test_store` (`OwnerScopeTests`) |
| OWN-4 | `test_ownership` (`CursorOwnershipTests`), `test_unit_pagination` |
| OWN-5 | `test_ownership` (`PerAccountCapacityTests`), `test_storage_quota`, `test_auth_registration` (`AccountCapacityTests`) |
| DUR-2 | `test_store` (`TransactionTests`), `test_crash` |
| DUR-3 | `test_store` (`SchemaVersionTests`), `test_dbtool` (`InitAndLockTests`) |
| DUR-4 | `test_dbtool` |
| DUR-5 | `test_store` (`TransactionTests`, a commit that fails is not reported as success), `test_failures` |
| RPC-1 | `test_site` (`RpcMountTests`), `test_rpc_gate` (`ServicesTests`), `Assig07/tests/` |
| RPC-2 | `test_rpc_gate` (`RunSizeTests`, `HowOftenTests`, `SessionCookieTests`) |
| STU-1 | `tests/js/boundaries.test.mjs` (which script may know what. No browser storage, no cookie access), `storage.test.mjs`, `auth.test.mjs` |
| STU-2 | Browser R1, R2, S1, S2, W1, W2, O1. `tests/js/forms.test.mjs` |
| STU-3 | Browser P4 and P5 |
| STU-4 | Browser P1 to P3 and C1 to C3 |
| STU-5 | Browser C4 to C6 and V2. `tests/js/runner.test.mjs` |
| STU-6 | Browser P1, C7 and E1 to E4 |
| STU-7 | Browser V1, V2, E1, L1. `tests/js/lambda3.test.mjs`, `forms.test.mjs` |
| STU-8 | Browser G0 to G6 |
| DOC-1 to DOC-4 | The documents themselves. `test_schema` ties `API.md`, `openapi.yaml`, and `api.schema.json` to the code. `.gitignore` excludes the environment, caches and database files |

Not tied to a requirement of the assignment: `test_site` (`SecurityHeaderTests`,
`PageMarkupTests`, `NoCorsTests`) for the Content Security Policy and the
pages' markup and `test_looks` for the look, including the contrast of
every text colour. `test_site` (`ExampleProgramTests`) reads the five example
programs from the studio page and runs each on the real LAMBDA3: the four
correct ones must give the value the page states, type-check and compile to
both targets, and the deliberate mistake must be reported as a type error.
Breaking the examples four ways (a wrong stated value, a changed program, the
mistake corrected and an example removed) failed these tests each time, after
the unbroken copy had passed.

The browser run also measures the layout of the Programs tab. G2 sets three
window heights (1100, 860 and 740 pixels) and requires at each that the
editor card and the notes at the foot are inside the window and that the page
is no taller than the window, with a taller editor in a taller window. G6
requires that a long answer (emitted Python) leaves the panes and the card at
the same height and scrolls inside the output pane. With the earlier rule
that let the output grow put back, G6 failed (444 to 683 pixels). P3 puts
sixty stand-in entries in the list of saved programs and requires that the
list scrolls inside the rail while the page stays no taller than the window.
The Test collections tab is not part of this: it scrolls as a page.

The numbers under "Looks" and "Browser demonstration" in the table below were
measured on 2026-12-07 while a second, plain look existed. That look was
removed on 2026-12-13.

## End-to-end demonstration

`tests/browser/studio_flows.mjs` starts the application as the README does,
on a new database, and drives Google Chrome through it. A second "browser",
played by the script over HTTP with its own cookies, stands for another
device of the same user. Nothing is mocked: registration and sign-in use the
production Argon2id work factor, and programs run in the real LAMBDA3.

The assignment's required demonstration is covered by these checks:

| Step the assignment names | Checks |
| --- | --- |
| Register an account | R1, R2 |
| Sign in | S1, S2, S3 |
| Save and reload a program | P1, P2 |
| Create and execute a collection with one expected value and one expected LAMBDA3 error, and show the results | C1, C4 |
| Unsaved edits survive an authentication failure | E2, E3, E4 |

All 37 checks, in order:

| ID | What is shown |
| --- | --- |
| G0 | The site opens on the sign-in portal, and a guest goes on from there into the studio |
| G1 | A guest sees the studio, with both services connected and a note that nothing is saved |
| G2 | A guest can write a program and run it in the real LAMBDA3 |
| G3 | A guest cannot save: Save asks for sign-in, sends nothing and the text stays |
| G4 | The API itself refuses a guest, whatever the page shows |
| G5 | The status line names how a run went and gives the LAMBDA3 error code |
| G6 | A guest can also type-check the program and translate it to Python and to JavaScript |
| R1 | Registration refuses weak passwords with advice, and counts characters as the server does |
| R2 | Registering is acknowledged the same way whether or not the username was free |
| S1 | A wrong password gets one generic error and no session |
| S2 | Signing in opens the studio as that account |
| S3 | The session cookie is HttpOnly, SameSite=Strict, host-only, short-lived and invisible to scripts |
| P1 | Create a program and run it. Unsaved edits are marked until saved |
| P2 | After a browser reload the user is still signed in, and the program is listed, opens and saves |
| P3 | A second program is listed after the first |
| P4 | A stale save shows a conflict, keeps local edits and overwrites nothing |
| P5 | Reload server copy loads revision 3 and keeps the user's version visible |
| C1 | Create a collection and add cases of each expected kind |
| C2 | Edit a case in place and delete another. Order is kept |
| C3 | The collection reloads from the server, also after a browser reload |
| C4 | Running the collection uses the real LAMBDA3: an expected value and expected errors pass, mismatches fail |
| C5 | A run uses the cases saved on the server, not a stale page or unsaved form text |
| C6 | Editing a case during a run cannot mislabel its result |
| C7 | Unsaved collection and case edits are marked, and leaving warns |
| V1 | Validation and duplicate-name errors are shown and nothing is saved |
| V2 | When LAMBDA3 cannot be reached, every case fails as a transport failure and the run continues |
| T1 | A CSRF token that went stale is replaced without the user noticing |
| E1 | With the server stopped, a save reports a network error and the edits stay |
| E2 | After a restart the session is gone: the save is refused, a sign-in dialog opens and the edits stay |
| E3 | A wrong password in the dialog changes nothing. The right one signs in again and keeps every edit |
| E4 | The save then succeeds, and everything saved before the restart is still there |
| W1 | The password dialog refuses a wrong current password and mismatched new passwords |
| W2 | Changing the password signs out the other browser, keeps this page signed in and retires the old password |
| F1 | Every change the page made carried the CSRF token. A request without it, or from elsewhere, is refused |
| O1 | Signing out ends the session on the server and goes back to the portal |
| L1 | Too many failed sign-ins are refused with a clear wait, without saying whether the account exists |
| Z1 | Every update and delete carried If-Match. Nothing but the library went to the API. No page errors |

After every check the script also verifies that nothing with the `hidden`
attribute is displayed and that content meant for signed-in users or for
guests is shown only to them, under whichever look is running.

## Durability evidence

- **Restart.** `test_restart` starts the server as a real process, stores
  records over HTTP, stops it, starts it again on the same file and reads
  the same records. The old session is refused after the restart, as
  documented.
- **Killed in the middle of a change.** `test_crash` runs a separate writer
  process and kills it with `SIGKILL` at chosen points: after the first
  statement of a change, halfway through rewriting a collection's cases, just
  before the commit and just after it. Reopened, the database holds the
  whole previous state in the first three cases and the whole new state in
  the last, and passes its integrity check. A writer killed at ten random
  moments never leaves a partial change and never loses a committed one.
- **Backup and restore.** `test_dbtool` backs up a live server's database
  while it is being written, restores it elsewhere and compares. It also
  shows that a backup with one changed byte is refused by its checksum, that
  a restore is refused while a server holds the lock and that the replaced
  file is kept.
- **What these tests cannot show.** A killed process loses nothing the
  operating system already holds. Surviving a power cut also needs the commit
  to be on the disk itself. That is what `synchronous=FULL` and `fullfsync`
  are for, and `test_store` checks that they are set, but no test here cuts
  the power.

## Public deployment checks

The site was put online through a Cloudflare quick tunnel on 2026-12-08, on a
new database, with `--origin` set to the tunnel's `https://` address,
`--client-address-header CF-Connecting-IP` and `--max-accounts 25`. These
checks were then made **through the public address** with
`tests/public_checks.py`, using two throwaway accounts with random passwords:

| Check the assignment lists | Observed |
| --- | --- |
| The page loads over HTTPS | `200`, with a valid certificate, `Strict-Transport-Security` and the Content Security Policy |
| Registration and sign-in work | `200` and `200`, for both accounts |
| The session cookie | `__Host-lambda_studio_session`, `Secure`, `HttpOnly` |
| An authenticated library operation succeeds | `POST /api/v1/programs`: `201`, `ETag: "1"` |
| An unauthenticated API request is rejected | `GET /api/v1/programs`: `401 authentication_required` |
| A cross-account lookup returns not found | The other account's `GET` and `DELETE` of that program: `404 record_not_found` |
| A CSRF-invalid mutation is rejected | `DELETE` without the token: `403`, check `token`. `DELETE` with a foreign `Origin`: `403`, check `origin`. The program stayed at revision 1 |
| Saved data remains after a deployment restart | The server was stopped and started again on the same database. The account signed in again and read the same program back |
| LAMBDA3 through the public address | `POST /rpc`, `6 * 7`: `42 : sint` |

**From another device on another network.** In a second run the same day,
the site was opened on a phone over a cellular connection, not the host's
network. The server's log of that session shows:

| Check | Observed from the phone |
| --- | --- |
| The page loads over HTTPS | The portal, the register page and the studio: `200` |
| Registration and sign-in work | `POST /auth/register`: `200`. `POST /auth/login`: `200`, then the studio opened signed in (`GET /auth/me`: `200`) |
| An authenticated library operation succeeds | `GET /programs` and `GET /collections` with the session: `200` |
| An unauthenticated API request is rejected | `GET /auth/me` before sign-in and after sign-out: `401` |
| Sign-out | `POST /auth/logout`: `204`, and the next request was answered as a guest |
| LAMBDA3 | Programs ran through `POST /rpc`, signed in and as a guest |

Limits of this record, stated plainly:

- The cross-account lookup, the CSRF-invalid mutations and the restart were
  checked through the public address from the host machine (the first
  table), not from the phone. No program was saved from the phone.
- Both runs were trials on a quick tunnel, which was closed afterwards. Those
  addresses no longer answer. The address for the review window is in
  `README.md` once the site is deployed for it.

## Sensitivity checks

During development the tests were themselves tested: one safeguard at a time
was removed from a scratch copy of the project, and the tests were run there
to see whether they notice. The scripts that do this are not part of the
submission.

| Area | Deliberate breaks | Noticed |
| --- | --- | --- |
| Ownership and the store | 15 | 15 |
| Authentication | 47 | 47 |
| Storage quota | 18 | 18 |
| Backup, restore, crash safety | 18 | 18 |
| Looks | 19 | 19 |
| The status line's script | 5 | 5 |
| Browser demonstration | 11 | 11 |

Two things about these numbers, stated plainly:

- The first runs for ownership and for authentication were made in a scratch
  copy in which one test already failed, so every break looked noticed. Run
  again against a copy that passes, they gave 14 of 15 and 46 of 47. The two
  gaps were in the tests, not the code, and each got a test:
  `OwnerScopeTests.test_another_owner_cannot_read_update_or_delete_a_collection`
  and `WindowTests.test_events_outside_the_window_are_forgotten`. The table
  shows the numbers after that.
- Each run was made on the code as it stood at the time. They were not
  repeated after later changes, and no such run was made for the allowances
  at `/rpc` (`rpc_gate.py`), which are covered by ordinary tests only.

## Not tested

- A power failure, as explained above.
- Behaviour under heavy load, or with more than one server process. The
  application is a single process by design.
- Browsers other than Google Chrome.
