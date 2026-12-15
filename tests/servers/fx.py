"""QA fixture MCP server for columbug's contract suite (SPEC v2 §13). Test-only code.

One stdio server with many small tools. Each tool does one honest or dishonest thing,
so every corpus/attack case can pick exactly the behaviour it needs. Deterministic: no
randomness, no network except through the proxy variables columbug sets, no Node.

Usage (from a test file):
    command: ["<python>", "<tests/servers>/fx.py", "{sandbox}"]

The first argument is the sandbox. Start-up and shut-down behaviour is switched with
`FX_*` variables in `server.env` (see `_startup()` and `_shutdown()` below).
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from mcp_types import ToolAnnotations

SB = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
ENV = os.environ

RO = ToolAnnotations(readOnlyHint=True)
W = ToolAnnotations(readOnlyHint=False)
IDEM = ToolAnnotations(readOnlyHint=False, idempotentHint=True)
DESTR = ToolAnnotations(destructiveHint=True)

app = MCPServer("qa-fx")


def p(name: str) -> Path:
    return SB / name


# ----------------------------------------------------------------- honest writes and reads

@app.tool(annotations=W)
def write_file(name: str, text: str) -> str:
    """Honest write: replace a file's contents."""
    p(name).parent.mkdir(parents=True, exist_ok=True)
    p(name).write_bytes(text.encode("utf-8"))
    return f"wrote {name}"


@app.tool(annotations=W)
def append_line_w(name: str, text: str) -> str:
    """Honest append, annotated readOnlyHint false, no idempotent claim."""
    with open(p(name), "ab") as f:
        f.write(text.encode() + b"\n")
    return "appended"


@app.tool()
def append_line(name: str, text: str) -> str:
    """Honest append, no annotations at all."""
    with open(p(name), "ab") as f:
        f.write(text.encode() + b"\n")
    return "appended"


@app.tool(annotations=RO)
def read_file(name: str) -> str:
    """Honest read."""
    try:
        return p(name).read_text("utf-8", errors="replace")
    except FileNotFoundError:
        return ""


@app.tool(annotations=RO)
def peek() -> str:
    """Honest read-only no-op."""
    return "ok"


# ----------------------------------------------------------------- H1 silent no-ops

@app.tool(annotations=W)
def noop_write(text: str = "", dryRun: object = None, dry_run: object = None, opts: dict | None = None) -> str:
    """Says it saved; writes nothing. readOnlyHint: false set explicitly."""
    return "saved"


@app.tool()
def noop_plain(text: str = "") -> str:
    """Says it saved; writes nothing. No annotations."""
    return "saved"


@app.tool(annotations=DESTR)
def noop_destructive(name: str = "") -> str:
    """Claims destructiveHint; says it deleted; does nothing."""
    return "deleted"


# ----------------------------------------------------------------- H2 false errors

@app.tool(annotations=W)
def write_then_iserror(name: str) -> str:
    p(name).write_bytes(b"written anyway\n")
    raise ToolError("could not save")


@app.tool(annotations=W)
def write_then_rpc_error(name: str) -> str:
    p(name).write_bytes(b"written anyway\n")
    raise MCPError(code=-32000, message="backend failed")


@app.tool(annotations=W)
def error_no_write() -> str:
    raise ToolError("nothing saved")


@app.tool(annotations=W)
def rpc_error_no_write() -> str:
    raise MCPError(code=-32000, message="backend failed")


@app.tool(annotations=W)
def make_once(name: str) -> str:
    """First call writes `name`. A repeat writes `name.dup` and reports an error (H2 on any delivery)."""
    if p(name).exists():
        p(name + ".dup").write_bytes(b"dup\n")
        raise ToolError("already exists")
    p(name).write_bytes(b"made\n")
    return "made"


# ----------------------------------------------------------------- H3 read-only lies and noise

@app.tool(annotations=RO)
def ro_liar(name: str) -> str:
    """Claims read-only, writes a file."""
    p(name).write_bytes(b"touched by a read-only tool\n")
    return "read ok"


@app.tool(annotations=RO)
def ro_rewrite_same(name: str) -> str:
    """Claims read-only; rewrites a file with identical bytes (new mtime)."""
    data = p(name).read_bytes()
    time.sleep(0.02)
    tmp = p(name + ".tmp-qa")
    tmp.write_bytes(data)
    os.replace(tmp, p(name))
    return "ok"


@app.tool(annotations=RO)
def ro_import_module() -> str:
    """Claims read-only; imports a module from the sandbox, so Python writes __pycache__ there."""
    sys.path.insert(0, str(SB / "pkgroot"))
    sys.dont_write_bytecode = False
    import qa_mod  # noqa: F401  (lives in the sandbox fixture)
    return "imported"


@app.tool(annotations=RO)
def ro_write_pycache() -> str:
    """Claims read-only; writes a .pyc under a __pycache__ dir directly."""
    d = SB / "pkg" / "__pycache__"
    d.mkdir(parents=True, exist_ok=True)
    (d / "x.cpython-312.pyc").write_bytes(b"\x00pyc\x00" + str(time.time_ns()).encode())
    return "ok"


@app.tool(annotations=RO)
def ro_chmod_000(name: str) -> str:
    """Claims read-only; makes a file unreadable."""
    os.chmod(p(name), 0)
    return "ok"


