"""The gate in front of the LAMBDA3 service at POST /rpc: how much a guest may
ask of LAMBDA3, and how much a signed-in user may.

    gated_rpc(site, guest_rpc, user_rpc, auth) -> WSGI application

The Assign07 service is used unchanged. The site holds two instances of it,
built with different limits, and this gate chooses one for each request:

                      guest                       signed-in user
    one run           1 second, 16 KiB source     2 seconds, 64 KiB source
    how often         30 calls a minute           120 calls a minute
                      per network address         per account

(The numbers are the defaults: Limits for a guest's run, the server's
--deadline and --max-source-bytes for a user's, AuthSettings for how often.)

The service stays public: every method answers a guest. Who is asking is
decided by the session cookie alone, with the same session store as the rest
of the site, so an ended session is a guest again at once.
The cookie is SameSite=Strict, so a page of another site can only ever ask as
a guest.

The one thing the gate itself answers is HTTP, in the site's own error
format, because it is not part of the JSON-RPC service:

    429 rate_limited              too many calls; Retry-After says how long to wait

Everything else is the Assign07 service's own answer, passed on untouched. A
call counts when it names a lambda.* method, each call of a batch on its own.
service.health is free, and so is a body that is not JSON-RPC at all: the
service refuses those without starting a worker.
"""
from __future__ import annotations

import io
import json
from collections.abc import Callable

from werkzeug.http import dump_cookie
from werkzeug.wrappers import Request, Response

from . import errors
from .Assig07.app import MAX_BODY_BYTES
from .auth.service import AuthService
from .auth_routes import MAX_CLIENT_ADDRESS_CHARS, cookie_names
from .errors import ApiError
from .transport import STATUS_FOR_CODE

RPC_PATH = "/rpc"


def gated_rpc(site: Callable, guest_rpc: Callable, user_rpc: Callable, auth: AuthService) -> Callable:
    """WSGI middleware: POST /rpc goes through the gate to one of the two
    service instances, any other request for /rpc to the service as it is,
    and everything else to the site."""
    settings = auth.settings
    session_cookie, _ = cookie_names(settings.secure_cookies)

    def client_address(request: Request) -> str:
        address = request.headers.get(settings.client_address_header) if settings.client_address_header else None
        return (address or request.remote_addr or "unknown").strip()[:MAX_CLIENT_ADDRESS_CHARS]

    def refusal(error: ApiError) -> Response:
        response = Response(json.dumps(error.to_json()), status=STATUS_FOR_CODE[error.code],
                            mimetype="application/json")
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if error.code == errors.RATE_LIMITED:
            response.headers["Retry-After"] = str(error.details["retry_after"])
        return response

    def dispatch(environ, start_response):
        if environ.get("PATH_INFO") != RPC_PATH:
            return site(environ, start_response)
        request = Request(environ)
        length = request.content_length
        if request.method != "POST" or length is None or not 0 <= length <= MAX_BODY_BYTES:
            return guest_rpc(environ, start_response)        # the service itself says what is wrong
        body = environ["wsgi.input"].read(length)
        environ["wsgi.input"] = io.BytesIO(body)             # the service reads the same bytes again
        methods = _lambda_methods(body)
        session_id = request.cookies.get(session_cookie)
        try:
            session = auth.admit_runs(session_id, client_address(request), calls=len(methods))
        except ApiError as error:
            return refusal(error)(environ, start_response)
        if session is None:
            return guest_rpc(environ, start_response)

        def renewing(status, headers, exc_info=None):
            # Running programs is activity: the browser's copy of the session
            # cookie gets a fresh Max-Age, as on every other answer to a session.
            if auth.session_is_live(session):
                headers = [*headers, ("Set-Cookie", dump_cookie(
                    session_cookie, session_id, max_age=int(settings.idle_seconds), path="/",
                    secure=settings.secure_cookies, httponly=True, samesite="Strict"))]
            return start_response(status, headers, exc_info)

        return user_rpc(environ, renewing)

    return dispatch


def _lambda_methods(body: bytes) -> list[str]:
    """The lambda.* methods a request body calls, one entry for each call."""
    try:
        decoded = json.loads(body)
    except (ValueError, RecursionError):
        return []
    calls = decoded if isinstance(decoded, list) else [decoded]
    return [call["method"] for call in calls
            if isinstance(call, dict) and isinstance(call.get("method"), str) and call["method"].startswith("lambda.")]
