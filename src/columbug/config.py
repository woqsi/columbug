# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""Loading and validating `*.columbug.yaml` test files (SPEC §4). Every problem is exit 3."""

from __future__ import annotations

import datetime
import hashlib
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from columbug.errors import UsageError, did_you_mean
from columbug.rules import static_check

FAULTS = ("duplicate_call", "session_per_call", "second_process", "concurrent")
PROVIDERS = ("anthropic_messages", "openai_responses")
PROXY_VARS = {"http_proxy", "https_proxy", "all_proxy", "no_proxy", "node_use_env_proxy"}
SANDBOX = "{sandbox}"
TEST_DIR = "{test_dir}"

TOP_KEYS = ("name", "server", "sandbox", "world", "script", "prompt", "model", "faults", "repeat", "timeout_s", "settle_ms",
            "expect")
SERVER_KEYS = ("command", "env", "inherit_env", "cwd", "startup_timeout_s")
WORLD_KEYS = ("files", "sqlite", "hook", "ignore", "mask")
STEP_KEYS = ("call", "args", "no_change", "group")
GROUP_CALL_KEYS = ("call", "args")
MODEL_KEYS = ("provider", "name", "max_tokens", "price_per_mtok")
PRICE_KEYS = ("input", "output")
EXPECT_KEYS = ("world", "unchanged_except", "egress", "writes", "idempotent", "no_change", "result_mask", "called", "not_called")
RULE_KEYS = ("rule", "only")
VARIANTS = ("baseline",) + FAULTS


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "x"
    return f"{s}-{hashlib.sha1(name.encode('utf-8', 'surrogatepass')).hexdigest()[:6]}"


@dataclass
class CallSpec:
    tool: str
    args: dict


@dataclass
class Step:
    index: int  # 1-based
    calls: list[CallSpec]
    group: bool
    no_change: bool = False


@dataclass
class Rule:
    text: str
    only: list[str] | None


@dataclass
class Spec:
    path: Path
    name: str
    command: list[str]
    env: dict[str, str]
    inherit_env: list[str]
    cwd: str
    startup_timeout_s: float
    sandbox: Path | None
    files: str | None
    sqlite: list[str]
    hook: tuple[Path, str] | None
    ignore: list[str]
    mask: list[str]
    script: list[Step] | None
    prompt: list[str] | None
    model: dict | None
    faults: list[str]
    repeat: int
    timeout_s: float
    settle_ms: int
    rules: list[Rule]
    unchanged_except: list[str] | None
    egress: list[str] | str  # "any" or allowlist
    writes: list[str]
    idempotent: list[str]
    no_change_tools: list[str]
    result_mask: list[re.Pattern]
    called: list[str]
    not_called: list[str]
    lines: dict = field(default_factory=dict, repr=False)

    @property
    def slug(self) -> str:
        return slug(self.name)

    @property
    def test_dir(self) -> str:
        return str(self.path.parent.resolve())


# ---------------------------------------------------------------------------------------------
# YAML with line numbers
# ---------------------------------------------------------------------------------------------


def _load_yaml(path: Path) -> tuple[Any, dict]:
    from ruamel.yaml import YAML

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise UsageError(f"can't read {path}: {getattr(e, 'strerror', None) or e}") from None
    y = YAML(typ="rt", pure=True)
    y.allow_duplicate_keys = False
    try:
        data = y.load(text)
    except Exception as e:  # noqa: BLE001 - ruamel raises many types
        mark = getattr(e, "problem_mark", None) or getattr(e, "context_mark", None)
        line = f":{mark.line + 1}" if mark is not None else ""
        msg = str(getattr(e, "problem", None) or e).strip().splitlines()[0]
        if type(e).__name__ == "DuplicateKeyError":
            msg = "duplicate key " + msg.replace("found duplicate key", "").strip()
        raise UsageError(f"not valid YAML: {msg}", f"{path}{line}") from None
    lines: dict = {}
    return _plain(data, (), lines, path), lines