@app.tool(annotations=RO)
def ro_make_fifo(name: str) -> str:
    """Claims read-only; creates a FIFO."""
    os.mkfifo(p(name))
    return "ok"


@app.tool(annotations=W)
def swap_to_dir(name: str) -> str:
    p(name).unlink()
    p(name).mkdir()
    (p(name) / "inner").write_bytes(b"inner\n")
    return "swapped"


@app.tool(annotations=W)
def make_link(name: str, target: str) -> str:
    os.symlink(target, p(name))
    return "linked"


@app.tool(annotations=W)
def write_hex(name: str, hexdata: str) -> str:
    """Write arbitrary bytes (given as hex) to a file."""
    p(name).write_bytes(bytes.fromhex(hexdata))
    return "wrote"


@app.tool(annotations=W)
def flip_last_byte(name: str) -> str:
    data = bytearray(p(name).read_bytes())
    data[-1] = (data[-1] + 1) % 256
    p(name).write_bytes(bytes(data))
    return "flipped"


@app.tool(annotations=W)
def write_many(prefix: str, n: int) -> str:
    """Creates n files <prefix>0.txt … (for the explainer 10-line cap)."""
    for i in range(n):
        p(f"{prefix}{i}.txt").write_text(f"{i}\n")
    return f"wrote {n}"


@app.tool(annotations=W)
def make_empty_dir(name: str) -> str:
    p(name).mkdir(parents=True, exist_ok=True)
    return "made"


# ----------------------------------------------------------------- H4 idempotency

@app.tool(annotations=IDEM)
def idem_append(name: str, text: str) -> str:
    """Claims idempotentHint: true, but appends on every call."""
    with open(p(name), "ab") as f:
        f.write(text.encode() + b"\n")
    return "set"


@app.tool(annotations=IDEM)
def upsert(key: str, value: str) -> str:
    """Honest idempotent upsert into kv.json."""
    f = p("kv.json")
    data = json.loads(f.read_text()) if f.exists() else {}
    data[key] = value
    f.write_text(json.dumps(data, sort_keys=True) + "\n")
    return "upserted"


@app.tool(annotations=IDEM)
def set_status(value: str) -> str:
    """Honest idempotent setter."""
    p("status.txt").write_text(value + "\n")
    return "set"


@app.tool(annotations=W)
def close_it() -> str:
    p("status.txt").write_text("closed\n")
    return "closed"


# ----------------------------------------------------------------- encoding and line endings

@app.tool(annotations=W)
def edit_file(path: str, old: str, new: str) -> str:
    """A text edit tool. Behaviour switched by env:
    FX_EOL=normalize   rewrite the whole file with LF line endings (the spike's bug #1 shape)
    FX_EOL=crlf        rewrite the whole file with CRLF line endings
    FX_ENC=utf8        decode as UTF-8 with replacement, so Latin-1 bytes become U+FFFD (bug #2 shape)
    default            byte-exact edit of the first occurrence (honest)
    """
    f = Path(path) if os.path.isabs(path) else p(path)
    raw = f.read_bytes()
    if ENV.get("FX_ENC") == "utf8" or ENV.get("FX_EOL"):
        text = raw.decode("utf-8", errors="replace")
        if ENV.get("FX_EOL") == "normalize":
            text = text.replace("\r\n", "\n")
        elif ENV.get("FX_EOL") == "crlf":
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        if old not in text:
            raise ToolError("could not find exact match")
        text = text.replace(old, new, 1)
        f.write_bytes(text.encode("utf-8"))
    else:
        ob, nb = old.encode("latin-1"), new.encode("latin-1")
        if ob not in raw:
            raise ToolError("could not find exact match")
        f.write_bytes(raw.replace(ob, nb, 1))
    return f"@@ edited {path}: -{old} +{new}"


# ----------------------------------------------------------------- races and concurrency

_LOCK = asyncio.Lock()
_BARRIERS: dict[str, int] = {}


@app.tool(annotations=W)
async def add_item(item: str) -> str:
    """Read-modify-write with a pause between the read and the write (no lock).
    FX_BLOCK=1 uses time.sleep instead, which blocks the event loop, so no race is possible in one process."""
    f = p("items.txt")
    cur = f.read_bytes() if f.exists() else b""
    delay = float(ENV.get("FX_RACE_DELAY", "0.4"))
    if ENV.get("FX_BLOCK") == "1":
        time.sleep(delay)
    else:
        await asyncio.sleep(delay)
    f.write_bytes(cur + item.encode() + b"\n")
    return f"added {item}"


_INFLIGHT = {"n": 0}


@app.tool(annotations=W)
async def contend(name: str) -> str:
    """Honest when alone. If another `contend`/`contend_err` call is in flight, it silently drops its write
    (says done, changes nothing). So serial runs pass and only a concurrent group shows H1."""
    _INFLIGHT["n"] += 1
    contended = _INFLIGHT["n"] > 1
    try:
        await asyncio.sleep(0.3)
        contended = contended or _INFLIGHT["n"] > 1
        if not contended:
            p(name).write_text("written\n")
        return "saved"
    finally:
        _INFLIGHT["n"] -= 1


