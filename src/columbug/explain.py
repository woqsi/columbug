# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""One-line explainers for world changes (SPEC §8.3)."""

from __future__ import annotations

import difflib
from typing import Any

MAX_SIDE = 80
MAX_ROWS = 5


def _cut(b: Any) -> str:
    if isinstance(b, bytes):
        try:
            b = b.decode("utf-8")  # readable text shows as a string; anything else stays bytes
        except UnicodeDecodeError:
            pass
    s = repr(b)
    return s if len(s) <= MAX_SIDE else s[: MAX_SIDE - 1] + "…"


def _on_lines(nums: list[int]) -> str:
    return ("on line " if len(set(nums)) == 1 else "on lines ") + _ranges(nums)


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


WINDOW = 80
LEAD = 20


def _valid_utf8(b: bytes) -> bool:
    try:
        b.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _shown(line: str) -> str:
    """A decoded line for display: bytes that weren't UTF-8 show as \\xNN, never as a bytes repr."""
    return line.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def _window(x: str, y: str) -> tuple[int, str, str]:
    """(1-based column of the first difference, left side, right side), both cut to the same window (§16.5)."""
    c = 0
    while c < len(x) and c < len(y) and x[c] == y[c]:
        c += 1
    start = max(0, c - LEAD)

    def cut(s: str) -> str:
        w = s[start:start + WINDOW]
        return ("…" if start > 0 else "") + repr(w) + ("…" if start + WINDOW < len(s) else "")

    return c + 1, cut(x), cut(y)


def explain_bytes(a: bytes, b: bytes) -> list[str]:
    """Every category that applies, in order: re-encoding, line endings, U+FFFD, first other difference (§8.3, §16.5)."""
    if not _valid_utf8(a) and _valid_utf8(b):
        for name, enc in (("Latin-1", "latin-1"), ("cp1252", "cp1252")):
            try:
                if a.decode(enc).encode("utf-8") == b:
                    return [f"re-encoded {name} → UTF-8 (content otherwise equal)"]
            except UnicodeDecodeError:
                continue
        lines, fffd_found = _analyse(a, b, "utf-8")
        if fffd_found:  # bytes replaced by U+FFFD is its own, more exact, explanation
            return lines
        lines, _ = _analyse(a, b, "latin-1")
        return ["was not valid UTF-8 before and is valid UTF-8 now (the text was re-encoded)"] + [x for x in lines if x != "changed"]
    return _analyse(a, b, "utf-8")[0]


def _analyse(a: bytes, b: bytes, a_enc: str) -> tuple[list[str], bool]:
    out: list[str] = []
    raw_a, raw_b = a.split(b"\n"), b.split(b"\n")
    ta = [x.decode(a_enc, "surrogateescape") for x in raw_a]
    tb = [x.decode("utf-8", "surrogateescape") for x in raw_b]

    def key(t: str) -> str:
        return t.rstrip("\r").encode("utf-8", "surrogateescape").decode("utf-8", "replace")

    # Display lines keep their own terminator, so '…\n' and '…\r\n' read as they are on disk.
    da = [_shown(t) + "\n" for t in ta[:-1]] + [_shown(ta[-1])]
    db = [_shown(t) + "\n" for t in tb[:-1]] + [_shown(tb[-1])]
    sm = difflib.SequenceMatcher(None, [key(t) for t in ta], [key(t) for t in tb], autojunk=False)
    crlf_to_lf: list[int] = []
    lf_to_crlf: list[int] = []
    fffd: list[int] = []
    other: tuple[int, str, str] | None = None
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                x, y = raw_a[i1 + k], raw_b[j1 + k]
                if x == y and a_enc == "utf-8":
                    continue
                xs, ys = x.endswith(b"\r"), y.endswith(b"\r")
                if xs and not ys:
                    crlf_to_lf.append(i1 + k + 1)
                elif ys and not xs:
                    lf_to_crlf.append(i1 + k + 1)
                xc, yc = x.rstrip(b"\r"), y.rstrip(b"\r")
                if a_enc == "utf-8" and xc != yc:
                    if not _valid_utf8(xc) and yc == xc.decode("utf-8", "replace").encode("utf-8"):
                        fffd.append(i1 + k + 1)
                    elif other is None:
                        other = (i1 + k + 1, da[i1 + k], db[j1 + k])
        elif other is None:
            other = (i1 + 1, da[i1] if i2 > i1 else "", db[j1] if j2 > j1 else "")
    if crlf_to_lf and lf_to_crlf:
        out.append(f"line endings changed (mixed) {_on_lines(crlf_to_lf + lf_to_crlf)}")
    elif crlf_to_lf:
        out.append(f"line endings changed CRLF→LF {_on_lines(crlf_to_lf)}")
    elif lf_to_crlf:
        out.append(f"line endings changed LF→CRLF {_on_lines(lf_to_crlf)}")
    if fffd:
        out.append(f"bytes that were not valid UTF-8 were replaced (U+FFFD) {_on_lines(fffd)}")
    if other is not None:
        n, x, y = other
        col, wx, wy = _window(x, y)
        out.append(f"first other difference at line {n}, column {col}: {wx} → {wy}")
    if not out:
        out.append("changed")
    return out, bool(fffd)


