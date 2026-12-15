# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""One run = one variant × one repeat (SPEC §6.1, §7)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio

from columbug.config import Spec, Step, expand
from columbug.hook import HookError, HookRunner
from columbug.normalize import IDENTITY, PathNorm
from columbug.proxy import EgressProxy
from columbug.server import Connection, Outcome, StartupFailed, ToolInfo
from columbug.transport import ServerProcess
from columbug.world import WorldError, apply_ignore, changed_paths, snapshot_files, snapshot_sqlite, sqlite_skip

RUN_CAP_S = 300.0
POLL_MS = 50

FAULT_DESCRIPTIONS = {
    "baseline": "your script, one call at a time",
    "duplicate_call": "every write delivered twice, as some hosts do",
    "session_per_call": "fresh server process for every call",
    "second_process": "two server processes on the same data",
    "concurrent": "calls in a group sent at the same moment",
}

NODE_WORDS = ("node", "npx", "tsx")


@dataclass
class Message:
    level: str  # "fail" | "error" | "note"
    text: str
    detail: list[str] = field(default_factory=list)
    key: tuple | None = None  # §16.10: messages with the same key print once per variant (no-annotation NOTEs: the tool)


@dataclass
class CallRecord:
    n: int
    step: int | None
    turn: int | None
    tool: str
    args: dict
    duplicate: bool
    process: str
    status: str = "ok"  # ok | error | rpc_error | timeout | closed | malformed
    text: str = ""
    structured: Any = None
    schema_error: str | None = None
    duration_ms: int = 0
    unknown: bool = False
    raw_args: str | None = None  # model driver: the arguments as the model sent them
    sent_args: Any = None  # the arguments exactly as sent (raw paths); args holds the normalised form (§16.4)
    text_raw: str = ""  # the result text exactly as received; text holds the normalised form

    @property
    def is_error(self) -> bool:
        return self.status in ("error", "rpc_error")

    @property
    def sent(self) -> bool:
        return self.status != "malformed"

    def ref(self) -> str:
        """The where-label: `step S / call #n [(duplicate) ]tool(args)` (PRODUCT 2.5)."""
        head = f"turn {self.turn}" if self.turn is not None else f"step {self.step}"
        dup = "(duplicate) " if self.duplicate else ""
        return f"{head} / call #{self.n} {dup}{self.tool}({args_summary(self.args if self.raw_args is None else self.raw_args)})"

    def short_ref(self) -> str:
        return self.ref()


def _arg_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (list, tuple)):
        return "[…]" if v else "[]"
    if isinstance(v, dict):
        return "{…}" if v else "{}"
    return repr(v)


def args_summary(args: Any) -> str:
    """`key="value", n=1` for messages: escaped first, then cut to 60 characters on whole escapes (§16.12)."""
    from columbug.textsafe import cut_escaped, escape

    if isinstance(args, dict):
        s = ", ".join(f"{escape(str(k))}={escape(_arg_value(v))}" for k, v in args.items())
    else:
        s = escape(str(args))
    return cut_escaped(s, 60)


@dataclass
class Segment:
    kind: str  # startup | call | group | shutdown
    calls: list[CallRecord]
    step: int | None
    before: dict
    after: dict
    late_ms: int | None = None
    at_once: bool = False
    no_change: bool = False
    replies: tuple = ()  # a group sent at once: call indices (given order) in the order their replies arrived

    @property
    def label(self) -> str:
        if self.kind in ("startup", "shutdown"):
            return self.kind
        if len(self.calls) == 1:
            return self.calls[0].ref()
        c = self.calls[0]
        head = f"turn {c.turn}" if c.turn is not None else f"step {self.step}"
        return f"{head} (a group of {len(self.calls)} calls)"