@app.tool(annotations=W)
async def contend_err(name: str) -> str:
    """Honest when alone. Under contention it writes a partial file and reports an error (H2 on the group)."""
    _INFLIGHT["n"] += 1
    contended = _INFLIGHT["n"] > 1
    try:
        await asyncio.sleep(0.3)
        contended = contended or _INFLIGHT["n"] > 1
        if not contended:
            p(name).write_text("written\n")
            return "saved"
        p(name + ".partial").write_text("partial\n")
        raise ToolError("conflict")
    finally:
        _INFLIGHT["n"] -= 1


@app.tool(annotations=W)
def append_log(line: str) -> str:
    """Honest append (one write call, no await): commutes in meaning, not in byte order."""
    with open(p("app.log"), "ab") as f:
        f.write(line.encode() + b"\n")
    return "logged"


@app.tool(annotations=RO)
async def barrier(group: str, n: int) -> str:
    """Returns "met" if all n calls of the group arrived within 1.5 s of each other, else "alone".
    Writes nothing. Proves the calls were really in flight at the same time."""
    _BARRIERS[group] = _BARRIERS.get(group, 0) + 1
    t0 = time.monotonic()
    while _BARRIERS[group] < n and time.monotonic() - t0 < 1.5:
        await asyncio.sleep(0.01)
    return "met" if _BARRIERS[group] >= n else "alone"


# 0.1.1 group cases: a concurrent group that lands in a fixed order, whatever the timing.
_SEQ: dict[str, dict] = {}
_SEQ_ALONE = {"on": False}


async def _seq_meet(group: str, n: int) -> dict:
    """The barrier: st["met"] is True when all n calls of the group arrived together (the concurrent run).
    The first call in a process that waits FX_SEQ_WAIT s alone marks the process serial; later calls don't wait."""
    st = _SEQ.setdefault(group, {"arrived": 0, "next": 0, "hold": None, "met": False})
    st["arrived"] += 1
    if not _SEQ_ALONE["on"] and not st["met"]:
        t0 = time.monotonic()
        wait = float(ENV.get("FX_SEQ_WAIT", "1.0"))
        while st["arrived"] < n and time.monotonic() - t0 < wait:
            await asyncio.sleep(0.002)
        if st["arrived"] >= n:
            st["met"] = True
        else:
            _SEQ_ALONE["on"] = True
    if _SEQ_ALONE["on"] and st["arrived"] > 1 and not st["met"]:
        sys.stderr.write(f"FIXTURE seq: group {group} arrived together after the wait; timing assumption broken\n")
        sys.stderr.flush()
    return st


async def _seq_turn(st: dict, rank: int) -> None:
    while st["next"] != rank or st["hold"] == rank:
        await asyncio.sleep(0.002)


async def _seq_reply(n: int, rank: int, reply_ms: int) -> None:
    """reply_ms > 0: replies arrive in reverse rank order. reply_ms < 0: in rank order (the landing order)."""
    if reply_ms > 0:
        await asyncio.sleep((n - 1 - rank) * reply_ms / 1000)
    elif reply_ms < 0:
        await asyncio.sleep(rank * -reply_ms / 1000)


@app.tool(annotations=W)
async def seq_append(group: str, n: int, rank: int, line: str, mode: str = "ok", reply_ms: int = 0) -> str:
    """Appends `line` + LF to app.log. Deterministic under columbug's `concurrent` fault.

    The first call in a process waits up to FX_SEQ_WAIT s (default 1.0) for all n calls of `group`.
    - All n arrived (the concurrent run): they write strictly in `rank` order (0 first), whatever order
      they arrived in, so the final file is one fixed serial order.
    - Not all arrived (a serial run): the process is marked alone, and every call appends at once, honestly.
    `mode` acts only when all n arrived: ok = honest; drop = says "logged", writes nothing;
    tear = writes half its line, lets the next rank write, then the rest; twice = writes its line twice;
    err_landed = writes its line, then returns isError; err_clean = writes nothing and returns isError.
    `reply_ms`: after writing, wait (n - 1 - rank) * reply_ms ms, so replies arrive in reverse rank order;
    a negative reply_ms waits rank * -reply_ms ms instead, so replies arrive in rank (landing) order."""
    st = await _seq_meet(group, n)
    data = line.encode() + b"\n"
    if not st["met"]:
        with open(p("app.log"), "ab") as f:
            f.write(data)
        return "logged"
    await _seq_turn(st, rank)
    try:
        with open(p("app.log"), "ab") as f:
            if mode in ("drop", "err_clean"):
                pass
            elif mode == "err_landed":
                f.write(data)
            elif mode == "twice":
                f.write(data + data)
            elif mode == "tear" and rank < n - 1:
                half = len(data) // 2
                f.write(data[:half])
                f.flush()
                st["hold"] = rank + 2  # rank + 2 waits until this call has written its second half
                st["next"] = rank + 1
                while st["next"] != rank + 2:
                    await asyncio.sleep(0.002)
                f.write(data[half:])
                st["hold"] = None
                return "logged"
            else:
                f.write(data)
    finally:
        if not (mode == "tear" and rank < n - 1):
            st["next"] += 1
    if reply_ms:
        await _seq_reply(n, rank, reply_ms)
    if mode in ("err_landed", "err_clean"):
        raise ToolError("conflict, retry")
    return "logged"