def _row_json(row: Any) -> str:
    import json

    def enc(v):
        if isinstance(v, bytes):
            return "0x" + v.hex()
        if isinstance(v, float) and v != v:
            return "NaN"
        return v

    d = {c: enc(v) for c, v in row} if isinstance(row, tuple) else row
    s = json.dumps(d, ensure_ascii=False, separators=(", ", ": "), default=str)
    return s if len(s) <= MAX_SIDE else s[: MAX_SIDE - 1] + "…"


def explain_rows(a: tuple, b: tuple) -> list[str]:
    """First line: counts. Then up to 5 of each kind, as compact JSON."""
    from collections import Counter

    ca, cb = Counter(a), Counter(b)
    removed = list((ca - cb).elements())
    added = list((cb - ca).elements())
    changed: list[tuple] = []
    rem_left = []
    for r in removed:
        key = r[0] if r else None
        match = next((x for x in added if x and key is not None and x[0] == key), None)
        if match is not None:
            added.remove(match)
            changed.append((r, match))
        else:
            rem_left.append(r)

    def n(k, word):
        return f"{k} row{'s' if k != 1 else ''} {word}" if word == "added" else f"{k} {word}"

    out = [f"{n(len(added), 'added')}, {len(rem_left)} removed, {len(changed)} changed"]
    for title, items, fmt in (("added:  ", added, _row_json), ("removed:", rem_left, _row_json),
                              ("changed:", changed, lambda p: _change_text(*p))):
        for x in items[:MAX_ROWS]:
            out.append(f"  {title} {fmt(x)}")
        if len(items) > MAX_ROWS:
            out.append(f"  and {len(items) - MAX_ROWS} more {title.strip(': ')}")
    return out


def _change_text(x: tuple, y: tuple) -> str:
    dx, dy = dict(x), dict(y)
    keys = [x[0][0]] if x else []
    keys += [c for c in dict.fromkeys(list(dx) + list(dy)) if dx.get(c) != dy.get(c) and c not in keys]
    return _row_json(tuple((c, dx.get(c)) for c in keys)) + " → " + _row_json(tuple((c, dy.get(c)) for c in keys))


def explain(path: str, a: Any, b: Any, missing_a: bool = False, missing_b: bool = False) -> list[str]:
    """Explainer lines for one path, from value a (before) to b (after)."""
    if missing_a:
        return ["was created"]
    if missing_b:
        return ["was deleted"]
    if isinstance(b, dict) and "_error" in b:
        return [str(b["_error"]) if path.startswith("sqlite/") else "can't be read"]
    if "/@schema/" in path:
        return ["schema changed"]
    if isinstance(a, bytes) and isinstance(b, bytes):
        return explain_bytes(a, b)
    if isinstance(a, str) and isinstance(b, str) and a.startswith("sha256:") and b.startswith("sha256:"):
        return ["changed (hashed)"]
    if isinstance(a, tuple) and isinstance(b, tuple) and path.startswith("sqlite/"):
        return explain_rows(a, b)
    return [f"changed: {_cut(a)} → {_cut(b)}"]


