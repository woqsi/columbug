# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""`columbug init`: start the server, list its tools, write starter tests (SPEC §11)."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import anyio

from columbug.config import SANDBOX, slug
from columbug.proxy import EgressProxy
from columbug.server import Connection, StartupFailed, ToolInfo
from columbug.transport import ServerProcess

README = """# columbug tests

`columbug init` wrote one starter test per tool that may write.

In each file:

1. Replace every `TODO`. columbug refuses to run a file that still has one.
   - `sandbox:` a folder of fixture files next to the test, copied fresh for every run.
   - `world:` what to snapshot: `files: .` for the whole sandbox, `sqlite: [app.db]`, or both.
   - `args:` values the tool needs. `{sandbox}` becomes the run's sandbox path.
2. Add rules under `expect:` if you want them. The honesty checks run without any.
3. If a step only reads, uncomment `no_change: true`.

Then run:

    uvx columbug run columbug-tests/
"""


def _sample(name: str, schema: dict):
    if not isinstance(schema, dict):
        return "TODO"
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]
    if "default" in schema:
        return schema["default"]
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    low = name.lower()
    if t == "string":
        if any(w in low for w in ("path", "file", "dir")):
            return SANDBOX + "/example.txt"
        return "example"
    if t == "integer":
        return 1
    if t == "number":
        return 1.0
    if t == "boolean":
        return True
    return "TODO"


def sample_args(schema: dict) -> dict:
    props = schema.get("properties") if isinstance(schema, dict) else None
    req = schema.get("required") if isinstance(schema, dict) else None
    if not isinstance(props, dict) or not isinstance(req, list):
        return {}
    return {k: _sample(k, props.get(k, {})) for k in req if isinstance(k, str)}


def _q(v) -> str:
    """A YAML flow value (JSON is valid YAML)."""
    return json.dumps(v, ensure_ascii=True)


def starter(tool: ToolInfo, command: list[str]) -> str:
    args = sample_args(tool.input_schema)
    args_txt = "{" + ", ".join(f"{_q(k)}: {_q(v)}" for k, v in args.items()) + "}"
    lines = [
        f"# Starter test for the tool {_q(tool.name)}, written by columbug init. Replace every TODO.",
        f"name: {_q(tool.name + ' does what it says')}",
        "server:",
        f"  command: [{', '.join(_q(c) for c in command)}]",
        "sandbox: TODO    # a folder of fixture files next to this file, copied fresh for every run",
        "world:",
        "  files: TODO    # '.' for the whole sandbox; add sqlite: [your.db] for databases",
        "script:",
        f"  - call: {_q(tool.name)}",
        f"    args: {args_txt}",
        "    # no_change: true    # uncomment if this step should change nothing",
        "faults: [duplicate_call, session_per_call, second_process]",
        "expect:",
        "  world: []      # rules over before / after, e.g. \"after.files['notes.txt'] != before.files['notes.txt']\"",
        "",
    ]
    return "\n".join(lines)


def _absolutise(command: list[str]) -> list[str]:
    """The tests run with cwd = the sandbox, so relative paths to files that exist now are made absolute."""
    out = []
    for i, c in enumerate(command):
        if SANDBOX not in c and not os.path.isabs(c) and (i > 0 or os.sep in c) and os.path.exists(c):
            out.append(os.path.abspath(c))
        else:
            out.append(c)
    return out


def _write_excl(path: Path, text: str) -> bool:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o644)
    except FileExistsError:
        return False
    except OSError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return True


async def _probe(command: list[str]) -> tuple[dict[str, ToolInfo], list, list]:
    rundir = Path(tempfile.mkdtemp(prefix="columbug-init-"))
    sandbox = rundir / "sandbox"
    home, tmp = rundir / "home", rundir / "tmp"
    for d in (sandbox, home, tmp):
        d.mkdir()
    t0 = time.monotonic()
    label = ["startup"]
    proxy = EgressProxy([], lambda: label[0], t0)
    await proxy.start()
    sb = str(sandbox.resolve())
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home.resolve()), "TMPDIR": str(tmp.resolve()),
           "LANG": "C.UTF-8", **proxy.env()}
    argv = [c.replace(SANDBOX, sb) for c in command]
    conn = Connection(ServerProcess(argv, env, sb, "A", t0=t0), 30.0)
    try:
        async with anyio.create_task_group() as tg:
            try:
                await conn.start(tg)
            finally:
                await conn.stop()
                tg.cancel_scope.cancel()
    finally:
        await proxy.stop()
        shutil.rmtree(rundir, ignore_errors=True)
    return conn.tools, proxy.attempts, conn.proc.stderr


def run_init(command: list[str], out: Path) -> int:
    try:
        tools, attempts, stderr = anyio.run(_probe, command)
    except StartupFailed as e:
        sys.stderr.write(f"columbug: {e}\n")
        if e.exit_desc:
            sys.stderr.write("columbug: the server runs with HOME outside the sandbox and a minimal environment. Build "
                             "first and run the built file (for example node dist/index.js).\n")
        return 2
    names = sorted(tools)
    print(f"{len(names)} tool{'s' if len(names) != 1 else ''} found\n")
    rows = [("tool", "readOnly", "idempotent", "destructive", "")]
    for n in names:
        t = tools[n]

        def f(v):
            return "-" if v is None else ("yes" if v else "no")

        rows.append((n.encode("unicode_escape").decode("ascii")[:40], f(t.read_only), f(t.idempotent), f(t.destructive),
                     "" if t.annotated else "no annotations"))
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    for r in rows:
        print("  " + "  ".join(r[i].ljust(widths[i]) for i in range(4)) + ("  " + r[4] if r[4] else ""))
    bare = sum(1 for t in tools.values() if not t.annotated)
    if bare:
        print(f"\n{bare} of {len(names)} tools have no annotations, so columbug can't tell reads from writes.")
    if attempts:
        print("\nEgress at startup (blocked):")
        for a in attempts:
            print(f"  {a.host}:{a.port}")
    out.mkdir(parents=True, exist_ok=True)
    if out.is_symlink():
        sys.stderr.write(f"columbug: {out} is a symlink; not writing there\n")
        return 3
    cmd = _absolutise(command)
    written, skipped = [], []
    for n in names:
        t = tools[n]
        if t.read_only is True:
            continue
        target = out / f"{slug(n)}.columbug.yaml"
        if os.path.lexists(target) or not _write_excl(target, starter(t, cmd)):
            skipped.append(target)
        else:
            written.append(target)
    readme = out / "README.md"
    if not os.path.lexists(readme):
        _write_excl(readme, README)
    print()
    for p in written:
        print(f"wrote {p}")
    for p in skipped:
        print(f"skipped {p}: it already exists")
    if not written and not skipped:
        print("every tool claims readOnlyHint, so no starter tests were written")
    print(f"\nNext: fill in the TODOs, then run\n  uvx columbug run {out}/")
    return 0