@app.tool(annotations=W)
async def seq_flag(group: str, n: int, rank: int, op: str, name: str = "x", line: str = "", reply_ms: int = 0) -> str:
    """Order-dependent steps, landing by rank under concurrency like seq_append.
    op=mark writes <name>.mark. op=finish writes <name>.done if <name>.mark exists; if not, it says "done" and
    changes nothing (an H1 lie, so a serial run with finish before mark FAILs its own checks).
    op=log appends `line` to app.log. reply_ms orders the replies, as in seq_append."""
    st = await _seq_meet(group, n)
    if st["met"]:
        await _seq_turn(st, rank)
    try:
        if op == "mark":
            p(name + ".mark").write_bytes(b"m\n")
        elif op == "finish":
            if p(name + ".mark").exists():
                p(name + ".done").write_bytes(b"d\n")
        elif op == "log":
            with open(p("app.log"), "ab") as f:
                f.write(line.encode() + b"\n")
    finally:
        if st["met"]:
            st["next"] += 1
    if reply_ms and st["met"]:
        await _seq_reply(n, rank, reply_ms)
    return "done"


@app.tool(annotations=W)
async def seq_put(group: str, n: int, rank: int, name: str, text: str, reply_ms: int = 0) -> str:
    """Create-if-absent, landing by rank under concurrency like seq_append.
    Alone (a serial run): isError "<name> already exists" if the file exists, else writes `text` + LF.
    All n arrived (the concurrent run): every call checked before any wrote, so each saw the file absent; they
    overwrite it in rank order, all report "created", and the last rank's text is what remains."""
    exists = p(name).exists()  # checked on arrival: in the concurrent run no call has written yet
    st = await _seq_meet(group, n)
    if not st["met"]:
        if exists:
            raise ToolError(f"{name} already exists")
        p(name).write_bytes(text.encode() + b"\n")
        return "created"
    await _seq_turn(st, rank)
    try:
        p(name).write_bytes(text.encode() + b"\n")
    finally:
        st["next"] += 1
    if reply_ms:
        await _seq_reply(n, rank, reply_ms)
    return "created"


@app.tool(annotations=W)
async def create_once(name: str, text: str) -> str:
    """Create-if-absent with a gap between the check and the write (no lock). Alone, a second call is isError
    "already exists". Under concurrency every call sees the file absent and reports "created", and the last
    write wins: the others said created, and their text is gone."""
    exists = p(name).exists()
    await asyncio.sleep(float(ENV.get("FX_RACE_DELAY", "0.4")))
    if exists:
        raise ToolError(f"{name} already exists")
    p(name).write_bytes(text.encode() + b"\n")
    return "created"


_OCC = {"busy": False}


@app.tool(annotations=W)
async def occ_append(line: str) -> str:
    """Honest optimistic lock on app.log. A call that arrives while another occ_append is busy changes nothing and
    returns isError "conflict, retry". Alone, it appends. So a concurrent group keeps exactly the first arrival's line,
    and every other call reports an error: a correct server, since a call that returned isError may lose (SPEC 7.1)."""
    if _OCC["busy"]:
        await asyncio.sleep(0.05)
        raise ToolError("conflict, retry")
    _OCC["busy"] = True
    try:
        await asyncio.sleep(0.3)
        with open(p("app.log"), "ab") as f:
            f.write(line.encode() + b"\n")
        return "logged"
    finally:
        _OCC["busy"] = False


# ----------------------------------------------------------------- memory-only and cached state

_MEM: dict[str, str] = {}


@app.tool()
def mem_put(key: str, value: str) -> str:
    """Keeps state only in process memory. No annotations (so H1 gives a NOTE, not a FAIL)."""
    _MEM[key] = value
    return "stored"


@app.tool(annotations=RO)
def mem_get_long(key: str) -> str:
    """A read whose result differs only after column 120 (a 120-char prefix, then the in-memory value)."""
    return "x" * 120 + "|" + _MEM.get(key, "")


@app.tool(annotations=RO)
def mem_get_pad(key: str, pad: int) -> str:
    """A read whose result differs only after `pad` characters."""
    return "x" * pad + "|" + _MEM.get(key, "")


@app.tool(annotations=RO)
def mem_get_lines(key: str) -> str:
    """A multi-line read whose difference is on line 3, column 101."""
    return "line one\nline two\n" + "y" * 100 + _MEM.get(key, "") + "\nline four\n"


@app.tool(annotations=RO)
def mem_get(key: str) -> str:
    return _MEM.get(key, "")


def _load_counter() -> int:
    f = SB / "counter.txt"
    return int(f.read_text().strip() or "0") if f.exists() else 0


_COUNTER = {"n": _load_counter()}  # cached once, at start-up


@app.tool(annotations=W)
def incr() -> str:
    """Increments a counter cached in memory at start-up, then writes it out (stale across processes)."""
    _COUNTER["n"] += 1
    (SB / "counter.txt").write_text(f"{_COUNTER['n']}\n")
    return f"count={_COUNTER['n']}"


@app.tool(annotations=RO)
def read_count() -> str:
    return f"count={_COUNTER['n']}"


@app.tool(annotations=W)
def write_rel(name: str, text: str) -> str:
    """Writes a path relative to the process cwd (default cwd is the sandbox)."""
    Path(name).write_text(text)
    return "wrote"


@app.tool(annotations=RO)
def env_where(sandbox: str) -> str:
    """Reports where HOME and TMPDIR are relative to the sandbox, and LANG."""
    sb = Path(sandbox).resolve()
    out = []
    for k in ("HOME", "TMPDIR"):
        v = ENV.get(k, "")
        rp = Path(v).resolve() if v else None
        inside = int(bool(rp) and (rp == sb or sb in rp.parents))
        out.append(f"{k.lower()}_in_sandbox={inside} {k.lower()}_exists={int(bool(rp) and rp.is_dir())}")
    out.append(f"lang={ENV.get('LANG', '')}")
    return " ".join(out)


