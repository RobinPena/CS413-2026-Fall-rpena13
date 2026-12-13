"""POST /api/v1/auth/register through HTTP: what it validates, what it stores,
and how little its answer reveals.
"""
from __future__ import annotations

import re
import unittest

from .auth_support import OTHER_PASSWORD, PASSWORD, AuthTestCase

ACKNOWLEDGEMENT = {
    "status": "received",
    "message": "Registration received. If that username was available, the account now exists and you "
               "can sign in. If signing in fails, the username was already taken: register again with "
               "another one.",
}


class RegistrationValidationTests(AuthTestCase):

    def account_count(self) -> int:
        with self.store.transaction():
            return self.store.account_count()

    def test_usernames_of_the_wrong_form_are_refused(self):
        for username in ("", "ab", "a" * 33, "_alice", "-alice", "al ice", "alice!", "ålice", "алиса"):
            with self.subTest(username=username):
                self.assertInvalid(self.browser.register(username), "username", "invalid_value")
        self.assertEqual(self.account_count(), 0)

    def test_password_length_limits(self):
        short = self.assertInvalid(self.browser.register("alice", "only 14 chars!"), "password", "too_short",
                                   limit=15)
        self.assertIn("at least 15 characters", short["message"])
        self.assertInvalid(self.browser.register("alice", "x" * 257), "password", "too_long", limit=256)
        self.assertEqual(self.account_count(), 0)
        longest = "".join(str(number) for number in range(1, 200))[:256]
        self.assertEqual(self.browser.register("alice", "exactly 15 char").status_code, 200)
        self.assertEqual(self.browser.register("bob", longest).status_code, 200)
        self.assertEqual(self.browser.sign_in("bob", longest).status_code, 200)       # all 256 are used

    def test_blocklisted_passwords_are_refused_with_advice(self):
        cases = [("passwordpassword1", "list of commonly used passwords"),
                 ("Correct Horse Battery Staple", "list of commonly used passwords"),
                 ("alice-alice-alice-2026", "made only from your username"),
                 ("lambda studio cs413", "the name of this service"),
                 ("abcabcabcabcabc", "repeats one short pattern"),
                 ("abcdefghijklmnop", "run of consecutive characters")]
        for password, explanation in cases:
            with self.subTest(password=password):
                error = self.assertInvalid(self.browser.register("alice", password), "password", "blocklisted")
                self.assertIn(explanation, error["message"])
                self.assertIn("Choose a different one", error["message"])
        self.assertEqual(self.account_count(), 0)

    def test_no_composition_rules_and_any_printable_text(self):
        for number, password in enumerate(["plain lowercase words only", "ALL CAPITALS AND SPACES",
                                           "  spaces at both ends  ", "日本語のパスワードは長いです。",
                                           "🙂🙃😉😊😇🥰😍🤩😘😗😚😙😋😛😜", "839201746502817364"]):
            with self.subTest(password=password):
                browser = self.new_browser(address=f"203.0.113.{number}")
                self.assertEqual(browser.register(f"user{number}", password).status_code, 200)
                self.assertEqual(browser.sign_in(f"user{number}", password).status_code, 200)

    def test_the_body_must_be_exactly_a_username_and_a_password(self):
        post = lambda body: self.browser.post("/auth/register", body)
        self.browser.fetch_token()
        self.assertInvalid(post({"password": PASSWORD}), "username", "missing")
        self.assertInvalid(post({"username": "alice"}), "password", "missing")
        self.assertInvalid(post({"username": None, "password": PASSWORD}), "username", "wrong_type")
        self.assertInvalid(post({"username": "alice", "password": 123456789012345}), "password", "wrong_type")
        self.assertInvalid(post({"username": "alice", "password": ["a"] * 20}), "password", "wrong_type")
        self.assertInvalid(post({"username": "alice", "password": "bad \ud800 surrogate text"}),
                           "password", "invalid_text")
        self.assertInvalid(post(["alice", PASSWORD]), None, "not_object")
        self.assertInvalid(self.browser.post("/auth/register", raw=b"{not json"), None, "malformed_json")
        self.assertError(self.browser.post("/auth/register", raw=b"username=alice",
                                           content_type="application/x-www-form-urlencoded"),
                         415, "unsupported_media_type")
        self.assertInvalid(self.browser.post("/auth/register?next=/", {"username": "alice", "password": PASSWORD}),
                           "next", "unknown_parameter")
        self.assertEqual(self.account_count(), 0)

    def test_a_client_cannot_choose_its_account_id_or_any_other_field(self):
        base = {"username": "alice", "password": PASSWORD}
        self.browser.fetch_token()
        for extra, reason in (("id", "server_managed_field"), ("created_at", "server_managed_field"),
                              ("owner_id", "unknown_field"), ("account_id", "unknown_field"),
                              ("user_id", "unknown_field"), ("role", "unknown_field"),
                              ("password_hash", "unknown_field")):
            with self.subTest(extra=extra):
                self.assertInvalid(self.browser.post("/auth/register", {**base, extra: "usr_chosen"}), extra, reason)
        self.assertEqual(self.account_count(), 0)