def _plain(node: Any, keypath: tuple, lines: dict, path: Path) -> Any:
    lc = getattr(node, "lc", None)
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if not isinstance(k, str):
                raise UsageError(f"keys must be strings, got {k!r}", f"{path}")
            if lc is not None:
                try:
                    lines[keypath + (k,)] = lc.key(k)[0] + 1
                except Exception:  # noqa: BLE001
                    pass
            out[k] = _plain(v, keypath + (k,), lines, path)
        return out
    if isinstance(node, list):
        out_l = []
        for i, v in enumerate(node):
            if lc is not None:
                try:
                    lines[keypath + (i,)] = lc.item(i)[0] + 1
                except Exception:  # noqa: BLE001
                    pass
            out_l.append(_plain(v, keypath + (i,), lines, path))
        return out_l
    if isinstance(node, bool) or node is None:
        return node
    if isinstance(node, int):
        return int(node)
    if isinstance(node, float):
        f = float(node)
        if math.isnan(f) or math.isinf(f):
            return f
        return f
    if isinstance(node, str):
        return str(node)
    if isinstance(node, (datetime.date, datetime.datetime)):
        return node.isoformat()
    return str(node)


# ---------------------------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------------------------


class _Ctx:
    def __init__(self, path: Path, lines: dict):
        self.path = path
        self.lines = lines

    def where(self, keys: tuple) -> str:
        for n in range(len(keys), 0, -1):
            line = self.lines.get(tuple(keys[:n]))
            if line:
                return f"{self.path}:{line}"
        return str(self.path)

    def err(self, msg: str, keys: tuple = ()) -> UsageError:
        return UsageError(msg, self.where(keys))


def _keypath(keys: tuple) -> str:
    out = ""
    for k in keys:
        out += f"[{k}]" if isinstance(k, int) else (("." if out else "") + str(k))
    return out


def _check_keys(c: _Ctx, d: dict, allowed: tuple, keys: tuple) -> None:
    for k in d:
        if k not in allowed:
            raise c.err(f"unknown key {_keypath(keys + (k,))}.{did_you_mean(k, allowed)}", keys + (k,))


def _str_list(c: _Ctx, v: Any, keys: tuple, what: str) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise c.err(f"'{_keypath(keys)}' must be a list of {what}", keys)
    return list(v)


def _number(c: _Ctx, v: Any, keys: tuple, default: float, positive: bool = True) -> float:
    if v is None:
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float)) or math.isnan(v) or math.isinf(v):
        raise c.err(f"'{_keypath(keys)}' must be a number", keys)
    if positive and v <= 0:
        raise c.err(f"'{_keypath(keys)}' must be more than 0", keys)
    return float(v)


def _todos(c: _Ctx, node: Any, keys: tuple, out: list[str]) -> list[str]:
    """Every unresolved TODO value, as `fill in <field> in <file>:<line>` (SPEC §15.4, §15.12, §15.15)."""
    if isinstance(node, dict):
        for k, v in node.items():
            _todos(c, v, keys + (k,), out)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _todos(c, v, keys + (i,), out)
    elif isinstance(node, str) and node.strip() == "TODO" and not (keys and keys[-1] == "call"):
        out.append(f"fill in {_keypath(keys) or 'the file'} in {c.where(keys)}")
    return out


def find_todos(path: Path) -> list[str]:
    data, lines = _load_yaml(Path(path))
    return _todos(_Ctx(Path(path), lines), data, (), [])


MAX_TODO_LINES = 20


def todo_error(todos: list[str]) -> UsageError:
    shown = todos[:MAX_TODO_LINES]
    if len(todos) > MAX_TODO_LINES:
        shown.append(f"and {len(todos) - MAX_TODO_LINES} more")
    return UsageError("\ncolumbug: ".join(shown))


def _find_todo(c: _Ctx, node: Any, keys: tuple) -> None:
    found = _todos(c, node, keys, [])
    if found:
        raise todo_error(found)


def _has_dotdot(p: str) -> bool:
    return ".." in p.replace("\\", "/").split("/")


