"""HTTP layer: the whole site in one app, with the REST routes of API.md as
thin adapters around StudioService.

    create_app(limits=Limits(), *, store, auth=None, authenticate=None,
               look=DEFAULT_LOOK, snapshot_clock=time.monotonic, rpc_config=None) -> Flask app

The one app serves three things on one origin:

- the sign-in portal at / (and at /signin), where a visitor signs in or goes on as a guest,
  the studio at /workspace, the registration page at /register, and their
  files under /studio/. The pages can wear one of
  several looks (studio/looks/*.css); /studio/look.css is the one this server
  was started with;
- the REST API under /api/v1: the library routes here, and the
  authentication routes under /api/v1/auth (auth_routes.py);
- the Assign07 LAMBDA3 JSON-RPC service at POST /rpc. That is a separate
  Flask app (Assig07/app.py) with its own contract (Assig07/RPC.md) and its
  own error bodies. Requests for exactly /rpc are handed to it before this
  app sees them, and it holds no reference to the store.

Every program, collection, and case route requires an account. Before such
a route runs, `authenticate(request)` must return the verified account ID
(or raise a 401 or 403 ApiError). In the real site that function is the
authentication layer's gate: a live session, and for a state-changing
request its Origin and CSRF token (auth/service.py). The route then works
through a StudioService built for that account only, so the owner always
comes from the server's own check and never from the request's body, query,
path, or headers.

A route does only HTTP work, in the order of API.md section 9:

1. check the media type;
2. read the body within the size limit;
3. decode it as strict JSON;
4. hand the query parameters, body, and If-Match header to validation.py;
5. call one service operation;
6. turn the returned record into a JSON response with its status and headers.

Every failure becomes the JSON error envelope of API.md section 8. That
includes Flask and Werkzeug's own 404, 405, and 413 responses and any
unexpected exception, which is logged here and never shown to the client.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from flask import Flask, Request, Response, g, request, send_from_directory
from werkzeug.exceptions import MethodNotAllowed, NotFound, RequestEntityTooLarge

from . import errors
from .Assig07.app import create_app as create_rpc_app
from .Assig07.service import DEFAULT_MAX_SOURCE_BYTES
from .Assig07.worker import DEFAULT_DEADLINE_SECONDS
from .auth.service import AuthService
from .auth_routes import add_auth_routes
from .errors import ApiError
from .limits import Limits
from .models import Collection, Program, collection_json, program_json
from .pagination import Page, SnapshotRegistry
from .rpc_gate import gated_rpc
from .service import StudioService
from .store import Storage
from .transport import (
    API, API_VERSION, allow_header, checked_body, error_response, json_response, no_content,
    plain_text, query_arguments,
)
from .validation import (
    IfMatch, case_fields, collection_fields, no_query_parameters, page_request, parse_if_match,
    program_fields,
)

RPC_PATH = "/rpc"
STUDIO_DIR = Path(__file__).resolve().parent / "studio"
PAGES = {"/": "signin.html", "/signin": "signin.html", "/workspace": "index.html", "/register": "register.html"}
LOOKS_DIR = STUDIO_DIR / "looks"
DEFAULT_LOOK = "sage"


def available_looks() -> tuple[str, ...]:
    """The looks the pages can wear: one stylesheet each in studio/looks/."""
    return tuple(sorted(path.stem for path in LOOKS_DIR.glob("*.css")))

# Sent with every answer of this app. The pages load scripts and styles only
# from this origin, run no inline script, may not be framed by any site, and
# send no Referer; other origins may not embed or read anything served here.
HSTS = "max-age=31536000"          # one year; sent only by a site whose origin is https://
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; "
                               "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}

logger = logging.getLogger(__name__)


Authenticate = Callable[[Request], str]
"""Return the request's verified account ID, or raise ApiError (401 or 403)."""


def refuse_every_request(_request: Request) -> str:
    """The `authenticate` of an app built without an account system: no
    request is authenticated, so every library route answers 401."""
    raise errors.authentication_required()


