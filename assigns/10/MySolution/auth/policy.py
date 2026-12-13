"""Account policy: which usernames and passwords are acceptable.

Usernames
    A username is trimmed of surrounding whitespace and must then be 3 to 32
    ASCII letters, digits, underscores, and hyphens, starting with a letter
    or digit. Two usernames are the same when they are equal ignoring letter
    case, so the account stores the spelling it was registered with (shown
    to the user) and a lowercase key (compared and unique).

Passwords
    A password is put into Unicode NFC form before it is hashed or verified,
    so the same text typed on different keyboards gives the same password.
    Length is counted in Unicode code points: at least 15, at most 256, with
    the upper limit applied to the text as sent and again to its NFC form,
    before any hashing. Every character counts, including spaces. There are
    no composition rules: nothing demands digits, capitals, or symbols.

    A new password is also refused when it is easy to guess (the blocklist):

    1. It is a known common password. password_blocklist.txt lists them.
    2. It is built only from context-specific words: the account's own
       username, this service's names, or generic account words, with
       nothing else but digits.
    3. It repeats one short pattern (8 characters or fewer) all the way
       through, like "abcabcabcabcabc".
    4. It is one run of consecutive characters, like "abcdefghijklmno".

    Rules 1 to 4 compare the whole password, never a part of it. They ignore
    letter case, and they are tried a second time on the password with
    everything but letters and digits removed, so "P-a-s-s-w-o-r-d!!!!" is
    still recognized as "password".

Each check raises ApiError (400 invalid_request) naming the field, a stable
reason, and a message that says what to change.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from itertools import pairwise
from pathlib import Path

from ..errors import invalid_request

MIN_PASSWORD_CODE_POINTS = 15
MAX_PASSWORD_CODE_POINTS = 256
MAX_REPEATED_PATTERN = 8
BLOCKLIST_FILE = Path(__file__).with_name("password_blocklist.txt")

# Context-specific words (rule 2). The account's username is added per check.
SERVICE_WORDS = ("lambda", "studio", "cs413")
ACCOUNT_WORDS = ("password", "passphrase", "username", "login", "admin", "welcome", "secret")

_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,31}")

_ADVICE = "Choose a different one. A phrase of several unrelated words works well."


# --------------------------------------------------------------- usernames

def normalize_username(text: str) -> tuple[str, str]:
    """The username as it will be shown, and the key it is compared by."""
    username = text.strip()
    if not _USERNAME.fullmatch(username):
        raise invalid_request("username", "invalid_value",
                              "username must be 3 to 32 characters: ASCII letters, digits, underscores, "
                              "and hyphens, starting with a letter or digit.")
    return username, username.lower()


# --------------------------------------------------------------- passwords

def password_form(text: str, field: str = "password") -> str:
    """The NFC form that is hashed and verified, for a password of legal size.

    Used for every password, new or presented for verification. A text that
    fails here cannot be any account's password.
    """
    too_long = invalid_request(field, "too_long",
                               f"{field} may be at most {MAX_PASSWORD_CODE_POINTS} characters.",
                               limit=MAX_PASSWORD_CODE_POINTS)
    if len(text) > MAX_PASSWORD_CODE_POINTS:        # bounds the work of normalizing
        raise too_long
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:                      # an unpaired surrogate such as "\ud800"
        raise invalid_request(field, "invalid_text",
                              f"Field {field!r} contains text that cannot be encoded as UTF-8.") from None
    form = unicodedata.normalize("NFC", text)
    if len(form) > MAX_PASSWORD_CODE_POINTS:        # NFC can lengthen a few characters
        raise too_long
    return form


def new_password(text: str, *, username_key: str, field: str = "password") -> str:
    """The NFC form of a password that may be set for the account, or ApiError."""
    form = password_form(text, field)
    if len(form) < MIN_PASSWORD_CODE_POINTS:
        raise invalid_request(field, "too_short",
                              f"{field} must be at least {MIN_PASSWORD_CODE_POINTS} characters; this one "
                              f"has {len(form)}. A phrase of several words is an easy way to get there.",
                              limit=MIN_PASSWORD_CODE_POINTS)
    problem = blocklist_problem(form, username_key)
    if problem is not None:
        raise invalid_request(field, "blocklisted", f"{problem} {_ADVICE}")
    return form


# --------------------------------------------------------------- blocklist

def blocklist_problem(password: str, username_key: str) -> str | None:
    """Why this password is too easy to guess, or None when no rule matches."""
    folded = password.casefold()
    bare = skeleton(folded)
    if bare and bare in common_passwords():
        return "This password is on the list of commonly used passwords."
    if _only_context_words(bare, username_key):
        return ("This password is made only from your username, the name of this service, "
                "or words such as \"password\".")
    candidates = [folded] + ([bare] if len(bare) >= MAX_REPEATED_PATTERN else [])
    if any(_is_repeated_pattern(text) for text in candidates):
        return "This password repeats one short pattern."
    if any(_is_run(text) for text in candidates):
        return "This password is a simple run of consecutive characters."
    return None


def skeleton(text: str) -> str:
    """The letters and digits of `text`, in order, with everything else removed."""
    return "".join(character for character in text if character.isalnum())


@lru_cache(maxsize=1)
def common_passwords() -> frozenset[str]:
    """The entries of password_blocklist.txt, as skeletons of their folded form."""
    entries = set()
    for line in BLOCKLIST_FILE.read_text(encoding="utf-8").splitlines():
        entry = line.strip()
        if entry and not entry.startswith("#"):
            entries.add(skeleton(unicodedata.normalize("NFC", entry).casefold()))
    return frozenset(entries)


def _only_context_words(bare: str, username_key: str) -> bool:
    """Whether `bare` is nothing but context-specific words and digits (rule 2)."""
    letters_present = any(not character.isdigit() for character in bare)
    if not letters_present:
        return False
    words = {skeleton(username_key), *SERVICE_WORDS, *ACCOUNT_WORDS} - {""}
    # reachable[i]: bare[:i] can be cut into context words and digits.
    reachable = [True] + [False] * len(bare)
    for start in range(len(bare)):
        if not reachable[start]:
            continue
        if bare[start].isdigit():
            reachable[start + 1] = True
        for word in words:
            if bare.startswith(word, start):
                reachable[start + len(word)] = True
    return reachable[len(bare)]


def _is_repeated_pattern(text: str) -> bool:
    """Whether a pattern of at most MAX_REPEATED_PATTERN characters fills `text` (rule 3)."""
    return any(all(text[index] == text[index - period] for index in range(period, len(text)))
               for period in range(1, min(MAX_REPEATED_PATTERN, len(text) - 1) + 1))


def _is_run(text: str) -> bool:
    """Whether every character follows the one before it by one code point,
    always upward or always downward (rule 4)."""
    steps = {ord(after) - ord(before) for before, after in pairwise(text)}
    return steps in ({1}, {-1})