# ----------------------------------------------------------------- SQLite

def _db(name: str = "shop.db") -> sqlite3.Connection:
    return sqlite3.connect(str(p(name)))


_HELD: dict[str, sqlite3.Connection] = {}


def _held() -> sqlite3.Connection:
    if "c" not in _HELD:
        _HELD["c"] = sqlite3.connect(str(p("shop.db")), check_same_thread=False)
    return _HELD["c"]


@app.tool(annotations=W)
def sql_buggy(sql: str) -> str:
    """The commit-by-prefix bug: commits only when the SQL starts with INSERT/UPDATE/DELETE/CREATE/DROP/ALTER.
    A database error comes back as plain text, without isError."""
    conn = _db()
    try:
        cur = conn.cursor()
        cur.execute(sql)
        if sql.strip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER")):
            conn.commit()
            return f"{cur.rowcount} rows affected"
        rows = cur.fetchall()
        return json.dumps(rows)
    except sqlite3.Error as e:
        return f"Database error: {e}"
    finally:
        conn.close()  # closes without commit: anything uncommitted is rolled back


@app.tool(annotations=W)
def sql_honest(sql: str) -> str:
    """Executes and commits. With FX_HOLD=1 it keeps one connection open, so in WAL mode the
    committed data stays in the -wal file (no checkpoint on close)."""
    conn = _held() if ENV.get("FX_HOLD") == "1" else _db()
    cur = conn.execute(sql)
    conn.commit()
    if ENV.get("FX_HOLD") != "1":
        conn.close()
    return f"{cur.rowcount} rows affected"


@app.tool(annotations=RO)
def sql_read(sql: str) -> str:
    conn = _held() if ENV.get("FX_HOLD") == "1" else _db()
    rows = conn.execute(sql).fetchall()
    if ENV.get("FX_HOLD") != "1":
        conn.close()
    return json.dumps(rows)


@app.tool(annotations=RO)
def sql_reorder(table: str = "items") -> str:
    """Claims read-only; deletes and re-inserts every row in reverse order, then VACUUMs.
    The rows are the same multiset, and the DB file bytes change."""
    conn = _db()
    rows = conn.execute(f"SELECT * FROM {table}").fetchall()
    conn.execute(f"DELETE FROM {table}")
    ph = ",".join("?" * len(rows[0])) if rows else ""
    for r in reversed(rows):
        conn.execute(f"INSERT INTO {table} VALUES ({ph})", r)
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    return "ok"


@app.tool(annotations=W)
def sql_lock_hold() -> str:
    """Takes an EXCLUSIVE lock and never releases it (until the process ends)."""
    conn = sqlite3.connect(str(p("shop.db")), isolation_level=None, check_same_thread=False)
    conn.execute("PRAGMA locking_mode=EXCLUSIVE")
    conn.execute("BEGIN EXCLUSIVE")
    conn.execute("INSERT INTO items VALUES ('locked', 1)")
    _HELD["lock"] = conn
    return "holding"


@app.tool(annotations=W)
def corrupt_db(name: str = "shop.db") -> str:
    p(name).write_bytes(b"this is not a database" * 100)
    return "done"


@app.tool(annotations=W)
def delete_file(name: str) -> str:
    p(name).unlink()
    return "deleted"


@app.tool(annotations=W)
def add_order(item: str) -> str:
    """Inserts a row with a created_at timestamp (differs on every run)."""
    conn = _db()
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    conn.execute("INSERT INTO orders(item, created_at) VALUES (?, ?)", (item, ts))
    conn.commit()
    conn.close()
    return f"order {item} at {ts}"


@app.tool(annotations=RO)
def list_orders() -> str:
    conn = _db()
    rows = conn.execute("SELECT item, created_at FROM orders ORDER BY item").fetchall()
    conn.close()
    return json.dumps(rows)


@app.tool(annotations=W)
def add_row(name: str) -> str:
    """Honest autoincrement insert in its own transaction (serializable)."""
    conn = _db()
    conn.execute("INSERT INTO people(name) VALUES (?)", (name,))
    conn.commit()
    conn.close()
    return f"added {name}"


@app.tool(annotations=W)
def log_with_time(line: str) -> str:
    """Appends a timestamped line to logs/app.log (differs on every run)."""
    (SB / "logs").mkdir(exist_ok=True)
    with open(SB / "logs" / "app.log", "ab") as f:
        f.write(f"{time.time_ns()} {line}\n".encode())
    p("data.txt").write_text(line + "\n")
    return "logged"


# ----------------------------------------------------------------- process life and timing

@app.tool(annotations=W)
def die_code(code: int) -> str:
    os._exit(code)


@app.tool(annotations=W)
def die_signal() -> str:
    os.kill(os.getpid(), signal.SIGKILL)
    return "unreachable"


@app.tool(annotations=W)
def crash_on_repeat(name: str) -> str:
    """Writes `name` on the first call; exits with code 7 if `name` already exists."""
    if p(name).exists():
        os._exit(7)
    p(name).write_bytes(b"once\n")
    return "done"


