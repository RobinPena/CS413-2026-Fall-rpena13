"""CSRF contexts for requests made before sign-in.

Registration and sign-in change state, so they need CSRF protection, but no
session exists yet to bind a token to. An anonymous context fills that gap:

    context_id, csrf_token = contexts.issue(context_id_from_cookie)
    contexts.matches(context_id_from_cookie, token_from_header) -> bool
    contexts.discard(context_id)

The context identifier travels in its own HttpOnly cookie, so page scripts
cannot read it. The token is returned in the response body, kept by the page
in memory, and sent back in the X-CSRF-Token header. Another site can make
the browser send the cookie, but it can neither read the token nor set the
header, so a forged request has no matching pair.

A context is not a session: it names no account and grants nothing except
the right to submit the registration or sign-in form. It lasts 15 minutes by
default, and asking again replaces its token. After sign-in it is discarded,
and the new session carries its own token (sessions.py).

Like sessions, contexts live only in this process, as digests (tokens.py).
Their number is bounded: when the table is full, the oldest are dropped,
which at worst makes a waiting sign-in page fetch a new token.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from . import tokens


@dataclass
class _Context:
    token_digest: str
    expires_at: float


class AnonymousCsrfContexts:

    def __init__(self, *, lifetime_seconds: float = 15 * 60, max_contexts: int = 10_000,
                 clock: Callable[[], float] = time.time) -> None:
        self.lifetime_seconds = lifetime_seconds
        self._max_contexts = max_contexts
        self._clock = clock
        self._lock = threading.Lock()
        self._contexts: OrderedDict[str, _Context] = OrderedDict()    # by context digest, oldest first

    def issue(self, context_id: str | None) -> tuple[str, str]:
        """A fresh token for the caller's context, starting a new context when
        the caller has none that is still known. Returns (context_id, token)."""
        csrf_token = tokens.new_secret()
        with self._lock:
            now = self._clock()
            self._forget_expired(now)
            known = tokens.is_well_formed(context_id) and tokens.digest(context_id) in self._contexts
            if not known:
                context_id = tokens.new_secret()
            key = tokens.digest(context_id)
            self._contexts[key] = _Context(tokens.digest(csrf_token), now + self.lifetime_seconds)
            self._contexts.move_to_end(key)
            while len(self._contexts) > self._max_contexts:
                self._contexts.popitem(last=False)
        return context_id, csrf_token

    def matches(self, context_id: str | None, csrf_token: str) -> bool:
        if not tokens.is_well_formed(context_id):
            return False
        with self._lock:
            context = self._contexts.get(tokens.digest(context_id))
            if context is None or self._clock() >= context.expires_at:
                return False
            return tokens.same_digest(context.token_digest, tokens.digest(csrf_token))

    def discard(self, context_id: str | None) -> None:
        if tokens.is_well_formed(context_id):
            with self._lock:
                self._contexts.pop(tokens.digest(context_id), None)

    def count(self) -> int:
        with self._lock:
            self._forget_expired(self._clock())
            return len(self._contexts)

    def _forget_expired(self, now: float) -> None:
        expired = [key for key, context in self._contexts.items() if now >= context.expires_at]
        for key in expired:
            del self._contexts[key]
