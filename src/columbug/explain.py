# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""One-line explainers for world changes (SPEC §8.3)."""

from __future__ import annotations

import difflib
from typing import Any

MAX_SIDE = 80
MAX_ROWS = 5


def _cut(b: Any) -> str:
    s = repr(b)
    return s if len(s) <= MAX_SIDE else s[: MAX_SIDE - 1] + "…"


def _ranges(nums: list[int]) -> str:
    nums = sorted(set(nums))
    out: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        out.append(f"{start}" if start == prev else f"{start}–{prev}")
        start = prev = n
    out.append(f"{start}" if start == prev else f"{start}–{prev}")
    return ", ".join(out)


def _norm(line: bytes) -> bytes:
    if line.endswith(b"\r"):
        line = line[:-1]
    return line.decode("utf-8", "replace").encode("utf-8")


def explain_bytes(a: bytes, b: bytes) -> list[str]:
    """Every category that applies, in order: line endings, U+FFFD, first other difference."""
    la, lb = a.split(b"\n"), b.split(b"\n")
    sm = difflib.SequenceMatcher(None, [_norm(x) for x in la], [_norm(x) for x in lb], autojunk=False)
    crlf_to_lf: list[int] = []
    lf_to_crlf: list[int] = []
    fffd: list[int] = []
    other: tuple[int, bytes, bytes] | None = None
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                x, y = la[i1 + k], lb[j1 + k]
                if x == y:
                    continue
                xs, ys = x.endswith(b"\r"), y.endswith(b"\r")
                if xs and not ys:
                    crlf_to_lf.append(i1 + k + 1)
                elif ys and not xs:
                    lf_to_crlf.append(i1 + k + 1)
                xc, yc = x.rstrip(b"\r"), y.rstrip(b"\r")
                if xc != yc:
                    try:
                        xc.decode("utf-8")
                        valid = True
                    except UnicodeDecodeError:
                        valid = False
                    if not valid and yc == xc.decode("utf-8", "replace").encode("utf-8"):
                        fffd.append(i1 + k + 1)
                    elif other is None:
                        other = (i1 + k + 1, x, y)
        elif other is None:
            line = i1 + 1
            other = (line, b"\n".join(la[i1:i2]) if i2 > i1 else b"", b"\n".join(lb[j1:j2]) if j2 > j1 else b"")
    out: list[str] = []
    if crlf_to_lf and lf_to_crlf:
        out.append(f"line endings changed (mixed) on lines {_ranges(crlf_to_lf + lf_to_crlf)}")
    elif crlf_to_lf:
        out.append(f"line endings changed CRLF→LF on lines {_ranges(crlf_to_lf)}")
    elif lf_to_crlf:
        out.append(f"line endings changed LF→CRLF on lines {_ranges(lf_to_crlf)}")
    if fffd:
        out.append(f"bytes that were not valid UTF-8 were replaced (U+FFFD) on line {_ranges(fffd)}")
    if other is not None:
        n, x, y = other
        out.append(f"first other difference at line {n}: {_cut(x)} → {_cut(y)}")
    if not out:
        out.append("changed")
    return out


def _row_text(row: tuple) -> str:
    return "{" + ", ".join(f"{c}: {v!r}" for c, v in row) + "}"


def explain_rows(a: tuple, b: tuple) -> list[str]:
    from collections import Counter

    ca, cb = Counter(a), Counter(b)
    removed = list((ca - cb).elements())
    added = list((cb - ca).elements())
    changed: list[tuple] = []
    # Pair a removed and an added row that share their first column: that's a change.
    rem_left = []
    for r in removed:
        key = r[0] if r else None
        match = next((x for x in added if x and key is not None and x[0] == key), None)
        if match is not None:
            added.remove(match)
            changed.append((r, match))
        else:
            rem_left.append(r)
    out: list[str] = []
    for title, items, fmt in (("added", added, _row_text), ("removed", rem_left, _row_text),
                              ("changed", changed, lambda p: _change_text(*p))):
        if not items:
            continue
        shown = [fmt(x) for x in items[:MAX_ROWS]]
        more = f" and {len(items) - MAX_ROWS} more" if len(items) > MAX_ROWS else ""
        out.append(f"rows {title}: " + "; ".join(shown) + more)
    return out or ["rows changed"]


def _change_text(x: tuple, y: tuple) -> str:
    dx, dy = dict(x), dict(y)
    diffs = [f"{c}: {dx.get(c)!r} → {dy.get(c)!r}" for c in dict.fromkeys(list(dx) + list(dy)) if dx.get(c) != dy.get(c)]
    first = x[0] if x else ("", None)
    return f"{first[0]}={first[1]!r}: " + ", ".join(diffs)


def explain(path: str, a: Any, b: Any, missing_a: bool = False, missing_b: bool = False) -> list[str]:
    """Explainer lines for one path, from value a (before) to b (after)."""
    if missing_a:
        return ["created" + (f" ({_short(b)})" if not isinstance(b, bytes) and b is not None else "")]
    if missing_b:
        return ["deleted"]
    if isinstance(a, bytes) and isinstance(b, bytes):
        return explain_bytes(a, b)
    if isinstance(a, str) and isinstance(b, str) and a.startswith("sha256:") and b.startswith("sha256:"):
        return ["changed (hashed)"]
    if isinstance(a, tuple) and isinstance(b, tuple) and path.startswith("sqlite/"):
        return explain_rows(a, b)
    return [f"changed: {_cut(a)} → {_cut(b)}"]


def _short(v: Any) -> str:
    return _cut(v)