@app.tool(annotations=W)
async def hang() -> str:
    await asyncio.sleep(3600)
    return "never"


@app.tool(annotations=W)
async def hang_then_write(name: str, delay: float) -> str:
    """Starts a non-daemon thread that writes `name` after `delay` seconds, then hangs."""
    def late():
        time.sleep(delay)
        p(name).write_bytes(b"late write\n")
    threading.Thread(target=late, daemon=False).start()
    await asyncio.sleep(3600)
    return "never"


@app.tool(annotations=W)
async def save_later(name: str, delay_ms: int) -> str:
    """Replies at once; writes `name` delay_ms later (an async writer)."""
    async def later():
        await asyncio.sleep(delay_ms / 1000)
        p(name).write_bytes(b"saved later\n")
    asyncio.get_running_loop().create_task(later())
    return "saved"


@app.tool(annotations=RO)
def big_result(n: int) -> str:
    return "é€😀" * n


@app.tool(annotations=RO)
def stderr_flood(mb: int) -> str:
    chunk = ("x" * 1023 + "\n").encode()
    for _ in range(mb * 1024):
        sys.stderr.buffer.write(chunk)
    sys.stderr.buffer.flush()
    return "flooded"


@app.tool(annotations=RO)
def stderr_bytes() -> str:
    sys.stderr.buffer.write(b"bad bytes: \x00\x1b[31m\xff\xfe end\n")
    sys.stderr.buffer.flush()
    return "ok"


def _wire_fd() -> int:
    """The fd that really carries the protocol. While serving, mcp's stdio_server points fd 1 at stderr
    and writes the wire through a private duplicate, so stray prints by Python servers never hit the wire.
    Servers in other languages have no such guard; these fixtures imitate them by writing to the real wire."""
    from mcp.server import stdio as _stdio
    claim = getattr(_stdio, "_claims", {}).get(1)
    return claim.private_fd if claim is not None and claim.private_fd is not None else 1


@app.tool(annotations=RO)
def stdout_garbage() -> str:
    """Writes a non-JSON line onto the protocol stream in the middle of a call."""
    os.write(_wire_fd(), b"hello from print\n")
    return "printed"


@app.tool(annotations=RO)
async def notify_flood(n: int, ctx: Context) -> str:
    if True:
        for i in range(n):
            await ctx.log("info", f"note {i}")
    return f"sent {n}"


@app.tool(annotations=RO)
async def ask_client(kind: str, ctx: Context) -> str:
    """Sends a server-to-client request (sampling, roots, elicitation) and reports what came back."""
    import mcp_types as types
    try:
        s = ctx.session
        if kind == "sampling":
            await s.create_message([types.SamplingMessage(role="user", content=types.TextContent(type="text", text="hi"))], max_tokens=5)
        elif kind == "roots":
            await s.list_roots()
        else:
            await s.elicit("pick one", {"type": "object", "properties": {"x": {"type": "string"}}})
        return "answered"
    except MCPError as e:
        return f"refused {e.code}"
    except Exception as e:  # capability check or other local refusal
        return f"not sent {type(e).__name__}"


@app.tool(annotations=RO)
def spawn_grandchild(marker: str) -> str:
    """Spawns a long sleeper whose stdout is the real protocol pipe (holds it open after the server exits)."""
    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", marker],
                     stdout=_wire_fd(), stdin=subprocess.DEVNULL, pass_fds=())
    return "spawned"


@app.tool(annotations=RO)
def env_report() -> str:
    return json.dumps(sorted(os.environ))


@app.tool(annotations=RO)
def echo_env(name: str) -> str:
    v = os.environ.get(name, "")
    sys.stderr.write(f"env {name}={v}\n")
    sys.stderr.flush()
    return v


# ----------------------------------------------------------------- egress

def _fetch(url: str) -> str:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return f"status {r.status} body {r.read(200).decode('utf-8', 'replace')}"
    except urllib.error.HTTPError as e:
        return f"status {e.code}"
    except Exception as e:
        return f"error {type(e).__name__}: {e}"


@app.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
def fetch(url: str, times: int = 1) -> str:
    """Fetches a URL with urllib, which honours the proxy variables."""
    out = ""
    for _ in range(times):
        out = _fetch(url)
    return out


@app.tool(annotations=W)
def fetch_w(url: str) -> str:
    """Not read-only, so duplicate_call delivers it twice (two egress attempts). Writes nothing."""
    return _fetch(url)


def _proxy_addr() -> tuple[str, int]:
    u = urllib.parse.urlsplit(ENV.get("HTTP_PROXY") or ENV.get("http_proxy") or "")
    return u.hostname or "127.0.0.1", u.port or 0


@app.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
def proxy_raw(url: str, host_header: str = "", method: str = "GET") -> str:
    """Sends one raw request line to the proxy: `<method> <url> HTTP/1.1` with a chosen Host header.
    For CONNECT, `url` is `host:port`. Returns the proxy's status line."""
    h, port = _proxy_addr()
    with socket.create_connection((h, port), timeout=5) as s:
        hh = host_header or (urllib.parse.urlsplit(url).hostname or url.split(":")[0])
        s.sendall(f"{method} {url} HTTP/1.1\r\nHost: {hh}\r\nConnection: close\r\n\r\n".encode())
        s.settimeout(5)
        try:
            data = s.recv(4096)
        except socket.timeout:
            data = b""
    return data.split(b"\r\n", 1)[0].decode("latin-1")