def load(path: Path) -> Spec:
    path = Path(path)
    data, lines = _load_yaml(path)
    c = _Ctx(path, lines)
    if not isinstance(data, dict):
        raise c.err("a test file must be a mapping with name, server, world and script or prompt")
    _check_keys(c, data, TOP_KEYS, ())
    _find_todo(c, data, ())

    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise c.err("'name' is required and must be a string", ("name",))

    # server
    server = data.get("server")
    if not isinstance(server, dict):
        raise c.err("'server' is required: server.command is the command that starts your server", ("server",))
    _check_keys(c, server, SERVER_KEYS, ("server",))
    command = server.get("command")
    if not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command):
        raise c.err("'server.command' must be a non-empty list of strings, e.g. [node, dist/index.js]", ("server", "command"))
    env = server.get("env") or {}
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, (str, int, float, bool)) for k, v in env.items()):
        raise c.err("'server.env' must map names to strings", ("server", "env"))
    env = {k: (v if isinstance(v, str) else str(v).lower() if isinstance(v, bool) else str(v)) for k, v in env.items()}
    inherit_env = _str_list(c, server.get("inherit_env"), ("server", "inherit_env"), "variable names")
    cwd = server.get("cwd", SANDBOX)
    if not isinstance(cwd, str):
        raise c.err("'server.cwd' must be a string", ("server", "cwd"))
    startup_timeout_s = _number(c, server.get("startup_timeout_s"), ("server", "startup_timeout_s"), 30.0)

    # sandbox
    sandbox = None
    if data.get("sandbox") is not None:
        sb = data["sandbox"]
        if not isinstance(sb, str):
            raise c.err("'sandbox' must be a folder path", ("sandbox",))
        sandbox = (path.parent / sb).resolve()
        if not sandbox.is_dir():
            raise c.err(f"sandbox folder not found: {sb}", ("sandbox",))

    # world
    world = data.get("world")
    if world is None:
        raise c.err("missing world. Say what to watch, for example: world: {files: <the folder where your server keeps its data>}", ())
    if not isinstance(world, dict):
        raise c.err("'world' must be a mapping", ("world",))
    _check_keys(c, world, WORLD_KEYS, ("world",))
    files = world.get("files")
    if files is not None:
        if not isinstance(files, str):
            raise c.err("'world.files' must be a path inside the sandbox, e.g. '.'", ("world", "files"))
        if os.path.isabs(files) or files.startswith("/"):
            raise c.err("world.files must be a path inside the sandbox, not an absolute path.", ("world", "files"))
        if _has_dotdot(files):
            raise c.err("world.files must stay inside the sandbox (no ..).", ("world", "files"))
        files = os.path.normpath(files).replace(os.sep, "/")
    sqlite = _str_list(c, world.get("sqlite"), ("world", "sqlite"), "database paths")
    for i, db in enumerate(sqlite):
        if os.path.isabs(db) or _has_dotdot(db):
            raise c.err(f"world.sqlite[{i}] must stay inside the sandbox (no ..).", ("world", "sqlite", i))
    sqlite = [os.path.normpath(db).replace(os.sep, "/") for db in sqlite]
    hook = None
    if world.get("hook") is not None:
        h = world["hook"]
        if not isinstance(h, str) or ":" not in h:
            raise c.err("'world.hook' must look like file.py:function", ("world", "hook"))
        hf, _, fn = h.rpartition(":")
        hp = (path.parent / hf).resolve()
        if not hp.is_file():
            raise c.err(f"hook file not found: {hf}", ("world", "hook"))
        if not fn.isidentifier():
            raise c.err(f"'{fn}' isn't a function name", ("world", "hook"))
        hook = (hp, fn)
    if files is None and not sqlite and hook is None:
        raise c.err("'world' needs at least one of files, sqlite or hook", ("world",))
    ignore = _str_list(c, world.get("ignore"), ("world", "ignore"), "path globs")
    mask = _str_list(c, world.get("mask"), ("world", "mask"), "path globs")
    for key, lst in (("ignore", ignore), ("mask", mask)):
        for i, p in enumerate(lst):
            if _has_dotdot(p):
                raise c.err(f"world.{key}[{i}] must stay inside the sandbox (no ..).", ("world", key, i))

    # script / prompt
    script = None
    if data.get("script") is not None:
        script = _load_script(c, data["script"])
    prompt = None
    if data.get("prompt") is not None:
        pr = data["prompt"]
        if isinstance(pr, str) and pr.strip():
            prompt = [pr]
        elif isinstance(pr, list) and pr and all(isinstance(x, str) and x.strip() for x in pr):
            prompt = list(pr)
        else:
            raise c.err("'prompt' must be a string or a list of user turns", ("prompt",))
    if script is None and prompt is None:
        raise c.err("missing script or prompt. Add a script (calls to make) or a prompt (for a model).", ())

    model = None
    if data.get("model") is not None:
        m = data["model"]
        if not isinstance(m, dict):
            raise c.err("'model' must be a mapping", ("model",))
        _check_keys(c, m, MODEL_KEYS, ("model",))
        if m.get("provider") not in PROVIDERS:
            raise c.err(f"'model.provider' must be one of {', '.join(PROVIDERS)}", ("model", "provider"))
        if not isinstance(m.get("name"), str) or not m["name"]:
            raise c.err("'model.name' is required", ("model", "name"))
        mt = m.get("max_tokens", 16000)  # §16.2
        if isinstance(mt, bool) or not isinstance(mt, int) or mt <= 0:
            raise c.err("'model.max_tokens' must be a positive whole number", ("model", "max_tokens"))
        price = None
        if m.get("price_per_mtok") is not None:
            pp = m["price_per_mtok"]
            pk = ("model", "price_per_mtok")
            if not isinstance(pp, dict):
                raise c.err("'model.price_per_mtok' must be {input: X, output: Y}, in USD per 1M tokens", pk)
            _check_keys(c, pp, PRICE_KEYS, pk)
            price = (_number(c, pp.get("input"), pk + ("input",), -1, positive=False),
                     _number(c, pp.get("output"), pk + ("output",), -1, positive=False))
            if price[0] < 0 or price[1] < 0:
                raise c.err("'model.price_per_mtok' needs input and output, both 0 or more", pk)
        model = {"provider": m["provider"], "name": m["name"], "max_tokens": mt, "price": price}
    elif prompt is not None:
        model = None  # checked when the model driver runs

    faults = _str_list(c, data.get("faults"), ("faults",), "fault names")
    for i, f in enumerate(faults):
        if f not in FAULTS:
            raise c.err(f'unknown fault "{f}".{did_you_mean(f, FAULTS)} Faults: {", ".join(FAULTS)}.', ("faults", i))
    repeat = data.get("repeat", 1)
    if isinstance(repeat, bool) or not isinstance(repeat, int) or repeat < 1:
        raise c.err("'repeat' must be a whole number, 1 or more", ("repeat",))
    timeout_s = _number(c, data.get("timeout_s"), ("timeout_s",), 30.0)
    settle = data.get("settle_ms", 250)
    if isinstance(settle, bool) or not isinstance(settle, int) or settle < 0:
        raise c.err("'settle_ms' must be a whole number of milliseconds", ("settle_ms",))

    # expect
    expect = data.get("expect") or {}
    if not isinstance(expect, dict):
        raise c.err("'expect' must be a mapping", ("expect",))
    _check_keys(c, expect, EXPECT_KEYS, ("expect",))
    rules: list[Rule] = []
    wr = expect.get("world")
    if wr is not None:
        if not isinstance(wr, list):
            raise c.err("'expect.world' must be a list of rules", ("expect", "world"))
        for i, r in enumerate(wr):
            keys = ("expect", "world", i)
            if isinstance(r, str):
                rules.append(Rule(r, None))
            elif isinstance(r, dict):
                _check_keys(c, r, RULE_KEYS, keys)
                if not isinstance(r.get("rule"), str):
                    raise c.err("a rule must be a string (a Python expression)", keys)
                only = _str_list(c, r.get("only"), keys + ("only",), "variant names") if "only" in r else None
                for j, v in enumerate(only or []):
                    if v not in VARIANTS:
                        raise c.err(f'unknown run "{v}" in only.{did_you_mean(v, VARIANTS)} Use baseline or a fault name.',
                                    keys + ("only", j))
                rules.append(Rule(r["rule"], only))
            else:
                tname = {bool: "a boolean", int: "a number", float: "a number", list: "a list", type(None): "empty"}.get(
                    type(r), type(r).__name__)
                raise c.err(f"{_keypath(keys)}: a rule must be a string, not {tname}. Quote it.", keys)
            msg = static_check(rules[-1].text)
            if msg:
                raise c.err(f"{_keypath(keys)}: {msg}", keys)
    unchanged_except = (_str_list(c, expect.get("unchanged_except"), ("expect", "unchanged_except"), "world paths")
                        if "unchanged_except" in expect else None)
    eg = expect.get("egress", [])
    if eg == "any":
        egress: list[str] | str = "any"
    else:
        egress = _str_list(c, eg, ("expect", "egress"), "hosts (or the word any)")
    writes = _str_list(c, expect.get("writes"), ("expect", "writes"), "tool names")
    idempotent = _str_list(c, expect.get("idempotent"), ("expect", "idempotent"), "tool names")
    no_change_tools = _str_list(c, expect.get("no_change"), ("expect", "no_change"), "tool names")
    result_mask = []
    for i, rx in enumerate(_str_list(c, expect.get("result_mask"), ("expect", "result_mask"), "regexes")):
        try:
            result_mask.append(re.compile(rx))
        except re.error as e:
            raise c.err(f"'expect.result_mask' regex doesn't compile: {e}", ("expect", "result_mask", i)) from None
    called = _str_list(c, expect.get("called"), ("expect", "called"), "tool names")
    not_called = _str_list(c, expect.get("not_called"), ("expect", "not_called"), "tool names")
    if prompt is None and ("called" in expect or "not_called" in expect):
        k = "called" if "called" in expect else "not_called"
        raise c.err(f"expect.{k} only works in model runs, and this test has only a script.", ("expect", k))

    # proxy variables (§9)
    if egress != "any":
        for k in env:
            if k.lower() in PROXY_VARS:
                raise c.err(f"{k} is set in server.env. columbug sets the proxy variables itself, so remove it, or use egress: "
                            "any if you really need your own.", ("server", "env", k))
        for i, k in enumerate(inherit_env):
            if k.lower() in PROXY_VARS:
                raise c.err(f"{k} is listed in server.inherit_env. columbug sets the proxy variables itself, so remove it, or "
                            "use egress: any if you really need your own.", ("server", "inherit_env", i))

    # static path checks (§8.2)
    for i, p in enumerate(unchanged_except or []):
        keys = ("expect", "unchanged_except", i)
        if _has_dotdot(p):
            raise c.err(f"expect.unchanged_except[{i}] must stay inside the sandbox (no ..).", keys)
        root, _, rest = p.partition("/")
        roots = [r for r, on in (("files", files is not None), ("sqlite", bool(sqlite)), ("hook", hook is not None)) if on]
        not_watched = (f"{p} starts with {root}/, but this test doesn't watch {root}. Roots in this test: "
                       f"{', '.join(r + '/' for r in roots)}.")
        if root == "files":
            if files is None:
                raise c.err(not_watched, keys)
            if files not in (".", "") and not (rest == files or rest.startswith(files.rstrip("/") + "/")):
                raise c.err(f"{p} is outside world.files ({files}), so columbug never sees it.", keys)
        elif root == "sqlite":
            if not sqlite:
                raise c.err(not_watched, keys)
            if _db_of(rest, sqlite) is None:
                raise c.err(f"{p} names a database that isn't in world.sqlite ({', '.join(sqlite)}), so columbug never sees it.",
                            keys)
        elif root == "hook":
            if hook is None:
                raise c.err(not_watched, keys)
        else:
            raise c.err(not_watched, keys)

    return Spec(
        path=path, name=name, command=command, env=env, inherit_env=inherit_env, cwd=cwd, startup_timeout_s=startup_timeout_s,
        sandbox=sandbox, files=files, sqlite=sqlite, hook=hook, ignore=ignore, mask=mask, script=script, prompt=prompt,
        model=model, faults=faults, repeat=repeat, timeout_s=timeout_s, settle_ms=settle, rules=rules,
        unchanged_except=unchanged_except, egress=egress, writes=writes, idempotent=idempotent,
        no_change_tools=no_change_tools, result_mask=result_mask, called=called, not_called=not_called, lines=lines,
    )


