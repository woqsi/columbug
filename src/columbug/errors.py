# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""Usage and test-file errors: always exit 3 (SPEC §3)."""

from __future__ import annotations

import difflib


class UsageError(Exception):
    """A usage or test-file error. `where` is "file:line" or "file" or ""."""

    def __init__(self, message: str, where: str = ""):
        super().__init__(message)
        self.message = message
        self.where = where

    def __str__(self) -> str:
        return f"{self.where}: {self.message}" if self.where else self.message


def suggestion(word: str, choices) -> str | None:
    m = difflib.get_close_matches(word, list(choices), n=1, cutoff=0.6)
    return m[0] if m else None


def did_you_mean(word: str, choices) -> str:
    """' Did you mean <x>?' or ''."""
    m = suggestion(word, choices)
    return f" Did you mean {m}?" if m else ""
