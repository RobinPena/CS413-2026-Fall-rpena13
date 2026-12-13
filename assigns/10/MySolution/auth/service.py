"""AuthService: accounts, sign-in, and the checks every protected request passes.

    auth = AuthService(store, settings)

    session = auth.admit_request(presented, needs_session=True)    the gate, run before a route
    auth.register(presented, username, password)
    signed_in = auth.sign_in(presented, session, username, password)
    auth.sign_out(session)
    account = auth.current_account(session)
    signed_in = auth.change_password(presented, session, current_password, new_password)
    grant = auth.csrf_bootstrap(presented, session)

`presented` is what one request carried: its method, Origin header, session
cookie, CSRF cookie and header, and network address. The HTTP adapter
(auth_routes.py) builds it; nothing here reads a request or sets a cookie.

The gate, `admit_request`, is the only way in. In order:

1. Session. The session cookie must name a live session (sessions.py), or
   the answer is 401 authentication_required. Routes that work before
   sign-in (registration, sign-in) skip this step only.
2. Forgery. A state-changing method (anything but GET, HEAD, OPTIONS) must
   carry an Origin header equal to one of this site's own origins, and an
   X-CSRF-Token equal to the token of its context: the session's token when
   it has a session, else the anonymous context's (csrf.py). Otherwise the
   answer is 403 csrf_failed.

The account a request acts for is `session.account_id`, a value the server
looked up from its own session table. No route takes an account or owner ID
from the client.

Failures say as little as possible. Sign-in gives one answer, 401
invalid_credentials, for an unknown username, a wrong password, and an
unusable stored verifier, and does the same amount of password hashing in
each case. Registration acknowledges every well-formed request the same way,
whether or not the username was free.

Limits on attempts and failures are in AuthSettings; throttle.py explains
why a lock always ends. Nothing here logs a password, a verifier, a session
identifier, a CSRF token, or a username that failed to sign in.
"""
from __future__ import annotations

import logging
import math
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .. import errors
from ..errors import ApiError
from ..models import Account, utc_timestamp
from ..store import Storage
from . import policy, tokens
from .csrf import AnonymousCsrfContexts
from .passwords import PasswordVerifiers
from .sessions import Session, SessionStore
from .throttle import Limits, Rule, Throttle

logger = logging.getLogger(__name__)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
ACCOUNT_ID_PREFIX = "usr_"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

REGISTRATION_ACKNOWLEDGEMENT = (
    "Registration received. If that username was available, the account now exists and you can "
    "sign in. If signing in fails, the username was already taken: register again with another one.")


@dataclass(frozen=True)
class AuthSettings:
    """Everything configurable about authentication. The defaults are the contract (API.md)."""
    origins: frozenset[str]                 # the exact Origin values that are this site
    secure_cookies: bool                    # True whenever the site is served over HTTPS
    client_address_header: str | None = None     # set only behind a trusted proxy that fills it in
    idle_seconds: float = 10 * 60           # also the Max-Age of the session cookie
    absolute_seconds: float = 12 * 60 * 60
    anonymous_csrf_seconds: float = 15 * 60
    max_sessions_per_account: int = 10
    max_accounts: int = 100
    # Every attempt counts toward these:
    signin_attempts_per_client: Rule = Rule(100, 15 * 60)
    registrations_per_client: Rule = Rule(10, 60 * 60)
    registrations_per_username: Rule = Rule(5, 60 * 60)
    password_changes_per_client: Rule = Rule(20, 15 * 60)
    # Only failures count toward these:
    signin_failures_per_account_and_client: Rule = Rule(5, 15 * 60)
    signin_failures_per_account: Rule = Rule(100, 60 * 60)
    password_failures_per_account: Rule = Rule(5, 15 * 60)
    # Calls to LAMBDA3 (rpc_gate.py):
    runs_per_guest_client: Rule = Rule(30, 60)
    runs_per_account: Rule = Rule(120, 60)