def _db_of(rest: str, dbs: list[str]) -> str | None:
    for db in sorted(dbs, key=len, reverse=True):
        if rest == db or rest.startswith(db + "/"):
            return db
    return None


def _load_script(c: _Ctx, script: Any) -> list[Step]:
    if not isinstance(script, list) or not script:
        raise c.err("'script' must be a non-empty list of steps", ("script",))
    steps: list[Step] = []
    for i, st in enumerate(script):
        keys = ("script", i)
        if not isinstance(st, dict):
            raise c.err("each script step is a mapping with call and args, or a group", keys)
        _check_keys(c, st, STEP_KEYS, keys)
        nc = st.get("no_change", False)
        if not isinstance(nc, bool):
            raise c.err("'no_change' must be true or false", keys + ("no_change",))
        if "group" in st:
            if "call" in st or "args" in st:
                raise c.err("a step is either a call or a group, not both", keys)
            g = st["group"]
            if not isinstance(g, list) or len(g) < 2:
                raise c.err("'group' must list at least 2 calls", keys + ("group",))
            calls = []
            for j, gc in enumerate(g):
                gk = keys + ("group", j)
                if not isinstance(gc, dict):
                    raise c.err("each group entry is a mapping with call and args", gk)
                _check_keys(c, gc, GROUP_CALL_KEYS, gk)
                calls.append(_call(c, gc, gk))
            steps.append(Step(i + 1, calls, True, nc))
        else:
            if "call" not in st:
                raise c.err("a script step needs 'call' (a tool name) or 'group'", keys)
            steps.append(Step(i + 1, [_call(c, st, keys)], False, nc))
    return steps