def create_app(limits: Limits = Limits(), *, store: Storage,
               auth: AuthService | None = None,
               authenticate: Authenticate | None = None,
               look: str = DEFAULT_LOOK,
               snapshot_clock: Callable[[], float] = time.monotonic,
               rpc_config: Mapping[str, object] | None = None) -> Flask:
    """Build the site around `store`.

    `auth` is the account system. With it the app serves the authentication
    routes, and library requests are authenticated by its sessions. Without
    it every library request is refused.

    `look` names the stylesheet in studio/looks/ that the pages wear. It
    changes how the pages look and nothing about what they do.

    `rpc_config` is passed to the Assign07 app (DEADLINE_SECONDS,
    MAX_SOURCE_BYTES). Two arguments exist for tests: `authenticate` replaces
    the session check on library routes with a stand-in, and
    `snapshot_clock` lets list snapshots expire without waiting.
    """
    if look not in available_looks():
        raise ValueError(f"unknown look {look!r}; the looks are: {', '.join(available_looks())}")
    snapshots = SnapshotRegistry(limits.max_snapshots, limits.snapshot_idle_seconds,
                                 clock=snapshot_clock)

    def library() -> StudioService:
        """The business rules, acting for this request's verified account."""
        account_id = g.get("account_id")
        if not account_id:      # a library route that skipped the check: fail closed
            raise RuntimeError("a library route ran without a verified account")
        return StudioService(store, limits, owner_id=account_id, snapshots=snapshots)

    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = limits.max_body_bytes
    # Paths match exactly (API.md section 1): "//" is not redirected to "/".
    # This must be set before the routes are added.
    app.url_map.merge_slashes = False
    _add_health_route(app)
    _add_program_routes(app, library, limits)
    _add_collection_routes(app, library, limits)
    _add_case_routes(app, library, limits)
    session_authenticate = add_auth_routes(app, auth, limits) if auth is not None else refuse_every_request
    _require_accounts(app, authenticate if authenticate is not None else session_authenticate)
    _add_studio_routes(app, look)
    _add_options(app, https=auth is not None and auth.settings.secure_cookies)
    _add_error_handlers(app, limits)
    user_rpc = create_rpc_app(rpc_config)
    if auth is None:
        app.wsgi_app = _with_rpc(user_rpc, app.wsgi_app)
    else:
        # A guest's calls go to a second instance of the service with a guest's limits.
        settings = user_rpc.config
        guest_rpc = create_rpc_app({
            **(rpc_config or {}),
            "DEADLINE_SECONDS": min(float(settings.get("DEADLINE_SECONDS", DEFAULT_DEADLINE_SECONDS)),
                                    limits.guest_run_seconds),
            "MAX_SOURCE_BYTES": min(int(settings.get("MAX_SOURCE_BYTES", DEFAULT_MAX_SOURCE_BYTES)),
                                    limits.guest_source_bytes)})
        app.wsgi_app = gated_rpc(app.wsgi_app, guest_rpc, user_rpc, auth)
    return app


def is_library_rule(rule: str) -> bool:
    return rule.startswith((f"{API}/programs", f"{API}/collections"))


def _require_accounts(app: Flask, authenticate: Authenticate) -> None:
    """Authenticate every request to a program, collection, or case route
    before the route reads anything else from the request.

    The protected routes are found from the URL map, so a library route added
    later is covered without being listed here. OPTIONS reveals only the
    Allow header and is not checked.
    """
    library_endpoints = frozenset(rule.endpoint for rule in app.url_map.iter_rules()
                                  if is_library_rule(rule.rule))

    @app.before_request
    def identify_account():
        if request.endpoint in library_endpoints and request.method != "OPTIONS":
            g.account_id = authenticate(request)


def _with_rpc(rpc_app: Flask, site: Callable) -> Callable:
    """WSGI middleware: requests for exactly /rpc go to the Assign07 app."""

    def dispatch(environ, start_response):
        target = rpc_app if environ.get("PATH_INFO") == RPC_PATH else site
        return target(environ, start_response)

    return dispatch


