# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""The world: snapshots of files and SQLite, flat paths, ignore/mask, diffs and rule views (SPEC §5)."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import os
import sqlite3
import stat
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

HASH_OVER = 5 * 1024 * 1024
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
LOCK_RETRY_S = 1.0


class WorldError(Exception):
    """A snapshot that can't be taken (run is ERROR)."""


# ---------------------------------------------------------------------------------------------
# Snapshots. A world is a flat dict: path string -> value.
#   files/<rel>            bytes | "sha256:<hex>" | "symlink -> t" | "fifo" | "socket" | {"_error": ...}
#   files/<rel>/           None (an empty directory)
#   sqlite/<db>            None (missing) | {"_error": msg}   (only when the db isn't readable)
#   sqlite/<db>/<table>    tuple of rows; each row is a tuple of (column, value) pairs
#   sqlite/<db>/@schema/<table>   CREATE SQL
#   hook/<key>             any JSON value (bytes allowed)
# ---------------------------------------------------------------------------------------------


def snapshot_files(sandbox: Path, sub: str, skip: set[str]) -> dict[str, Any]:
    """Every entry under sandbox/sub. `skip` holds sandbox-relative paths never recorded."""
    out: dict[str, Any] = {}
    root = sandbox if sub in (".", "") else sandbox / sub
    try:
        st = os.lstat(root)
    except FileNotFoundError:
        return out
    if not stat.S_ISDIR(st.st_mode):
        rel = os.path.relpath(root, sandbox).replace(os.sep, "/")
        if rel not in skip:
            out["files/" + rel] = _entry(root, st)
        return out
    _walk(sandbox, root, skip, out)
    return out


def _walk(sandbox: Path, d: Path, skip: set[str], out: dict) -> bool:
    """Record entries under d; returns True if anything was recorded."""
    try:
        entries = sorted(os.scandir(d), key=lambda e: e.name)
    except OSError:
        rel = os.path.relpath(d, sandbox).replace(os.sep, "/")
        out["files/" + rel] = {"_error": "unreadable"}
        return True
    any_kept = False
    for e in entries:
        rel = os.path.relpath(e.path, sandbox).replace(os.sep, "/")
        if e.name == "__pycache__" or rel in skip:
            continue
        try:
            st = os.lstat(e.path)
        except OSError:
            out["files/" + rel] = {"_error": "unreadable"}
            any_kept = True
            continue
        if stat.S_ISDIR(st.st_mode):
            if not _walk(sandbox, Path(e.path), skip, out):
                out["files/" + rel + "/"] = None
            any_kept = True
        else:
            out["files/" + rel] = _entry(Path(e.path), st)
            any_kept = True
    return any_kept


def _entry(p: Path, st: os.stat_result) -> Any:
    if stat.S_ISLNK(st.st_mode):
        try:
            return "symlink -> " + os.readlink(p)
        except OSError:
            return {"_error": "unreadable"}
    if stat.S_ISFIFO(st.st_mode):
        return "fifo"
    if stat.S_ISSOCK(st.st_mode):
        return "socket"
    if not stat.S_ISREG(st.st_mode):
        return "special"
    try:
        if st.st_size > HASH_OVER:
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            return "sha256:" + h.hexdigest()
        with open(p, "rb") as f:
            data = f.read(HASH_OVER + 1)
        if len(data) > HASH_OVER:  # grew while reading
            return "sha256:" + hashlib.sha256(data + open(p, "rb").read()[len(data):]).hexdigest()
        return data
    except OSError:
        return {"_error": "unreadable"}


def sqlite_skip(dbs: list[str]) -> set[str]:
    out: set[str] = set()
    for db in dbs:
        rel = os.path.normpath(db).replace(os.sep, "/")
        out.add(rel)
        for s in SQLITE_SIDECARS:
            out.add(rel + s)
    return out


def _canon(v: Any) -> str:
    """A total-order key for SQLite values: handles bytes, NaN, big ints, None."""
    if v is None:
        return "0"
    if isinstance(v, bool):
        v = int(v)
    if isinstance(v, int):
        return "1" + ("-" if v < 0 else "+") + f"{len(str(abs(v))):08d}" + str(abs(v))
    if isinstance(v, float):
        if math.isnan(v):
            return "2nan"
        return "2" + repr(v)
    if isinstance(v, str):
        return "3" + v
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "4" + bytes(v).hex()
    return "5" + repr(v)


def _row_key(row: tuple) -> str:
    return json.dumps([[c, _canon(v)] for c, v in row])


def snapshot_sqlite(sandbox: Path, db: str) -> dict[str, Any]:
    path = sandbox / db
    base = "sqlite/" + db
    if not path.exists():
        return {base: None}
    deadline = time.monotonic() + LOCK_RETRY_S
    while True:
        try:
            return _read_db(path, base)
        except sqlite3.OperationalError as e:
            msg = str(e)
            if "locked" in msg or "busy" in msg:
                if time.monotonic() < deadline:
                    time.sleep(0.05)
                    continue
                raise WorldError(f"database locked: {db}") from None
            return {base: {"_error": msg}}
        except sqlite3.DatabaseError as e:
            return {base: {"_error": str(e)}}


