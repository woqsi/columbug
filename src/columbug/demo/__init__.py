# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""`columbug demo`: run a small buggy server and show what columbug finds (SPEC §12, PRODUCT Part 5)."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from importlib import resources
from pathlib import Path

DEMO_FILES = ("typo.columbug.yaml", "race.columbug.yaml", "fixtures/server.py", "fixtures/notes.md", "fixtures/todo.md")
TESTS = ("typo.columbug.yaml", "race.columbug.yaml")


def run_demo() -> int:
    from columbug import report
    from columbug.config import load
    from columbug.engine import run_test

    try:
        tmp = Path(tempfile.mkdtemp(prefix="columbug-demo-"))
    except OSError as e:
        sys.stderr.write(f"columbug: can't create a temporary folder: {e}\n")
        return 3
    try:
        src = resources.files("columbug.demo")
        for name in DEMO_FILES:
            dest = tmp / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src.joinpath(name).read_bytes())
        for test in TESTS:
            p = tmp / test
            p.write_text(p.read_text().replace("PYTHON", json.dumps(sys.executable)))
        results = [run_test(load(tmp / t), "scripted", None, None) for t in TESTS]
        st = report.Style(report.use_color(sys.stdout))
        sys.stdout.write(report.text_report(results, "scripted", False, None, st))
        if [tr.verdict for tr in results] != ["FAIL", "FAIL"]:
            sys.stderr.write("columbug: the demo did not behave as expected. This is a bug in columbug; please report it.\n")
            return 2
        print("\nNow try it on your server: uvx columbug init -- <your server command>")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