# ------------------------------------------------------------------ routes

def _add_health_route(app: Flask) -> None:

    @app.get(f"{API}/health")
    def health():
        no_query_parameters(query_arguments())
        return json_response(200, {"status": "ok", "version": API_VERSION})


def _add_program_routes(app: Flask, library: Callable[[], StudioService], limits: Limits) -> None:

    @app.post(f"{API}/programs")
    def create_program():
        program = library().create_program(checked_body(program_fields, limits))
        return program_response(201, program, location=f"{API}/programs/{program.id}")

    @app.get(f"{API}/programs")
    def list_programs():
        page = library().list_programs(page_request(query_arguments(), limits))
        return page_response(page, program_json)

    @app.get(f"{API}/programs/<program_id>")
    def get_program(program_id: str):
        no_query_parameters(query_arguments())
        return program_response(200, library().get_program(program_id))

    @app.put(f"{API}/programs/<program_id>")
    def replace_program(program_id: str):
        fields = checked_body(program_fields, limits)
        return program_response(200, library().replace_program(program_id, if_match(), fields))

    @app.delete(f"{API}/programs/<program_id>")
    def delete_program(program_id: str):
        no_query_parameters(query_arguments())
        library().delete_program(program_id, if_match())
        return no_content()


def _add_collection_routes(app: Flask, library: Callable[[], StudioService], limits: Limits) -> None:

    @app.post(f"{API}/collections")
    def create_collection():
        collection = library().create_collection(checked_body(collection_fields, limits))
        return collection_response(201, collection, location=f"{API}/collections/{collection.id}")

    @app.get(f"{API}/collections")
    def list_collections():
        page = library().list_collections(page_request(query_arguments(), limits))
        return page_response(page, collection_json)

    @app.get(f"{API}/collections/<collection_id>")
    def get_collection(collection_id: str):
        no_query_parameters(query_arguments())
        return collection_response(200, library().get_collection(collection_id))

    @app.put(f"{API}/collections/<collection_id>")
    def replace_collection(collection_id: str):
        fields = checked_body(collection_fields, limits)
        return collection_response(200, library().replace_collection(collection_id, if_match(), fields))

    @app.delete(f"{API}/collections/<collection_id>")
    def delete_collection(collection_id: str):
        no_query_parameters(query_arguments())
        library().delete_collection(collection_id, if_match())
        return no_content()


def _add_case_routes(app: Flask, library: Callable[[], StudioService], limits: Limits) -> None:
    """Case mutations answer with the whole parent collection and its new ETag."""

    @app.post(f"{API}/collections/<collection_id>/cases")
    def add_case(collection_id: str):
        fields = checked_body(case_fields, limits)
        return collection_response(201, library().add_case(collection_id, if_match(), fields))

    @app.put(f"{API}/collections/<collection_id>/cases/<case_id>")
    def replace_case(collection_id: str, case_id: str):
        fields = checked_body(case_fields, limits)
        return collection_response(200, library().replace_case(collection_id, case_id, if_match(), fields))

    @app.delete(f"{API}/collections/<collection_id>/cases/<case_id>")
    def delete_case(collection_id: str, case_id: str):
        no_query_parameters(query_arguments())
        return collection_response(200, library().delete_case(collection_id, case_id, if_match()))


def _add_studio_routes(app: Flask, look: str) -> None:
    """The studio page, the sign-in and registration pages, and their files.

    All of them are public: they hold no account's data, and everything they
    show about an account they fetch from the API, which decides. The browser
    revalidates them on every load, so a changed file is never served stale
    from its cache.
    """

    def serve(page: str):
        return lambda: send_from_directory(STUDIO_DIR, page, max_age=0)

    for path, page in PAGES.items():
        app.add_url_rule(path, endpoint=f"page:{path}", view_func=serve(page), methods=["GET"])

    @app.get("/studio/look.css")
    def look_stylesheet():
        """The stylesheet of the look this server was started with."""
        return send_from_directory(LOOKS_DIR, f"{look}.css", max_age=0)

    @app.get("/studio/<path:filename>")
    def studio_file(filename: str):
        return send_from_directory(STUDIO_DIR, filename, max_age=0)


