# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""Custom snapshot hooks, run in a fresh Python subprocess per run (SPEC §5.3)."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

import anyio

HOOK_TIMEOUT_S = 5.0

# Runs in the child with `python -I`. Its own imports happen before the hook's folder is put on
# sys.path (at the end), so a hook-side json.py can't shadow them.
_CHILD = r'''
import base64, importlib.util, json, sys, traceback, uuid
from pathlib import Path
hook_file, func_name, sandbox = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.append(str(Path(hook_file).parent))
def enc(o):
    if isinstance(o, (bytes, bytearray, memoryview)):
        return {"$b64": base64.b64encode(bytes(o)).decode()}
    raise TypeError(f"{type(o).__name__} is not JSON-serialisable")
def out(obj):
    sys.__stdout__.write(json.dumps(obj) + "\n"); sys.__stdout__.flush()
try:
    spec = importlib.util.spec_from_file_location("columbug_hook_" + uuid.uuid4().hex, hook_file)
    mod = importlib.util.module_from_spec(spec)
    sys.stdout = sys.stderr
    spec.loader.exec_module(mod)
    fn = getattr(mod, func_name)
except BaseException as e:
    out({"error": f"hook could not be loaded: {type(e).__name__}: {e}"}); sys.exit(0)
for line in sys.stdin:
    try:
        v = fn(Path(sandbox))
        if not isinstance(v, dict):
            out({"error": f"hook returned {type(v).__name__}, not a dict"}); continue
        bad = [k for k in v if not isinstance(k, str)]
        if bad:
            out({"error": f"hook returned a non-string key {bad[0]!r}"}); continue
        try:
            s = json.dumps({"ok": v}, default=enc, allow_nan=False)
        except (TypeError, ValueError) as e:
            out({"error": f"hook returned a value that can't be turned into JSON: {e}"}); continue
        sys.__stdout__.write(s + "\n"); sys.__stdout__.flush()
    except BaseException as e:
        out({"error": f"hook raised {type(e).__name__}: {e}"})
'''


class HookError(Exception):
    pass


def _dec(o: dict) -> Any:
    if len(o) == 1 and "$b64" in o and isinstance(o["$b64"], str):
        return base64.b64decode(o["$b64"])
    return o


class HookRunner:
    def __init__(self, hook_file: Path, func: str, sandbox: Path, env: dict[str, str]):
        self.hook_file = hook_file
        self.func = func
        self.sandbox = sandbox
        self.env = env
        self._proc = None
        self._buf = b""

    async def start(self) -> None:
        self._proc = await anyio.open_process(
            [sys.executable, "-I", "-c", _CHILD, str(self.hook_file), self.func, str(self.sandbox)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.env,
            cwd=str(self.hook_file.parent), start_new_session=True)

    async def snapshot(self) -> dict[str, Any]:
        if self._proc is None:
            await self.start()
        assert self._proc is not None
        try:
            with anyio.fail_after(HOOK_TIMEOUT_S):
                await self._proc.stdin.send(b"snap\n")
                line = await self._readline()
        except TimeoutError:
            await self.close()
            raise HookError(f"hook took longer than {HOOK_TIMEOUT_S:g} s") from None
        except (anyio.BrokenResourceError, anyio.ClosedResourceError, anyio.EndOfStream, OSError):
            raise HookError("hook process ended unexpectedly") from None
        try:
            msg = json.loads(line, object_hook=_dec)
        except ValueError:
            raise HookError("hook process wrote something columbug can't read") from None
        if "error" in msg:
            raise HookError(msg["error"])
        return {"hook/" + k: v for k, v in msg["ok"].items()}

    async def _readline(self) -> bytes:
        while b"\n" not in self._buf:
            chunk = await self._proc.stdout.receive()
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return line

    async def close(self) -> None:
        p = self._proc
        self._proc = None
        if p is None:
            return
        with anyio.CancelScope(shield=True):
            with suppress(Exception):
                await p.stdin.aclose()
            with anyio.move_on_after(1.0):
                await p.wait()
            if p.returncode is None:
                with suppress(Exception):
                    p.kill()
                with anyio.move_on_after(1.0):
                    await p.wait()
