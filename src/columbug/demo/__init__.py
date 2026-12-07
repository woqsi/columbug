# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""`columbug demo`: run a small buggy server and show the red result (SPEC §12)."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from importlib import resources
from pathlib import Path

DEMO_FILES = ("server.py", "eol.columbug.yaml", "race.columbug.yaml", "notes/menu.txt", "notes/app.py")


def run_demo() -> int:
    from columbug import report
    from columbug.config import load
    from columbug.engine import run_test

    tmp = Path(tempfile.mkdtemp(prefix="columbug-demo-"))
    try:
        src = resources.files("columbug.demo")
        for name in DEMO_FILES:
            dest = tmp / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.joinpath(name).read_bytes())
        for test in ("eol.columbug.yaml", "race.columbug.yaml"):
            p = tmp / test
            text = p.read_text().replace("PYTHON", json.dumps(sys.executable)).replace("SERVER", json.dumps(str(tmp / "server.py")))
            p.write_text(text)
        print("columbug demo: a small notes server with two bugs that call-only tests pass.\n")
        results = []
        for test in ("eol.columbug.yaml", "race.columbug.yaml"):
            spec = load(tmp / test)
            results.append(run_test(spec, "scripted", None, None))
        st = report.Style(report.use_color(sys.stdout))
        sys.stdout.write(report.text_report(results, "scripted", False, None, st))
        print("\nNow try it on your server: uvx columbug init -- <your server command>")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