def settings_for(host: str, port: int, public_origin: str | None = None, **overrides) -> AuthSettings:
    """The settings for serving at `host`:`port`, reached by browsers at `public_origin`.

    Without `public_origin` the site is local-only: `host` must be a loopback
    address, the origin is http://<loopback>:<port>, and the cookies are sent
    without Secure because loopback HTTP has no TLS. That is the one case in
    which Secure is off. Any other deployment must name an https:// origin,
    and then the cookies are Secure and carry the __Host- prefix.
    """
    if public_origin is None:
        if host not in LOOPBACK_HOSTS:
            raise ValueError(f"serving on {host} is not local-only: name the site's https:// origin")
        names = ("127.0.0.1", "localhost") if host != "::1" else ("[::1]",)
        return AuthSettings(origins=frozenset(f"http://{name}:{port}" for name in names),
                            secure_cookies=False, **overrides)
    parts = urlsplit(public_origin)
    if parts.scheme not in ("http", "https") or not parts.hostname or public_origin != f"{parts.scheme}://{parts.netloc}":
        raise ValueError(f"an origin is scheme://host[:port] with no path: {public_origin!r}")
    if parts.scheme == "http" and not (parts.hostname in LOOPBACK_HOSTS and host in LOOPBACK_HOSTS):
        raise ValueError("a plain http:// origin is allowed only for a loopback address served on "
                         "loopback; a public site must use https://")
    return AuthSettings(origins=frozenset({public_origin}), secure_cookies=parts.scheme == "https",
                        **overrides)


@dataclass(frozen=True)
class Presented:
    """The authentication material one request carried. Its repr shows no secret."""
    method: str
    client: str                                      # network address: the client throttle key
    origin: str | None = None                        # Origin header
    session_id: str | None = field(default=None, repr=False)        # session cookie
    csrf_context_id: str | None = field(default=None, repr=False)   # anonymous CSRF cookie
    csrf_token: str | None = field(default=None, repr=False)        # X-CSRF-Token header


@dataclass(frozen=True)
class SignedIn:
    """A new session: the cookie value and CSRF token to hand to the browser, once."""
    account: Account
    session_id: str = field(repr=False)
    csrf_token: str = field(repr=False)


@dataclass(frozen=True)
class CsrfGrant:
    csrf_token: str = field(repr=False)
    context_id: str | None = field(repr=False)       # set when an anonymous context cookie must be sent
    expires_in: int = 0                              # seconds the token can be relied on