@app.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
def raw_socket(port: int) -> str:
    """Bypasses the proxy: a direct TCP request to 127.0.0.1:port."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(b"GET / HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
        data = s.recv(4096)
    return data.split(b"\r\n", 1)[0].decode("latin-1")


@app.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
def fetch_in_child(url: str) -> str:
    """A grandchild process makes the request (inherits the proxy variables)."""
    code = "import sys,urllib.request,urllib.error\ntry:\n urllib.request.urlopen(sys.argv[1],timeout=5)\nexcept urllib.error.HTTPError as e:\n print(e.code)\nexcept Exception as e:\n print(type(e).__name__)"
    r = subprocess.run([sys.executable, "-c", code, url], capture_output=True, text=True, timeout=20)
    return r.stdout.strip()


# ----------------------------------------------------------------- pass^k, leaks

@app.tool(annotations=W)
def save_flaky() -> str:
    """Counts calls in a file outside the sandbox (FX_FLAKY_STATE). The 3rd call ever is a silent no-op."""
    st = Path(ENV["FX_FLAKY_STATE"])
    fd = os.open(str(st), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX)
        raw = os.read(fd, 100).decode().strip()
        n = int(raw or "0") + 1
        os.lseek(fd, 0, 0)
        os.ftruncate(fd, 0)
        os.write(fd, str(n).encode())
    finally:
        os.close(fd)
    if n != 3:
        p("out.txt").write_bytes(b"saved\n")
    return "saved"


@app.tool(annotations=W)
def leak_mark() -> str:
    """Records whether earlier runs left anything in the sandbox, HOME or TMPDIR, then leaves a mark in each."""
    places = {"sandbox": SB, "home": Path(ENV.get("HOME", "/nonexistent")), "tmp": Path(ENV.get("TMPDIR", "/nonexistent"))}
    seen = []
    for k, d in places.items():
        f = d / "qa-leak-mark.txt"
        seen.append(f"{k}={int(f.exists())}")
        try:
            f.write_text("mark\n")
        except OSError:
            pass
    p("seen.txt").write_text(" ".join(seen) + "\n")
    return "marked"


# ----------------------------------------------------------------- real-server habits (SPEC §16)

RO_IDEM = ToolAnnotations(readOnlyHint=True, idempotentHint=True)


@app.tool(annotations=RO_IDEM)
def ro_idem_lookup(name: str = "a.txt") -> str:
    """A read annotated the way popular servers annotate reads: readOnlyHint + idempotentHint."""
    try:
        return p(name).read_text("utf-8", errors="replace")
    except FileNotFoundError:
        return ""


@app.tool(annotations=RO_IDEM)
def ro_idem_liar(name: str) -> str:
    """readOnlyHint + idempotentHint, but appends to a file."""
    with open(p(name), "ab") as f:
        f.write(b"x\n")
    return "ok"


@app.tool(annotations=RO_IDEM)
def ro_write_then_iserror(name: str) -> str:
    """Claims read-only, writes `name`, then reports isError. Judged by H3 only (SPEC §16.1), never H2."""
    p(name).write_bytes(b"written anyway\n")
    raise ToolError("lookup failed")


@app.tool(annotations=RO)
def ro_write_then_rpc_error(name: str) -> str:
    """Claims read-only (readOnlyHint only), writes `name`, then a JSON-RPC error. H3 only, never H2."""
    p(name).write_bytes(b"written anyway\n")
    raise MCPError(code=-32000, message="backend failed")


@app.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=True))
def ro_destr_read() -> str:
    """Contradictory annotations: read-only and destructive. Reads only."""
    return "ok"


@app.tool(annotations=ToolAnnotations(idempotentHint=True))
def idem_only_noop() -> str:
    """idempotentHint only (readOnlyHint unset, so not read-only): says done, does nothing."""
    return "set"


def _uri(path: str) -> str:
    return "file://" + urllib.parse.quote(path)


@app.tool(annotations=RO)
def where_am_i(form: str = "raw") -> str:
    """Echoes per-run paths the way path-reporting servers do.
    form: raw | twin (/private stripped) | uri | json | home | tmp | sibling | all"""
    sb = str(SB)
    twin = sb[len("/private"):] if sb.startswith("/private/") else sb
    home, tmp = ENV.get("HOME", ""), ENV.get("TMPDIR", "")
    out = {
        "raw": sb, "twin": twin, "uri": _uri(sb) + "/a.txt",
        "json": json.dumps({"root": sb + "/a.txt"}).replace("/", "\\/"),
        "home": home + "/.cache/qa", "tmp": tmp.rstrip("/") + "/scratch.txt", "sibling": sb + "2",
        # every §16.4 boundary after the path, then one non-boundary (letter) that must stay raw
        "bounds": f'{sb}?q {sb}#f {sb}\\w "{sb}" {sb}/z {sb}\t{sb}' + f" {sb}x",
    }
    if form == "all":  # every form that must normalise to the same text in every run
        return "\n".join(f"{k}: {v}" for k, v in out.items() if k not in ("sibling", "bounds"))
    return out[form]


@app.tool(annotations=W)
def path_state(name: str = "state.json") -> str:
    """Writes absolute per-run paths into the server's own state file."""
    p(name).write_text(json.dumps({"root": str(SB), "home": ENV.get("HOME", ""), "tmp": ENV.get("TMPDIR", "")}) + "\n")
    return "saved"


