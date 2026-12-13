"""Password verifiers (auth/passwords.py): the Argon2id work factor, the
verifier format, verification, upgrades, and failing closed on bad data.

ProductionWorkFactorTests hashes with the real parameters (about 0.1 s per
hash). The other classes use the test-only tiny work factor, which changes
the cost and nothing else.
"""
from __future__ import annotations

import time
import unittest
from unittest import mock

from argon2 import PasswordHasher, Type, extract_parameters

from MySolution.auth import policy
from MySolution.auth.passwords import (
    DEFAULT_MEMORY_KIB, DEFAULT_TIME_COST, MIN_MEMORY_KIB, MIN_TIME_COST, PasswordVerifiers,
)

from .auth_support import PASSWORD, TEST_ONLY_VERIFIERS


class ProductionWorkFactorTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls) -> None:
        cls.verifiers = PasswordVerifiers()
        started = time.perf_counter()
        cls.verifier = cls.verifiers.hash(PASSWORD)
        cls.seconds = time.perf_counter() - started

    def test_the_default_work_factor_meets_and_exceeds_the_required_minimum(self):
        self.assertEqual((MIN_MEMORY_KIB, MIN_TIME_COST), (19 * 1024, 2))
        self.assertEqual(self.verifiers.parameters,
                         {"memory_kib": 64 * 1024, "time_cost": 3, "parallelism": 1})
        self.assertGreaterEqual(DEFAULT_MEMORY_KIB, MIN_MEMORY_KIB)
        self.assertGreaterEqual(DEFAULT_TIME_COST, MIN_TIME_COST)

    def test_the_verifier_names_its_algorithm_and_parameters(self):
        self.assertTrue(self.verifier.startswith("$argon2id$v=19$m=65536,t=3,p=1$"), self.verifier[:40])
        parameters = extract_parameters(self.verifier)
        self.assertIs(parameters.type, Type.ID)
        self.assertEqual((parameters.salt_len, parameters.hash_len), (16, 32))
        self.assertNotIn(PASSWORD, self.verifier)

    def test_it_verifies_the_right_password_only(self):
        self.assertTrue(self.verifiers.verify(self.verifier, PASSWORD))
        self.assertFalse(self.verifiers.verify(self.verifier, PASSWORD + " "))
        self.assertFalse(self.verifiers.needs_upgrade(self.verifier))

    def test_one_hash_is_slow_for_a_guesser_and_usable_for_a_person(self):
        self.assertGreater(self.seconds, 0.01)
        self.assertLess(self.seconds, 2.0)

    def test_a_weaker_work_factor_is_refused_unless_marked_for_tests(self):
        for parameters in ({"memory_kib": MIN_MEMORY_KIB - 1}, {"time_cost": 1},
                           {"memory_kib": 8, "time_cost": 1}):
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                PasswordVerifiers(**parameters)
        PasswordVerifiers(memory_kib=MIN_MEMORY_KIB, time_cost=MIN_TIME_COST)      # the minimum itself is allowed


class VerifierTests(unittest.TestCase):

    def setUp(self) -> None:
        self.verifiers = PasswordVerifiers(**TEST_ONLY_VERIFIERS)

    def test_every_hash_has_its_own_salt(self):
        first, second = self.verifiers.hash(PASSWORD), self.verifiers.hash(PASSWORD)
        self.assertNotEqual(first, second)
        self.assertTrue(self.verifiers.verify(first, PASSWORD) and self.verifiers.verify(second, PASSWORD))

    def test_long_passwords_are_not_truncated(self):
        for length in (64, 72, 73, 128, 256):          # 72 is where bcrypt would stop reading
            with self.subTest(length=length):
                password = "".join(str(number) for number in range(1, 200))[:length]
                changed_at_the_end = password[:-1] + ("!" if password[-1] != "!" else "?")
                verifier = self.verifiers.hash(password)
                self.assertTrue(self.verifiers.verify(verifier, password))
                self.assertFalse(self.verifiers.verify(verifier, changed_at_the_end))

    def test_spaces_case_and_unicode_all_matter(self):
        password = "Ünïcödé pass phrase ✓"
        verifier = self.verifiers.hash(password)
        self.assertTrue(self.verifiers.verify(verifier, password))
        for other in (password.lower(), password.replace(" ", ""), password + " ", " " + password,
                      password.replace("✓", "✔")):
            with self.subTest(other=other):
                self.assertFalse(self.verifiers.verify(verifier, other))

    def test_nfc_makes_equivalent_spellings_one_password(self):
        composed, decomposed = "café au lait, deux sucres", "café au lait, deux sucres"
        verifier = self.verifiers.hash(policy.password_form(decomposed))
        self.assertTrue(self.verifiers.verify(verifier, policy.password_form(composed)))
        self.assertFalse(self.verifiers.verify(verifier, decomposed))       # raw, not normalized: differs

    def test_a_verifier_from_other_parameters_still_verifies_and_asks_for_an_upgrade(self):
        older = PasswordVerifiers(memory_kib=16, time_cost=2, weak_parameters_for_tests=True).hash(PASSWORD)
        self.assertTrue(self.verifiers.verify(older, PASSWORD))
        self.assertTrue(self.verifiers.needs_upgrade(older))
        self.assertFalse(self.verifiers.needs_upgrade(self.verifiers.hash(PASSWORD)))

    def test_the_decoy_matches_nothing(self):
        self.assertIsNone(self.verifiers.verify_decoy(PASSWORD))
        self.assertFalse(self.verifiers.verify(self.verifiers._decoy, PASSWORD))


