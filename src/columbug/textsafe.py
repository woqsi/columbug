# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""One helper for printing untrusted text (SPEC §16.10, §16.11).

Server output, tool names and args, model text and provider errors can carry control characters.
Printed raw, C0/C1 controls can move the cursor, clear the screen or start terminal escape
sequences (ESC [, or the one-byte C1 CSI U+009B), and line separators can split a line. Every
one of them is shown as a visible escape instead. columbug's own ANSI colours are added after
this, so they are unaffected.
"""

from __future__ import annotations

import re

_NAMED = {"\r\n": "\\r\\n", "\n": "\\n", "\r": "\\r", "\t": "\\t", "\v": "\\v", "\f": "\\f"}
# C0 (U+0000-001F), DEL and C1 (U+007F-009F), plus the Unicode line and paragraph separators.
_UNSAFE = re.compile("\r\n|[\x00-\x1f\x7f-\x9f  ]")


def _escape_one(ch: str) -> str:
    if ch in _NAMED:
        return _NAMED[ch]
    o = ord(ch)
    return f"\\x{o:02x}" if o < 0x80 else f"\\u{o:04x}"


def escape(s: str) -> str:
    """The text with every control character and line break shown as an escape. Always one line."""
    return _UNSAFE.sub(lambda m: _escape_one(m.group(0)), s)


def escape_cut(s: str, limit: int) -> str:
    """escape(), cut to at most `limit` UTF-8 bytes on whole characters and whole escapes, with "…" if cut."""
    out: list[str] = []
    size = 0
    for m in re.finditer("\r\n|.", s, re.S):
        tok = m.group(0)
        piece = _escape_one(tok) if _UNSAFE.fullmatch(tok) else tok
        n = len(piece.encode("utf-8", "surrogatepass"))
        if size + n > limit:
            return "".join(out) + "…"
        out.append(piece)
        size += n
    return "".join(out)