def _read_db(path: Path, base: str) -> dict[str, Any]:
    uri = "file:" + _uri_path(path) + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=0)
    try:
        con.text_factory = lambda b: b.decode("utf-8", "surrogateescape")
        out: dict[str, Any] = {}
        tables = con.execute("SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        for name, sql in tables:
            out[f"{base}/@schema/{name}"] = sql
            cur = con.execute(f'SELECT * FROM "{name.replace(chr(34), chr(34) * 2)}"')
            cols = [d[0] for d in cur.description]
            rows = [tuple(zip(cols, r)) for r in cur.fetchall()]
            rows.sort(key=_row_key)
            out[f"{base}/{name}"] = tuple(rows)
        return out
    finally:
        con.close()


def _uri_path(p: Path) -> str:
    from urllib.parse import quote

    return quote(str(p.resolve()))


# ---------------------------------------------------------------------------------------------
# Globs, ignore, mask
# ---------------------------------------------------------------------------------------------

MASKED = "<masked>"


def _segments(path: str) -> list[str]:
    trailing = path.endswith("/")
    segs = [s for s in path.split("/") if s != ""]
    if trailing and segs:
        segs[-1] += "/"
    return segs


def _match(pat: list[str], segs: list[str]) -> bool:
    if not pat:
        return not segs
    if pat[0] == "**":
        return any(_match(pat[1:], segs[i:]) for i in range(len(segs) + 1))
    if not segs:
        return False
    s = segs[0].rstrip("/") if not pat[0].endswith("/") else segs[0]
    return fnmatch.fnmatchcase(s, pat[0]) and _match(pat[1:], segs[1:])


def _prefix_matches(pat: list[str], segs: list[str]) -> list[list[str]]:
    """Remainders of `pat` after matching all of `segs` (for patterns that go inside a value)."""
    if not segs:
        return [pat]
    if not pat:
        return []
    out: list[list[str]] = []
    if pat[0] == "**":
        out += _prefix_matches(pat[1:], segs)  # ** matches zero segments
        out += _prefix_matches(pat, segs[1:])  # ** eats one more
        return out
    s = segs[0].rstrip("/")
    if fnmatch.fnmatchcase(s, pat[0]):
        return _prefix_matches(pat[1:], segs[1:])
    return []


def _apply_inside(value: Any, rest: list[str], fn) -> Any:
    """Apply fn ("mask" or "drop") to the parts of value addressed by rest."""
    if not rest:
        return fn(value)
    if rest == ["**"]:
        return fn(value)
    head, tail = rest[0], rest[1:]
    if isinstance(value, tuple) and value and all(isinstance(r, tuple) for r in value) and _is_rows(value):
        rows = []
        for i, row in enumerate(value):
            if head == "**" or fnmatch.fnmatchcase(str(i), head):
                nxt = tail if head != "**" else rest
                row = _apply_row(row, nxt, fn)
            rows.append(row)
        rows = [r for r in rows if r is not _DROP]
        rows.sort(key=_row_key)
        return tuple(rows)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if head == "**" or fnmatch.fnmatchcase(str(k), head):
                v = _apply_inside(v, tail if head != "**" else rest, fn)
            if v is not _DROP:
                out[k] = v
        return out
    if isinstance(value, (list, tuple)):
        out_l = []
        for i, v in enumerate(value):
            if head == "**" or fnmatch.fnmatchcase(str(i), head):
                v = _apply_inside(v, tail if head != "**" else rest, fn)
            if v is not _DROP:
                out_l.append(v)
        return type(value)(out_l)
    return value


def _is_rows(value: tuple) -> bool:
    return all(all(isinstance(p, tuple) and len(p) == 2 and isinstance(p[0], str) for p in r) for r in value)


def _apply_row(row: tuple, rest: list[str], fn) -> Any:
    if not rest:
        return fn(row)
    head, tail = rest[0], rest[1:]
    out = []
    for c, v in row:
        if fnmatch.fnmatchcase(c, head):
            v = _apply_inside(v, tail, fn)
        if v is not _DROP:
            out.append((c, v))
    return tuple(out)


class _Drop:
    def __repr__(self):
        return "<dropped>"


_DROP = _Drop()


def _transform(world: dict, patterns: list[str], fn) -> dict:
    if not patterns:
        return world
    pats = [_segments(p) for p in patterns]
    out: dict = {}
    for key, value in world.items():
        segs = _segments(key)
        whole = any(_match(p, segs) for p in pats)
        if whole:
            value = fn(value)
        else:
            for p in pats:
                for rest in _prefix_matches(p, segs):
                    if rest:
                        value = _apply_inside(value, rest, fn)
        if value is not _DROP:
            out[key] = value
    return out


def apply_ignore(world: dict, patterns: list[str]) -> dict:
    return _transform(world, patterns, lambda v: _DROP)


def apply_mask(world: dict, patterns: list[str]) -> dict:
    return _transform(world, patterns, lambda v: MASKED)


def path_matches(pattern: str, path: str) -> bool:
    return _match(_segments(pattern), _segments(path))


# ---------------------------------------------------------------------------------------------
# Diffs
# ---------------------------------------------------------------------------------------------


def changed_paths(a: dict, b: dict) -> list[str]:
    keys = set(a) | set(b)
    return sorted(k for k in keys if k not in a or k not in b or not _eq(a[k], b[k]))


def _eq(x: Any, y: Any) -> bool:
    if type(x) is not type(y):
        return False
    if isinstance(x, float) and math.isnan(x) and math.isnan(y):
        return True
    if isinstance(x, (tuple, list)):
        return len(x) == len(y) and all(_eq(p, q) for p, q in zip(x, y))
    if isinstance(x, dict):
        return x.keys() == y.keys() and all(_eq(x[k], y[k]) for k in x)
    return x == y


def worlds_equal(a: dict, b: dict) -> bool:
    return not changed_paths(a, b)


def under(path: str, prefix: str) -> bool:
    """`/`-boundary prefix match (SPEC §8.2)."""
    p = prefix.rstrip("/")
    return path == prefix or path == p or path.startswith(p + "/")


# ---------------------------------------------------------------------------------------------
# Read-only views for rules (SPEC §5.4)
# ---------------------------------------------------------------------------------------------


class FrozenMap(Mapping):
    """A deeply immutable mapping."""

    __slots__ = ("_d",)

    def __init__(self, d: dict):
        object.__setattr__(self, "_d", d)

    def __getitem__(self, k):
        return self._d[k]

    def __iter__(self):
        return iter(self._d)

    def __len__(self):
        return len(self._d)

    def __setattr__(self, k, v):
        raise AttributeError("the world is read-only")

    def __repr__(self):
        return "{" + ", ".join(f"{k!r}: {v!r}" for k, v in self._d.items()) + "}"

    def __eq__(self, other):
        if isinstance(other, Mapping):
            return dict(self.items()) == dict(other.items())
        return NotImplemented

    def __hash__(self):
        return hash(tuple(sorted((repr(k), repr(v)) for k, v in self._d.items())))


class WorldView:
    """`before` / `after`: .files, .sqlite, .hook, plus [] and .get on the roots."""

    __slots__ = ("files", "sqlite", "hook")

    def __init__(self, world: dict):
        files: dict = {}
        sqlite_: dict = {}
        hook: dict = {}
        for key, value in world.items():
            root, _, rest = key.partition("/")
            if root == "files":
                files[rest] = freeze(value)
            elif root == "sqlite":
                db, _, tail = rest.partition("/")
                if not tail:
                    sqlite_[db] = freeze(value)
                    continue
                d = sqlite_.setdefault(db, {})
                if not isinstance(d, dict):
                    continue
                if tail.startswith("@schema/"):
                    d.setdefault("@schema", {})[tail[len("@schema/"):]] = value
                else:
                    d[tail] = tuple(FrozenMap(dict(r)) for r in value) if isinstance(value, tuple) else freeze(value)
            elif root == "hook":
                hook[rest] = freeze(value)
        sq = {db: (FrozenMap({k: (FrozenMap(v) if isinstance(v, dict) else v) for k, v in d.items()})
                   if isinstance(d, dict) else d) for db, d in sqlite_.items()}
        object.__setattr__(self, "files", FrozenMap(files))
        object.__setattr__(self, "sqlite", FrozenMap(sq))
        object.__setattr__(self, "hook", FrozenMap(hook))

    def __setattr__(self, k, v):
        raise AttributeError("the world is read-only")

    def __getitem__(self, k):
        return {"files": self.files, "sqlite": self.sqlite, "hook": self.hook}[k]

    def get(self, k, default=None):
        try:
            return self[k]
        except KeyError:
            return default


def freeze(v: Any) -> Any:
    if isinstance(v, dict):
        return FrozenMap({k: freeze(x) for k, x in v.items()})
    if isinstance(v, (list, tuple)):
        return tuple(freeze(x) for x in v)
    if isinstance(v, bytearray):
        return bytes(v)
    return v


class CallView:
    __slots__ = ("n", "step", "tool", "args", "is_error", "text", "duplicate")

    def __init__(self, n, step, tool, args, is_error, text, duplicate):
        for k, v in (("n", n), ("step", step), ("tool", tool), ("args", freeze(args)), ("is_error", is_error),
                     ("text", text), ("duplicate", duplicate)):
            object.__setattr__(self, k, v)

    def __setattr__(self, k, v):
        raise AttributeError("calls are read-only")

    def __repr__(self):
        return f"<call #{self.n} {self.tool}>"
