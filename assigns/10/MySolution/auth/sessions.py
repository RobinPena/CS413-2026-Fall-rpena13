"""Server-side sessions, kept in this process only.

    session_id, csrf_token = sessions.create(account_id)    the only time either secret is visible
    session = sessions.find(session_id)                     a live session, or None
    sessions.revoke(session) / sessions.revoke_account(account_id)

A session is the server's record that one browser signed in as one account.
The browser holds only the opaque session identifier, in an HttpOnly cookie.
The record holds the identifier's digest (tokens.py), never the identifier,
together with the account ID, when it was created, when it was last used,
when it expires for good, whether it was revoked, and the digest of the CSRF
token bound to it.

A session is live while all of these hold, checked on every request:

- it has not been revoked (sign-out, a newer sign-in from the same browser,
  or a password change);
- it was used within the idle timeout (10 minutes by default);
- it is younger than the absolute lifetime (12 hours by default), however
  busy it has been.

Nothing here is written to disk. When the server process stops, every
session ends, and after a restart every browser must sign in again. A backup
of the database therefore contains no session, and restoring one cannot
revive any.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from . import tokens


@dataclass
class Session:
    id_digest: str
    account_id: str
    created_at: float
    last_activity_at: float
    expires_at: float               # created_at + the absolute lifetime
    csrf_token_digest: str
    revoked: bool = False


class SessionStore:

    def __init__(self, *, idle_seconds: float = 10 * 60, absolute_seconds: float = 12 * 60 * 60,
                 max_per_account: int = 10, clock: Callable[[], float] = time.time) -> None:
        self.idle_seconds = idle_seconds
        self.absolute_seconds = absolute_seconds
        self._max_per_account = max_per_account
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}       # by id_digest

    def create(self, account_id: str) -> tuple[str, str]:
        """Start a session and return its new identifier and CSRF token.

        Every call makes a fresh identifier; an identifier is never reused or
        carried over from before sign-in, which is what defeats session
        fixation.
        """
        session_id, csrf_token = tokens.new_secret(), tokens.new_secret()
        with self._lock:
            now = self._clock()
            self._forget_ended(now)
            mine = sorted((s for s in self._sessions.values() if s.account_id == account_id and not s.revoked),
                          key=lambda s: s.created_at)
            for oldest in mine[:max(0, len(mine) - self._max_per_account + 1)]:
                oldest.revoked = True                 # keep each account's sessions bounded
            self._sessions[tokens.digest(session_id)] = Session(
                id_digest=tokens.digest(session_id), account_id=account_id, created_at=now,
                last_activity_at=now, expires_at=now + self.absolute_seconds,
                csrf_token_digest=tokens.digest(csrf_token))
        return session_id, csrf_token

    def find(self, session_id: str | None) -> Session | None:
        """The live session with this identifier, marked as used now; else None.

        Missing, malformed, unknown, revoked, and expired identifiers all get
        the same answer.
        """
        if not tokens.is_well_formed(session_id):
            return None
        with self._lock:
            session = self._sessions.get(tokens.digest(session_id))
            if session is None:
                return None
            now = self._clock()
            if not self._is_live(session, now):
                # Ended for good: forgetting it now means no later change of
                # the clock can bring it back.
                del self._sessions[session.id_digest]
                return None
            session.last_activity_at = now
            return session

    def is_live(self, session: Session) -> bool:
        """Whether the session is still live now, without counting this as use."""
        with self._lock:
            return self._is_live(session, self._clock())

    def revoke(self, session: Session) -> None:
        with self._lock:
            session.revoked = True

    def revoke_account(self, account_id: str) -> int:
        """Revoke every session of the account; returns how many were live."""
        with self._lock:
            now = self._clock()
            live = [s for s in self._sessions.values() if s.account_id == account_id and self._is_live(s, now)]
            for session in self._sessions.values():
                if session.account_id == account_id:
                    session.revoked = True
            return len(live)

    def new_csrf_token(self, session: Session) -> str:
        """Bind a fresh CSRF token to the session; the previous one stops working."""
        csrf_token = tokens.new_secret()
        with self._lock:
            session.csrf_token_digest = tokens.digest(csrf_token)
        return csrf_token

    def csrf_token_matches(self, session: Session, csrf_token: str) -> bool:
        with self._lock:
            return tokens.same_digest(session.csrf_token_digest, tokens.digest(csrf_token))

    def live_count(self, account_id: str | None = None) -> int:
        with self._lock:
            now = self._clock()
            return sum(1 for s in self._sessions.values()
                       if self._is_live(s, now) and account_id in (None, s.account_id))

    def _is_live(self, session: Session, now: float) -> bool:
        return (not session.revoked and now < session.expires_at
                and now - session.last_activity_at < self.idle_seconds)

    def _forget_ended(self, now: float) -> None:
        """Drop records that can never be live again, so memory stays bounded."""
        ended = [digest for digest, session in self._sessions.items() if not self._is_live(session, now)]
        for digest in ended:
            del self._sessions[digest]
