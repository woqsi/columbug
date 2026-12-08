# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""Per-run path normalisation (SPEC §16.4).

Each run has its own sandbox, home and tmp folders, so any path to them differs from run to
run. Before cross-run comparisons, printed messages, rules and --json, this run's paths are
replaced with `{sandbox}`, `{home}` and `{tmp}`. Only this run's paths are touched, longest form
first, and only at a path boundary. The timeline keeps the raw values.
"""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import quote

# A replacement happens only when the path ends the string or is followed by one of these.
_BOUNDARY = r"(?=$|[/\\\"'\s?#])"


def _forms(path: str) -> list[str]:
    """Every spelling of one folder: as given, resolved, the macOS /private twin, file:// and JSON-escaped."""
    plain: set[str] = {path.rstrip("/")}
    try:
        plain.add(os.path.realpath(path).rstrip("/"))
    except OSError:
        pass
    for p in list(plain):
        if p.startswith("/private/"):
            plain.add(p[len("/private"):])
        elif os.path.exists("/private" + p):
            plain.add("/private" + p)
    out: set[str] = set()
    for p in plain:
        if not p:
            continue
        out.add(p)
        out.add(p.replace("/", "\\/"))  # JSON-escaped
        out.add("file://" + quote(p))  # percent-encoded URI
        out.add("file://" + p)
    return sorted(out, key=len, reverse=True)


class PathNorm:
    def __init__(self, folders: dict[str, str]):
        """folders: token -> path, e.g. {"{sandbox}": "/tmp/columbug-x/sandbox"}."""
        pairs: list[tuple[str, str]] = []
        for token, path in folders.items():
            for f in _forms(path):
                repl = ("file://" + token) if f.startswith("file://") else token
                pairs.append((f, repl))
        pairs.sort(key=lambda p: len(p[0]), reverse=True)
        self._pairs = pairs
        self._rx = re.compile("|".join(f"(?:{re.escape(f)}){_BOUNDARY}" for f, _ in pairs)) if pairs else None
        self._map = dict(pairs)
        self._brx = (re.compile(b"|".join(re.escape(f.encode("utf-8", "surrogateescape")) + _BOUNDARY.encode()
                                          for f, _ in pairs)) if pairs else None)
        self._bmap = {f.encode("utf-8", "surrogateescape"): r.encode() for f, r in pairs}

    def text(self, s: str) -> str:
        if self._rx is None or not s:
            return s
        return self._rx.sub(lambda m: self._map[m.group(0)], s)

    def data(self, b: bytes) -> bytes:
        if self._brx is None or not b:
            return b
        return self._brx.sub(lambda m: self._bmap[m.group(0)], b)

    def value(self, v: Any) -> Any:
        """Normalise strings and bytes anywhere inside v (dicts, lists, tuples, SQLite rows)."""
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, bytes):
            return self.data(v)
        if isinstance(v, dict):
            return {k: self.value(x) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x) for x in v]
        if isinstance(v, tuple):
            return tuple(self.value(x) for x in v)
        return v


IDENTITY = PathNorm({})


def expand_tokens(v: Any, folders: dict[str, str]) -> Any:
    """The inverse for replay: put this run's folders back where the tokens are (file:// forms included)."""
    if isinstance(v, str):
        for token, path in folders.items():
            v = v.replace("file://" + token, "file://" + quote(path)).replace(token, path)
        return v
    if isinstance(v, list):
        return [expand_tokens(x, folders) for x in v]
    if isinstance(v, dict):
        return {k: expand_tokens(x, folders) for k, x in v.items()}
    return v
