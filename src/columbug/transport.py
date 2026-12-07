# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""columbug's own stdio transport (SPEC §2, §6.1).

It spawns the server in its own process group, with exactly the environment it is given, and
bridges its pipes to the in-memory streams the SDK's ClientSession expects. All protocol
handling stays in the SDK. On top of the SDK's own transport it gives:

- the exit code or signal;
- an exact environment (nothing inherited);
- timestamped stderr lines, drained continuously so a flood never deadlocks the run;
- a JSON-RPC -32601 reply to any request the server sends to the client (sampling, elicitation,
  roots), so the server never hangs waiting for us;
- detection of non-protocol bytes on stdout;
- a bounded stop: close stdin, 2 s, SIGTERM the group, 2 s, SIGKILL the group (5 s at most).
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from contextlib import suppress
from dataclasses import dataclass, field

import anyio
import mcp_types as types
from anyio.abc import Process
from mcp.shared.message import SessionMessage

STDIN_GRACE_S = 2.0
TERM_GRACE_S = 2.0
KILL_REAP_S = 1.0
STDERR_KEEP_LINES = 5000
STDERR_LINE_MAX = 4000
NON_JSON_PREVIEW = 200


@dataclass
class StderrLine:
    t_ms: int
    process: str
    text: str


@dataclass
class Exit:
    code: int | None  # None while running
    t_ms: int

    @property
    def describe(self) -> str:
        if self.code is None:
            return "still running"
        if self.code < 0:
            return f"signal {-self.code}"
        return f"code {self.code}"