class AuthService:

    def __init__(self, store: Storage, settings: AuthSettings, *,
                 verifiers: PasswordVerifiers | None = None,
                 clock: Callable[[], float] = time.time,
                 timestamp: Callable[[], str] = utc_timestamp) -> None:
        self.settings = settings
        self._store = store
        self._verifiers = verifiers if verifiers is not None else PasswordVerifiers()
        self._sessions = SessionStore(idle_seconds=settings.idle_seconds,
                                      absolute_seconds=settings.absolute_seconds,
                                      max_per_account=settings.max_sessions_per_account, clock=clock)
        self._anonymous = AnonymousCsrfContexts(lifetime_seconds=settings.anonymous_csrf_seconds, clock=clock)
        self._throttle = Throttle(clock=clock)
        self._timestamp = timestamp

    # ------------------------------------------------------------ the gate

    def admit_request(self, presented: Presented, *, needs_session: bool) -> Session | None:
        """Run the session and forgery checks for one request; see the module text."""
        session = self._sessions.find(presented.session_id)
        if needs_session and session is None:
            raise errors.authentication_required()
        if presented.method not in SAFE_METHODS:
            self._check_origin(presented, required=True)
            self._check_csrf_token(presented, session)
        return session

    def _check_origin(self, presented: Presented, *, required: bool) -> None:
        if presented.origin is None:
            if required:
                raise errors.csrf_failed("origin", "A request that changes something must carry an "
                                                   "Origin header naming this site.")
        elif presented.origin not in self.settings.origins:
            raise errors.csrf_failed("origin", "This request did not come from this site's own pages.")

    def _check_csrf_token(self, presented: Presented, session: Session | None) -> None:
        token = presented.csrf_token
        if token is None:
            raise errors.csrf_failed("token", "A request that changes something must carry the "
                                              "X-CSRF-Token header. GET /api/v1/auth/csrf gives a token.")
        if tokens.is_well_formed(token):
            if session is not None:
                matches = self._sessions.csrf_token_matches(session, token)
            else:
                matches = self._anonymous.matches(presented.csrf_context_id, token)
            if matches:
                return
        raise errors.csrf_failed("token", "The X-CSRF-Token header is not this browser's current token. "
                                          "Get a new one from GET /api/v1/auth/csrf and send the request again.")

    def admit_runs(self, session_id: str | None, client: str, *, calls: int) -> Session | None:
        """Count `calls` calls to LAMBDA3 and say who makes them: the live
        session, or None for a guest. A guest is counted by network address
        and a user by account, so signing in on many machines gains nothing.
        Raises rate_limited when the limit is reached."""
        session = self._sessions.find(session_id)
        if session is None:
            limit = (f"run:client:{client}", self.settings.runs_per_guest_client)
        else:
            limit = (f"run:account:{session.account_id}", self.settings.runs_per_account)
        for _ in range(calls):
            self._admit([limit])
        return session

    def session_is_live(self, session: Session) -> bool:
        """Whether a session admitted earlier in this request is still live
        (it may have been ended since, by sign-out or a password change)."""
        return self._sessions.is_live(session)

    def csrf_bootstrap(self, presented: Presented, session: Session | None) -> CsrfGrant:
        """A fresh CSRF token for the caller's context; any earlier token of that context stops working.

        With a live session (as found by the gate) the token is bound to the
        session. Without one it is bound to an anonymous context, which is
        started here when the caller has none. A request that names a foreign
        Origin gets nothing.
        """
        self._check_origin(presented, required=False)
        if session is not None:
            return CsrfGrant(self._sessions.new_csrf_token(session), None, int(self._sessions.idle_seconds))
        context_id, csrf_token = self._anonymous.issue(presented.csrf_context_id)
        return CsrfGrant(csrf_token, context_id, int(self._anonymous.lifetime_seconds))

    # -------------------------------------------------------- registration

    def register(self, presented: Presented, username: str, password: str) -> None:
        """Create the account if the username is free. Returns nothing either
        way: the caller gives the same acknowledgement in both cases."""
        settings = self.settings
        shown, key = policy.normalize_username(username)
        password = policy.new_password(password, username_key=key)
        self._admit([(f"register:client:{presented.client}", settings.registrations_per_client),
                     (f"register:username:{key}", settings.registrations_per_username)])
        # Hashing happens whether or not the name is free, so both cases take the same time.
        verifier = self._verifiers.hash(password)
        now = self._timestamp()
        account = Account(id=ACCOUNT_ID_PREFIX + secrets.token_urlsafe(12), username=shown,
                          created_at=now, updated_at=now)
        with self._store.transaction():
            if self._store.account_count() >= settings.max_accounts:
                raise errors.capacity_limit("accounts", settings.max_accounts,
                                            f"This service holds at most {settings.max_accounts} accounts, "
                                            "so no new account can be registered.")
            created = self._store.add_account(account, key, verifier)
        if created:
            logger.info("Account %s registered.", account.id)
        else:
            logger.info("A registration named a username that is already taken; nothing was created.")

    # -------------------------------------------------- sign-in, sign-out

    def sign_in(self, presented: Presented, session: Session | None, username: str, password: str) -> SignedIn:
        """Verify the credentials and start a new session.

        `session` is the live session the browser already had, if any; it is
        revoked, and the new session gets a new identifier and CSRF token.
        """
        settings = self.settings
        self._admit([(f"signin:client:{presented.client}", settings.signin_attempts_per_client)])
        try:
            _shown, key = policy.normalize_username(username)
            password = policy.password_form(password)
        except ApiError:              # no account can have such a username or password
            raise errors.invalid_credentials() from None
        failures = [(f"signin:pair:{key}|{presented.client}", settings.signin_failures_per_account_and_client),
                    (f"signin:account:{key}", settings.signin_failures_per_account)]
        self._admit(failures)         # counted as a failure now, forgiven below if the password is right

        with self._store.transaction():
            found = self._store.find_credentials(key)
        usable = found is not None and self._verifiers.is_supported(found[1])
        if found is not None and not usable:
            logger.error("The stored password verifier of account %s is malformed or unsupported; "
                         "sign-in is refused.", found[0].id)
        if usable:
            matched = self._verifiers.verify(found[1], password)
        else:
            self._verifiers.verify_decoy(password)       # the same work as a real check
            matched = False
        if not matched:
            logger.info("A sign-in attempt from %s failed.", presented.client)
            raise errors.invalid_credentials()

        account, verifier = found
        self._throttle.forgive(failures)
        if self._verifiers.needs_upgrade(verifier):
            upgraded = self._verifiers.hash(password)
            with self._store.transaction():
                self._store.set_password_hash(account.id, upgraded, account.updated_at)
            logger.info("The password verifier of account %s was upgraded to the current parameters.", account.id)
        if session is not None:
            self._sessions.revoke(session)
        self._anonymous.discard(presented.csrf_context_id)
        session_id, csrf_token = self._sessions.create(account.id)
        logger.info("Account %s signed in.", account.id)
        return SignedIn(account, session_id, csrf_token)

    def sign_out(self, session: Session) -> None:
        self._sessions.revoke(session)
        logger.info("Account %s signed out.", session.account_id)

    def current_account(self, session: Session) -> Account:
        with self._store.transaction():
            account = self._store.get_account(session.account_id)
        if account is None:           # the account no longer exists, so neither do its sessions
            self._sessions.revoke_account(session.account_id)
            raise errors.authentication_required()
        return account

    # ------------------------------------------------------ password change

    def change_password(self, presented: Presented, session: Session,
                        current_password: str, new_password: str) -> SignedIn:
        """Replace the password after verifying the current one, end every
        session of the account, and start a new one for this browser."""
        settings = self.settings
        with self._store.transaction():
            account = self._store.get_account(session.account_id)
            verifier = self._store.password_hash_of(session.account_id)
        if account is None or verifier is None:
            self._sessions.revoke_account(session.account_id)
            raise errors.authentication_required()
        new_password = policy.new_password(new_password, username_key=account.username.lower(),
                                           field="new_password")
        self._admit([(f"password:client:{presented.client}", settings.password_changes_per_client)])
        failures = [(f"password:account:{account.id}", settings.password_failures_per_account)]
        self._admit(failures)
        try:
            matched = self._verifiers.verify(verifier, policy.password_form(current_password, "current_password"))
        except ApiError:
            matched = False
        if not matched:
            logger.info("A password change for account %s gave a wrong current password.", account.id)
            raise errors.invalid_request("current_password", "incorrect_password",
                                         "The current password is incorrect.")
        self._throttle.forgive(failures)

        new_verifier = self._verifiers.hash(new_password)
        with self._store.transaction():
            self._store.set_password_hash(account.id, new_verifier, self._timestamp())
        ended = self._sessions.revoke_account(account.id)       # this session included
        session_id, csrf_token = self._sessions.create(account.id)
        logger.info("Account %s changed its password; %d session(s) ended.", account.id, ended)
        return SignedIn(account, session_id, csrf_token)

    # ------------------------------------------------------------- helpers

    def _admit(self, limits: Limits) -> None:
        wait = self._throttle.admit(limits)
        if wait > 0:
            logger.info("Throttled: %s", ", ".join(key.split(":", 2)[0] + ":" + key.split(":", 2)[1]
                                                     for key, _rule in limits))
            raise errors.rate_limited(math.ceil(wait))