class FailClosedTests(unittest.TestCase):
    """A verifier that is malformed or unsupported verifies nothing, and never raises."""

    def setUp(self) -> None:
        self.verifiers = PasswordVerifiers(**TEST_ONLY_VERIFIERS)
        self.good = self.verifiers.hash(PASSWORD)

    def test_bad_verifier_data_never_verifies(self):
        argon2i = "$argon2i$v=19$m=8,t=1,p=1$c2FsdHNhbHRzYWx0$" + self.good.rsplit("$", 1)[1]
        bad = {
            "empty": "", "not a string": None, "a number": 12345, "plaintext": PASSWORD,
            "another scheme": "$2b$12$abcdefghijklmnopqrstuuJ3xM1Z3v1QbqZ8QmQmQmQmQmQmQmQmQ",
            "sha256 hex": "5e884898da28047151d0e56f8dc6292773603d0d6aabbdd62a11ef721d1542d8",
            "prefix only": "$argon2id$", "no hash part": self.good.rsplit("$", 1)[0],
            "argon2i": argon2i, "argon2d": self.good.replace("$argon2id$", "$argon2d$"),
            "old version": self.good.replace("v=19", "v=16"),
            "non-numeric cost": self.good.replace("t=1", "t=one"),
            "zero memory": self.good.replace("m=8", "m=0"),
            "truncated": self.good[:-10], "extra field": self.good + "$extra",
            "garbage salt": self.good.replace(self.good.split("$")[4], "***"),
            "the test-only marker": "test-only account: no password verifies against this",
        }
        for label, verifier in bad.items():
            with self.subTest(label=label):
                self.assertFalse(self.verifiers.verify(verifier, PASSWORD))

    def test_verifiers_asking_for_unreasonable_work_never_reach_the_library(self):
        # A stored verifier that demands 4 TiB of memory, four billion passes,
        # or 64 lanes would stall the server if the library attempted it. The
        # library call is replaced by a spy here, so this test can only fail
        # fast: it never performs that work, even if the guard were removed.
        unreasonable = {"4 TiB of memory": self.good.replace("m=8", "m=4294967295"),
                        "2 GiB of memory": self.good.replace("m=8", "m=2097152"),
                        "four billion passes": self.good.replace("t=1", "t=4294967295"),
                        "64 lanes": self.good.replace("p=1", "p=64")}
        with mock.patch.object(PasswordHasher, "verify") as library_verify:
            for label, verifier in unreasonable.items():
                with self.subTest(label=label):
                    self.assertFalse(PasswordVerifiers.is_supported(verifier))
                    self.assertFalse(self.verifiers.verify(verifier, PASSWORD))
            library_verify.assert_not_called()
            self.verifiers.verify(self.good, PASSWORD)          # a supported one does reach it
            library_verify.assert_called_once()

    def test_only_argon2id_is_supported(self):
        self.assertTrue(PasswordVerifiers.is_supported(self.good))
        for other in (self.good.replace("$argon2id$", "$argon2i$"), self.good.replace("$argon2id$", "$argon2d$"),
                      self.good.replace("$argon2id$", "$pbkdf2-sha256$")):
            self.assertFalse(PasswordVerifiers.is_supported(other))


if __name__ == "__main__":
    unittest.main()
