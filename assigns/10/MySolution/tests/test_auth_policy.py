"""The account policy (auth/policy.py): username normalization, password
length and normalization, and the blocklist. No HTTP, no database.
"""
from __future__ import annotations

import unicodedata
import unittest

from MySolution.auth import policy
from MySolution.errors import ApiError

COMPOSED = "café au lait, deux sucres"            # é as one code point
DECOMPOSED = "café au lait, deux sucres"         # e followed by a combining accent


class PolicyTestCase(unittest.TestCase):

    def assertRefused(self, reason: str, call, *args, field: str = "password", **kwargs) -> dict:
        with self.assertRaises(ApiError) as caught:
            call(*args, **kwargs)
        error = caught.exception.to_json()["error"]
        self.assertEqual((error["code"], error["field"], error["reason"]), ("invalid_request", field, reason))
        return error


class UsernameTests(PolicyTestCase):

    def test_accepted_usernames_keep_their_spelling_and_get_a_lowercase_key(self):
        for text, shown, key in [("alice", "alice", "alice"), ("Alice", "Alice", "alice"),
                                 ("ROBIN-pena_13", "ROBIN-pena_13", "robin-pena_13"),
                                 ("abc", "abc", "abc"), ("9lives", "9lives", "9lives"),
                                 ("a" * 32, "a" * 32, "a" * 32)]:
            with self.subTest(text=text):
                self.assertEqual(policy.normalize_username(text), (shown, key))

    def test_surrounding_whitespace_is_trimmed(self):
        for text in ("  alice", "alice\t", " \n alice \r\n", " alice "):
            with self.subTest(text=text):
                self.assertEqual(policy.normalize_username(text), ("alice", "alice"))

    def test_names_that_differ_only_in_case_share_one_key(self):
        keys = {policy.normalize_username(text)[1] for text in ("Robin", "robin", "ROBIN", " rObIn ")}
        self.assertEqual(keys, {"robin"})

    def test_other_forms_are_refused(self):
        for text in ("", "   ", "ab", "a" * 33, "_alice", "-alice", "al ice", "alice!", "al.ice",
                     "alice@example.org", "ålice", "алиса", "alicé", "al\nice", "alice\x00"):
            with self.subTest(text=text):
                error = self.assertRefused("invalid_value", policy.normalize_username, text, field="username")
                self.assertIn("3 to 32 characters", error["message"])


class PasswordFormTests(PolicyTestCase):

    def test_composed_and_decomposed_text_become_the_same_password(self):
        self.assertNotEqual(COMPOSED, DECOMPOSED)
        self.assertEqual(policy.password_form(COMPOSED), policy.password_form(DECOMPOSED))
        self.assertEqual(policy.password_form(DECOMPOSED), unicodedata.normalize("NFC", DECOMPOSED))

    def test_nothing_is_trimmed_or_altered_beyond_nfc(self):
        for text in ("  leading and trailing spaces  ", "tabs\tand\nnewlines stay", "MiXeD CaSe StAyS",
                     "symbols !@#$%^&*() stay", "日本語のパスワードです", "🙂🙃😉😊😇🥰😍🤩😘😗😚😙😋😛😜"):
            with self.subTest(text=text):
                self.assertEqual(policy.password_form(text), text)

    def test_256_code_points_are_accepted_and_257_are_refused(self):
        self.assertEqual(len(policy.password_form("x" * 256)), 256)
        error = self.assertRefused("too_long", policy.password_form, "x" * 257)
        self.assertEqual(error["limit"], 256)

    def test_the_limit_counts_code_points_not_bytes(self):
        astral = "𝔘" * 256                                    # 4 UTF-8 bytes each
        self.assertEqual(len(astral.encode("utf-8")), 1024)
        self.assertEqual(policy.password_form(astral), astral)

    def test_text_that_grows_past_the_limit_in_nfc_is_refused(self):
        grows = "क़" * 200                                # each becomes two code points in NFC
        self.assertEqual(len(unicodedata.normalize("NFC", grows)), 400)
        self.assertRefused("too_long", policy.password_form, grows)

    def test_an_unpaired_surrogate_is_refused(self):
        self.assertRefused("invalid_text", policy.password_form, "a lone \ud800 surrogate here")

    def test_the_field_name_is_the_callers(self):
        self.assertRefused("too_long", policy.password_form, "x" * 300, "new_password", field="new_password")


class NewPasswordLengthTests(PolicyTestCase):

    def new(self, text: str, username: str = "someone") -> str:
        return policy.new_password(text, username_key=username)

    def test_fifteen_code_points_is_the_minimum(self):
        error = self.assertRefused("too_short", self.new, "only 14 chars!")
        self.assertEqual(error["limit"], 15)
        self.assertIn("at least 15 characters; this one has 14", error["message"])
        self.assertEqual(self.new("exactly 15 char"), "exactly 15 char")

    def test_length_is_counted_after_nfc(self):
        fourteen_composed = "é" * 2 + "abcdefghijkl"        # 16 code points as sent, 14 in NFC
        self.assertEqual(len(fourteen_composed), 16)
        self.assertRefused("too_short", self.new, fourteen_composed)

    def test_each_code_point_counts_once_whatever_its_size(self):
        fifteen = "🙂🙃😉😊😇🥰😍🤩😘😗😚😙😋😛😜"
        self.assertEqual(len(fifteen), 15)
        self.assertEqual(self.new(fifteen), fifteen)

    def test_spaces_count_and_are_kept(self):
        self.assertRefused("too_short", self.new, "k q z w v b t")           # 13
        self.assertEqual(self.new("k q z w v b t s"), "k q z w v b t s")     # 15

    def test_no_composition_rules(self):
        for text in ("alllowercaseletterswithoutanythingelse", "ALL UPPERCASE WORDS ONLY HERE",
                     "839201746502817364", "!@#$%^&*()_+{}|:<>?~", "plain words make fine passphrases"):
            with self.subTest(text=text):
                self.assertEqual(self.new(text), text)

    def test_the_longest_password_is_accepted_whole(self):
        longest = "".join(str(number) for number in range(1, 200))[:256]
        self.assertEqual(len(longest), 256)
        self.assertEqual(self.new(longest), longest)


