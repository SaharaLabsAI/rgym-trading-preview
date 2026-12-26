"""A WebSocket client in the Python standard library (RFC 6455), for rgym's agent base image, which has no WebSocket
package.

    ws = connect("wss://proxy-news.internal/v1/stream")     # ws:// or wss://; wss verifies against the system store
    ws.send_json({"action": "subscribe", "sources": ["bwenews"]})
    msg = ws.recv_json()                                     # blocks; Closed when the server closes
    ws.close()

What it does: one TCP connection (socket.create_connection, no timeout unless one is given), TLS through
ssl.create_default_context() (the system trust store: SSL_CERT_FILE / the OpenSSL default paths) with SNI and
hostname checking, the HTTP/1.1 upgrade with a random Sec-WebSocket-Key whose Sec-WebSocket-Accept is checked, text
and binary frames masked as a client must, any payload length (7, 16 and 64-bit forms), fragmented messages
reassembled, pings answered with pongs, and the close handshake. No extensions are offered, so the server sends
frames uncompressed.

Reads block on the socket itself with no timeout (no poll, no select): a reader thread waits for the next frame for as
long as it takes. `send_*` may be called from another thread while one thread reads (a lock serialises writes).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import ssl
import struct
import threading
from urllib.parse import urlsplit

__all__ = ["Closed", "HandshakeError", "WebSocket", "connect"]

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
MAX_HEAD = 64 * 1024                        # bytes of the handshake response's head
MAX_MESSAGE = 64 * 1024 * 1024              # bytes of one reassembled message


class HandshakeError(OSError):
    """The server did not upgrade the connection (`status`, `head` hold what it said)."""

    def __init__(self, message: str, status: int | None = None, head: bytes = b"") -> None:
        super().__init__(message)
        self.status, self.head = status, head


class Closed(EOFError):
    """The connection is closed: the server's close frame (`code`, `reason`) or the end of the byte stream."""

    def __init__(self, message: str, code: int | None = None, reason: str = "") -> None:
        super().__init__(message)
        self.code, self.reason = code, reason


def _mask(data: bytes, key: bytes) -> bytes:
    """XOR with the 4-byte key repeated (RFC 6455, section 5.3), as one big-integer operation."""
    n = len(data)
    if n == 0:
        return b""
    k = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(k, "big")).to_bytes(n, "big")


