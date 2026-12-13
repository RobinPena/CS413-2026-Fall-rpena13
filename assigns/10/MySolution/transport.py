"""HTTP transport rules shared by every API route (API.md sections 1, 8, and 9):
strict JSON request bodies in, JSON bodies and the error envelope out.

Nothing here knows about programs, collections, accounts, or sessions. The
library routes (app.py) and the authentication routes (auth_routes.py) both
build on these helpers, so they read and answer requests the same way.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable

from flask import Response, request
from werkzeug.http import parse_options_header

from . import errors
from .errors import ApiError
from .limits import Limits
from .validation import no_query_parameters

API = "/api/v1"
API_VERSION = "1.0"

# The HTTP status for each error code (API.md section 8).
STATUS_FOR_CODE = {
    errors.INVALID_REQUEST: 400,
    errors.AUTHENTICATION_REQUIRED: 401,
    errors.INVALID_CREDENTIALS: 401,
    errors.CSRF_FAILED: 403,
    errors.RECORD_NOT_FOUND: 404,
    errors.METHOD_NOT_ALLOWED: 405,
    errors.DUPLICATE_NAME: 409,
    errors.REVISION_CONFLICT: 409,
    errors.CAPACITY_LIMIT: 409,
    errors.PAYLOAD_TOO_LARGE: 413,
    errors.UNSUPPORTED_MEDIA_TYPE: 415,
    errors.PRECONDITION_REQUIRED: 428,
    errors.RATE_LIMITED: 429,
    errors.INTERNAL_ERROR: 500,
}

# The order in which the Allow header lists methods.
METHOD_ORDER = ("GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS")


# --------------------------------------------------------------- requests

class _DuplicateMember(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def _object_without_duplicates(pairs: list[tuple[str, object]]) -> dict:
    """json.loads hook: build an object, refusing a member name that repeats."""
    members = {}
    for name, value in pairs:
        if name in members:
            raise _DuplicateMember(name)
        members[name] = value
    return members


def _reject_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


def is_json_media_type(content_type: str | None) -> bool:
    """application/json in any letter case, with no charset or charset=utf-8."""
    if not content_type:
        return False
    media_type, options = parse_options_header(content_type)
    charset = options.get("charset")
    return media_type.lower() == "application/json" and (charset is None or charset.lower() == "utf-8")


def decode_json(raw: bytes) -> object:
    """The body as strict UTF-8 JSON (API.md section 1), or invalid_request."""
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_object_without_duplicates,
                          parse_constant=_reject_constant)
    except _DuplicateMember as duplicate:
        raise errors.invalid_request(None, "duplicate_member",
                                     f"Member {duplicate.name!r} appears more than once in one object.") from None
    # ValueError covers invalid UTF-8, JSON syntax errors (including a
    # byte-order mark), NaN/Infinity, and integers too long to convert.
    except (ValueError, RecursionError):
        raise errors.invalid_request(None, "malformed_json", "The request body is not valid JSON.") from None


def checked_body(validate: Callable[[object, Limits], object], limits: Limits):
    """Steps 3-6 of API.md section 9 for POST and PUT: media type, size, JSON,
    query parameters, then the body's fields."""
    if not is_json_media_type(request.headers.get("Content-Type")):
        raise ApiError(errors.UNSUPPORTED_MEDIA_TYPE,
                       "Request bodies must be sent with Content-Type: application/json.")
    body = decode_json(request.get_data(cache=False))   # 413 past MAX_CONTENT_LENGTH
    no_query_parameters(query_arguments())
    return validate(body, limits)


def query_arguments() -> dict[str, list[str]]:
    """Every query parameter with all of its values, in request order."""
    return {name: request.args.getlist(name) for name in request.args}


# -------------------------------------------------------------- responses

def json_response(status: int, body: dict, *, revision: int | None = None,
                  location: str | None = None) -> Response:
    response = Response(json.dumps(body), status=status, mimetype="application/json")
    if revision is not None:
        response.headers["ETag"] = f'"{revision}"'
    if location is not None:
        response.headers["Location"] = location
    return response


def plain_text(status: int, text: str) -> Response:
    """A short answer outside the API, where the JSON envelope does not apply."""
    return Response(text, status=status, mimetype="text/plain")


def no_content() -> Response:
    response = Response(status=204)
    del response.headers["Content-Type"]   # no body, so no media type
    return response


def error_response(error: ApiError) -> Response:
    response = json_response(STATUS_FOR_CODE[error.code], error.to_json())
    if error.code == errors.RATE_LIMITED:
        response.headers["Retry-After"] = str(error.details["retry_after"])
    return response


def allow_header(methods: Iterable[str]) -> str:
    return ", ".join(method for method in METHOD_ORDER if method in methods)