@dataclass
class ServerProcess:
    """One server process and its pipes. Start it inside a task group with `run`."""

    argv: list[str]
    env: dict[str, str]
    cwd: str
    label: str  # "A" or "B"
    t0: float = field(default_factory=time.monotonic)
    stderr: list[StderrLine] = field(default_factory=list)
    stderr_dropped: int = 0
    protocol_error: str | None = None  # first 200 bytes of non-protocol stdout
    exit: Exit | None = None
    stopping: bool = False
    exited: anyio.Event = field(default_factory=anyio.Event)
    _proc: Process | None = None
    _stdin_lock: anyio.Lock = field(default_factory=anyio.Lock)

    def now_ms(self) -> int:
        return int((time.monotonic() - self.t0) * 1000)

    async def spawn(self) -> None:
        """Start the process. Raises OSError when the command can't be started."""
        self._proc = await anyio.open_process(
            self.argv,
            env=self.env,
            cwd=self.cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc else None

    async def run(self, task_status=anyio.TASK_STATUS_IGNORED):
        """Bridge the pipes. Yields (via task_status) the session's (read_stream, write_stream)."""
        assert self._proc is not None
        proc = self._proc
        read_writer, read_stream = anyio.create_memory_object_stream[SessionMessage | Exception](64)
        write_stream, write_reader = anyio.create_memory_object_stream[SessionMessage](64)
        stdout_done = anyio.Event()

        async def write_raw(data: bytes) -> None:
            async with self._stdin_lock:
                with suppress(anyio.ClosedResourceError, anyio.BrokenResourceError, OSError):
                    await proc.stdin.send(data)

        async def refuse(req: types.JSONRPCRequest) -> None:
            err = {
                "jsonrpc": "2.0",
                "id": req.id,
                "error": {"code": types.METHOD_NOT_FOUND, "message": f"columbug does not support {req.method}"},
            }
            import json

            await write_raw((json.dumps(err) + "\n").encode())

        async def stdout_reader() -> None:
            buf = b""
            try:
                async for chunk in proc.stdout:
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        if not line.strip():
                            continue
                        if self.protocol_error is not None:
                            continue
                        try:
                            msg = types.jsonrpc_message_adapter.validate_json(line, by_name=False)
                        except ValueError:
                            self.protocol_error = line[:NON_JSON_PREVIEW].decode("utf-8", "replace")
                            await read_writer.aclose()  # pending calls end with "connection closed"
                            continue
                        if isinstance(msg, types.JSONRPCRequest) and msg.method != "ping":
                            await refuse(msg)
                            continue
                        with suppress(anyio.ClosedResourceError, anyio.BrokenResourceError):
                            await read_writer.send(SessionMessage(msg))
                if buf.strip() and self.protocol_error is None:
                    try:
                        types.jsonrpc_message_adapter.validate_json(buf, by_name=False)
                    except ValueError:
                        self.protocol_error = buf[:NON_JSON_PREVIEW].decode("utf-8", "replace")
            except (anyio.ClosedResourceError, anyio.BrokenResourceError, OSError):
                pass
            finally:
                stdout_done.set()
                with suppress(Exception):
                    await read_writer.aclose()

        async def stderr_reader() -> None:
            buf = b""
            try:
                async for chunk in proc.stderr:
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        self._keep_stderr(line)
                    if len(buf) > STDERR_LINE_MAX:
                        self._keep_stderr(buf)
                        buf = b""
                if buf:
                    self._keep_stderr(buf)
            except (anyio.ClosedResourceError, anyio.BrokenResourceError, OSError):
                pass

        async def stdin_writer() -> None:
            try:
                async with write_reader:
                    async for sm in write_reader:
                        data = sm.message.model_dump_json(by_alias=True, exclude_unset=True)
                        await write_raw((data + "\n").encode())
            except (anyio.ClosedResourceError, anyio.BrokenResourceError):
                pass

        async def waiter() -> None:
            code = await proc.wait()
            self.exit = Exit(code, self.now_ms())
            self.exited.set()
            # Let stdout drain what the process wrote before it died; the reader ends at EOF.

        async with anyio.create_task_group() as tg:
            tg.start_soon(stdout_reader)
            tg.start_soon(stderr_reader)
            tg.start_soon(stdin_writer)
            tg.start_soon(waiter)
            task_status.started((read_stream, write_stream))
            await self.exited.wait()
            # The process is gone: give stdout a moment to reach EOF (a surviving child can hold
            # the pipe open), then stop the pipe tasks.
            with anyio.move_on_after(1.0):
                await stdout_done.wait()
            tg.cancel_scope.cancel()
        with suppress(Exception):
            await read_writer.aclose()
        with suppress(Exception):
            await write_stream.aclose()

    def _keep_stderr(self, raw: bytes) -> None:
        text = raw.rstrip(b"\r").decode("utf-8", "replace")
        if len(text) > STDERR_LINE_MAX:
            text = text[:STDERR_LINE_MAX] + "…"
        if len(self.stderr) >= STDERR_KEEP_LINES:
            self.stderr_dropped += 1
            return
        self.stderr.append(StderrLine(self.now_ms(), self.label, text))

    async def stop(self) -> None:
        """Close stdin; after 2 s SIGTERM the group; after 2 s more SIGKILL it. Bounded at ~5 s."""
        self.stopping = True
        proc = self._proc
        if proc is None or self.exit is not None:
            return
        with anyio.CancelScope(shield=True):
            async with self._stdin_lock:
                with suppress(Exception):
                    await proc.stdin.aclose()
            with anyio.move_on_after(STDIN_GRACE_S):
                await self.exited.wait()
            if self.exit is None:
                self._signal_group(signal.SIGTERM)
                with anyio.move_on_after(TERM_GRACE_S):
                    await self.exited.wait()
            if self.exit is None:
                self._signal_group(signal.SIGKILL)
                with anyio.move_on_after(KILL_REAP_S):
                    await self.exited.wait()
        # Anything else left in the group (children that outlived the leader) goes too.
        self._signal_group(signal.SIGKILL)

    def _signal_group(self, sig: int) -> None:
        if self._proc is None:
            return
        with suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(self._proc.pid, sig)
