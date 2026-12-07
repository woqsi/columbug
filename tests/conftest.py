# MIT License. Copyright (c) 2026 Woq. See LICENSE.
import json
import sys
import textwrap
from pathlib import Path

import pytest

HERE = Path(__file__).parent
LAB = HERE / "eng_servers" / "lab.py"


@pytest.fixture
def make(tmp_path):
    """Write a test file that runs the lab server; returns its path."""

    def _make(body: str, files: dict | None = None, name: str = "t.columbug.yaml", server_extra: str = "") -> Path:
        sb = tmp_path / "fx"
        sb.mkdir(exist_ok=True)
        for k, v in (files or {}).items():
            p = sb / k
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(v if isinstance(v, bytes) else v.encode())
        head = (f"server:\n  command: [{json.dumps(sys.executable)}, {json.dumps(str(LAB))}, \"{{sandbox}}\"]\n"
                + textwrap.indent(textwrap.dedent(server_extra), "  ") + "sandbox: fx\n")
        p = tmp_path / name
        p.write_text(head + textwrap.dedent(body))
        return p

    return _make


def messages(tr, variant="baseline", level=None):
    v = next(v for v in tr.variants if v.name == variant)
    return [m.text for r in v.runs for m in r.messages if level is None or m.level == level]


def details(tr, variant="baseline"):
    v = next(v for v in tr.variants if v.name == variant)
    return [d for r in v.runs for m in r.messages for d in m.detail]
