"""Password verifiers: Argon2id, through the maintained argon2-cffi library.

    verifiers = PasswordVerifiers()                 the production work factor
    verifier = verifiers.hash(password)             "$argon2id$v=19$m=65536,t=3,p=1$<salt>$<hash>"
    verifiers.verify(verifier, password) -> bool
    verifiers.needs_upgrade(verifier) -> bool

No hashing is implemented here. argon2-cffi picks a fresh random 16-byte
salt for every hash, and its verify function does the comparison. The
verifier is a self-describing string: it names the algorithm, version, and
work parameters next to the salt and hash. So a verifier made with older
parameters still verifies, and `needs_upgrade` then says it should be
replaced with one made at today's parameters.

Work factor: 64 MiB of memory, 3 passes, 1 lane, 32-byte hash. That is
above the required minimum (19 MiB, 2 passes, 1 lane) and takes about 0.1 s
per hash or verification on the development machine (README.md has the
measurements). A work factor below that minimum is refused unless the caller
states that it is for tests.

Verification fails closed. A verifier that is malformed, is not Argon2id, or
asks for unreasonable amounts of work is never handed to the library: it
verifies nothing, whatever the password.

Passwords must already be in the form policy.password_form gives them.
"""
from __future__ import annotations

import threading

from argon2 import PasswordHasher, Type, extract_parameters
from argon2.exceptions import Argon2Error

from . import tokens

MIN_MEMORY_KIB = 19 * 1024        # the assignment's minimum: 19 MiB,
MIN_TIME_COST = 2                 # two passes,
PARALLELISM = 1                   # one lane

DEFAULT_MEMORY_KIB = 64 * 1024
DEFAULT_TIME_COST = 3

# The most work a stored verifier may ask for; anything larger is unsupported.
MAX_MEMORY_KIB = 1024 * 1024
MAX_TIME_COST = 16
ARGON2_VERSION = 19


class PasswordVerifiers:

    def __init__(self, *, memory_kib: int = DEFAULT_MEMORY_KIB, time_cost: int = DEFAULT_TIME_COST,
                 max_concurrent: int = 4, weak_parameters_for_tests: bool = False) -> None:
        if not weak_parameters_for_tests and (memory_kib < MIN_MEMORY_KIB or time_cost < MIN_TIME_COST):
            raise ValueError(f"Argon2id needs at least {MIN_MEMORY_KIB} KiB and {MIN_TIME_COST} passes")
        self._hasher = PasswordHasher(time_cost=time_cost, memory_cost=memory_kib,
                                      parallelism=PARALLELISM, hash_len=32, salt_len=16, type=Type.ID)
        # Each hash holds `memory_kib` of memory while it runs, so only a few may run at once.
        self._slots = threading.BoundedSemaphore(max_concurrent)
        # Verified in place of a real verifier when no account matches, so
        # that answering "no such account" costs the same as "wrong password".
        self._decoy = self._hasher.hash(tokens.new_secret())

    @property
    def parameters(self) -> dict[str, int]:
        return {"memory_kib": self._hasher.memory_cost, "time_cost": self._hasher.time_cost,
                "parallelism": self._hasher.parallelism}

    def hash(self, password: str) -> str:
        with self._slots:
            return self._hasher.hash(password)

    def verify(self, verifier: str, password: str) -> bool:
        """Whether `password` matches `verifier`. Never raises for bad data."""
        if not self.is_supported(verifier):
            return False
        try:
            with self._slots:
                return self._hasher.verify(verifier, password)
        except (Argon2Error, ValueError):     # a mismatch, or a verifier the library rejects
            return False

    def verify_decoy(self, password: str) -> None:
        """Spend the work of one verification without any account's verifier."""
        self.verify(self._decoy, password)

    def needs_upgrade(self, verifier: str) -> bool:
        """Whether a verifier that just matched was made with other parameters than today's."""
        return self._hasher.check_needs_rehash(verifier)

    @staticmethod
    def is_supported(verifier: object) -> bool:
        """Whether `verifier` is a well-formed Argon2id verifier asking for a sane amount of work."""
        if not isinstance(verifier, str) or not verifier.startswith("$argon2id$"):
            return False
        try:
            parameters = extract_parameters(verifier)
        except (Argon2Error, ValueError):     # InvalidHashError is a ValueError
            return False
        return (parameters.type is Type.ID and parameters.version == ARGON2_VERSION
                and 0 < parameters.memory_cost <= MAX_MEMORY_KIB
                and 0 < parameters.time_cost <= MAX_TIME_COST
                and 0 < parameters.parallelism <= PARALLELISM)
