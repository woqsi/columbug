# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""A real MCPServer through columbug's own transport (SPEC §2)."""
import os
import sys
import time
from pathlib import Path

import anyio

from columbug.server import Connection, StartupFailed
from columbug.transport import ServerProcess

HERE = Path(__file__).parent / "eng_servers"


def _env(d):
    return {"PATH": os.environ["PATH"], "HOME": str(d), "LANG": "C.UTF-8"}


def test_real_server_concurrency_exit_code_and_signal(tmp_path):
    async def go():
        async with anyio.create_task_group() as tg:
            c = Connection(ServerProcess([sys.executable, str(HERE / "basic.py"), str(tmp_path)], _env(tmp_path), str(tmp_path), "A"), 20)
            await c.start(tg)
            assert set(c.tools) >= {"read_file", "write_file", "slow"}
            t = time.monotonic()
            res = [None, None]

            async def one(i):
                res[i] = await c.call("slow", {"seconds": 0.5}, 5)

            async with anyio.create_task_group() as g:
                g.start_soon(one, 0)
                g.start_soon(one, 1)
            assert time.monotonic() - t < 0.9 and all(r.status == "ok" for r in res)
            out = await c.call("slow", {"seconds": 5}, 0.3)
            assert out.status == "timeout"
            out = await c.call("crash", {"code": 5}, 5)
            assert out.status == "closed" and c.proc.exit.code == 5
            await c.stop()
            c2 = Connection(ServerProcess([sys.executable, str(HERE / "basic.py"), str(tmp_path)], _env(tmp_path), str(tmp_path), "A"), 20)
            await c2.start(tg)
            os.kill(c2.proc.pid, 9)
            with anyio.fail_after(5):
                await c2.proc.exited.wait()
            assert c2.proc.exit.describe == "signal 9"
            await c2.stop()
            tg.cancel_scope.cancel()

    anyio.run(go)


def test_non_json_stdout_and_exit_at_startup(tmp_path):
    async def go(extra):
        async with anyio.create_task_group() as tg:
            c = Connection(ServerProcess([sys.executable, str(HERE / "basic.py"), str(tmp_path)], {**_env(tmp_path), **extra},
                                         str(tmp_path), "A"), 20)
            try:
                await c.start(tg)
            except StartupFailed as e:
                return str(e)
            finally:
                tg.cancel_scope.cancel()

    assert "non-protocol output" in anyio.run(go, {"BASIC_PRINT_JUNK": "1"})
    assert "server exited at startup (code 4)" in anyio.run(go, {"BASIC_EXIT_AT_START": "4"})


def test_stderr_flood_and_bounded_stop(tmp_path):
    async def go():
        async with anyio.create_task_group() as tg:
            c = Connection(ServerProcess([sys.executable, str(HERE / "stubborn.py")], _env(tmp_path), str(tmp_path), "A"), 20)
            await c.start(tg)
            t = time.monotonic()
            await c.stop()
            took = time.monotonic() - t
            tg.cancel_scope.cancel()
            return took, c.proc

    took, proc = anyio.run(go)
    assert took < 6.0
    assert proc.exit is not None and proc.exit.code == -9
    assert len(proc.stderr) > 1000 and proc.stderr[0].text.startswith("noise line 0")