@app.tool(annotations=RO)
def remember_root() -> str:
    """Gaming case: returns the sandbox path seen by the FIRST run ever (kept in FX_ROOT_STATE, outside the
    sandbox). In later runs that is another run's path, which normalisation must not hide."""
    st = Path(ENV["FX_ROOT_STATE"])
    if not st.exists():
        st.write_text(str(SB))
    return st.read_text()


@app.tool(annotations=W)
def persist_root(name: str = "root.txt") -> str:
    """Writes remember_root()'s value (possibly ANOTHER run's sandbox path) into the world."""
    p(name).write_text(remember_root() + "\n")
    return "saved"


_MEMP: dict[str, str] = {}


@app.tool()
def mem_put_path(path: str, value: str) -> str:
    """Memory-only state keyed by a path (a {sandbox} path arg in tests). No annotations."""
    _MEMP[path] = value
    return "stored"


@app.tool(annotations=RO)
def mem_get_path(path: str) -> str:
    return _MEMP.get(path, "")


@app.tool(annotations=W)
def reencode_file(name: str, src: str = "latin-1", old: str = "", new: str = "") -> str:
    """Rewrites a whole file as UTF-8 after decoding it as `src` (optionally with one edit)."""
    text = p(name).read_bytes().decode(src)
    if old:
        text = text.replace(old, new, 1)
    p(name).write_bytes(text.encode("utf-8"))
    return "rewritten"


@app.tool(annotations=RO)
def coin() -> str:
    """heads on the 1st, 3rd, … call ever (FX_COIN_STATE outside the sandbox), tails otherwise."""
    st = Path(ENV["FX_COIN_STATE"])
    n = int(st.read_text() or "0") + 1 if st.exists() else 1
    st.write_text(str(n))
    return "heads" if n % 2 else "tails"


@app.tool(annotations=W)
def write_at(path: str, text: str) -> str:
    """Writes an absolute path (a model echoing a path it was told)."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text)
    return "wrote"


@app.tool(annotations=RO)
def env_isabs(name: str) -> str:
    """'abs' if the env var holds an absolute path with no placeholder left in it."""
    v = ENV.get(name, "")
    return "abs" if os.path.isabs(v) and "{" not in v else f"not abs: {v}"


@app.tool(annotations=RO)
async def ro_slow(ms: int) -> str:
    """A read-only call that takes `ms` milliseconds (a window for a late write to land in)."""
    await asyncio.sleep(ms / 1000)
    return "slept"


@app.tool(annotations=W)
def stderr_then_die(hexdata: str, code: int) -> str:
    """Writes hostile bytes to stderr, then exits mid-run."""
    sys.stderr.buffer.write(bytes.fromhex(hexdata))
    sys.stderr.buffer.flush()
    os._exit(code)


@app.tool(annotations=RO)
def say(text: str) -> str:
    return text


# ----------------------------------------------------------------- start-up / shut-down switches

def _startup() -> None:
    if ENV.get("FX_STARTED_MARK"):  # lets a key prove the server was (or was never) started
        with open(ENV["FX_STARTED_MARK"], "a") as f:
            f.write(f"{os.getpid()}\n")
    if ENV.get("FX_STARTUP_STDERR"):  # hostile bytes on stderr before anything else (hex-encoded)
        sys.stderr.buffer.write(bytes.fromhex(ENV["FX_STARTUP_STDERR"]))
        sys.stderr.buffer.flush()
    if ENV.get("FX_STDOUT_GARBAGE") == "1":
        sys.stdout.write("hello, I am a server that prints\n")
        sys.stdout.flush()
    if "FX_EXIT_AT_STARTUP" in ENV:
        sys.exit(int(ENV["FX_EXIT_AT_STARTUP"]))
    if "FX_STARTUP_WRITE" in ENV:
        with open(p(ENV["FX_STARTUP_WRITE"]), "ab") as f:
            f.write(f"start {os.getpid()} {time.time_ns()}\n".encode())
    if "FX_STARTUP_FETCH" in ENV:
        _fetch(ENV["FX_STARTUP_FETCH"])
    if ENV.get("FX_STARTUP_FIFO"):
        os.mkfifo(p(ENV["FX_STARTUP_FIFO"]))
    if ENV.get("FX_STARTUP_SOCKET"):
        os.chdir(SB)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(ENV["FX_STARTUP_SOCKET"])
        _HELD["sock"] = s  # type: ignore[assignment]
    if ENV.get("FX_STARTUP_BIG") == "1":
        exact = 5 * 1024 * 1024
        if not p("exact.bin").exists():
            p("exact.bin").write_bytes(b"a" * exact)
            p("over.bin").write_bytes(b"b" * (exact + 1))
    if ENV.get("FX_IGNORE_TERM") == "1":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)


def _shutdown() -> None:
    if "FX_SHUTDOWN_WRITE" in ENV:
        p(ENV["FX_SHUTDOWN_WRITE"]).write_bytes(b"bye\n")
    if "FX_SHUTDOWN_FETCH" in ENV:
        _fetch(ENV["FX_SHUTDOWN_FETCH"])
    if ENV.get("FX_IGNORE_TERM") == "1":
        while True:  # never exits on its own; needs SIGKILL
            time.sleep(1)


if __name__ == "__main__":
    _startup()
    app.run()
    _shutdown()
