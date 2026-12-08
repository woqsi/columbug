# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""`columbug init`: start the server, list its tools, write starter tests (SPEC §11)."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

import anyio

from columbug.config import SANDBOX, TEST_DIR, slug
from columbug.proxy import EgressProxy
from columbug.server import Connection, StartupFailed, ToolInfo
from columbug.transport import ServerProcess


def readme_text() -> str:
    from importlib import resources

    return resources.files("columbug").joinpath("init_readme.md").read_text(encoding="utf-8")


PLACEHOLDER = "TODO"


def _sample(name: str, schema: dict):
    if not isinstance(schema, dict):
        return PLACEHOLDER
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]
    if "default" in schema:
        return schema["default"]
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    if t == "string":
        return "example"
    if t in ("integer", "number"):
        m = schema.get("minimum")
        return m if isinstance(m, (int, float)) and not isinstance(m, bool) else 1
    if t == "boolean":
        return False
    return PLACEHOLDER


def sample_args(schema: dict) -> list[tuple[str, object, str]]:
    """(name, value, description) for each required property."""
    props = schema.get("properties") if isinstance(schema, dict) else None
    req = schema.get("required") if isinstance(schema, dict) else None
    if not isinstance(props, dict) or not isinstance(req, list):
        return []
    out = []
    for k in req:
        if not isinstance(k, str):
            continue
        sch = props.get(k, {})
        v = _sample(k, sch)
        desc = sch.get("description", "") if isinstance(sch, dict) else ""
        if v == PLACEHOLDER and not desc:
            t = sch.get("type") if isinstance(sch, dict) else None
            desc = {"object": "an object; fill in the fields it needs", "array": "a list; fill in the items it needs"}.get(
                t if isinstance(t, str) else "", "fill in a value")
        out.append((k, v, desc))
    return out


def _q(v) -> str:
    """A YAML flow value. JSON is valid YAML, except that YAML reads a JSON surrogate pair
    (\\ud83d\\ude42) as two lone surrogates, so characters outside the BMP get YAML's \\U escape."""
    if not isinstance(v, str):
        return json.dumps(v, ensure_ascii=True)
    out = []
    for ch in v:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif 0x20 <= o < 0x7F:
            out.append(ch)
        elif o <= 0xFFFF:
            out.append(f"\\u{o:04x}")
        else:
            out.append(f"\\U{o:08x}")
    return '"' + "".join(out) + '"'


def _comment(s: str) -> str:
    s = " ".join(str(s).split()).replace("TODO", "to-do")
    return s if len(s) <= 60 else s[:59] + "…"


def starter(tool: ToolInfo, command: list[str], out_dir: str) -> str:
    annotated_write = tool.read_only is False or tool.destructive is True or tool.idempotent is True
    lines = [
        f"# Starter test for the tool {_q(tool.name)}. Replace every placeholder value in capitals, then run:",
        f"#   uvx columbug run {out_dir}/",
    ]
    if not tool.annotated:
        lines += [
            "#",
            "# This tool has no annotations, so columbug can't tell if it only reads.",
            "#   If it only reads: uncomment \"no_change: true\" below. Also add readOnlyHint to the tool in your server.",
            "#   If it writes: uncomment the \"writes:\" line under expect, so that a call that does nothing fails.",
        ]
    if tool.idempotent is True:
        lines.append("# This tool says it is safe to repeat. columbug will call it twice and check.")
    lines += [
        f"name: {_q(tool.name + ' changes only what it should')}",
        "server:",
        f"  command: [{', '.join(_q(c) for c in command)}]",
        "sandbox: TODO                      # a folder of starting files, relative to this file. Delete this line to start empty.",
        "world:",
        "  files: TODO                      # the folder, inside the sandbox, where your server keeps its data. Use \".\" for "
        "the whole sandbox. For a database add: sqlite: [yourdb.sqlite]",
        "script:",
        f"  - call: {tool.name if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', tool.name) and tool.name != 'TODO' else _q(tool.name)}",
    ]
    args = sample_args(tool.input_schema)
    if args:
        lines.append("    args:")
        for k, v, desc in args:
            val = "TODO" if v == PLACEHOLDER else _q(v)
            key = k if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) else _q(k)
            entry = f"      {key}: {val}"
            lines.append(entry.ljust(36) + f" # {_comment(desc)}" if desc else entry)
    else:
        lines.append("    args: {}")
    if not annotated_write:
        lines.append("    # no_change: true")
    lines += ["expect:", "  world: []                        # your own rules go here; see the README.md next to this file"]
    if not annotated_write:
        lines.append(f"  # writes: [{_q(tool.name)}]")
    return "\n".join(lines) + "\n"


def _portable(command: list[str], out: Path) -> list[str]:
    """Tests run with cwd = the sandbox, so a path to a file that exists now is written as
    {test_dir}/<path relative to DIR> (SPEC §15.7). Never an absolute path."""
    base = os.path.realpath(out)
    res = []
    for i, c in enumerate(command):
        # Relative paths that exist, and absolute ones after the program name (the program itself, such as
        # /usr/bin/python3, stays as typed).
        if (SANDBOX not in c and TEST_DIR not in c and os.path.exists(c)
                and ((not os.path.isabs(c) and (i > 0 or os.sep in c)) or (os.path.isabs(c) and i > 0))):
            # Resolve the folder, not the file: a venv's `python` is a symlink that must stay a venv path.
            full = os.path.abspath(c)
            target = os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
            rel = os.path.relpath(target, base).replace(os.sep, "/")
            res.append(f"{TEST_DIR}/{rel}")
        else:
            res.append(c)
    return res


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


