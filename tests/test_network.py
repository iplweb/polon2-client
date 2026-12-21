"""The limits against a real HTTP server on 127.0.0.1 (real ``requests`` and
urllib3, no test doubles): redirects, compression bombs, trickling bodies."""

import gzip
import io
import sys
import threading
import time
import tracemalloc
import zlib
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from polon2_client import (
    Environment,
    PolonClient,
    PolonConnectionError,
    PolonHTTPError,
    PolonResponseTooLarge,
    Token,
    login,
)

from .fakes import tok

INSTITUTION = "00000000-0000-0000-0000-000000000001"

#: Decompressed size of the bombs: more than the default 32 MiB API limit.
BOMB_BYTES = 64 * 1024 * 1024


def _gzip_bomb():
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", compresslevel=9) as f:
        zeros = b"\0" * (1024 * 1024)
        for _ in range(BOMB_BYTES // len(zeros)):
            f.write(zeros)
    return out.getvalue()


def _deflate_json(data: bytes):
    c = zlib.compressobj(wbits=-15)
    return c.compress(data) + c.flush()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    bomb = None
    seen = None  # list of (method, path, body)

    def log_message(self, *args):
        pass  # keep the test output clean

    def _record(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.seen.append((self.command, self.path, body))

    def _send(self, status, body=b"", headers=()):
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client hung up — expected for the bombs

    def _trickle(self, first, piece):
        try:
            self.wfile.write(first)
            for _ in range(400):  # at most ~20 s, then give up
                self.wfile.write(piece)
                self.wfile.flush()
                time.sleep(0.05)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client hung up — what the test wants

    def do_POST(self):
        self._record()
        if self.path == "/token-307":
            self._send(307, headers=[("Location", "/steal")])
        elif self.path == "/steal":
            self._send(200, b"{}")
        else:
            self._send(404)

    def do_GET(self):
        self._record()
        if self.path.startswith("/redirect-bomb"):
            self._send(
                302,
                self.bomb,
                [("Location", "/ok"), ("Content-Encoding", "gzip")],
            )
        elif self.path.startswith("/bomb"):
            self._send(200, self.bomb, [("Content-Encoding", "gzip")])
        elif self.path.startswith("/ok-deflate"):
            self._send(
                200,
                _deflate_json(b'{"ok": true}'),
                [("Content-Type", "application/json"), ("Content-Encoding", "deflate")],
            )
        elif self.path.startswith("/ok-chunked"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for part in (b'{"items": ', b"[1, 2, 3]", b"}"):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                self.wfile.flush()
                time.sleep(0.05)
            self.wfile.write(b"0\r\n\r\n")
        elif self.path.startswith("/gzip-nothing"):
            # Valid gzip that never decompresses to anything: a header, then
            # empty deflate blocks for ever.
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            gzip_header = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff"
            self._trickle(gzip_header, b"\0\0\0\xff\xff")
        elif self.path.startswith("/chunk-ext"):
            # A chunk-size line that never ends (a trickled chunk extension).
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self._trickle(b"1;", b"a")
        elif self.path.startswith("/drip"):
            self.send_response(200)
            self.send_header("Content-Length", "1000000")
            self.end_headers()
            try:
                for _ in range(400):  # at most ~20 s, then give up
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(0.05)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the client hung up — what the test wants
        else:
            self._send(404)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # The client dropping the connection after an aborted read is what
        # these tests provoke; anything else is reported as usual.
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


@pytest.fixture(scope="module")
def server():
    Handler.bomb = _gzip_bomb()
    Handler.seen = []
    httpd = Server(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base
    httpd.shutdown()
    httpd.server_close()


def _client(base, **kw):
    env = Environment("local", base)
    token = Token(
        access_token=tok("a"),
        refresh_token=tok("r"),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        refresh_expires_at=None,
        environment="local",
    )
    return PolonClient(token, institution=INSTITUTION, environment=env, **kw)


def test_login_307_does_not_resend_the_password(server):
    Handler.seen.clear()
    env = Environment("local", server, token_url=f"{server}/token-307")
    with pytest.raises(PolonHTTPError) as e:
        login("user", "pa" + "ss", "123456", env, timeout=(2, 2))
    assert e.value.status_code == 307
    assert [path for _, path, _ in Handler.seen] == ["/token-307"]


def test_redirect_with_compression_bomb_is_not_read(server):
    tracemalloc.start()
    try:
        with pytest.raises(PolonHTTPError) as e:
            _client(server, timeout=(2, 5)).get("redirect-bomb")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert e.value.status_code == 302
    assert peak < 8 * 1024 * 1024


def test_compression_bomb_stops_at_the_limit(server):
    tracemalloc.start()
    try:
        with pytest.raises(PolonResponseTooLarge):
            _client(server, timeout=(2, 5)).get("bomb")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 2 * 32 * 1024 * 1024 + 8 * 1024 * 1024


def test_trickling_body_is_aborted_at_the_deadline(server):
    client = _client(server, timeout=(2, 2), max_read_seconds=0.5)
    start = time.monotonic()
    with pytest.raises(PolonConnectionError) as e:
        client.get("drip")
    assert "longer than 0.5 s" in str(e.value)
    assert time.monotonic() - start < 3


@pytest.mark.parametrize("path", ["gzip-nothing", "chunk-ext"])
def test_body_blocking_inside_one_read_is_aborted_at_the_deadline(server, path):
    client = _client(server, timeout=(2, 2), max_read_seconds=0.5)
    start = time.monotonic()
    with pytest.raises(PolonConnectionError) as e:
        client.get(path)
    assert "longer than 0.5 s" in str(e.value)
    assert time.monotonic() - start < 3


def test_compressed_and_chunked_responses_still_decode(server):
    client = _client(server, timeout=(2, 5))
    assert client.get("ok-deflate") == {"ok": True}
    assert client.get("ok-chunked") == {"items": [1, 2, 3]}


def test_session_response_hooks_still_run(server):
    seen = []
    client = _client(server, timeout=(2, 5))
    client.session.hooks["response"].append(lambda r, **kw: seen.append(r.status_code))
    assert client.get("ok-deflate") == {"ok": True}
    with pytest.raises(PolonHTTPError):
        client.get("redirect-bomb")
    assert seen == [200]  # the redirect is refused before later hooks


def test_session_response_hook_may_be_a_single_function(server):
    seen = []
    client = _client(server, timeout=(2, 5))
    client.session.hooks["response"] = lambda r, **kw: seen.append(r.status_code)
    assert client.get("ok-deflate") == {"ok": True}
    assert seen == [200]
