"""Starting the real LAMBDA-studio server process for integration tests.

The server runs as its own process on a free local port, exactly as the
README starts it (python -m MySolution, from assigns/10/), and is stopped
when the test is done. SiteClient talks to it the way a browser page does:
it keeps the cookies the server sets, holds the CSRF token in memory, and
sends Origin and X-CSRF-Token on state-changing requests.
"""
from __future__ import annotations

from email.message import Message
import http.cookiejar
import json
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

SOLUTION_DIR = Path(__file__).resolve().parent.parent       # assigns/10/MySolution
ASSIGN10_DIR = SOLUTION_DIR.parent

# Never send local test traffic through an HTTP proxy from the environment.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def post_json(url: str, body: object, timeout: float = 10.0) -> tuple[int, object]:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    with _opener.open(request, timeout=timeout) as reply:
        return reply.status, json.loads(reply.read())


def get(url: str, timeout: float = 5.0) -> tuple[int, bytes, str]:
    with _opener.open(url, timeout=timeout) as reply:
        return reply.status, reply.read(), reply.headers.get("Content-Type", "")


class ServiceProcess:
    """A service started with `python -B -m <module> --port <port> ...`, stopped by stop()."""

    def __init__(self, name: str, python: Path | str, cwd: Path, module: str, *options: str,
                 port: int | None = None) -> None:
        self.name = name
        self.port = port if port is not None else free_port()
        self.output: str | None = None        # the whole log, once the process has stopped
        self.url = f"http://127.0.0.1:{self.port}"
        command = [str(python), "-B", "-m", module, "--port", str(self.port), *options]
        # The log goes to a temporary file: a pipe that nobody reads would
        # fill up with request lines and stall the service.
        self.log = tempfile.TemporaryFile()
        self.process = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL,
                                        stdout=self.log, stderr=subprocess.STDOUT)

    def log_text(self) -> str:
        if self.output is not None:
            return self.output
        self.log.seek(0)
        return self.log.read().decode(errors="replace")

    def wait_until_ready(self, probe, seconds: float = 20.0) -> None:
        """Poll probe() (which raises until the service answers) or fail with its log."""
        deadline = time.monotonic() + seconds
        while True:
            if self.process.poll() is not None:
                raise RuntimeError(f"{self.name} exited:\n{self.log_text()}")
            try:
                probe()
                return
            except OSError:
                if time.monotonic() > deadline:
                    log = self.log_text()
                    self.stop()
                    raise RuntimeError(f"{self.name} did not start within {seconds} s:\n{log}") from None
                time.sleep(0.05)

    def stop(self, *, kill: bool = False) -> str:
        """Stop the process and return everything it logged.

        The default is SIGTERM, the signal an operator's stop command sends.
        kill=True sends SIGKILL instead: the process ends at once, with no
        chance to close anything, as in a crash or power cut.
        """
        if self.output is not None:
            return self.output
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGKILL if kill else signal.SIGTERM)
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.output = ""
        self.log.seek(0)
        self.output = self.log.read().decode(errors="replace")
        self.log.close()
        return self.output


def start_site(database: Path, *options: str, port: int | None = None) -> ServiceProcess:
    """python -m MySolution on `database`: the page, the REST API, and /rpc on one port.

    Tests always name the database, so they never touch the default one.
    """
    service = ServiceProcess("LAMBDA-studio", sys.executable, ASSIGN10_DIR, "MySolution",
                             "--db", str(database), *options, port=port)
    service.wait_until_ready(lambda: get(f"{service.url}/api/v1/health"))
    return service


class SiteClient:
    """One browser profile talking to a real server over HTTP."""

    def __init__(self, url: str) -> None:
        self.url = url                     # the site's origin, such as http://127.0.0.1:50123
        self.token: str | None = None
        self.jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                   urllib.request.HTTPCookieProcessor(self.jar))

    def request(self, method: str, path: str, body: object = None, *, if_match: str | None = None,
                timeout: float = 20.0) -> tuple[int, object, Message]:
        """Send one API request; returns (status, decoded JSON body or None, headers).

        The headers are looked up by name without regard to case, as HTTP defines them."""
        headers = {}
        if method not in ("GET", "HEAD"):
            headers["Origin"] = self.url
            if self.token is not None:
                headers["X-CSRF-Token"] = self.token
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if if_match is not None:
            headers["If-Match"] = if_match
        request = urllib.request.Request(f"{self.url}/api/v1{path}", data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=timeout) as reply:
                status, payload, reply_headers = reply.status, reply.read(), reply.headers
        except urllib.error.HTTPError as error:
            with error:
                status, payload, reply_headers = error.code, error.read(), error.headers
        return status, (json.loads(payload) if payload else None), reply_headers

    def fetch_token(self) -> str:
        status, body, _headers = self.request("GET", "/auth/csrf")
        assert status == 200, body
        self.token = body["csrf_token"]
        return self.token

    def sign_in(self, username: str, password: str) -> tuple[int, object]:
        self.fetch_token()
        status, body, _headers = self.request("POST", "/auth/login", {"username": username, "password": password})
        if status == 200:
            self.token = body["csrf_token"]
        return status, body

    def cookie(self, name: str) -> str | None:
        return next((cookie.value for cookie in self.jar if cookie.name == name), None)
