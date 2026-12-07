"""QA contract suite: every corpus/ and attack/ case against its answer key (SPEC v2).

Needs the columbug build under test (see qa_lib.columbug_cmd). A missing CLI is an error, never a skip.
For the gate tally (FALSE_PASS / FALSE_FAIL / MISMATCH counts), run `python tests/qa_gate.py`.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qa_lib import iter_case_dirs, run_case  # noqa: E402

CASES = iter_case_dirs()


@pytest.mark.parametrize("suite,case_dir", CASES, ids=[f"{s}/{d.name}" for s, d in CASES])
def test_contract_case(suite, case_dir, tmp_path):
    out = run_case(suite, case_dir, tmp_path)
    detail = "\n".join(str(m) for m in out.misses)
    if out.result is not None and out.misses:
        detail += f"\n--- exit {out.result.exit}, {out.result.elapsed:.1f}s\n--- stdout (tail)\n{out.result.stdout[-3000:]}\n--- stderr (tail)\n{out.result.stderr[-2000:]}"
    assert not out.misses, detail