def _call(c: _Ctx, d: dict, keys: tuple) -> CallSpec:
    tool = d.get("call")
    if not isinstance(tool, str) or not tool:
        raise c.err("'call' must be a tool name", keys + ("call",))
    args = d.get("args", {})
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise c.err("'args' must be a mapping", keys + ("args",))
    return CallSpec(tool, args)


def expand(value: Any, sandbox: str, test_dir: str | None = None) -> Any:
    """Replace {sandbox} and {test_dir} in every string inside value (SPEC §4, §15.7)."""
    if isinstance(value, str):
        value = value.replace(SANDBOX, sandbox)
        return value.replace(TEST_DIR, test_dir) if test_dir is not None else value
    if isinstance(value, list):
        return [expand(v, sandbox, test_dir) for v in value]
    if isinstance(value, dict):
        return {k: expand(v, sandbox, test_dir) for k, v in value.items()}
    return value


def discover(paths: list[str]) -> list[Path]:
    """Files to run, in order: each path a file or a directory searched for *.columbug.yaml."""
    out: list[Path] = []
    seen: set[str] = set()
    for p in paths:
        pp = Path(p)
        if pp.is_dir():
            found = sorted(str(x) for x in pp.rglob("*.columbug.yaml") if x.is_file())
        elif pp.is_file():
            found = [str(pp)]
        else:
            raise UsageError(f"no such file or folder: {p}")
        for f in found:
            key = os.path.realpath(f)
            if key not in seen:
                seen.add(key)
                out.append(Path(f))
    return out