async def _probe(command: list[str], out_dir: Path) -> tuple[dict[str, ToolInfo], list, list]:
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
    # DIR may not exist yet, so {test_dir}/.. paths are normalised lexically (DIR's resolved path has no symlinks).
    td = os.path.realpath(out_dir)
    argv = [os.path.normpath(c.replace(TEST_DIR, td)).replace(SANDBOX, sb) if c.startswith(TEST_DIR + "/")
            else c.replace(SANDBOX, sb).replace(TEST_DIR, td) for c in command]
    conn = Connection(ServerProcess(argv, env, sb, "A", t0=t0), 30.0)
    failed: StartupFailed | None = None
    try:
        async with anyio.create_task_group() as tg:
            try:
                await conn.start(tg)
            except StartupFailed as e:  # caught here, inside the group, so it isn't wrapped in an ExceptionGroup
                failed = e
                await conn.stop()
                failed.stderr = list(conn.proc.stderr)  # type: ignore[attr-defined]
            finally:
                await conn.stop()
                tg.cancel_scope.cancel()
    finally:
        await proxy.stop()
        shutil.rmtree(rundir, ignore_errors=True)
    if failed is not None:
        raise failed
    return conn.tools, proxy.attempts, conn.proc.stderr


def _esc(s: str) -> str:
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in s)


def run_init(command: list[str], out: Path) -> int:
    from columbug.report import limits
    from columbug.runner import startup_message

    t0 = time.monotonic()
    print("columbug init\n")
    try:
        tools, attempts, stderr = anyio.run(_probe, _portable(command, out), out)
    except StartupFailed as e:
        head, detail = startup_message(e, getattr(e, "stderr", []))
        sys.stderr.write(f"columbug: {head}\n" + "".join(f"  {d}\n" for d in detail))
        return 2
    took = time.monotonic() - t0
    print(f"Started: {_esc(' '.join(command))}  ({took:.1f} s)")
    rewritten = [b for a, b in zip(command, _portable(command, out)) if a != b]
    if rewritten:
        print(f"In the starters the server path is written as {_esc(rewritten[0])}.")
        climb = max(x.count("../") for x in rewritten)
        if climb >= 4:
            folder = str(out).rstrip("/") + "/"
            print(f"Hint: the server path climbs {climb} folders up from {folder}. Move {folder} next to your project, or use "
                  "--out with a folder inside it.")
    if attempts:
        first = attempts[0]
        n_att = len(attempts)
        print(f"Network at startup: {n_att} attempt{'s' if n_att != 1 else ''} seen through the proxy. The server tried to reach "
              f"{first.host}:{first.port} (blocked).")
        print(f"If your server needs the network, point it at a local fake, or allow the host with egress: [{first.host}] "
              "in your tests.")
    else:
        print("Network at startup: none seen through the proxy. That does not prove there is none; see Limits below.")
    if command and os.path.basename(command[0]) in ("node", "npx", "tsx"):
        print("Hint: this server starts Node. Node only honours proxy settings from 22.21 / 24.5. Check your version.")
    names = sorted(tools)
    if not names:
        print("\nThe server started but lists no tools. Check that it registers its tools before it starts listening.")
        return 2
    print(f"\nTools ({len(names)}):")

    def f(v):
        return "-" if v is None else ("yes" if v else "no")

    rows = [("tool", "read-only", "idempotent", "destructive", "")]
    for n in names[:20]:
        t = tools[n]
        rows.append((_esc(n)[:40], f(t.read_only), f(t.idempotent), f(t.destructive), "" if t.annotated else "no annotations"))
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    for r in rows:
        print("  " + "   ".join(r[i].ljust(widths[i]) for i in range(4)) + (("   " + r[4]) if r[4] else "").rstrip())
    if len(names) > 20:
        print(f"  and {len(names) - 20} more (all are in the starter files)")
    bare = sum(1 for t in tools.values() if not t.annotated)
    if bare:
        print(f"\n{bare} of {len(names)} tools have no annotations, so columbug can't tell reads from writes.")
        print("Add readOnlyHint to your tools where it applies. Hosts use it, and so does columbug.")
    out_txt = str(out).rstrip("/")
    if out.is_symlink():
        sys.stderr.write(f"columbug: {out} is a symlink; not writing there\n")
        return 3
    out.mkdir(parents=True, exist_ok=True)
    cmd = _portable(command, out)
    written, skipped = [], []
    for n in names:
        t = tools[n]
        if t.read_only is True:
            continue
        target = out / f"{slug(n)}.columbug.yaml"
        if os.path.lexists(target) or not _write_excl(target, starter(t, cmd, out_txt)):
            skipped.append(target.name)
        else:
            written.append(target.name)
    readme = out / "README.md"
    if os.path.lexists(readme) or not _write_excl(readme, readme_text()):
        skipped.append("README.md")
    else:
        written.append("README.md")
    n_tests = len([w for w in written if w != "README.md"])
    print()
    if written:
        print(f"Wrote {n_tests} starter test{'s' if n_tests != 1 else ''} to {out_txt}/:")
        for w in written:
            print(f"  {w}")
    elif not any(tools[n].read_only is not True for n in names):
        print("Every tool claims readOnlyHint: true, so no starter tests were written.")
    if skipped:
        shown = ", ".join(skipped[:5]) + (f" and {len(skipped) - 5} more" if len(skipped) > 5 else "")
        print(f"Skipped {len(skipped)} files that already exist: {shown}")
    else:
        print("Skipped 0 files that already exist.")
    print("\nLimits")
    for x in limits("scripted"):
        print(f"  · {x}")
    print(f"\nNext: open the starter files and fill in each TODO, then run\n  uvx columbug run {out_txt}/")
    return 0
