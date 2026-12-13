"""HTTP adapter for the authentication layer: its routes, cookies, and headers.

    authenticate = add_auth_routes(app, auth, limits)

adds the authentication routes of API.md to the app and returns the function
that authenticates library requests (app.py calls it before every program,
collection, and case route).

    GET  /api/v1/auth/csrf       public      a CSRF token for this browser
    POST /api/v1/auth/register   pre-auth    create an account
    POST /api/v1/auth/login      pre-auth    sign in: sets the session cookie
    POST /api/v1/auth/logout     session     sign out: ends the session
    GET  /api/v1/auth/me         session     the signed-in account
    PUT  /api/v1/auth/password   session     change the password

All knowledge of cookies and headers is in this file. It copies what a
request carried into a `Presented` value, and AuthService decides. Before a
route below runs, the gate (AuthService.admit_request) has already checked
the session, where one is needed, and the Origin and X-CSRF-Token of every
state-changing request. A request that fails is answered with 401 or 403
before its body is read.

Cookies. Both are HttpOnly, SameSite=Strict, Path=/, and have no Domain
attribute, so the browser sends them to this host only and page scripts
cannot read them.

    lambda_studio_session   the opaque session identifier; Max-Age is the
                            idle timeout (10 minutes), and the cookie is
                            sent again, with a fresh Max-Age, on every
                            answer to a request that used the session
    lambda_studio_csrf      the anonymous CSRF context identifier, used only
                            before sign-in; Max-Age 15 minutes

The session cookie's Max-Age only tells the browser when to forget it. What
ends a session is the server's own record (auth/sessions.py): a cookie the
browser still holds is worth nothing once the server's timeouts have passed.

Over HTTPS (settings.secure_cookies) both also get Secure and the __Host-
name prefix, which makes browsers refuse them from any other host or path.
Plain HTTP is possible only on a loopback address (auth/service.py,
settings_for), where the unprefixed names are used without Secure.

The session identifier appears nowhere but in that cookie: never in a URL,
a response body, or a log line. The CSRF token appears only in the JSON
bodies of the csrf, login, and password routes, where the page reads it.
"""
from __future__ import annotations

from collections.abc import Callable

from flask import Flask, Request, Response, g, request

from .auth.service import REGISTRATION_ACKNOWLEDGEMENT, AuthService, Presented, SignedIn
from .limits import Limits
from .models import account_json
from .transport import API, checked_body, json_response, no_content, query_arguments
from .validation import credentials_fields, no_query_parameters, password_change_fields

SESSION_COOKIE = "lambda_studio_session"
CSRF_COOKIE = "lambda_studio_csrf"
HOST_PREFIX = "__Host-"
CSRF_HEADER = "X-CSRF-Token"
MAX_CLIENT_ADDRESS_CHARS = 64

# Whether each route needs a live session before it runs.
NEEDS_SESSION = {"auth_csrf": False, "auth_register": False, "auth_login": False,
                 "auth_logout": True, "auth_me": True, "auth_password": True}


def cookie_names(secure: bool) -> tuple[str, str]:
    """(session cookie name, anonymous CSRF cookie name) for this deployment."""
    prefix = HOST_PREFIX if secure else ""
    return prefix + SESSION_COOKIE, prefix + CSRF_COOKIE


