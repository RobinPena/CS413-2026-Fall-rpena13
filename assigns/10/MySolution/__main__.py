"""Start LAMBDA-studio: the page, the REST API, and the LAMBDA3 service, in one process.

    python -m MySolution [--host 127.0.0.1] [--port 8010] [--db PATH]
                         [--origin https://studio.example.org]
                         [--client-address-header NAME] [--max-accounts N] [--look sage]
                         [--deadline 2.0] [--max-source-bytes 65536]

Run from assigns/10/, then open http://HOST:PORT/ in a browser. The REST API
is at /api/v1 and the LAMBDA3 JSON-RPC service at POST /rpc on the same
origin. Accounts and library records are kept in the SQLite database at
--db (default: $LAMBDA_STUDIO_DB, else MySolution/instance/studio.sqlite3),
which is created, or migrated to the current schema, on start. One server at
a time may use a database; python -m MySolution.dbtool checks it, backs it
up, and restores it.

Without --origin the site is local-only: it must listen on a loopback
address, and it accepts requests from http://127.0.0.1:PORT and
http://localhost:PORT. A site reached any other way must be given its exact
public https:// origin with --origin; its cookies are then Secure and
state-changing requests must come from that origin (auth/service.py,
settings_for). --client-address-header names the request header in which a
trusted reverse proxy passes the real client address, for the sign-in
limits; without it the connection's own address is used. --look picks how
the pages look, from the stylesheets in MySolution/studio/looks/.
"""
from __future__ import annotations

import argparse
import logging
import math
import signal
import sys
from pathlib import Path

import waitress

from .app import API, DEFAULT_LOOK, available_looks, create_app
from .Assig07.service import DEFAULT_MAX_SOURCE_BYTES
from .Assig07.worker import DEFAULT_DEADLINE_SECONDS
from .auth.service import AuthService, settings_for
from .store import DatabaseInUse, SqliteStore, default_database, exclusive_use


def positive(convert):
    """An argparse type: convert the text, then require a finite value above zero."""
    def parse(text: str):
        value = convert(text)
        if not (math.isfinite(value) and value > 0):
            raise argparse.ArgumentTypeError(f"must be a finite number greater than 0: {text}")
        return value
    parse.__name__ = convert.__name__  # argparse names the type in its errors
    return parse


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m MySolution",
        description="Serve LAMBDA-studio: the sign-in portal at /, the studio at /workspace, the REST API at "
                    f"{API} and the LAMBDA3 service at POST /rpc.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="interface to bind (default: %(default)s)")
    parser.add_argument("--port", type=int, default=8010, help="TCP port (default: %(default)s)")
    parser.add_argument("--db", type=Path, default=default_database(),
                        help="SQLite database file (default: %(default)s)")
    parser.add_argument("--origin", metavar="ORIGIN",
                        help="the site's public origin, such as https://studio.example.org; "
                             "required unless the site is local-only (default: http://HOST:PORT)")
    parser.add_argument("--client-address-header", metavar="NAME",
                        help="request header in which a trusted reverse proxy gives the client "
                             "address, such as CF-Connecting-IP (default: none)")
    parser.add_argument("--max-accounts", type=positive(int), default=None, metavar="N",
                        help="how many accounts may exist; registration is refused beyond it (default: 100)")
    parser.add_argument("--look", choices=available_looks(), default=DEFAULT_LOOK,
                        help="how the pages look (default: %(default)s)")
    parser.add_argument("--deadline", type=positive(float), default=DEFAULT_DEADLINE_SECONDS,
                        help="seconds allowed for each lambda.* call (default: %(default)s)")
    parser.add_argument("--max-source-bytes", type=positive(int), default=DEFAULT_MAX_SOURCE_BYTES,
                        help="largest LAMBDA3 source param, in UTF-8 bytes (default: %(default)s)")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("MySolution")
    try:
        overrides = {} if args.max_accounts is None else {"max_accounts": args.max_accounts}
        settings = settings_for(args.host, args.port, args.origin,
                                client_address_header=args.client_address_header, **overrides)
    except ValueError as problem:
        parser.error(str(problem))
    try:
        with exclusive_use(args.db):      # one server per database, for as long as this one runs
            serve(args, settings, log)
    except DatabaseInUse as problem:
        log.error("Not started: %s.", problem)
        sys.exit(1)


SERVER_THREADS = 8


def with_access_log(app):
    """Log one line for each request: the method, the path, and the status.

    Never the query string, a header, a cookie, or a body, so no password,
    session identifier, token, or cursor can reach the log this way.
    """
    log = logging.getLogger("MySolution.access")

    def logged(environ, start_response):
        def record(status, headers, exc_info=None):
            log.info('"%s %s %s" %s', environ.get("REQUEST_METHOD"), environ.get("PATH_INFO"),
                     environ.get("SERVER_PROTOCOL"), status.split(" ", 1)[0])
            return start_response(status, headers, exc_info)
        return app(environ, record)

    return logged


def serve(args: argparse.Namespace, settings, log: logging.Logger) -> None:
    store = SqliteStore(args.db)
    log.info("LAMBDA-studio listening on http://%s:%d/ (API %s, LAMBDA3 /rpc)", args.host, args.port, API)
    log.info("Site origin: %s; cookies %s", ", ".join(sorted(settings.origins)),
             "Secure, __Host- prefixed" if settings.secure_cookies else "without Secure (loopback HTTP only)")
    log.info("Database: %s", store.path)
    log.info("Sessions are kept in memory: every restart signs everyone out.")
    log.info("Look: %s", args.look)

    app = create_app(store=store, auth=AuthService(store, settings), look=args.look,
                     rpc_config={"DEADLINE_SECONDS": args.deadline,
                                 "MAX_SOURCE_BYTES": args.max_source_bytes})
    # SIGTERM (an operator's stop command) ends the server the way Ctrl-C
    # does, so the database is closed properly on the way out.
    signal.signal(signal.SIGTERM, lambda _signal, _frame: sys.exit(0))
    try:
        # waitress is a production WSGI server: no debugger, no reloader, a
        # fixed pool of threads. Nothing of Flask's development server is used.
        waitress.serve(with_access_log(app), host=args.host, port=args.port, threads=SERVER_THREADS,
                       ident="LAMBDA-studio", _quiet=True)
    finally:
        store.close()
        log.info("LAMBDA-studio stopped; the database is closed.")


if __name__ == "__main__":
    main()
