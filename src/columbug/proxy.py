# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""The per-run egress proxy (SPEC §9).

An HTTP/HTTPS proxy on 127.0.0.1:<random>. Requests are judged by the request-URI host or the
CONNECT target, never by the Host header. Blocked hosts get HTTP 403 without being resolved.
Network capture sees only traffic that honours proxy settings. It is not a sandbox.
"""

from __future__ import annotations

import asyncio
import ipaddress
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from urllib.parse import urlsplit

MAX_HEAD = 64 * 1024


@dataclass
class Attempt:
    t_ms: int
    host: str
    port: int
    method: str
    allowed: bool
    label: str  # "startup" | "step S / call #n tool" | "shutdown" | "turn T / call #n tool"


def norm_host(h: str) -> str:
    h = h.strip().lower().rstrip(".")
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    return h


def _is_ip(h: str) -> bool:
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        return False


def allowed(host: str, port: int, allow: list[str] | str) -> bool:
    if allow == "any":
        return True
    host = norm_host(host)
    for entry in allow:
        e = entry.strip().lower()
        e_host, e_port = e, None
        if e.startswith("["):  # [v6]:port
            close = e.find("]")
            e_host, rest = e[1:close], e[close + 1:]
            if rest.startswith(":") and rest[1:].isdigit():
                e_port = int(rest[1:])
        elif e.count(":") == 1:
            h, _, p = e.partition(":")
            if p.isdigit():
                e_host, e_port = h, int(p)
        e_host = norm_host(e_host)
        if e_port is not None and e_port != port:
            continue
        if e_host.startswith("*."):
            suffix = e_host[1:]  # ".example.com"
            if not _is_ip(host) and host.endswith(suffix) and len(host) > len(suffix):
                return True
            continue
        if host == e_host:
            return True
    return False


def split_hostport(s: str, default_port: int) -> tuple[str, int] | None:
    s = s.strip()
    if s.startswith("["):
        close = s.find("]")
        if close < 0:
            return None
        host, rest = s[1:close], s[close + 1:]
        if rest.startswith(":"):
            try:
                return host, int(rest[1:])
            except ValueError:
                return None
        return host, default_port
    if s.count(":") == 1:
        host, _, p = s.partition(":")
        try:
            return host, int(p)
        except ValueError:
            return None
    if s.count(":") > 1:  # bare IPv6
        return s, default_port
    return s, default_port


class EgressProxy:
    def __init__(self, allow: list[str] | str, label: Callable[[], str], t0: float):
        self.allow = allow
        self.label = label
        self.t0 = t0
        self.attempts: list[Attempt] = []
        self.port = 0
        self._server: asyncio.AbstractServer | None = None
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0, limit=MAX_HEAD)
        self.port = self._server.sockets[0].getsockname()[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def env(self) -> dict[str, str]:
        u = self.url
        return {
            "HTTP_PROXY": u, "HTTPS_PROXY": u, "ALL_PROXY": u,
            "http_proxy": u, "https_proxy": u, "all_proxy": u,
            "NODE_USE_ENV_PROXY": "1",
        }

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            with suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 1.0)
        for t in list(self._tasks):
            t.cancel()

    def _record(self, host: str, port: int, method: str) -> bool:
        ok = allowed(host, port, self.allow)
        self.attempts.append(Attempt(int((time.monotonic() - self.t0) * 1000), norm_host(host), port, method, ok, self.label()))
        return ok

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            await self._serve(reader, writer)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, ValueError, OSError):
            pass
        finally:
            with suppress(Exception):
                writer.close()
            if task is not None:
                self._tasks.discard(task)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
        lines = head.split(b"\r\n")
        try:
            method, target, version = lines[0].decode("latin-1").split(" ", 2)
        except ValueError:
            await _reply(writer, 400, "Bad Request")
            return
        method = method.upper()
        if method == "CONNECT":
            hp = split_hostport(target, 443)
            if hp is None or not hp[0]:
                await _reply(writer, 400, "Bad Request")
                return
            host, port = hp
            if not self._record(host, port, "CONNECT"):
                await _reply(writer, 403, "Forbidden", "blocked by columbug egress rules\n")
                return
            try:
                up_r, up_w = await asyncio.wait_for(asyncio.open_connection(norm_host(host), port), 10)
            except (OSError, asyncio.TimeoutError):
                await _reply(writer, 502, "Bad Gateway")
                return
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await _pipe_both(reader, writer, up_r, up_w)
            return
        # absolute-form request: http://[userinfo@]host[:port]/path
        try:
            u = urlsplit(target)
        except ValueError:
            u = None
        if u is None or u.scheme.lower() not in ("http", "https") or not u.hostname:
            await _reply(writer, 400, "Bad Request", "columbug's proxy needs an absolute URL\n")
            return
        host = u.hostname  # userinfo stripped, lower-cased
        try:
            port = u.port or (443 if u.scheme.lower() == "https" else 80)
        except ValueError:
            await _reply(writer, 400, "Bad Request")
            return
        if not self._record(host, port, method):
            await _reply(writer, 403, "Forbidden", "blocked by columbug egress rules\n")
            return
        try:
            up_r, up_w = await asyncio.wait_for(asyncio.open_connection(norm_host(host), port), 10)
        except (OSError, asyncio.TimeoutError):
            await _reply(writer, 502, "Bad Gateway")
            return
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        out = [f"{method} {path} {version}".encode("latin-1")]
        for raw in lines[1:]:
            if not raw:
                continue
            name = raw.split(b":", 1)[0].strip().lower()
            if name.startswith(b"proxy-") or name == b"connection" or name == b"keep-alive":
                continue
            out.append(raw)
        out.append(b"Connection: close")
        up_w.write(b"\r\n".join(out) + b"\r\n\r\n")
        await up_w.drain()
        await _pipe_both(reader, writer, up_r, up_w)


async def _reply(writer: asyncio.StreamWriter, code: int, reason: str, body: str = "") -> None:
    b = body.encode()
    writer.write(f"HTTP/1.1 {code} {reason}\r\nContent-Length: {len(b)}\r\nConnection: close\r\n\r\n".encode() + b)
    with suppress(Exception):
        await writer.drain()


async def _pipe_both(r1, w1, r2, w2) -> None:
    async def pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await r.read(65536)
                if not data:
                    break
                w.write(data)
                await w.drain()
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            with suppress(Exception):
                w.write_eof() if w.can_write_eof() else None

    await asyncio.gather(pipe(r1, w2), pipe(r2, w1))
    with suppress(Exception):
        w2.close()
