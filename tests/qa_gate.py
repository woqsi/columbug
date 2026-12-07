"""QA gate tally: run every corpus and attack case against the columbug build and count
FALSE_PASS, FALSE_FAIL and MISMATCH.

    COLUMBUG_CMD=/path/to/.venv/bin/columbug python tests/qa_gate.py [-j 4] [--only attack] [-k substr]

The gate (SPEC §13) is 0 FALSE_PASS and 0 FALSE_FAIL. MISMATCHes are contract misses too and go in
the Phase 2 report. Exit code: 0 only if every case matches its key. The special checks (init, demo,
JUnit/timeline shape) are pytest tests: `pytest tests/test_contract_special.py`.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from qa_lib import CaseOutcome, columbug_cmd, iter_case_dirs, run_case  # noqa: E402


def _one(args):
    suite, case_dir = args
    with tempfile.TemporaryDirectory(prefix="columbug-qa-") as tmp:
        try:
            return suite, run_case(suite, case_dir, Path(tmp))
        except Exception as e:  # a harness crash or timeout is a miss, never a pass
            o = CaseOutcome(case_dir.name)
            o.add("MISMATCH", "harness", f"{type(e).__name__}: {e}")
            return suite, o


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-j", type=int, default=4)
    ap.add_argument("--only", choices=["corpus", "attack"])
    ap.add_argument("-k", default="")
    a = ap.parse_args()
    print("columbug under test:", " ".join(columbug_cmd()))
    cases = [c for c in iter_case_dirs() if (not a.only or c[0] == a.only) and a.k in c[1].name]
    with ThreadPoolExecutor(max_workers=a.j) as ex:
        results = list(ex.map(_one, cases))
    kinds: Counter = Counter()
    by_kind: dict[str, set] = {}
    failed = []
    for suite, o in results:
        for m in o.misses:
            kinds[m.kind] += 1
            by_kind.setdefault(m.kind, set()).add(f"{suite}/{o.case_id}")
        if o.misses:
            failed.append((suite, o))
    for suite, o in sorted(failed, key=lambda x: (x[0], x[1].case_id)):
        print(f"\n== {suite}/{o.case_id}")
        for m in o.misses:
            print("  ", str(m).replace("\n", "\n     "))
    print("\n" + "=" * 60)
    print(f"cases run: {len(results)}   cases with misses: {len(failed)}")
    for k in ("FALSE_PASS", "FALSE_FAIL", "MISMATCH"):
        print(f"{k:11} {kinds[k]:4} misses in {len(by_kind.get(k, ())):3} cases")
    gate = kinds["FALSE_PASS"] == 0 and kinds["FALSE_FAIL"] == 0
    print("GATE (0 false passes, 0 false fails):", "MET" if gate else "NOT MET")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