class RegistrationOutcomeTests(AuthTestCase):

    def answer(self, response) -> tuple:
        return response.status_code, sorted(response.headers.items()), response.data

    def test_a_new_and_a_taken_username_get_exactly_the_same_answer(self):
        new = self.browser.register("alice")
        taken = self.browser.register("alice", OTHER_PASSWORD)
        same_in_other_case = self.browser.register("  ALICE ", OTHER_PASSWORD)
        self.assertEqual(new.status_code, 200)
        self.assertEqual(new.json, ACKNOWLEDGEMENT)
        self.assertEqual(self.answer(taken), self.answer(new))
        self.assertEqual(self.answer(same_in_other_case), self.answer(new))

    def test_a_taken_username_keeps_its_account_and_password(self):
        self.browser.register("alice")
        before = self.stored_verifier("alice")
        self.browser.register("alice", OTHER_PASSWORD)
        self.browser.register("Alice", OTHER_PASSWORD)
        self.assertEqual(self.stored_verifier("alice"), before)
        with self.store.transaction():
            self.assertEqual(self.store.account_count(), 1)
        self.assertError(self.browser.sign_in("alice", OTHER_PASSWORD), 401, "invalid_credentials")
        self.assertEqual(self.browser.sign_in("alice", PASSWORD).status_code, 200)

    def test_both_cases_do_the_same_password_hashing(self):
        hashed = []
        real_hash = self.auth._verifiers.hash
        self.auth._verifiers.hash = lambda password: hashed.append(1) or real_hash(password)
        self.browser.register("alice")
        self.browser.register("alice", OTHER_PASSWORD)
        self.assertEqual(len(hashed), 2)

    def test_usernames_are_compared_without_case_and_shown_as_registered(self):
        self.browser.register("  Robin-Pena_13 ")
        for spelling in ("robin-pena_13", "ROBIN-PENA_13", " Robin-Pena_13\t"):
            with self.subTest(spelling=spelling):
                browser = self.new_browser()
                self.assertEqual(browser.sign_in(spelling).status_code, 200)
                self.assertSignedIn(browser, "Robin-Pena_13")

    def test_registering_does_not_sign_in(self):
        response = self.browser.register("alice")
        self.assertEqual(response.headers.getlist("Set-Cookie"), [])
        self.assertIsNone(self.browser.session_id)
        self.assertSignedOut(self.browser)

    def test_the_account_id_is_opaque_and_not_the_username(self):
        self.browser.register("alice")
        account = self.browser.sign_in("alice").json["account"]
        self.assertEqual(set(account), {"id", "username"})
        self.assertRegex(account["id"], r"^usr_[A-Za-z0-9_-]{16}$")
        self.assertNotIn("alice", account["id"].lower())
        other = self.new_browser()
        other.register("alice2")
        self.assertNotEqual(other.sign_in("alice2").json["account"]["id"], account["id"])

    def test_only_an_argon2id_verifier_of_the_password_is_stored(self):
        self.browser.register("alice", PASSWORD)
        verifier = self.stored_verifier("alice")
        self.assertRegex(verifier, r"^\$argon2id\$v=19\$m=\d+,t=\d+,p=1\$[A-Za-z0-9+/]+\$[A-Za-z0-9+/]+$")
        self.assertNotIn(PASSWORD, verifier)
        self.store.close()
        on_disk = b"".join(path.read_bytes() for path in self.store.path.parent.iterdir())
        self.assertIn(verifier.encode(), on_disk)
        self.assertNotIn(PASSWORD.encode(), on_disk)
        self.assertNotIn(PASSWORD.encode("utf-16-le"), on_disk)

    def test_equivalent_unicode_spellings_are_one_password(self):
        decomposed, composed = "café au lait, deux sucres", "café au lait, deux sucres"
        self.browser.register("alice", decomposed)
        self.assertEqual(self.browser.sign_in("alice", composed).status_code, 200)
        self.assertEqual(self.new_browser().sign_in("alice", decomposed).status_code, 200)


class AccountCapacityTests(AuthTestCase):

    overrides = {"max_accounts": 2}

    def test_the_service_holds_a_bounded_number_of_accounts(self):
        self.assertEqual(self.browser.register("alice").status_code, 200)
        self.assertEqual(self.browser.register("bob").status_code, 200)
        full = self.browser.register("carol")
        error = self.assertError(full, 409, "capacity_limit", resource="accounts", limit=2)
        self.assertIn("at most 2 accounts", error["message"])
        # A taken username gets the same answer, so the limit reveals nothing about names.
        taken = self.browser.register("alice", OTHER_PASSWORD)
        self.assertEqual((taken.status_code, taken.data), (full.status_code, full.data))
        self.assertEqual(self.browser.sign_in("alice").status_code, 200)


class RegistrationAnswerTests(AuthTestCase):

    def test_no_answer_holds_the_password_or_a_verifier(self):
        answers = [self.browser.register("alice"), self.browser.register("alice", OTHER_PASSWORD),
                   self.browser.register("bob", "short"), self.browser.register("b", PASSWORD)]
        verifier = self.stored_verifier("alice")
        for response in answers:
            text = response.get_data(as_text=True) + str(response.headers)
            for secret in (PASSWORD, OTHER_PASSWORD, verifier, "argon2"):
                self.assertNotIn(secret, text)
        self.assertEqual(re.findall(r"usr_\w+", "".join(r.get_data(as_text=True) for r in answers)), [])


if __name__ == "__main__":
    unittest.main()