@dataclass
class RunResult:
    test: str
    variant: str
    repeat: int
    order: tuple | None = None
    tools: dict[str, ToolInfo] = field(default_factory=dict)
    calls: list[CallRecord] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)
    before: dict = field(default_factory=dict)
    after: dict = field(default_factory=dict)
    seen_paths: set = field(default_factory=set)
    messages: list[Message] = field(default_factory=list)
    error: str | None = None
    not_run: list[int] = field(default_factory=list)
    stopped_early: bool = False
    egress: list = field(default_factory=list)
    stderr: list = field(default_factory=list)
    timeline: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0,
                                                 "cost_usd": 0.0, "requests": 0})
    model_text: list[str] = field(default_factory=list)
    attempted: list[str] = field(default_factory=list)  # model driver: every attempted tool name
    skipped: str | None = None
    duration_ms: int = 0
    model_run: bool = False
    cost_capped: bool = False  # §16.6: not run because of the cost cap (it sent no request)
    cap_stopped: bool = False  # §16.10: the cost cap stopped this run, before or after its first request
    norm: Any = None  # PathNorm for this run (§16.4)
    model_final_text: str | None = None
    final_answer: str | None = None  # the model's last finished reply text
    replay_of_repeat: int | None = None
    not_judged: list[str] = field(default_factory=list)  # §18: end-state checks skipped because the run ended in an error

    def fail(self, text: str, detail: list[str] | None = None) -> None:
        self.messages.append(Message("fail", text, detail or []))

    def note(self, text: str, detail: list[str] | None = None, key: tuple | None = None) -> None:
        self.messages.append(Message("note", text, detail or [], key))

    def set_error(self, text: str, detail: list[str] | None = None) -> None:
        if self.error is None:
            self.error = text
            self.messages.append(Message("error", text, detail or []))

    @property
    def not_run_reason(self) -> str | None:
        """§16.6: a run that was due but didn't happen."""
        if self.cost_capped:
            return "cost cap"
        if self.skipped:
            return "not applicable"
        return None

    @property
    def verdict(self) -> str:
        if self.not_run_reason:
            return "NOT RUN"
        if any(m.level == "fail" for m in self.messages):
            return "FAIL"
        if self.error:
            return "ERROR"
        return "PASS"


def stderr_tail(proc, n: int = 10) -> list[str]:
    lines = [x.text for x in (proc.stderr if proc is not None else [])][-n:]
    if not lines:
        return []
    return ["Last lines from the server's stderr:"] + ["  " + (x if len(x) <= 200 else x[:199] + "…") for x in lines]


def startup_message(e: StartupFailed, stderr) -> tuple[str, list[str]]:
    msg = str(e)
    tail = ["Last lines from the server's stderr:"] + ["  " + (x.text[:199] + "…" if len(x.text) > 200 else x.text)
                                                       for x in stderr[-10:]] if stderr else []
    if e.exit_desc is not None:
        return msg, ["columbug starts your server with HOME and TMPDIR outside the sandbox and almost nothing else from your "
                     "shell. If you start it with npx, tsx, volta or nvm, build first and run `node dist/index.js`, or add the "
                     "variable your launcher needs to `server.inherit_env`."] + tail
    if msg.startswith("server did not answer"):
        return msg, ["A cold `npx` can be slow. Build first and run `node dist/index.js`, or raise server.startup_timeout_s."] + tail
    if msg.startswith("server wrote non-protocol output"):
        head, _, first = msg.partition(": ")
        return head, [f"First 200 bytes: {first}", "On stdio, stdout is only for protocol messages. Send logs to stderr."]
    return msg, tail


def world_error_message(e: Exception) -> tuple[str, list[str]]:
    msg = str(e)
    if msg.startswith("hook changed the sandbox"):
        head, _, paths = msg.partition(": ")
        return "hook changed the sandbox", [f"A hook must only read. It changed: {paths}" if paths else "A hook must only read."]
    if msg.startswith("database locked"):
        db = msg.partition(": ")[2]
        return f"database locked: {db} stayed locked for 1 s", [
            "Something is holding a write lock on it while columbug tries to read."]
    return msg, []


class _Stop(Exception):
    """End the run's call loop (timeout, exit, error)."""


