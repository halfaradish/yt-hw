"""Loopback JSON control channel for one free-mode browser session.

The server is single-threaded on purpose: Playwright's sync objects must only be
used from the thread that created them. A bearer token in a user-private file
and a loopback-only bind keep other local programs (and web pages) from driving
the logged-in browser.
"""

from __future__ import annotations

import hmac
import json
import secrets
import sys
import traceback
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Protocol, cast

_TOKEN_HEADER = "X-YT-HW-Free-Token"
_MAX_REQUEST_BYTES = 2 * 1024 * 1024
_SERVER_TIMEOUT_S = 0.5


class RpcOperations(Protocol):
    def dispatch(self, op: str, args: Mapping[str, Any]) -> dict[str, Any]: ...

    def is_alive(self) -> bool: ...


class _ControlHTTPServer(HTTPServer):
    def __init__(self, control: FreeControlServer) -> None:
        super().__init__(("127.0.0.1", 0), _ControlHandler)
        self.control = control
        self.timeout = _SERVER_TIMEOUT_S


class _ControlHandler(BaseHTTPRequestHandler):
    server_version = "yt-hw-free/1"
    protocol_version = "HTTP/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send(self, status: int, payload: Mapping[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionError, OSError):
            # The caller may have timed out while the single-threaded server
            # was busy with an earlier operation; that is not a server failure.
            return

    def _reject(self, status: int, error_type: str, message: str) -> None:
        self._send(status, {"ok": False, "error": {"type": error_type, "message": message}})

    def do_POST(self) -> None:
        server = cast(_ControlHTTPServer, self.server)
        control = server.control
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else -1
        except ValueError:
            length = -1
        if length < 0:
            self._reject(400, "BadRequest", "缺少 Content-Length")
            return
        if length > _MAX_REQUEST_BYTES:
            self._reject(413, "BadRequest", "请求过大")
            return
        # Drain the (bounded) request body before any rejection: on Windows,
        # answering a request without consuming its body can surface as a
        # ConnectionAbortedError on the client instead of the intended JSON.
        body = self.rfile.read(length) if length else b""
        if self.path != "/rpc":
            self._reject(404, "NotFound", "未知的自由模式控制路径")
            return
        token = self.headers.get(_TOKEN_HEADER)
        if token is None or not hmac.compare_digest(
            token.encode("utf-8", errors="replace"), control.token.encode("utf-8")
        ):
            self._reject(403, "AuthError", "自由模式控制令牌无效")
            return
        if self.headers.get("Origin"):
            self._reject(403, "AuthError", "不接受来自浏览器页面的控制请求")
            return
        try:
            request: Any = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._reject(400, "BadRequest", "请求不是合法 JSON")
            return
        if not isinstance(request, dict):
            self._reject(400, "BadRequest", "请求必须是 JSON 对象")
            return
        op = request.get("op")
        args = request.get("args", {})
        if not isinstance(op, str) or not op:
            self._reject(400, "BadRequest", "缺少 op")
            return
        if not isinstance(args, dict):
            self._reject(400, "BadRequest", "args 必须是 JSON 对象")
            return
        if op == "close":
            control.request_stop()
            self._send(
                200,
                {"ok": True, "closing": True, "session_id": control.session_id},
            )
            return
        try:
            result = control.ops.dispatch(op, args)
        except Exception as exc:  # defensive: control server must keep answering
            traceback.print_exc(file=sys.stderr)
            self._reject(200, "FreeModeError", f"自由模式操作失败：{type(exc).__name__}")
            return
        try:
            json.dumps(result, ensure_ascii=False)
        except (TypeError, ValueError):
            self._reject(200, "FreeModeError", "自由模式操作返回了不可序列化的结果")
            return
        self._send(200, result)


class FreeControlServer:
    """Single-thread HTTP server bound to 127.0.0.1 with a random token."""

    def __init__(
        self,
        ops: RpcOperations,
        *,
        token: str | None = None,
        session_id: str = "",
    ) -> None:
        self.ops = ops
        self.token = token or secrets.token_urlsafe(32)
        self.session_id = session_id
        self._stop = False
        self._httpd = _ControlHTTPServer(self)

    @property
    def port(self) -> int:
        address = self._httpd.server_address
        return int(address[1])

    def request_stop(self) -> None:
        self._stop = True

    @property
    def stop_requested(self) -> bool:
        return self._stop

    def serve(self) -> None:
        """Serve until close is requested or the browser has no live page."""

        while not self._stop:
            self._httpd.handle_request()
            if not self._stop and not self.ops.is_alive():
                self._stop = True

    def close(self) -> None:
        try:
            self._httpd.server_close()
        finally:
            self._stop = True


__all__ = ["FreeControlServer", "RpcOperations"]