def _frame(opcode: int, payload: bytes, *, fin: bool = True) -> bytes:
    """A client frame: masked, with the shortest length form."""
    n = len(payload)
    head = bytes([(0x80 if fin else 0) | opcode])
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 1 << 16:
        head += bytes([0x80 | 126]) + struct.pack("!H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack("!Q", n)
    key = os.urandom(4)
    return head + key + _mask(payload, key)


class WebSocket:
    """An open client connection (made by `connect`)."""

    def __init__(self, sock: socket.socket, buffered: bytes = b"", *, url: str = "") -> None:
        self.sock, self.url = sock, url
        self._buf = bytearray(buffered)     # bytes read past the handshake's head
        self._send_lock = threading.Lock()
        self.closed = False                 # a close frame was sent or received, or the socket ended
        self.close_code: int | None = None

    # ---- reading

    def _fill(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                self.closed = True
                raise Closed("the connection ended without a close frame")
            self._buf += chunk
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _read_frame(self) -> tuple[bool, int, bytes]:
        b0, b1 = self._fill(2)
        fin, opcode, masked, n = bool(b0 & 0x80), b0 & 0x0F, bool(b1 & 0x80), b1 & 0x7F
        if b0 & 0x70:
            raise Closed(f"a frame with reserved bits set ({b0:#04x}): no extension was negotiated")
        if n == 126:
            (n,) = struct.unpack("!H", self._fill(2))
        elif n == 127:
            (n,) = struct.unpack("!Q", self._fill(8))
        if n > MAX_MESSAGE:
            raise Closed(f"a frame of {n} bytes")
        key = self._fill(4) if masked else b""
        payload = self._fill(n) if n else b""
        if masked:                          # a server must not mask; tolerated
            payload = _mask(payload, key)
        return fin, opcode, payload

    def recv(self) -> tuple[int, bytes]:
        """The next data message as (opcode, payload): OP_TEXT or OP_BINARY, fragments joined. Pings are answered
        and pongs dropped on the way. Closed when the server closes (its close frame is answered) or the stream
        ends."""
        if self.closed and not self._buf:
            raise Closed("the connection is closed", self.close_code)
        parts: list[bytes] = []
        first: int | None = None
        size = 0
        while True:
            fin, opcode, payload = self._read_frame()
            if opcode == OP_PING:
                self._send(OP_PONG, payload)
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else None
                reason = payload[2:].decode("utf-8", "replace")
                was_closed, self.closed, self.close_code = self.closed, True, code
                if not was_closed:          # answer the server's close with the same code
                    try:
                        self._send(OP_CLOSE, payload[:2], force=True)
                    except OSError:
                        pass
                raise Closed(f"closed by the server ({code}{': ' + reason if reason else ''})", code, reason)
            if opcode in (OP_TEXT, OP_BINARY):
                if first is not None:
                    raise Closed("a new data frame inside a fragmented message")
                first = opcode
            elif opcode == OP_CONT:
                if first is None:
                    raise Closed("a continuation frame with no message to continue")
            else:
                raise Closed(f"an unknown opcode {opcode:#x}")
            parts.append(payload)
            size += len(payload)
            if size > MAX_MESSAGE:
                raise Closed(f"a message over {MAX_MESSAGE} bytes")
            if fin:
                return first, b"".join(parts)

    def recv_text(self) -> str:
        """The next message as text (a binary one is decoded as UTF-8 too)."""
        _, payload = self.recv()
        return payload.decode("utf-8")

    def recv_json(self):
        return json.loads(self.recv_text())

    # ---- writing

    def _send(self, opcode: int, payload: bytes, *, force: bool = False) -> None:
        if self.closed and not force:
            raise Closed("the connection is closed", self.close_code)
        data = _frame(opcode, payload)
        with self._send_lock:
            self.sock.sendall(data)

    def send_text(self, text: str) -> None:
        self._send(OP_TEXT, text.encode("utf-8"))

    def send_binary(self, data: bytes) -> None:
        self._send(OP_BINARY, bytes(data))

    def send_json(self, obj) -> None:
        self.send_text(json.dumps(obj, separators=(",", ":"), ensure_ascii=False))

    def ping(self, payload: bytes = b"") -> None:
        self._send(OP_PING, payload)

    def close(self, code: int = 1000, reason: str = "") -> None:
        """Send a close frame (once). The server answers with its own, which a reader's `recv` then raises as
        Closed; `shutdown` ends the socket without waiting for it."""
        if self.closed:
            return
        self.closed = True
        try:
            self._send(OP_CLOSE, struct.pack("!H", code) + reason.encode("utf-8")[:123], force=True)
        except OSError:
            pass

    def shutdown(self) -> None:
        """Close the socket (a blocked reader then gets an error)."""
        self.closed = True
        for fn in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                fn()
            except OSError:
                pass


def connect(url: str, *, headers: dict | None = None, timeout: float | None = None,
            ssl_context: ssl.SSLContext | None = None) -> WebSocket:
    """Open `url` (ws://host[:port]/path or wss://...). `timeout` bounds the connect and the handshake only; the
    open socket blocks without one. `ssl_context` defaults to ssl.create_default_context() (system trust store,
    hostname checked)."""
    u = urlsplit(url)
    if u.scheme not in ("ws", "wss") or not u.hostname:
        raise ValueError(f"not a ws:// or wss:// URL: {url!r}")
    secure = u.scheme == "wss"
    port = u.port or (443 if secure else 80)
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    host_header = u.hostname if u.port is None else f"{u.hostname}:{u.port}"
    sock = socket.create_connection((u.hostname, port), timeout=timeout)
    try:
        if secure:
            ctx = ssl_context or ssl.create_default_context()
            sock = ctx.wrap_socket(sock, server_hostname=u.hostname)
        key = base64.b64encode(os.urandom(16)).decode()
        lines = [f"GET {path} HTTP/1.1", f"Host: {host_header}", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise HandshakeError("the connection ended during the handshake", head=buf)
            buf += chunk
            if len(buf) > MAX_HEAD and b"\r\n\r\n" not in buf:
                raise HandshakeError("the handshake response's head is too long", head=buf[:MAX_HEAD])
        head, rest = buf.split(b"\r\n\r\n", 1)
        status_line, *header_lines = head.decode("latin-1").split("\r\n")
        parts = status_line.split(" ", 2)
        status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
        if status != 101:
            raise HandshakeError(f"no upgrade: {status_line!r}", status, head)
        got = {}
        for line in header_lines:
            name, _, value = line.partition(":")
            got[name.strip().lower()] = value.strip()
        want = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        if got.get("sec-websocket-accept") != want:
            raise HandshakeError(f"Sec-WebSocket-Accept is {got.get('sec-websocket-accept')!r}, expected {want!r}",
                                 status, head)
        if "websocket" not in got.get("upgrade", "").lower():
            raise HandshakeError(f"Upgrade is {got.get('upgrade')!r}", status, head)
        sock.settimeout(None)               # reads block for as long as it takes
        return WebSocket(sock, rest, url=url)
    except BaseException:
        try:
            sock.close()
        except OSError:
            pass
        raise
