# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""One helper for printing untrusted text (SPEC §16.10, §16.11, §16.12).

Server output, tool names and args, model text and provider errors can carry control characters.
Printed raw, C0/C1 controls can move the cursor, clear the screen or start terminal escape
sequences (ESC [, or the one-byte C1 CSI U+009B). Line separators can split a line, and bidi
controls can reorder what a reader sees. Every one of them is shown as a visible escape instead.
columbug's own ANSI colours are added after this, so they are unaffected.

Untrusted summaries are cut after escaping, and never inside an escape sequence.
"""

from __future__ import annotations

import re

_NAMED = {"\r\n": "\\r\\n", "\n": "\\n", "\r": "\\r", "\t": "\\t", "\v": "\\v", "\f": "\\f"}

# C0 (U+0000-001F), DEL and C1 (U+007F-009F); the line and paragraph separators U+2028/U+2029;
# and the bidi controls U+200E, U+200F, U+202A-U+202E, U+2066-U+2069.
_UNSAFE = re.compile(
    "\r\n|[\\x00-\\x1f\\x7f-\\x9f\\u2028\\u2029\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u2069]")

# One printed unit of already-escaped text: a whole backslash escape, or one character.
_TOKEN = re.compile(r"\\(?:x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)|.", re.S)


def _escape_one(ch: str) -> str:
    if ch in _NAMED:
        return _NAMED[ch]
    o = ord(ch)
    return f"\\x{o:02x}" if o < 0x80 else f"\\u{o:04x}"


def escape(s: str) -> str:
    """The text with every control, line break and bidi character shown as an escape. Always one line."""
    return _UNSAFE.sub(lambda m: _escape_one(m.group(0)), s)


def _size(t: str, unit: str) -> int:
    return len(t.encode("utf-8", "surrogatepass")) if unit == "bytes" else len(t)


def cut_escaped(s: str, limit: int, unit: str = "chars") -> str:
    """Cut already-escaped text to at most `limit` characters (or UTF-8 bytes), never inside an escape.

    The result ends with "…" when it was cut, and the "…" counts toward the limit.
    """
    if _size(s, unit) <= limit:
        return s
    budget = limit - _size("…", unit)
    out: list[str] = []
    used = 0
    for m in _TOKEN.finditer(s):
        n = _size(m.group(0), unit)
        if used + n > budget:
            break
        out.append(m.group(0))
        used += n
    return "".join(out) + "…"


def escape_cut(s: str, limit: int) -> str:
    """escape(), then cut to at most `limit` UTF-8 bytes on whole characters and whole escapes, with "…" if cut."""
    return cut_escaped(escape(s), limit, unit="bytes")