def server_env(spec: Spec, home: Path, tmp: Path, proxy_env: dict[str, str], sandbox: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "LANG": "C.UTF-8",
    }
    env.update(proxy_env)
    for name in spec.inherit_env:
        if name in os.environ:
            env[name] = os.environ[name]
    for k, v in spec.env.items():
        if spec.egress != "any" and k.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy", "node_use_env_proxy"):
            continue
        env[k] = expand(v, sandbox, spec.test_dir)
    if spec.egress != "any":
        env.update(proxy_env)
    env.pop("NO_PROXY", None)
    env.pop("no_proxy", None)
    return env


class Run:
    """Executes one run. Model-driver runs pass a `model_driver` that calls `call_tool`."""

    def __init__(self, spec: Spec, variant: str, repeat: int, order: dict[int, tuple] | None = None, model_driver=None):
        self.spec = spec
        self.variant = variant
        self.repeat = repeat
        self.order = order or {}
        self.model_driver = model_driver
        self.res = RunResult(spec.name, variant, repeat, order=tuple(sorted(self.order.items())) if self.order else None)
        self.t0 = time.monotonic()
        self.deadline = self.t0 + RUN_CAP_S
        self.label = "startup"
        self.conns: list[Connection] = []
        self.n = 0
        self.hook: HookRunner | None = None
        self.current: dict = {}
        self.norm: PathNorm = IDENTITY
        self.proc_turn = 0  # alternation counter for second_process

    # ---- timeline ---------------------------------------------------------------------------
    def now_ms(self) -> int:
        return int((time.monotonic() - self.t0) * 1000)

    def ev(self, kind: str, **data) -> None:
        self.res.timeline.append({"t_ms": self.now_ms(), "kind": kind, **data})

    # ---- world ------------------------------------------------------------------------------
    async def snap(self) -> dict:
        spec = self.spec
        w: dict = {}
        if spec.files is not None:
            w.update(snapshot_files(self.sandbox, spec.files, self.skip))
        for db in spec.sqlite:
            w.update(snapshot_sqlite(self.sandbox, db))
        if self.hook is not None:
            pre = snapshot_files(self.sandbox, ".", set())
            w.update(await self.hook.snapshot())
            post = snapshot_files(self.sandbox, ".", set())
            moved = changed_paths(pre, post)
            if moved:
                raise HookError("hook changed the sandbox: " + ", ".join(moved[:5]))
        w = apply_ignore(w, spec.ignore)
        self.res.seen_paths.update(w.keys())
        return w

    async def settle(self) -> tuple[dict, int | None]:
        """Poll every 50 ms for the whole settle window; returns (settled world, late ms or None)."""
        t_reply = time.monotonic()
        first = await self.snap()
        last = first
        late: int | None = None
        window = self.spec.settle_ms / 1000
        while True:
            elapsed = time.monotonic() - t_reply
            if elapsed >= window:
                break
            await anyio.sleep(min(POLL_MS / 1000, window - elapsed))
            s = await self.snap()
            if late is None and changed_paths(first, s):
                late = int((time.monotonic() - t_reply) * 1000)
            last = s
        if late is not None and not changed_paths(first, last):
            late = None
        self.ev("settle", ms=int((time.monotonic() - t_reply) * 1000), late_ms=late)
        return last, late

    def add_segment(self, seg: Segment) -> None:
        self.res.segments.append(seg)
        paths = changed_paths(seg.before, seg.after)
        if paths:
            self.ev("world_diff", at=seg.label, paths=paths)
        self.current = seg.after

    # ---- servers ----------------------------------------------------------------------------
    async def start_conn(self, label: str, tg) -> Connection:
        spec = self.spec
        sb = str(self.sandbox)
        argv = [expand(a, sb, spec.test_dir) for a in spec.command]
        cwd = expand(spec.cwd, sb, spec.test_dir)
        if not os.path.isabs(cwd):
            cwd = str((self.sandbox / cwd).resolve())
        conn = Connection(ServerProcess(argv, self.env, cwd, label, t0=self.t0), spec.startup_timeout_s)
        self.ev("start", process=label, argv=argv)
        try:
            await conn.start(tg)
        except StartupFailed:
            self.res.stderr.extend(conn.proc.stderr)
            raise
        self.conns.append(conn)
        return conn

    async def stop_all(self) -> None:
        for c in list(self.conns):
            await c.stop()
            self.res.stderr.extend(c.proc.stderr)
            if c.proc.exit is not None:
                self.ev("exit", process=c.proc.label, code=c.proc.exit.code)
        self.conns.clear()

    # ---- calls ------------------------------------------------------------------------------
    def tools(self) -> dict[str, ToolInfo]:
        return self.res.tools

    def is_read_only(self, tool: str) -> bool:
        t = self.res.tools.get(tool)
        return bool(t and t.read_only is True)

    async def send(self, conn: Connection, tool: str, args: dict, step: int | None, turn: int | None,
                   duplicate: bool = False) -> CallRecord:
        self.n += 1
        rec = CallRecord(self.n, step, turn, tool, self.norm.value(args), duplicate, conn.proc.label, sent_args=args)
        self.res.calls.append(rec)
        if tool not in self.res.tools:
            rec.unknown = True
            self.res.fail(f"{rec.ref()} unknown tool {tool}.",
                          ["The server's tool list does not include it. Check the spelling against `columbug init`."])
        self.label = rec.short_ref()
        self.ev("call", n=rec.n, step=step, turn=turn, tool=tool, args=args, duplicate=duplicate, process=rec.process)
        remaining = self.deadline - time.monotonic()
        timeout = max(0.01, min(self.spec.timeout_s, remaining))
        if duplicate:
            self.ev("fault", fault="duplicate_call", n=rec.n, of=rec.n - 1)
        out: Outcome = await conn.call(tool, args, timeout)
        rec.status, rec.text_raw, rec.structured, rec.schema_error, rec.duration_ms = (
            out.status, out.text, out.structured, out.schema_error, out.duration_ms)
        rec.text = self.norm.text(out.text)
        if out.status == "timeout":
            rec.timeout_s = timeout  # type: ignore[attr-defined]
            rec.run_cap = timeout < self.spec.timeout_s  # type: ignore[attr-defined]
        self.ev("result", n=rec.n, status=rec.status, is_error=rec.is_error, text=rec.text_raw[:2048], ms=rec.duration_ms)
        return rec

    def check_outcome(self, rec: CallRecord, conn: Connection | None) -> None:
        """Raise _Stop after a timeout or an exit; record the FAIL/ERROR."""
        if rec.status == "timeout":
            if getattr(rec, "run_cap", False):
                self.res.fail(f"call #{rec.n} timed out after {int(RUN_CAP_S)}s (the whole-run cap)",
                              [rec.ref(), "The remaining steps were not run."])
            else:
                n = self.spec.timeout_s
                n_txt = f"{int(n)}s" if float(n).is_integer() else f"{n:g}s"
                self.res.fail(f"call #{rec.n} timed out after {n_txt}",
                              [rec.ref(), "The remaining steps were not run. If this call is slow on purpose, raise timeout_s "
                               "in the test file."])
            raise _Stop()
        if rec.status == "closed":
            proc = conn.proc if conn else None
            if proc is not None and proc.protocol_error is not None:
                self.res.set_error("server wrote non-protocol output to stdout",
                                   [f"First 200 bytes: {proc.protocol_error!r}",
                                    "On stdio, stdout is only for protocol messages. Send logs to stderr."])
            else:
                desc = proc.exit.describe if proc is not None and proc.exit else "connection closed"
                self.res.fail(f"server exited ({desc}) after call #{rec.n}",
                              [rec.ref(), "The remaining steps were not run."] + stderr_tail(proc))
            raise _Stop()
        if rec.schema_error and rec.status == "ok":
            self.res.fail(f"{rec.ref()} result doesn't match outputSchema.", [rec.schema_error[:200]])

    def pick(self, k: int) -> Connection:
        if self.variant == "second_process" and len(self.conns) > 1:
            return self.conns[k % 2]
        return self.conns[0]

    async def restart(self, tg) -> None:
        """session_per_call: stop the server and start a fresh one; changes go to `startup`."""
        before = self.current
        self.label = "startup"
        self.ev("fault", fault="session_per_call")
        await self.stop_all()
        await self.start_conn("A", tg)
        after, late = await self.settle()
        self.add_segment(Segment("startup", [], None, before, after, late))

    async def one_call(self, tool: str, args: dict, step: int | None, turn: int | None, conn: Connection,
                       no_change: bool, tg) -> CallRecord:
        """Send one call (plus its duplicate under duplicate_call), settle, record segments."""
        before = self.current
        rec = await self.send(conn, tool, args, step, turn)
        self.check_outcome(rec, conn)
        after, late = await self.settle()
        self.add_segment(Segment("call", [rec], step, before, after, late, no_change=no_change))
        if self.variant == "duplicate_call" and not self.is_read_only(tool):
            before2 = self.current
            dup = await self.send(conn, tool, args, step, turn, duplicate=True)
            self.check_outcome(dup, conn)
            after2, late2 = await self.settle()
            self.add_segment(Segment("call", [dup], step, before2, after2, late2, no_change=no_change))
        return rec

    async def call_tool(self, tool: str, args: dict, turn: int, tg) -> CallRecord:
        """Model driver entry point: one tool call in model order."""
        if self.variant == "session_per_call" and self.calls_made > 0:
            await self.restart(tg)
        conn = self.pick(self.calls_made)
        self.calls_made += 1
        return await self.one_call(tool, args, None, turn, conn, False, tg)

    async def run_step(self, step: Step, tg) -> None:
        sb = str(self.sandbox)
        calls = [(c.tool, expand(c.args, sb, self.spec.test_dir)) for c in step.calls]
        if step.group and step.index in self.order:
            calls = [calls[i] for i in self.order[step.index]]
        at_once = step.group and self.variant in ("concurrent", "second_process")
        if not at_once:
            for tool, args in calls:
                if self.variant == "session_per_call" and self.calls_made > 0:
                    await self.restart(tg)
                conn = self.pick(self.step_k)
                self.calls_made += 1
                await self.one_call(tool, args, step.index, None, conn, step.no_change, tg)
            self.step_k += 1
            return
        # the group, at once
        before = self.current
        recs: list[CallRecord | None] = [None] * len(calls)
        conns = [self.conns[i % len(self.conns)] if self.variant == "second_process" else self.conns[0]
                 for i in range(len(calls))]
        self.ev("fault", fault=self.variant, step=step.index, calls=len(calls))

        replies: list[int] = []

        async def go(i: int) -> None:
            recs[i] = await self.send(conns[i], calls[i][0], calls[i][1], step.index, None)
            replies.append(i)

        async with anyio.create_task_group() as g:
            for i in range(len(calls)):
                g.start_soon(go, i)
                await anyio.sleep(0)
        self.calls_made += len(calls)
        self.step_k += 1
        done = [r for r in recs if r is not None]
        stop = None
        for r, c in zip(done, conns):
            try:
                self.check_outcome(r, c)
            except _Stop as e:
                stop = stop or e
        if stop:
            raise stop
        after, late = await self.settle()
        self.add_segment(Segment("group", done, step.index, before, after, late, at_once=True, no_change=step.no_change,
                                 replies=tuple(replies)))

    # ---- the run ----------------------------------------------------------------------------
    async def execute(self) -> RunResult:
        spec = self.spec
        res = self.res
        self.calls_made = 0
        self.step_k = 0
        rundir = Path(tempfile.mkdtemp(prefix="columbug-"))
        self.rundir = rundir
        self.sandbox = (rundir / "sandbox")
        home, tmp = rundir / "home", rundir / "tmp"
        try:
            if spec.sandbox is not None:
                shutil.copytree(spec.sandbox, self.sandbox, symlinks=True)
            else:
                self.sandbox.mkdir()
            raw_sandbox = str(self.sandbox)
            self.sandbox = self.sandbox.resolve()
            home.mkdir()
            tmp.mkdir()
            self.folders = {"{sandbox}": str(self.sandbox), "{home}": str(home.resolve()), "{tmp}": str(tmp.resolve())}
            self.norm = PathNorm({"{sandbox}": raw_sandbox, "{home}": str(home), "{tmp}": str(tmp)})
            res.norm = self.norm
            self.skip = sqlite_skip(spec.sqlite)
            proxy = EgressProxy(spec.egress, lambda: self.label, self.t0)
            await proxy.start()
            self.env = server_env(spec, home.resolve(), tmp.resolve(), proxy.env(), str(self.sandbox))
            if spec.hook is not None:
                hook_env = {k: v for k, v in self.env.items() if "proxy" not in k.lower()}
                self.hook = HookRunner(spec.hook[0], spec.hook[1], self.sandbox, hook_env)
            try:
                async with anyio.create_task_group() as tg:
                    try:
                        await self._body(tg)
                    finally:
                        with anyio.CancelScope(shield=True):
                            await self._finish()
                        tg.cancel_scope.cancel()
            finally:
                await proxy.stop()
                res.egress = proxy.attempts
                for a in proxy.attempts:
                    self.ev("egress", host=a.host, port=a.port, method=a.method, allowed=a.allowed, at=a.label)
                if self.hook is not None:
                    await self.hook.close()
        finally:
            shutil.rmtree(rundir, ignore_errors=True)
            res.duration_ms = self.now_ms()
        return res

    async def _body(self, tg) -> None:
        spec, res = self.spec, self.res
        try:
            self.label = "startup"
            zero = await self.snap()
            self.current = zero
            n_procs = 2 if self.variant == "second_process" else 1
            for i in range(n_procs):
                conn = await self.start_conn("AB"[i], tg)
                if i == 0:
                    res.tools = dict(conn.tools)
                    self.ev("tools_list", tools=sorted(conn.tools))
            after, late = await self.settle()
            self.add_segment(Segment("startup", [], None, zero, after, late))
            res.before = after
        except StartupFailed as e:
            res.set_error(*startup_message(e, self.res.stderr))
            res.before = self.current
            return
        except (HookError, WorldError) as e:
            res.set_error(*world_error_message(e))
            return
        try:
            if self.model_driver is not None:
                await self.model_driver(self, tg)
            else:
                for st in spec.script or []:
                    if time.monotonic() >= self.deadline:
                        last = res.calls[-1].n if res.calls else 0
                        res.fail(f"call #{last} timed out after {int(RUN_CAP_S)}s (the whole-run cap)",
                                 ["The remaining steps were not run."])
                        raise _Stop()
                    await self.run_step(st, tg)
        except _Stop:
            res.stopped_early = True
            done_steps = {c.step for c in res.calls if c.step is not None}
            res.not_run = [s.index for s in spec.script or [] if s.index not in done_steps]
        except StartupFailed as e:  # a session_per_call restart
            res.set_error(*startup_message(e, self.res.stderr))
            res.stopped_early = True
            done_steps = {c.step for c in res.calls if c.step is not None}
            res.not_run = [s.index for s in spec.script or [] if s.index not in done_steps]
        except (HookError, WorldError) as e:
            res.set_error(*world_error_message(e))

    async def _finish(self) -> None:
        res = self.res
        before = self.current
        self.label = "shutdown"
        await self.stop_all()
        if res.error and not res.segments:
            res.after = before
            return
        try:
            after = await self.snap()
        except (HookError, WorldError) as e:
            res.set_error(*world_error_message(e))
            res.after = before
            return
        self.add_segment(Segment("shutdown", [], None, before, after))
        res.after = after
        if not res.before:
            res.before = res.segments[0].after if res.segments else after
        for line in res.stderr:
            res.timeline.append({"t_ms": line.t_ms, "kind": "stderr", "process": line.process, "line": line.text})
        res.timeline.sort(key=lambda e: e["t_ms"])


async def execute(spec: Spec, variant: str, repeat: int, order: dict | None = None, model_driver=None) -> RunResult:
    return await Run(spec, variant, repeat, order, model_driver).execute()
