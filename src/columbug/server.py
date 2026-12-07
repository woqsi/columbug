# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""One live connection to a server under test: process + SDK ClientSession (SPEC §6.1)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

import anyio
import mcp_types as types
from mcp import ClientSession
from mcp.shared.exceptions import MCPError

from columbug.transport import ServerProcess

MAX_TOOL_PAGES = 100


class StartupFailed(Exception):
    """The server could not be started or initialised."""

    def __init__(self, message: str, exit_desc: str | None = None):
        super().__init__(message)
        self.exit_desc = exit_desc


@dataclass
class ToolInfo:
    name: str
    read_only: bool | None  # readOnlyHint as claimed (None = not set)
    idempotent: bool | None
    destructive: bool | None
    annotated: bool
    input_schema: dict
    output_schema: dict | None
    description: str = ""

    @classmethod
    def from_tool(cls, t: types.Tool) -> ToolInfo:
        a = t.annotations
        return cls(
            name=t.name,
            read_only=getattr(a, "read_only_hint", None) if a else None,
            idempotent=getattr(a, "idempotent_hint", None) if a else None,
            destructive=getattr(a, "destructive_hint", None) if a else None,
            annotated=bool(a and any(getattr(a, k, None) is not None for k in
                                     ("read_only_hint", "idempotent_hint", "destructive_hint", "open_world_hint"))),
            input_schema=t.input_schema if isinstance(t.input_schema, dict) else {},
            output_schema=t.output_schema if isinstance(t.output_schema, dict) else None,
            description=t.description or "",
        )


@dataclass
class Outcome:
    """What came back from one tools/call."""

    status: str  # "ok" | "error" | "rpc_error" | "timeout" | "closed"
    text: str = ""
    structured: Any = None
    rpc_error: tuple[int, str] | None = None
    schema_error: str | None = None
    duration_ms: int = 0

    @property
    def is_error(self) -> bool:
        return self.status in ("error", "rpc_error")


def result_text(result: types.CallToolResult) -> str:
    parts: list[str] = []
    for c in result.content or []:
        t = getattr(c, "type", None)
        if t == "text":
            parts.append(c.text)
        else:
            try:
                d = c.model_dump(mode="json", by_alias=True, exclude_none=True)
            except Exception:
                d = {"type": str(t)}
            if isinstance(d.get("data"), str) and len(d["data"]) > 64:
                d["data"] = d["data"][:64] + "…"
            parts.append(json.dumps(d, ensure_ascii=False, sort_keys=True))
    return "\n".join(parts)


@dataclass
class Connection:
    proc: ServerProcess
    startup_timeout_s: float
    tools: dict[str, ToolInfo] = field(default_factory=dict)
    session: ClientSession | None = None
    _run_done: anyio.Event = field(default_factory=anyio.Event)
    _close: anyio.Event = field(default_factory=anyio.Event)
    _session_done: anyio.Event = field(default_factory=anyio.Event)
    stopped: bool = False

    async def start(self, tg: anyio.abc.TaskGroup) -> None:
        """Spawn, initialise and list every tools/list page. Raises StartupFailed."""
        try:
            await self.proc.spawn()
        except OSError as e:
            raise StartupFailed(f"could not start the server: {e.strerror or e}") from None

        async def runner(task_status=anyio.TASK_STATUS_IGNORED):
            try:
                await self.proc.run(task_status=task_status)
            finally:
                self._run_done.set()

        read_stream, write_stream = await tg.start(runner)

        async def holder(task_status=anyio.TASK_STATUS_IGNORED):
            # The SDK session must be entered and exited in one task.
            try:
                async with ClientSession(read_stream, write_stream) as s:
                    task_status.started(s)
                    await self._close.wait()
            except Exception:  # noqa: BLE001 - teardown noise after the server is gone
                pass
            finally:
                self._session_done.set()

        self.session = await tg.start(holder)
        try:
            with anyio.fail_after(self.startup_timeout_s):
                await self.session.initialize()
                cursor = None
                for _ in range(MAX_TOOL_PAGES):
                    params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
                    res = await self.session.list_tools(params=params)
                    for t in res.tools:
                        self.tools[t.name] = ToolInfo.from_tool(t)
                    cursor = res.next_cursor
                    if not cursor:
                        break
        except TimeoutError:
            await self.stop()
            raise StartupFailed(f"server did not answer initialize/tools/list within {self.startup_timeout_s:g}s") from None
        except Exception as e:  # noqa: BLE001 - any failure here is a startup failure
            await self._settle_exit(0.5)
            if self.proc.protocol_error is not None:
                await self.stop()
                raise StartupFailed("server wrote non-protocol output to stdout: " + repr(self.proc.protocol_error)) from None
            desc = self.proc.exit.describe if self.proc.exit else None
            await self.stop()
            if desc:
                raise StartupFailed(f"server exited at startup ({desc})", desc) from None
            raise StartupFailed(f"server failed to start: {type(e).__name__}: {e}") from None

    async def _settle_exit(self, wait_s: float) -> None:
        with anyio.move_on_after(wait_s):
            await self.proc.exited.wait()

    async def call(self, tool: str, args: dict, timeout_s: float) -> Outcome:
        assert self.session is not None
        t0 = time.monotonic()
        req = types.CallToolRequest(params=types.CallToolRequestParams(name=tool, arguments=args))
        out: Outcome
        result = None
        with anyio.move_on_after(timeout_s) as scope:
            try:
                result = await self.session.send_request(req, types.CallToolResult)
            except MCPError as e:
                if e.code == types.CONNECTION_CLOSED and (self.proc.exit is not None or self.proc.protocol_error is not None
                                                          or await self._closed_soon()):
                    out = Outcome("closed")
                else:
                    out = Outcome("rpc_error", text=e.error.message, rpc_error=(e.code, e.error.message))
            except (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream):
                out = Outcome("closed")
            except Exception as e:  # noqa: BLE001 - a result the SDK can't parse
                out = Outcome("rpc_error", text=f"invalid result: {type(e).__name__}: {e}"[:2000], rpc_error=(-32603, str(e)[:500]))
        if scope.cancelled_caught:
            out = Outcome("timeout")
        elif result is not None:
            out = Outcome("error" if result.is_error else "ok", text=result_text(result), structured=result.structured_content)
            if not result.is_error:
                info = self.tools.get(tool)
                if info is not None and info.output_schema is not None:
                    try:
                        await self.session.validate_tool_result(tool, result)
                    except RuntimeError as e:
                        out.schema_error = str(e)[:300]
                    except Exception as e:  # noqa: BLE001
                        out.schema_error = f"{type(e).__name__}: {e}"[:300]
        out.duration_ms = int((time.monotonic() - t0) * 1000)
        return out

    async def _closed_soon(self) -> bool:
        await self._settle_exit(0.5)
        return self.proc.exit is not None

    async def stop(self) -> None:
        if self.stopped:
            return
        self.stopped = True
        with anyio.CancelScope(shield=True):
            await self.proc.stop()
            self._close.set()
            with anyio.move_on_after(2.0):
                await self._session_done.wait()
            with anyio.move_on_after(2.0):
                await self._run_done.wait()
