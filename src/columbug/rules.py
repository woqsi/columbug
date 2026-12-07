# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""`expect.world` rules: static checks and evaluation (SPEC §8.2).

Rules are the test author's own code, like conftest.py. This is not a security boundary.
"""

from __future__ import annotations

import ast
import builtins
import json
import os
import select
import signal
import threading
import time
import warnings
from contextlib import contextmanager, suppress

from columbug.errors import did_you_mean

ALLOWED_BUILTINS = (
    "len all any set frozenset sorted sum min max abs str bytes int float list dict tuple range enumerate zip isinstance"
).split()
RULE_GLOBALS = ("before", "after", "calls", "json")
RULE_TIMEOUT_S = 5.0


def free_names(tree: ast.AST) -> list[str]:
    """Names loaded in an expression that aren't bound inside it (comprehension targets, lambda args)."""
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bound.add(node.id)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
    seen: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in bound and node.id not in seen:
            seen.append(node.id)
    return seen


def static_check(rule: str) -> str | None:
    """None if the rule compiles and only uses known names, else an error message."""
    try:
        tree = ast.parse(rule, mode="eval")
        compile(tree, "<rule>", "eval")
    except SyntaxError as e:
        return f"rule has a syntax error: {e.msg}"
    known = set(RULE_GLOBALS) | set(ALLOWED_BUILTINS)
    for name in free_names(tree):
        if name not in known:
            return (f"rule uses an unknown name {name}.{did_you_mean(name, known)} Rules can use: before, after, calls, json "
                    f"(only json.loads), and Python's {', '.join(ALLOWED_BUILTINS)}.")
    return None


class _RuleTimeout(BaseException):
    pass


@contextmanager
def _time_limit(seconds: float):
    """SIGALRM-based limit; only in the main thread (columbug runs checks there)."""
    if seconds <= 0 or threading.current_thread() is not threading.main_thread() or not hasattr(signal, "setitimer"):
        yield
        return

    def handler(signum, frame):
        raise _RuleTimeout()

    old = signal.signal(signal.SIGALRM, handler)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def _builtins() -> dict:
    return {name: getattr(builtins, name) for name in ALLOWED_BUILTINS}


class _Json:
    """`json` in rules: json.loads only (SPEC §15.3)."""

    __slots__ = ()

    @staticmethod
    def loads(s):
        return _json_loads(s)

    def __setattr__(self, k, v):
        raise AttributeError("json is read-only in rules")


def _json_loads(s):
    import json as _j

    from columbug.world import freeze

    return freeze(_j.loads(s))


JSON_NS = _Json()


def evaluate(rule: str, before, after, calls) -> tuple[bool, str | None]:
    """(passed, failure message). Never raises, never hangs past ~5 s.

    On POSIX the rule runs in a forked child, so even a C-level loop (`sum(range(10**18))`)
    that no signal can interrupt is killed at the limit.
    """
    if hasattr(os, "fork"):
        return _evaluate_forked(rule, before, after, calls)
    return _evaluate_here(rule, before, after, calls)


def _evaluate_forked(rule, before, after, calls) -> tuple[bool, str | None]:
    r, w = os.pipe()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        pid = os.fork()
    if pid == 0:  # child
        try:
            os.close(r)
            try:
                res = _evaluate_here(rule, before, after, calls, limit=False)
            except BaseException as e:  # noqa: BLE001
                res = (False, f"rule errored: {type(e).__name__}")
            data = json.dumps(res).encode()
            os.write(w, data)
        finally:
            os._exit(0)
    os.close(w)
    chunks: list[bytes] = []
    deadline = time.monotonic() + RULE_TIMEOUT_S
    timed_out = False
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                timed_out = True
                break
            ready, _, _ = select.select([r], [], [], left)
            if not ready:
                continue
            b = os.read(r, 65536)
            if not b:
                break
            chunks.append(b)
    finally:
        os.close(r)
        if timed_out:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        _, status = os.waitpid(pid, 0)
    if timed_out:
        return False, f"rule errored: took more than {RULE_TIMEOUT_S:g}s"
    try:
        passed, msg = json.loads(b"".join(chunks).decode())
        return bool(passed), msg
    except ValueError:
        if os.WIFSIGNALED(status):
            return False, f"rule errored: evaluation was killed (signal {os.WTERMSIG(status)}), probably out of memory"
        return False, "rule errored: evaluation ended without a result"


def _evaluate_here(rule: str, before, after, calls, limit: bool = True) -> tuple[bool, str | None]:
    try:
        code = compile(rule, "<rule>", "eval")
    except SyntaxError as e:
        return False, f"rule errored: SyntaxError: {e.msg}"
    g = {"__builtins__": _builtins(), "before": before, "after": after, "calls": calls, "json": JSON_NS}
    try:
        with _time_limit(RULE_TIMEOUT_S if limit else 0):
            value = eval(code, g)  # noqa: S307 - the test author's own expression (§8.2)
    except _RuleTimeout:
        return False, f"rule errored: took more than {RULE_TIMEOUT_S:g}s"
    except MemoryError:
        return False, "rule errored: MemoryError"
    except RecursionError as e:
        return False, f"rule errored: RecursionError: {e}"
    except Exception as e:  # noqa: BLE001 - every exception is a FAIL, never a PASS
        msg = f"rule errored: {type(e).__name__}: {e}"
        if isinstance(e, TypeError) and "bytes" in str(e) and "str" in str(e):
            msg += ". files are bytes; use b'…'"
        return False, msg
    if value is True:
        return True, None
    if value is False:
        return False, None
    return False, f"rule returned {type(value).__name__}, not a bool"
