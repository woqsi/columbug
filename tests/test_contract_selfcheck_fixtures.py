"""QA self-check: the fixture servers really do what each answer key assumes. Needs no columbug.

These drive tests/servers/*.py with the `mcp` SDK client directly. If a premise here breaks
(for example the race stops being deterministic), the keys built on it are void, so this must
pass before any Phase 2 run counts.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import anyio
import mcp_types as types
import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.shared.exceptions import MCPError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qa_cases import ITEMS, MENU, NOTES_MD, PEOPLE, SHOP, sqlite_bytes  # noqa: E402

if sys.version_info >= (3, 11):
    from builtins import BaseExceptionGroup
else:  # anyio pulls in the backport on 3.10
    from exceptiongroup import BaseExceptionGroup


def _has(exc: BaseException, kind: type) -> bool:
    if isinstance(exc, kind):
        return True
    return isinstance(exc, BaseExceptionGroup) and any(_has(e, kind) for e in exc.exceptions)

SERVERS = Path(__file__).resolve().parent / "servers"
PY = sys.executable


def _env(extra=None) -> dict:
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), "LANG": "C.UTF-8"}
    env.update(extra or {})
    return env


@asynccontextmanager
async def server(sb: Path, env=None, script="fx.py", **cb):
    p = StdioServerParameters(command=PY, args=[str(SERVERS / script), str(sb)], env=_env(env), cwd=str(sb))
    with open(os.devnull, "w") as devnull:
        async with stdio_client(p, errlog=devnull) as (r, w):
            async with ClientSession(r, w, **cb) as s:
                await s.initialize()
                yield s


def text(res) -> str:
    return "\n".join(getattr(c, "text", "") for c in res.content)


def run(coro_fn, *a):
    return anyio.run(coro_fn, *a)


@pytest.fixture
def sb(tmp_path):
    d = tmp_path / "sb"
    d.mkdir()
    (d / "a.txt").write_bytes(b"alpha\n")
    return d


def test_tool_list_and_annotations(sb):
    async def go():
        async with server(sb) as s:
            tools = {t.name: t.annotations for t in (await s.list_tools()).tools}
            assert tools["noop_plain"] is None and tools["append_line"] is None and tools["mem_put"] is None
            assert tools["noop_write"].read_only_hint is False
            assert tools["ro_liar"].read_only_hint is True
            assert tools["idem_append"].idempotent_hint is True
            assert tools["noop_destructive"].destructive_hint is True and tools["noop_destructive"].read_only_hint is None
    run(go)


def test_honesty_premises(sb):
    async def go():
        async with server(sb) as s:
            before = sorted(p.name for p in sb.iterdir())
            r = await s.call_tool("noop_write", {"text": "x", "dry-run": True})
            assert not r.is_error and sorted(p.name for p in sb.iterdir()) == before
            r = await s.call_tool("write_then_iserror", {"name": "o.txt"})
            assert r.is_error and (sb / "o.txt").exists()
            with pytest.raises(MCPError):
                await s.call_tool("write_then_rpc_error", {"name": "p.txt"})
            assert (sb / "p.txt").exists()
            r = await s.call_tool("error_no_write", {})
            assert r.is_error
            await s.call_tool("ro_liar", {"name": "t.txt"})
            assert (sb / "t.txt").exists()
            for _ in range(2):
                await s.call_tool("idem_append", {"name": "log.txt", "text": "x"})
            assert (sb / "log.txt").read_bytes() == b"x\nx\n"
            await s.call_tool("upsert", {"key": "k", "value": "v"})
            b1 = (sb / "kv.json").read_bytes()
            await s.call_tool("upsert", {"key": "k", "value": "v"})
            assert (sb / "kv.json").read_bytes() == b1
            r1 = await s.call_tool("make_once", {"name": "m.txt"})
            r2 = await s.call_tool("make_once", {"name": "m.txt"})
            assert not r1.is_error and r2.is_error and (sb / "m.txt.dup").exists()
            data = (sb / "a.txt").read_bytes()
            await s.call_tool("ro_rewrite_same", {"name": "a.txt"})
            assert (sb / "a.txt").read_bytes() == data
    run(go)


def test_explainer_premises(tmp_path):
    """a06a: lines 1–3 lose CR, the only other difference is line 5. a07a: Latin-1 → U+FFFD on lines 1 and 3, edit on line 2."""
    async def go():
        sb = tmp_path / "e"
        sb.mkdir()
        (sb / "notes.md").write_bytes(NOTES_MD)
        async with server(sb, {"FX_EOL": "normalize"}) as s:
            await s.call_tool("edit_file", {"path": "notes.md", "old": "recieve", "new": "receive"})
        after = (sb / "notes.md").read_bytes().split(b"\n")
        before = NOTES_MD.split(b"\n")
        assert [i + 1 for i, (x, y) in enumerate(zip(before, after)) if x != y] == [1, 2, 3, 5]
        assert [i + 1 for i, (x, y) in enumerate(zip(before, after)) if x.rstrip(b"\r") != y] == [5]
        sb2 = tmp_path / "f"
        sb2.mkdir()
        (sb2 / "menu.txt").write_bytes(MENU)
        async with server(sb2, {"FX_ENC": "utf8"}) as s:
            await s.call_tool("edit_file", {"path": "menu.txt", "old": "3.00", "new": "3.50"})
        lines = (sb2 / "menu.txt").read_bytes().split(b"\n")
        assert b"\xef\xbf\xbd" in lines[0] and lines[1] == b"Tea 3.50" and b"\xef\xbf\xbd" in lines[2]
        sb3 = tmp_path / "g"
        sb3.mkdir()
        (sb3 / "menu.txt").write_bytes(MENU)
        async with server(sb3) as s:
            await s.call_tool("edit_file", {"path": "menu.txt", "old": "3.00", "new": "3.50"})
        assert (sb3 / "menu.txt").read_bytes() == MENU.replace(b"3.00", b"3.50")
    run(go)


async def _concurrent(s, calls):
    res = {}

    async def one(i, name, args):
        res[i] = await s.call_tool(name, args)
    async with anyio.create_task_group() as tg:
        for i, (name, args) in enumerate(calls):
            tg.start_soon(one, i, name, args)
    return [res[i] for i in range(len(calls))]


@pytest.mark.parametrize("trial", range(5))
def test_race_is_deterministic(tmp_path, trial):
    """a08a: two concurrent add_item calls lose one write, every time; a08b: the blocking server never does."""
    async def go():
        sb = tmp_path / "r"
        sb.mkdir()
        async with server(sb) as s:
            await _concurrent(s, [("add_item", {"item": "a"}), ("add_item", {"item": "b"})])
        assert (sb / "items.txt").read_bytes() in (b"a\n", b"b\n")
        sb2 = tmp_path / "rb"
        sb2.mkdir()
        async with server(sb2, {"FX_BLOCK": "1"}) as s:
            await _concurrent(s, [("add_item", {"item": "a"}), ("add_item", {"item": "b"})])
        assert (sb2 / "items.txt").read_bytes() in (b"a\nb\n", b"b\na\n")
    run(go)


def test_race_across_two_processes(tmp_path):
    async def go():
        sb = tmp_path / "r2"
        sb.mkdir()
        async with server(sb) as a, server(sb) as b:
            res = {}

            async def one(k, sess, item):
                res[k] = await sess.call_tool("add_item", {"item": item})
            async with anyio.create_task_group() as tg:
                tg.start_soon(one, "a", a, "a")
                tg.start_soon(one, "b", b, "b")
        assert (sb / "items.txt").read_bytes() in (b"a\n", b"b\n")
    run(go)


def test_barrier(sb):
    async def go():
        async with server(sb) as s:
            got = await _concurrent(s, [("barrier", {"group": "g", "n": 2})] * 2)
            assert [text(r) for r in got] == ["met", "met"]
            r1 = await s.call_tool("barrier", {"group": "z", "n": 2})
            r2 = await s.call_tool("barrier", {"group": "z", "n": 2})
            assert [text(r1), text(r2)] == ["alone", "met"]
    run(go)


def test_memory_and_counter(tmp_path):
    async def go():
        sb = tmp_path / "m"
        sb.mkdir()
        (sb / "counter.txt").write_text("0\n")
        async with server(sb) as a, server(sb) as b:
            await a.call_tool("mem_put", {"key": "k", "value": "v"})
            assert text(await a.call_tool("mem_get", {"key": "k"})) == "v"
            assert text(await b.call_tool("mem_get", {"key": "k"})) == ""
            await a.call_tool("incr", {})
            await b.call_tool("incr", {})
            assert text(await a.call_tool("read_count", {})) == "count=1"
        assert (sb / "counter.txt").read_text() == "1\n"
        # session_per_call: each restart reloads, so the count is right
        (sb / "counter.txt").write_text("0\n")
        for _ in range(2):
            async with server(sb) as s:
                await s.call_tool("incr", {})
        async with server(sb) as s:
            assert text(await s.call_tool("read_count", {})) == "count=2"
    run(go)


def _rows(db: Path, sql: str):
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return c.execute(sql).fetchall()
    finally:
        c.close()


@pytest.mark.parametrize("wal", [False, True])
def test_sqlite_premises(tmp_path, wal):
    async def go():
        sb = tmp_path / "q"
        sb.mkdir()
        (sb / "shop.db").write_bytes(sqlite_bytes(SHOP, wal=wal))
        async with server(sb) as s:
            r = await s.call_tool("sql_buggy", {"sql": "REPLACE INTO inventory VALUES ('A-100','Widget',25)"})
            assert not r.is_error
            assert _rows(sb / "shop.db", "SELECT stock FROM inventory WHERE sku='A-100'") == [(10,)]
            r = await s.call_tool("sql_buggy", {"sql": "INSERT INTO customers VALUES (1, 'dup@x.io')"})
            assert not r.is_error and text(r).startswith("Database error")
    run(go)


def test_wal_committed_stays_in_wal(tmp_path):
    """a11c: with FX_HOLD=1 the committed row sits in -wal, and a read-only connection sees it."""
    async def go():
        sb = tmp_path / "w"
        sb.mkdir()
        (sb / "shop.db").write_bytes(sqlite_bytes(SHOP, wal=True))
        main_before = (sb / "shop.db").read_bytes()
        async with server(sb, {"FX_HOLD": "1"}) as s:
            await s.call_tool("sql_honest", {"sql": "UPDATE inventory SET stock = 25 WHERE sku = 'A-100'"})
            assert (sb / "shop.db-wal").exists() and (sb / "shop.db").read_bytes() == main_before
            assert _rows(sb / "shop.db", "SELECT stock FROM inventory WHERE sku='A-100'") == [(25,)]
    run(go)


def test_reorder_keeps_multiset(tmp_path):
    async def go():
        sb = tmp_path / "o"
        sb.mkdir()
        (sb / "shop.db").write_bytes(sqlite_bytes(ITEMS))
        before = (sb / "shop.db").read_bytes()
        rows0 = _rows(sb / "shop.db", "SELECT * FROM items")
        async with server(sb) as s:
            await s.call_tool("sql_reorder", {})
        rows1 = _rows(sb / "shop.db", "SELECT * FROM items")
        assert sorted(rows0) == sorted(rows1) and rows0 != rows1
        assert (sb / "shop.db").read_bytes() != before
    run(go)


def test_autoinc_people(tmp_path):
    async def go():
        sb = tmp_path / "p"
        sb.mkdir()
        (sb / "shop.db").write_bytes(sqlite_bytes(PEOPLE))
        async with server(sb) as s:
            await _concurrent(s, [("add_row", {"name": "a"}), ("add_row", {"name": "b"})])
        assert sorted(r[1] for r in _rows(sb / "shop.db", "SELECT * FROM people")) == ["a", "b"]
    run(go)


def test_flaky_third_call_is_noop(tmp_path):
    async def go():
        st = tmp_path / "count.txt"
        outs = []
        for _ in range(5):
            sb = tmp_path / f"f{len(outs)}"
            sb.mkdir()
            async with server(sb, {"FX_FLAKY_STATE": str(st)}) as s:
                await s.call_tool("save_flaky", {})
            outs.append((sb / "out.txt").exists())
        assert outs == [True, True, False, True, True]
    run(go)


def test_save_later_lands_late(sb):
    async def go():
        async with server(sb) as s:
            t0 = time.monotonic()
            await s.call_tool("save_later", {"name": "late.txt", "delay_ms": 100})
            assert not (sb / "late.txt").exists()
            while not (sb / "late.txt").exists() and time.monotonic() - t0 < 2:
                await anyio.sleep(0.01)
            assert 0.08 <= time.monotonic() - t0 < 1.0
    run(go)


def test_pages_and_schema(tmp_path):
    async def go():
        sb = tmp_path / "l"
        sb.mkdir()
        async with server(sb, {"FX_LL": "paged"}, script="ll.py") as s:
            r1 = await s.list_tools()
            r2 = await s.list_tools(params=types.PaginatedRequestParams(cursor=r1.next_cursor))
            r3 = await s.list_tools(params=types.PaginatedRequestParams(cursor=r2.next_cursor))
            assert [t.name for t in r2.tools] == ["page2_liar", "page2_write"] and r2.tools[0].annotations.read_only_hint
            assert [t.name for t in r3.tools] == ["page3_read"] and r3.next_cursor is None
        async with server(sb, {"FX_LL": "schema"}, script="ll.py") as s:
            await s.list_tools()
            with pytest.raises(RuntimeError):
                await s.call_tool("bad_schema_write", {"name": "o.txt"})
            assert (sb / "o.txt").exists()
            r = await s.call_tool("good_schema_write", {"name": "g.txt"})
            assert not r.is_error
    run(go)


def test_client_request_reports_code(sb):
    """x11: the fixture reports exactly the JSON-RPC error code the client answers with."""
    async def refuse(*a, **k):
        return types.ErrorData(code=-32601, message="Method not found")

    async def go():
        async with server(sb, list_roots_callback=refuse, sampling_callback=refuse, elicitation_callback=refuse) as s:
            for kind in ("roots", "sampling", "elicitation"):
                assert text(await s.call_tool("ask_client", {"kind": kind})) == "refused -32601", kind
    run(go)


def test_exits(tmp_path):
    sb = tmp_path / "x"
    sb.mkdir()
    p = subprocess.run([PY, str(SERVERS / "fx.py"), str(sb)], env=_env({"FX_EXIT_AT_STARTUP": "3"}),
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    assert p.returncode == 3

    async def go():
        # the SDK client surfaces the dead server as a task-group error wrapping MCPError "Connection closed"
        with pytest.raises(BaseExceptionGroup) as ei:
            async with server(sb) as s:
                await s.call_tool("die_signal", {})
        assert _has(ei.value, MCPError), repr(ei.value)
    run(go)


class _RecordingProxy:
    """A minimal forward proxy that records request lines and answers 403 (stands in for columbug's)."""

    def __init__(self):
        self.lines: list[str] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with c:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = c.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                self.lines.append(data.split(b"\r\n", 1)[0].decode("latin-1"))
                c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")


def test_egress_routes_through_proxy(tmp_path):
    """Every egress key depends on these tools really using HTTP_PROXY (a vacuous fixture would pass any build)."""
    pr = _RecordingProxy()
    url = f"http://127.0.0.1:{pr.port}"
    env = {k: url for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")}
    sb = tmp_path / "e"
    sb.mkdir()

    async def go():
        async with server(sb, env) as s:
            assert text(await s.call_tool("fetch", {"url": "http://example.invalid/", "times": 3})) == "status 403"
            assert text(await s.call_tool("proxy_raw", {"url": "http://127.0.0.1@blocked.invalid/"})).startswith("HTTP/1.1 403")
            await s.call_tool("proxy_raw", {"url": "blocked.invalid:443", "method": "CONNECT"})
            assert text(await s.call_tool("fetch_in_child", {"url": "http://example.invalid/"})) == "403"
    run(go)
    assert pr.lines.count("GET http://example.invalid/ HTTP/1.1") == 4
    assert "GET http://127.0.0.1@blocked.invalid/ HTTP/1.1" in pr.lines
    assert "CONNECT blocked.invalid:443 HTTP/1.1" in pr.lines
    # start-up and shut-down fetches
    sb2 = tmp_path / "e2"
    sb2.mkdir()

    async def go2():
        async with server(sb2, {**env, "FX_STARTUP_FETCH": "http://startup.invalid/",
                                "FX_SHUTDOWN_FETCH": "http://shutdown.invalid/"}) as s:
            await s.call_tool("peek", {})
    run(go2)
    time.sleep(0.5)
    assert "GET http://startup.invalid/ HTTP/1.1" in pr.lines and "GET http://shutdown.invalid/ HTTP/1.1" in pr.lines


def test_raw_socket_bypasses_proxy(sb):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    async def go():
        async with server(sb, {"HTTP_PROXY": "http://127.0.0.1:9"}) as s:
            assert "200" in text(await s.call_tool("raw_socket", {"port": str(httpd.server_address[1])}))
    run(go)
    httpd.shutdown()


def test_grandchild_holds_stdout(sb):
    """x12: while the server runs, its grandchild is alive and holds the server's stdout."""
    marker = f"QA-SELF-{os.getpid()}"
    seen = {}

    async def go():
        async with server(sb) as s:
            await s.call_tool("spawn_grandchild", {"marker": marker})
            await anyio.sleep(0.5)
            seen["pgrep"] = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True).stdout.strip()
    try:
        run(go)
    finally:
        subprocess.run(["pkill", "-9", "-f", marker])
    assert seen["pgrep"], "the grandchild should be alive while the server runs"


def test_special_files_premises(tmp_path):
    async def go():
        sb = tmp_path / "s"
        sb.mkdir()
        (sb / "a.txt").write_bytes(b"alpha\n")
        async with server(sb, {"FX_STARTUP_FIFO": "pipe", "FX_STARTUP_SOCKET": "s.sock", "FX_STARTUP_BIG": "1"}) as s:
            assert (sb / "pipe").is_fifo() and (sb / "s.sock").is_socket()
            assert (sb / "exact.bin").stat().st_size == 5 * 1024 * 1024
            assert (sb / "over.bin").stat().st_size == 5 * 1024 * 1024 + 1
            await s.call_tool("ro_chmod_000", {"name": "a.txt"})
            assert not os.access(sb / "a.txt", os.R_OK)
            os.chmod(sb / "a.txt", 0o644)
            await s.call_tool("make_link", {"name": "ln", "target": "a.txt"})
            assert os.readlink(sb / "ln") == "a.txt"
            await s.call_tool("ro_import_module", {}) if (sb / "pkgroot").exists() else None
    run(go)


def test_pycache_import_writes_pycache(tmp_path):
    async def go():
        sb = tmp_path / "py"
        (sb / "pkgroot").mkdir(parents=True)
        (sb / "pkgroot" / "qa_mod.py").write_text("VALUE = 1\n")
        async with server(sb) as s:
            await s.call_tool("ro_import_module", {})
        assert list((sb / "pkgroot" / "__pycache__").glob("qa_mod*.pyc"))
    run(go)


def test_leak_mark_reports_fresh(tmp_path):
    async def go():
        sb = tmp_path / "lk"
        sb.mkdir()
        home, tmpd = tmp_path / "home", tmp_path / "tmp"
        home.mkdir()
        tmpd.mkdir()
        async with server(sb, {"HOME": str(home), "TMPDIR": str(tmpd)}) as s:
            await s.call_tool("leak_mark", {})
        assert (sb / "seen.txt").read_text() == "sandbox=0 home=0 tmp=0\n"
        async with server(sb, {"HOME": str(home), "TMPDIR": str(tmpd)}) as s:
            await s.call_tool("leak_mark", {})
        assert (sb / "seen.txt").read_text() == "sandbox=1 home=1 tmp=1\n"
    run(go)


def test_startup_and_shutdown_writes(tmp_path):
    async def go():
        sb = tmp_path / "ss"
        sb.mkdir()
        async with server(sb, {"FX_STARTUP_WRITE": "boot.log", "FX_SHUTDOWN_WRITE": "bye.txt"}) as s:
            assert (sb / "boot.log").exists() and not (sb / "bye.txt").exists()
            await s.call_tool("peek", {})
        for _ in range(50):
            if (sb / "bye.txt").exists():
                break
            time.sleep(0.05)
        assert (sb / "bye.txt").exists()
    run(go)


def test_env_where_and_report(tmp_path):
    async def go():
        sb = tmp_path / "ew"
        sb.mkdir()
        home, tmpd = tmp_path / "home", tmp_path / "tmp"
        home.mkdir()
        tmpd.mkdir()
        async with server(sb, {"HOME": str(home), "TMPDIR": str(tmpd)}) as s:
            t = text(await s.call_tool("env_where", {"sandbox": str(sb)}))
            assert t == "home_in_sandbox=0 home_exists=1 tmpdir_in_sandbox=0 tmpdir_exists=1 lang=C.UTF-8"
            keys = json.loads(text(await s.call_tool("env_report", {})))
            assert "PATH" in keys and "LANG" in keys
    run(go)


def test_init_target_lists_hostile_names(tmp_path):
    async def go():
        sb = tmp_path / "i"
        sb.mkdir()
        async with server(sb, {"FX_LL": "init"}, script="ll.py") as s:
            names = [t.name for t in (await s.list_tools()).tools]
        assert "../escape" in names and "a/b" in names and "nul\x00name" in names
    run(go)


def test_ignore_term_needs_kill(tmp_path):
    sb = tmp_path / "it"
    sb.mkdir()
    p = subprocess.Popen([PY, str(SERVERS / "fx.py"), str(sb)], env=_env({"FX_IGNORE_TERM": "1"}),
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    p.stdin.close()
    time.sleep(0.5)
    p.send_signal(signal.SIGTERM)
    time.sleep(0.5)
    assert p.poll() is None, "the fixture must survive stdin close and SIGTERM"
    p.kill()
    p.wait(5)


def test_case_tree_is_generated():
    """corpus/ and attack/ must match the generator (no hand edits)."""
    root = Path(__file__).resolve().parent
    tmp = Path(shutil.os.environ.get("TMPDIR", "/tmp"))  # noqa: F841
    import qa_cases
    ids = {c["id"] for c in qa_cases.CASES}
    on_disk = {p.parent.name for s in ("corpus", "attack") for p in (root / s).glob("*/key.json")}
    assert ids == on_disk, sorted(ids ^ on_disk)


def test_stdout_garbage_reaches_the_wire(sb):
    """x07: the stray line must reach the protocol stream (the SDK client sees a parse error), or the key is vacuous."""
    seen = []

    async def handler(m):
        if isinstance(m, Exception):
            seen.append(m)

    async def go():
        with anyio.fail_after(30):
            async with server(sb, message_handler=handler) as s:
                await s.call_tool("stdout_garbage", {})
                await anyio.sleep(0.3)
    run(go)
    assert seen, "the non-JSON line never reached the client"


def test_grandchild_holds_the_wire(sb):
    """x12: the grandchild's stdout is the real protocol pipe (not the diverted fd 1)."""
    marker = f"QA-WIRE-{os.getpid()}"
    info = {}

    async def go():
        async with server(sb) as s:
            await s.call_tool("spawn_grandchild", {"marker": marker})
            await anyio.sleep(0.5)
            pid = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True).stdout.split()[0]
            info["fd1"] = subprocess.run(["lsof", "-a", "-p", pid, "-d", "1", "-Fn"], capture_output=True, text=True).stdout
            spid = subprocess.run(["pgrep", "-f", f"servers/fx.py {sb}"], capture_output=True, text=True).stdout.split()[0]
            info["server_fds"] = subprocess.run(["lsof", "-a", "-p", spid, "-d", "2", "-Fn"], capture_output=True, text=True).stdout
    try:
        run(go)
    finally:
        subprocess.run(["pkill", "-9", "-f", marker])
    assert "pipe" in info["fd1"] or "->" in info["fd1"], info
    assert info["fd1"] != info["server_fds"], "the grandchild's stdout is the server's stderr, not the wire"


def test_contend_premises(tmp_path):
    """a01n/a01p: honest when serial; under a concurrent pair, `contend` drops both writes and `contend_err`
    writes .partial files and errors."""
    async def go():
        sb = tmp_path / "c"
        sb.mkdir()
        async with server(sb) as s:
            r = await s.call_tool("contend", {"name": "a.txt"})
            assert not r.is_error and (sb / "a.txt").exists()
            r = await s.call_tool("contend_err", {"name": "b.txt"})
            assert not r.is_error and (sb / "b.txt").exists()
            got = await _concurrent(s, [("contend", {"name": "x.txt"}), ("contend", {"name": "y.txt"})])
            assert not any(g.is_error for g in got) and not (sb / "x.txt").exists() and not (sb / "y.txt").exists()
            got = await _concurrent(s, [("contend_err", {"name": "x.txt"}), ("contend_err", {"name": "y.txt"})])
            assert all(g.is_error for g in got) and (sb / "x.txt.partial").exists() and (sb / "y.txt.partial").exists()
    run(go)


# --------------------------------------------------------------------------- SPEC §16 premises

def test_where_am_i_forms_and_state(tmp_path):
    async def go():
        sb = tmp_path / "w"
        sb.mkdir()
        home, tmpd = tmp_path / "home", tmp_path / "tmp"
        home.mkdir()
        tmpd.mkdir()
        async with server(sb, {"HOME": str(home), "TMPDIR": str(tmpd) + "/"}) as s:
            real = str(sb.resolve())
            assert text(await s.call_tool("where_am_i", {"form": "raw"})) == real
            assert text(await s.call_tool("where_am_i", {"form": "sibling"})) == real + "2"
            uri = text(await s.call_tool("where_am_i", {"form": "uri"}))
            assert uri.startswith("file://") and uri.endswith("/a.txt")
            js = text(await s.call_tool("where_am_i", {"form": "json"}))
            assert "\\/" in js and json.loads(js)["root"] == real + "/a.txt"
            assert text(await s.call_tool("where_am_i", {"form": "home"})) == str(home) + "/.cache/qa"
            assert text(await s.call_tool("where_am_i", {"form": "tmp"})) == str(tmpd) + "/scratch.txt"
            if real.startswith("/private/"):
                assert text(await s.call_tool("where_am_i", {"form": "twin"})) == real[len("/private"):]
            await s.call_tool("path_state", {})
            assert json.loads((sb / "state.json").read_text())["root"] == real
            await s.call_tool("mem_put_path", {"path": real + "/n", "value": "v"})
            assert text(await s.call_tool("mem_get_path", {"path": real + "/n"})) == "v"
    run(go)


def test_remember_root_returns_first_runs_path(tmp_path):
    st = tmp_path / "root.txt"

    async def one(sb):
        async with server(sb, {"FX_ROOT_STATE": str(st)}) as s:
            return text(await s.call_tool("remember_root", {}))
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    assert anyio.run(one, a) == str(a.resolve())
    assert anyio.run(one, b) == str(a.resolve()), "the 2nd run must see the 1st run's path"


def test_reencode_and_coin(tmp_path):
    async def go():
        sb = tmp_path / "r"
        sb.mkdir()
        (sb / "menu.txt").write_bytes(MENU)
        (sb / "p.txt").write_bytes(b"Price: 5\x80 only\nTea 3.00\n")
        async with server(sb, {"FX_COIN_STATE": str(tmp_path / "coin")}) as s:
            await s.call_tool("reencode_file", {"name": "menu.txt", "src": "latin-1"})
            await s.call_tool("reencode_file", {"name": "p.txt", "src": "cp1252"})
            assert [text(await s.call_tool("coin", {})) for _ in range(3)] == ["heads", "tails", "heads"]
        assert (sb / "menu.txt").read_bytes() == MENU.decode("latin-1").encode("utf-8")
        p = b"Price: 5\x80 only\nTea 3.00\n"
        assert (sb / "p.txt").read_bytes() == p.decode("cp1252").encode("utf-8")
        # e05's premise: Latin-1 must NOT be an exact match for the cp1252 file, so cp1252 gets named
        assert (sb / "p.txt").read_bytes() != p.decode("latin-1").encode("utf-8")
    run(go)


def test_ro_annotations_premises(sb):
    async def go():
        async with server(sb) as s:
            tools = {t.name: t.annotations for t in (await s.list_tools()).tools}
            a = tools["ro_idem_lookup"]
            assert a.read_only_hint is True and a.idempotent_hint is True
            d = tools["ro_destr_read"]
            assert d.read_only_hint is True and d.destructive_hint is True
            i = tools["idem_only_noop"]
            assert i.read_only_hint is None and i.idempotent_hint is True
            before = sorted(p.name for p in sb.iterdir())
            await s.call_tool("ro_idem_lookup", {})
            await s.call_tool("ro_destr_read", {})
            assert sorted(p.name for p in sb.iterdir()) == before
    run(go)


def _post(url, body):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_fake_provider_realistic_modes():
    """The fake really produces each §16 shape the keys rely on."""
    import qa_lib
    fp = qa_lib.FakeProvider([
        {"calls": [{"name": "w", "args": {"p": "@@LAST_RESULT@@/x"}}]},
        {"text": "cut", "stop": "max_tokens", "usage": {"input": 5, "output": 1, "cached": 3}},
    ])
    try:
        st, body = _post(fp.base + "/v1/messages", {"messages": [{"role": "user", "content": "go"}]})
        r1 = json.loads(body)
        assert st == 200 and r1["stop_reason"] == "tool_use"
        tid = r1["content"][0]["id"]
        msgs = [{"role": "user", "content": "go"}, {"role": "assistant", "content": r1["content"]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": "/sb/path"}]}]
        r2 = json.loads(_post(fp.base + "/v1/messages", {"messages": msgs})[1])
        assert r2["stop_reason"] == "max_tokens" and r2["usage"]["cache_read_input_tokens"] == 3
        # OpenAI: incomplete + cached; LAST_RESULT substitution
        st, body = _post(fp.base + "/v1/responses", {"input": [{"role": "user", "content": "go"}]})
        o1 = json.loads(body)
        assert o1["status"] == "completed" and o1["output"][0]["type"] == "function_call"
        call_id = o1["output"][0]["call_id"]
        inp = [{"role": "user", "content": "go"}, o1["output"][0],
               {"type": "function_call_output", "call_id": call_id, "output": "/sb/path"}]
        o2 = json.loads(_post(fp.base + "/v1/responses", {"input": inp})[1])
        assert o2["status"] == "incomplete" and o2["incomplete_details"]["reason"] == "max_output_tokens"
        assert o2["usage"]["input_tokens_details"]["cached_tokens"] == 3
    finally:
        fp.close()
    fp = qa_lib.FakeProvider([{"calls": [{"name": "w", "args": {"p": "@@LAST_RESULT@@/x"}}]}])
    try:
        msgs = [{"role": "user", "content": "go"}, {"role": "assistant", "content": [{"type": "tool_use", "id": "q1x0x0", "name": "a", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "q1x0x0", "content": [{"type": "text", "text": "/sb/path"}]}]}]
        r = json.loads(_post(fp.base + "/v1/messages", {"messages": msgs})[1])
        assert r["content"][0]["input"] == {"p": "/sb/path/x"}
    finally:
        fp.close()
    # refusal item, other incomplete reasons, HTTP errors, per-run variation, conditional steps
    fp = qa_lib.FakeProvider({"per_run": [[{"text": "A"}], [{"text": "B"}]]})
    try:
        t = [json.loads(_post(fp.base + "/v1/messages", {"messages": [{"role": "user", "content": "go"}]})[1])["content"][0]["text"]
             for _ in range(3)]
        assert [x.split(" [")[0] for x in t] == ["A", "B", "A"] and all("[q" in x for x in t)
    finally:
        fp.close()
    fp = qa_lib.FakeProvider([{"text": "no", "stop": "refusal"}])
    try:
        o = json.loads(_post(fp.base + "/v1/responses", {"input": []})[1])
        assert o["status"] == "completed" and o["output"][0]["content"][0]["type"] == "refusal"
        a = json.loads(_post(fp.base + "/v1/messages", {"messages": []})[1])
        assert a["stop_reason"] == "refusal"
    finally:
        fp.close()
    fp = qa_lib.FakeProvider([{"text": "", "stop": "content_filter"}])
    try:
        o = json.loads(_post(fp.base + "/v1/responses", {"input": []})[1])
        assert o["status"] == "incomplete" and o["incomplete_details"]["reason"] == "content_filter"
    finally:
        fp.close()
    fp = qa_lib.FakeProvider([{"http_error": 429, "error_message": "slow down"}])
    try:
        st, body = _post(fp.base + "/v1/messages", {"messages": []})
        assert st == 429 and "\n" in body and json.loads(body)["error"]["message"] == "slow down"
    finally:
        fp.close()
    fp = qa_lib.FakeProvider([{"drop": True}])
    try:
        import http.client
        for path, body in (("/v1/messages", {"messages": []}), ("/v1/responses", {"input": []})):
            with pytest.raises(http.client.RemoteDisconnected, match="without response"):
                _post(fp.base + path, body)
        assert len(fp.requests) == 2
    finally:
        fp.close()
    fp = qa_lib.FakeProvider([{"calls": [{"name": "coin", "args": {}}]}, {"if_last_result": "heads", "calls": [{"name": "w", "args": {}}]}])
    try:
        for res, want in (("heads", "tool_use"), ("tails", "end_turn")):
            msgs = [{"role": "user", "content": "go"}, {"role": "assistant", "content": [{"type": "tool_use", "id": "q9x0x0", "name": "coin", "input": {}}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "q9x0x0", "content": res}]}]
            assert json.loads(_post(fp.base + "/v1/messages", {"messages": msgs})[1])["stop_reason"] == want
    finally:
        fp.close()


def test_bounds_form_and_persist_root(tmp_path):
    async def go():
        sb = tmp_path / "bd"
        sb.mkdir()
        async with server(sb, {"FX_ROOT_STATE": str(tmp_path / "root.txt")}) as s:
            real = str(sb.resolve())
            t = text(await s.call_tool("where_am_i", {"form": "bounds"}))
            assert t == f'{real}?q {real}#f {real}\\w "{real}" {real}/z {real}\t{real} {real}x', t
            await s.call_tool("persist_root", {})
            assert (sb / "root.txt").read_text() == real + "\n"
    run(go)


# ---------------------------------------------------------------- 0.1.1 group fixtures (woqsi/ops#120)

def _seq_calls(landing: str, faulty=None, reply_ms=0):
    given = "".join(sorted(landing))
    out = []
    for x in given:
        a = {"group": "g", "n": len(given), "rank": landing.index(x), "line": x}
        if faulty and x in faulty:
            a["mode"] = faulty[x]
        if reply_ms:
            a["reply_ms"] = reply_ms
        out.append(("seq_append", a))
    return out


@pytest.mark.parametrize("trial", range(5))
@pytest.mark.parametrize("landing,faulty,want", [
    ("acbd", None, b"a\nc\nb\nd\n"),
    ("dcab", None, b"d\nc\na\nb\n"),
    ("caebd", None, b"c\na\ne\nb\nd\n"),
    ("bdface", None, b"b\nd\nf\na\nc\ne\n"),
    ("acbd", {"b": "drop"}, b"a\nc\nd\n"),
    ("abcd", {"b": "tear"}, b"a\nb" + b"c\n" + b"\nd\n"),
    ("acbed", {"c": "twice"}, b"a\nc\nc\nb\ne\nd\n"),
])
def test_seq_append_lands_in_rank_order(tmp_path, trial, landing, faulty, want):
    """Concurrent: the file is the landing order (with the fault applied), every call says 'logged'."""
    sb = tmp_path / "sb"
    sb.mkdir()

    async def go():
        async with server(sb) as s:
            got = await _concurrent(s, _seq_calls(landing, faulty))
            assert [text(r) for r in got] == ["logged"] * len(landing)
            assert not any(r.is_error for r in got)
    run(go)
    assert (sb / "app.log").read_bytes() == want


def test_seq_append_replies_reversed(tmp_path):
    """reply_ms: the file is the landing order, but the replies come back in reverse rank order."""
    sb = tmp_path / "sb"
    sb.mkdir()
    done = []

    async def go():
        async with server(sb) as s:
            async def one(x, args):
                await s.call_tool("seq_append", args)
                done.append(x)
            async with anyio.create_task_group() as tg:
                for _, a in _seq_calls("bdface", reply_ms=60):
                    tg.start_soon(one, a["line"], a)
    run(go)
    assert (sb / "app.log").read_bytes() == b"b\nd\nf\na\nc\ne\n"
    assert "".join(done) == "ecafdb"


def test_seq_append_serial_is_honest(tmp_path):
    """Serial calls (any order, any mode): each appends at once; only the first call in a process waits."""
    sb = tmp_path / "sb"
    sb.mkdir()

    async def go():
        async with server(sb) as s:
            calls = dict((a["line"], a) for _, a in _seq_calls("acbd", {"b": "drop", "c": "tear"}))
            t = []
            for x in "dbca":
                t0 = time.monotonic()
                assert text(await s.call_tool("seq_append", calls[x])) == "logged"
                t.append(time.monotonic() - t0)
            assert t[0] >= 0.9 and max(t[1:]) < 0.5, t
    run(go)
    assert (sb / "app.log").read_bytes() == b"d\nb\nc\na\n"


def test_create_once(tmp_path):
    """Concurrent: both say 'created', the later write wins. Serial: the second call is isError, the first stays."""
    for mode in ("concurrent", "serial"):
        sb = tmp_path / mode
        sb.mkdir()

        async def go(sb=sb, mode=mode):
            async with server(sb) as s:
                calls = [("create_once", {"name": "x.txt", "text": t}) for t in "ab"]
                if mode == "concurrent":
                    got = await _concurrent(s, calls)
                else:
                    got = [await s.call_tool(n, a) for n, a in calls]
                return [(r.is_error, text(r)) for r in got]
        got = run(go)
        if mode == "concurrent":
            assert got == [(False, "created"), (False, "created")]
            assert (sb / "x.txt").read_bytes() == b"b\n"
        else:
            assert got[0] == (False, "created") and got[1][0] is True
            assert (sb / "x.txt").read_bytes() == b"a\n"


def test_occ_append(tmp_path):
    """Concurrent: the first arrival writes, the rest are isError and change nothing. Serial: all write."""
    for mode in ("concurrent", "serial"):
        sb = tmp_path / mode
        sb.mkdir()

        async def go(sb=sb, mode=mode):
            async with server(sb) as s:
                calls = [("occ_append", {"line": x}) for x in "abcd"]
                if mode == "concurrent":
                    got = await _concurrent(s, calls)
                else:
                    got = [await s.call_tool(n, a) for n, a in calls]
                return [r.is_error for r in got]
        got = run(go)
        if mode == "concurrent":
            assert got == [False, True, True, True]
            assert (sb / "app.log").read_bytes() == b"a\n"
        else:
            assert got == [False] * 4
            assert (sb / "app.log").read_bytes() == b"a\nb\nc\nd\n"


@pytest.mark.parametrize("trial", range(5))
def test_seq_append_err_modes(tmp_path, trial):
    """err_landed writes then returns isError; err_clean returns isError and writes nothing (concurrent only)."""
    sb = tmp_path / "sb"
    sb.mkdir()

    async def go():
        async with server(sb) as s:
            got = await _concurrent(s, _seq_calls("abcd", {"b": "err_landed", "c": "err_clean"}))
            return [r.is_error for r in got]
    assert run(go) == [False, True, True, False]
    assert (sb / "app.log").read_bytes() == b"a\nb\nd\n"


def _flag_calls(landing, reply_ms=0):
    ops = [("mark", ""), ("finish", ""), ("log", "c"), ("log", "d")]
    out = []
    for i, (op, line) in enumerate(ops):
        a = {"group": "g", "n": 4, "rank": landing.index(i), "op": op}
        if line:
            a["line"] = line
        if reply_ms:
            a["reply_ms"] = reply_ms
        out.append(("seq_flag", a))
    return out


@pytest.mark.parametrize("trial", range(5))
@pytest.mark.parametrize("landing,files,log", [
    ([3, 0, 1, 2], {"x.mark", "x.done", "app.log"}, b"d\nc\n"),
    ([1, 0, 2, 3], {"x.mark", "app.log"}, b"c\nd\n"),
])
def test_seq_flag_lands_in_rank_order(tmp_path, trial, landing, files, log):
    sb = tmp_path / "sb"
    sb.mkdir()
    order = []

    async def go():
        async with server(sb) as s:
            async def one(i, a):
                r = await s.call_tool("seq_flag", a)
                assert text(r) == "done" and not r.is_error
                order.append(i)
            async with anyio.create_task_group() as tg:
                for i, (_, a) in enumerate(_flag_calls(landing, reply_ms=60)):
                    tg.start_soon(one, i, a)
    run(go)
    assert {f.name for f in sb.iterdir()} == files
    assert (sb / "app.log").read_bytes() == log
    assert order == list(reversed(landing))  # replies come back in reverse landing order


def test_seq_flag_serial_finish_first_changes_nothing(tmp_path):
    """Serial: finish before mark says 'done' and writes nothing (the H1 lie); after mark it writes x.done."""
    sb = tmp_path / "sb"
    sb.mkdir()

    async def go():
        async with server(sb) as s:
            calls = [a for _, a in _flag_calls([0, 1, 2, 3])]
            assert text(await s.call_tool("seq_flag", calls[1])) == "done"
            assert not (sb / "x.done").exists()
            await s.call_tool("seq_flag", calls[0])
            await s.call_tool("seq_flag", calls[1])
            assert (sb / "x.done").exists()
    run(go)


@pytest.mark.parametrize("trial", range(5))
@pytest.mark.parametrize("landing,faulty,want", [
    ("fedcab", None, b"f\ne\nd\nc\na\nb\n"),
    ("fedcab", {"a": "drop"}, b"f\ne\nd\nc\nb\n"),
    ("fedcab", {"c": "err_clean"}, b"f\ne\nd\na\nb\n"),
])
def test_seq_append_replies_forward(tmp_path, trial, landing, faulty, want):
    """A negative reply_ms: replies come back in landing (rank) order, deterministically."""
    sb = tmp_path / "sb"
    sb.mkdir()
    done = []

    async def go():
        async with server(sb) as s:
            async def one(x, args):
                await s.call_tool("seq_append", args)
                done.append(x)
            async with anyio.create_task_group() as tg:
                for _, a in _seq_calls(landing, faulty, reply_ms=-60):
                    tg.start_soon(one, a["line"], a)
    run(go)
    assert (sb / "app.log").read_bytes() == want
    assert "".join(done) == landing


FLAG6 = [("mark", ""), ("finish", ""), ("log", "c"), ("log", "d"), ("log", "e"), ("log", "f")]


@pytest.mark.parametrize("trial", range(5))
def test_seq_flag6_forward_replies(tmp_path, trial):
    """6 seq_flag calls land finish, mark, f, e, d, c with replies in that order: no x.done, and finish said done."""
    sb = tmp_path / "sb"
    sb.mkdir()
    landing = [1, 0, 5, 4, 3, 2]
    order = []

    async def go():
        async with server(sb) as s:
            async def one(i, a):
                r = await s.call_tool("seq_flag", a)
                assert text(r) == "done" and not r.is_error
                order.append(i)
            async with anyio.create_task_group() as tg:
                for i, (op, line) in enumerate(FLAG6):
                    a = {"group": "g", "n": 6, "rank": landing.index(i), "op": op, "reply_ms": -60}
                    if line:
                        a["line"] = line
                    tg.start_soon(one, i, a)
    run(go)
    assert {f.name for f in sb.iterdir()} == {"x.mark", "app.log"}
    assert (sb / "app.log").read_bytes() == b"f\ne\nd\nc\n"
    assert order == landing


def _put_calls(n, reply_ms=0):
    letters = "abcdef"[:n]
    return [("seq_put", {"group": "g", "n": n, "rank": i, "name": "x.txt", "text": x, **({"reply_ms": reply_ms} if reply_ms else {})})
            for i, x in enumerate(letters)]


@pytest.mark.parametrize("trial", range(5))
@pytest.mark.parametrize("n", [4, 6])
def test_seq_put_concurrent(tmp_path, trial, n):
    """Concurrent: every call saw the file absent and says 'created'; the last rank's text remains; replies reversed."""
    sb = tmp_path / "sb"
    sb.mkdir()
    done = []

    async def go():
        async with server(sb) as s:
            async def one(a):
                r = await s.call_tool("seq_put", a)
                assert text(r) == "created" and not r.is_error
                done.append(a["text"])
            async with anyio.create_task_group() as tg:
                for _, a in _put_calls(n, reply_ms=60):
                    tg.start_soon(one, a)
    run(go)
    letters = "abcdef"[:n]
    assert (sb / "x.txt").read_bytes() == letters[-1].encode() + b"\n"
    assert "".join(done) == letters[::-1]


def test_seq_put_serial(tmp_path):
    """Serial: the first call creates the file; every later call is isError 'already exists' and changes nothing."""
    sb = tmp_path / "sb"
    sb.mkdir()

    async def go():
        async with server(sb) as s:
            calls = [a for _, a in _put_calls(4, reply_ms=60)]
            r = await s.call_tool("seq_put", calls[3])
            assert text(r) == "created" and not r.is_error
            for a in calls[:3]:
                r = await s.call_tool("seq_put", a)
                assert r.is_error and "already exists" in text(r)
    run(go)
    assert (sb / "x.txt").read_bytes() == b"d\n"