# --------------------------------------------- library requests and responses

def if_match() -> IfMatch:
    return parse_if_match(request.headers.get("If-Match"))


def program_response(status: int, program: Program, location: str | None = None) -> Response:
    return json_response(status, {"program": program_json(program)},
                         revision=program.revision, location=location)


def collection_response(status: int, collection: Collection, location: str | None = None) -> Response:
    return json_response(status, {"collection": collection_json(collection)},
                         revision=collection.revision, location=location)


def page_response(page: Page, record_json: Callable[[object], dict]) -> Response:
    """A list page. It carries no ETag: each item has its own revision."""
    items = [record_json(record) for record in page.items]
    return json_response(200, {"items": items, "next_cursor": page.next_cursor})


# ----------------------------------------------------- OPTIONS and errors

def is_api_path(path: str) -> bool:
    """Errors under /api answer with the JSON envelope; elsewhere in plain text."""
    return path == "/api" or path.startswith("/api/")


def _add_options(app: Flask, *, https: bool) -> None:
    """OPTIONS answers (API.md section 1).

    The page and the API share one origin, so the browser never makes a
    cross-origin request and the app sends no CORS headers at all.
    """

    # Every method accepted on each path. Several rules can share a path,
    # one per method, so Flask's automatic OPTIONS rule alone would not
    # list them all.
    methods_by_path: dict[str, set[str]] = {}
    for rule in app.url_map.iter_rules():
        methods_by_path.setdefault(rule.rule, set()).update(rule.methods or ())

    @app.before_request
    def answer_options():
        if request.method == "OPTIONS" and request.url_rule is not None:
            response = no_content()
            response.headers["Allow"] = allow_header(methods_by_path[request.url_rule.rule])
            return response
        return None

    @app.after_request
    def harden_answer(response: Response) -> Response:
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        if https:
            # A site served over HTTPS tells browsers never to try it over plain HTTP.
            response.headers["Strict-Transport-Security"] = HSTS
        # API answers hold one account's data or secrets meant for one page
        # load, so neither the browser nor anything in between may keep them.
        if is_api_path(request.path):
            response.headers["Cache-Control"] = "no-store"
        return response


def _add_error_handlers(app: Flask, limits: Limits) -> None:

    @app.errorhandler(ApiError)
    def api_error(error: ApiError):
        return error_response(error)

    @app.errorhandler(NotFound)
    def unknown_route(_error: NotFound):
        if not is_api_path(request.path):
            return plain_text(404, "404 Not Found\n")
        return error_response(ApiError(errors.RECORD_NOT_FOUND, "No API route matches this path."))

    @app.errorhandler(MethodNotAllowed)
    def wrong_method(error: MethodNotAllowed):
        if is_api_path(request.path):
            response = error_response(ApiError(errors.METHOD_NOT_ALLOWED,
                                               f"{request.method} is not allowed on this route."))
        else:
            response = plain_text(405, "405 Method Not Allowed\n")
        response.headers["Allow"] = allow_header(error.valid_methods or ())
        return response

    @app.errorhandler(RequestEntityTooLarge)
    def body_too_large(_error: RequestEntityTooLarge):
        return error_response(ApiError(errors.PAYLOAD_TOO_LARGE,
                                       f"Request bodies are limited to {limits.max_body_bytes} bytes.",
                                       limit=limits.max_body_bytes))

    @app.errorhandler(Exception)
    def unexpected_failure(error: Exception):
        # Any other exception, including an HTTP error the contract does not
        # define, is a bug. The traceback goes to the server log only.
        logger.error("Unexpected failure in %s %s", request.method, request.path, exc_info=error)
        return error_response(ApiError(errors.INTERNAL_ERROR,
                                       "The service failed unexpectedly. The failure was logged."))