class BlocklistTests(PolicyTestCase):

    def refused(self, text: str, username: str = "someone") -> str:
        error = self.assertRefused("blocklisted", policy.new_password, text, username_key=username)
        return error["message"]

    def accepted(self, text: str, username: str = "someone") -> None:
        self.assertEqual(policy.new_password(text, username_key=username), unicodedata.normalize("NFC", text))

    def test_common_passwords_are_refused_whatever_their_case_or_padding(self):
        for text in ("passwordpassword1", "PasswordPassword1", "1234567890123456", "qwertyuiopasdfgh",
                     "correct horse battery staple", "Correct-Horse-Battery-Staple!",
                     "P-a-s-s-w-o-r-d!!!!", "password!!!!!!!!", "  l e t m e i n  ",
                     "1 2 3 4 5 6 7 8", "Qwerty123!!!!!!!", "thequickbrownfoxjumpsoverthelazydog"):
            with self.subTest(text=text):
                self.assertIn("list of commonly used passwords", self.refused(text))

    def test_passwords_built_from_the_username_are_refused_for_that_account(self):
        for text in ("robinpena13robinpena13", "RobinPena13 RobinPena13", "robinpena13-2026-12"):
            with self.subTest(text=text):
                self.assertIn("made only from your username", self.refused(text, "robinpena13"))
        self.accepted("robinpena13-2026-12", "someone-else")

    def test_passwords_built_from_the_service_name_are_refused(self):
        for text in ("lambda-studio-2026", "LambdaStudioLambda", "lambda studio cs413",
                     "cs413 lambda studio 10", "studio.lambda.studio"):
            with self.subTest(text=text):
                self.assertIn("the name of this service", self.refused(text))

    def test_passwords_built_from_account_words_are_refused(self):
        for text in ("admin-login-password", "Welcome Admin 2026!", "secret password login",
                     "alice password lambda 1", "passphrase-username"):
            with self.subTest(text=text):
                self.assertIn("made only from", self.refused(text, "alice"))

    def test_repeated_short_patterns_are_refused(self):
        for text in ("aaaaaaaaaaaaaaa", "abababababababab", "abcabcabcabcabc", "xyz1xyz1xyz1xyz1xy",
                     "12ab34cd12ab34cd12", "ab-ab-ab-ab-ab-ab", "!?!?!?!?!?!?!?!?"):
            with self.subTest(text=text):
                self.assertIn("repeats one short pattern", self.refused(text))

    def test_runs_of_consecutive_characters_are_refused(self):
        for text in ("abcdefghijklmno", "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "zyxwvutsrqponmlk", "a b c d e f g h i j k l m n o"):
            with self.subTest(text=text):
                self.assertIn("run of consecutive characters", self.refused(text))

    def test_the_message_says_what_to_do(self):
        self.assertTrue(self.refused("passwordpassword1").endswith(
            "Choose a different one. A phrase of several unrelated words works well."))

    def test_whole_password_comparison_only(self):
        # Containing a common or context word is fine; consisting only of them is not.
        for text in ("my password is not a secret", "lambda calculus is beautiful", "purple monkey dishwasher",
                     "qwerty is a keyboard row", "alice likes green tea", "abcdefghijklmno and more",
                     "2026-12-07 15:30:00", "quiet river stone lamp", "seven green bottles on a wall"):
            with self.subTest(text=text):
                self.accepted(text, "alice")

    def test_digits_alone_are_not_context_words(self):
        self.accepted("839201746502817")
        self.accepted("31 12 2026 08 15 59")


class BlocklistFileTests(unittest.TestCase):

    def entries(self) -> list[str]:
        lines = policy.BLOCKLIST_FILE.read_text(encoding="utf-8").splitlines()
        return [line.strip() for line in lines if line.strip() and not line.startswith("#")]

    def test_the_file_is_documented_and_substantial(self):
        text = policy.BLOCKLIST_FILE.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Common passwords that LAMBDA-studio refuses"))
        self.assertGreaterEqual(len(self.entries()), 250)

    def test_entries_are_unique_and_in_comparison_form(self):
        entries = self.entries()
        self.assertEqual(len(entries), len(set(entries)))
        for entry in entries:
            with self.subTest(entry=entry):
                self.assertEqual(entry, policy.skeleton(entry.casefold()))
                self.assertGreaterEqual(len(entry), 4)
        self.assertEqual(policy.common_passwords(), frozenset(entries))


if __name__ == "__main__":
    unittest.main()