def add_auth_routes(app: Flask, auth: AuthService, limits: Limits) -> Callable[[Request], str]:
    settings = auth.settings
    session_cookie, csrf_cookie = cookie_names(settings.secure_cookies)
    session_cookie_age = int(settings.idle_seconds)

    def presented() -> Presented:
        """What this request carried, for the authentication layer to judge."""
        return Presented(method=request.method, client=client_address(),
                         origin=request.headers.get("Origin"),
                         session_id=request.cookies.get(session_cookie),
                         csrf_context_id=request.cookies.get(csrf_cookie),
                         csrf_token=request.headers.get(CSRF_HEADER))

    def client_address() -> str:
        """The network address used as the client throttle key.

        Behind a trusted proxy the configured header carries the real client;
        otherwise it is the address of the connection itself. A header a
        client could set on its own is never trusted by default.
        """
        address = None
        if settings.client_address_header:
            address = request.headers.get(settings.client_address_header)
        return (address or request.remote_addr or "unknown").strip()[:MAX_CLIENT_ADDRESS_CHARS]

    def set_cookie(response: Response, name: str, value: str, max_age: int | None = None) -> None:
        response.set_cookie(name, value, max_age=max_age, path="/", secure=settings.secure_cookies,
                            httponly=True, samesite="Strict")

    def clear_cookie(response: Response, name: str) -> None:
        response.delete_cookie(name, path="/", secure=settings.secure_cookies, httponly=True,
                               samesite="Strict")

    def signed_in_response(signed_in: SignedIn) -> Response:
        """The account and its new CSRF token in the body; the new session in the cookie."""
        response = json_response(200, {"account": account_json(signed_in.account),
                                       "csrf_token": signed_in.csrf_token})
        set_cookie(response, session_cookie, signed_in.session_id, max_age=session_cookie_age)
        clear_cookie(response, csrf_cookie)       # the anonymous context is over
        return response

    # ------------------------------------------------------------ the gate

    @app.before_request
    def admit_auth_request():
        if request.endpoint in NEEDS_SESSION and request.method != "OPTIONS":
            g.presented = presented()
            g.auth_session = auth.admit_request(g.presented, needs_session=NEEDS_SESSION[request.endpoint])

    def authenticate_library_request(_request: Request) -> str:
        """The verified account ID for a program, collection, or case request."""
        g.auth_session = auth.admit_request(presented(), needs_session=True)
        return g.auth_session.account_id

    @app.after_request
    def renew_session_cookie(response: Response) -> Response:
        """Give the browser's copy of the session cookie a fresh Max-Age.

        Only for a request that used a session, and only if that session is
        still live when the answer is built. Sign-out and password change end
        the session they used, so their answers are left alone, and a slow
        request cannot put back a cookie that a newer answer replaced.
        """
        session = g.get("auth_session")
        if session is not None and auth.session_is_live(session):
            set_cookie(response, session_cookie, request.cookies[session_cookie], max_age=session_cookie_age)
        return response

    # -------------------------------------------------------------- routes

    @app.get(f"{API}/auth/csrf", endpoint="auth_csrf")
    def csrf_bootstrap():
        no_query_parameters(query_arguments())
        grant = auth.csrf_bootstrap(g.presented, g.auth_session)
        response = json_response(200, {"csrf_token": grant.csrf_token, "expires_in": grant.expires_in})
        if grant.context_id is not None:
            set_cookie(response, csrf_cookie, grant.context_id, max_age=grant.expires_in)
        return response

    @app.post(f"{API}/auth/register", endpoint="auth_register")
    def register():
        credentials = checked_body(credentials_fields, limits)
        auth.register(g.presented, credentials.username, credentials.password)
        return json_response(200, {"status": "received", "message": REGISTRATION_ACKNOWLEDGEMENT})

    @app.post(f"{API}/auth/login", endpoint="auth_login")
    def login():
        credentials = checked_body(credentials_fields, limits)
        return signed_in_response(auth.sign_in(g.presented, g.auth_session, credentials.username,
                                               credentials.password))

    @app.post(f"{API}/auth/logout", endpoint="auth_logout")
    def logout():
        no_query_parameters(query_arguments())
        auth.sign_out(g.auth_session)
        response = no_content()
        clear_cookie(response, session_cookie)
        return response

    @app.get(f"{API}/auth/me", endpoint="auth_me")
    def me():
        no_query_parameters(query_arguments())
        return json_response(200, {"account": account_json(auth.current_account(g.auth_session))})

    @app.put(f"{API}/auth/password", endpoint="auth_password")
    def change_password():
        change = checked_body(password_change_fields, limits)
        return signed_in_response(auth.change_password(g.presented, g.auth_session, change.current_password,
                                                       change.new_password))

    return authenticate_library_request
