// Form helper tests (studio/js/forms.js): the parts that need no page. Run
// from assigns/10/ with:  node --test MySolution/tests/js/

import assert from "node:assert/strict";
import { test } from "node:test";

import { AuthError } from "../../studio/js/auth.js";
import { MIN_PASSWORD_CHARACTERS, describeAuthError, passwordLength } from "../../studio/js/forms.js";

test("password length is counted the way the server counts it", () => {
  assert.equal(MIN_PASSWORD_CHARACTERS, 15);
  assert.equal(passwordLength(""), 0);
  assert.equal(passwordLength("exactly 15 char"), 15);
  assert.equal(passwordLength("  spaces count  "), 16);
  assert.equal(passwordLength("🙂🙃😉"), 3);                    // code points, not UTF-16 units
  assert.equal("🙂🙃😉".length, 6);
  assert.equal(passwordLength("café"), 4);               // NFC first: e + accent is one character
  assert.equal(passwordLength("café"), 4);
});

test("messages written for the user are passed on as they are", () => {
  for (const kind of ["credentials", "validation", "throttled", "capacity", "network"]) {
    assert.equal(describeAuthError(new AuthError(kind, "The server's own words.")), "The server's own words.");
  }
});

test("other failures get plain words and no internal detail", () => {
  const forbidden = describeAuthError(new AuthError("forbidden", "X-CSRF-Token header is not this browser's token"));
  assert.match(forbidden, /could not confirm that this request came from this page/);
  assert.doesNotMatch(forbidden, /CSRF|token|header/);
  assert.match(describeAuthError(new AuthError("session", "Sign in to continue.")), /session has ended/);
  for (const kind of ["api", "http", "something new"]) {
    const text = describeAuthError(new AuthError(kind, "Traceback: sqlite3.OperationalError at store.py"));
    assert.equal(text, "The server could not complete this request. Try again in a moment.");
  }
});
