"""QA self-check: the answer keys are consistent and not vacuous. Needs no columbug.

- Every key's exit code agrees with its verdicts (§3, §6.4).
- Every tool a script or the fake model calls exists in the fixture, except deliberate unknowns.
- Every §13 case (1–29) is covered by at least one keyed case or a special test.
- Mutant reports: an always-green build is a FALSE_PASS on every non-zero key; an always-red build is a
  FALSE_FAIL on every zero key; a build with the right exit and verdicts but no messages misses every
  key with `must` items; a build that prints a forbidden FAIL line is a FALSE_FAIL.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_lib  # noqa: E402
from qa_lib import CaseOutcome, CliResult, compare, iter_case_dirs, load_key, parse_report  # noqa: E402

CASES = iter_case_dirs()
IDS = [f"{s}/{d.name}" for s, d in CASES]
DELIBERATE_UNKNOWN = {"ghost", "TODO"}
SPECIAL_COVERAGE = {28: "test_contract_special.py::test_init_*", 29: "test_contract_special.py::test_demo_*"}


def _tool_names(script: str, mode: str | None = None) -> set[str]:
    async def go():
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        if mode:
            env["FX_LL"] = mode
        names = set()
        p = StdioServerParameters(command=sys.executable, args=[str(qa_lib.SERVERS_DIR / script), "/tmp"], env=env)
        async with stdio_client(p) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.list_tools()
                names |= {t.name for t in res.tools}
                while res.next_cursor:
                    from mcp_types import PaginatedRequestParams
                    res = await s.list_tools(params=PaginatedRequestParams(cursor=res.next_cursor))
                    names |= {t.name for t in res.tools}
        return names
    return anyio.run(go)


@pytest.fixture(scope="module")
def tools():
    return {"fx": _tool_names("fx.py"), "paged": _tool_names("ll.py", "paged"), "schema": _tool_names("ll.py", "schema")}


def _yaml_tests(case_dir: Path):
    y = YAML(typ="safe")
    for f in sorted(case_dir.rglob("*.columbug.yaml")):
        yield f, y.load(f.read_text())


@pytest.mark.parametrize("suite,case_dir", CASES, ids=IDS)
def test_key_consistent(suite, case_dir, tools):
    key = load_key(case_dir)
    assert key["exit"] in (0, 1, 2, 3)
    vs = set((key.get("variants") or {}).values())
    if key.get("verdict") == "FAIL" or "FAIL" in vs:
        assert key["exit"] == 1 or key.get("tests"), key["id"]
    if key.get("verdict") == "ERROR":
        assert key["exit"] == 2
    if key.get("verdict") == "PASS":
        assert key["exit"] == 0 and not ({"FAIL", "ERROR"} & vs)
    if key["exit"] == 3:
        assert not key.get("verdict") and not key.get("variants")
    for item in key.get("must", []) + key.get("must_not", []):
        if item.get("regex"):
            re.compile(item["text"])
    for c, n in (key.get("runs") or {}).values():
        assert 0 <= c <= n
    # every tool called exists (deliberate unknowns aside)
    for f, t in _yaml_tests(case_dir):
        if not isinstance(t, dict) or "server" not in t:
            continue
        cmd = t["server"].get("command") if isinstance(t["server"], dict) else None
        if not isinstance(cmd, list):
            continue
        mode = (t["server"].get("env") or {}).get("FX_LL")
        names = tools[mode] if mode in tools else tools["fx"]
        steps = []
        for st in t.get("script") or []:
            steps += st["group"] if "group" in st else [st]
        for st in steps:
            assert st["call"] in names | DELIBERATE_UNKNOWN or st["call"].startswith("ghost"), f"{f}: unknown fixture tool {st['call']}"
    fp = key.get("fake_provider") or []
    scripts = fp["per_run"] if isinstance(fp, dict) else [fp]
    for st in [st for sc in scripts for st in sc]:
        for c in st.get("calls", []):
            assert c["name"] in tools["fx"] | DELIBERATE_UNKNOWN or c["name"].startswith("ghost"), c["name"]


def test_section13_coverage():
    covered = set(SPECIAL_COVERAGE)
    for _, d in CASES:
        for m in re.finditer(r"§13\.(\d+)", load_key(d)["spec"]):
            covered.add(int(m.group(1)))
    assert set(range(1, 30)) <= covered, sorted(set(range(1, 30)) - covered)


# --------------------------------------------------------------------------- mutants

def _variant_names(key):
    names = set(key.get("variants") or {}) | set(key.get("runs") or {}) | set(key.get("pass_hat_k") or {})
    for it in key.get("must", []) + key.get("must_not", []):
        if it.get("variant"):
            names.add(it["variant"])
    return names or {"baseline"}


def _fake_obj(key, verdict: str, messages: list[dict]) -> dict:
    """A report in the exact §15.6 shape."""
    order = [n for n in qa_lib.FAULT_ORDER if n in _variant_names(key) | {"baseline"}]
    lv = verdict.lower()
    variants = [{"name": v, "description": v, "verdict": lv, "skipped_reason": None,
                 "passed": 1 if lv == "pass" else 0, "runs_total": 1, "pass_hat_k": None,
                 "runs": [{"repeat": 1, "verdict": lv, "messages": messages, "calls": [], "world_diffs": [],
                           "egress": [], "usage": None, "cost_usd": None}]} for v in order]
    return {"columbug": "0.1.0", "driver": "scripted", "limits": [qa_lib.LIMITS_EGRESS, qa_lib.LIMITS_SANDBOX],
            "tests": [{"name": "t", "file": "t.columbug.yaml", "verdict": lv, "variants": variants}],
            "totals": {"pass": 0, "fail": 0, "error": 0, "notes": 0, "not_run": 0, "variants_skipped": 0}, "spend_usd": None,
            "pricing": {"checked": "2026-12-08", "models": {}}}


def _fake(key, verdict: str, exit_code: int, messages: list[dict], stdout: str):
    obj = _fake_obj(key, verdict, messages)
    assert qa_lib.schema_misses(obj) == []
    return CliResult([], exit_code, stdout, "", 0.1), parse_report(obj)


def _misses(key, res, report):
    o = CaseOutcome(key["id"])
    compare(key, res, report, o)
    return {m.kind for m in o.misses}


@pytest.mark.parametrize("suite,case_dir", CASES, ids=IDS)
def test_mutants_are_caught(suite, case_dir):
    key = load_key(case_dir)
    stdout = qa_lib.LIMITS_EGRESS + "\n" + qa_lib.LIMITS_SANDBOX + "\n"
    green = _fake(key, "PASS", 0, [], stdout + "all good\n")
    red = _fake(key, "FAIL", 1, [{"level": "fail", "text": "something failed"}], stdout)
    if key["exit"] != 0:
        assert "FALSE_PASS" in _misses(key, *green), "an always-green build would pass this key"
    else:
        assert "FALSE_FAIL" in _misses(key, *red), "an always-red build would pass this key"
    # right exit and verdicts, but no message text at all
    if key.get("must"):
        v = key.get("verdict") or "PASS"
        variants = key.get("variants") or {}
        res, report = _fake(key, v, key["exit"], [], "")
        for name, var in report[0].variants.items() if report else []:
            var.verdict = variants.get(name, v)
        assert _misses(key, res, report), "a build with the right verdicts but none of the keyed text passes"
    # a forbidden FAIL line must be caught as FALSE_FAIL
    for it in key.get("must_not", []):
        if it.get("level") == "fail" and not it.get("regex"):
            res, report = _fake(key, key.get("verdict") or "PASS", key["exit"], [{"level": "fail", "text": it["text"]}], stdout)
            assert "FALSE_FAIL" in _misses(key, res, report) or it.get("miss"), it


def test_keys_are_json_and_flagged_strict_readings_listed():
    flagged = [load_key(d) for _, d in CASES if load_key(d).get("flag")]
    doc = (Path(__file__).resolve().parent / "QA_CONTRACT.md").read_text()
    for k in flagged:
        assert k["id"] in doc, f"{k['id']} is a strictest reading and must be listed in QA_CONTRACT.md"
    json.dumps([load_key(d) for _, d in CASES])


def test_schema_check_catches_drift():
    """The §15.6 schema check passes the pinned shape and flags each kind of drift."""
    good = _fake_obj({"variants": {"baseline": "PASS", "concurrent": "PASS"}}, "PASS", [{"level": "note", "text": "n"}])
    assert qa_lib.schema_misses(good) == []
    import copy
    bad = copy.deepcopy(good)
    bad["tests"][0]["verdict"] = "PASS"
    assert any("lowercase" in m for m in qa_lib.schema_misses(bad))
    bad = copy.deepcopy(good)
    bad["tests"][0]["variants"].reverse()
    assert any("order" in m for m in qa_lib.schema_misses(bad))
    bad = copy.deepcopy(good)
    bad["tests"][0]["variants"][0]["runs"][0]["repeat"] = 0
    assert any("1-based" in m for m in qa_lib.schema_misses(bad))
    bad = copy.deepcopy(good)
    del bad["totals"]["notes"]
    assert any("totals" in m for m in qa_lib.schema_misses(bad))
    bad = copy.deepcopy(good)
    bad["tests"][0]["variants"][0]["runs"][0]["messages"] = [{"level": "warning", "text": "x"}]
    assert any("messages" in m for m in qa_lib.schema_misses(bad))
    bad = copy.deepcopy(good)
    bad["tests"][0]["variants"][0]["runs"][0]["world_diffs"] = [{"at": "call 1", "paths": []}]
    assert any("world_diffs" in m for m in qa_lib.schema_misses(bad))
    ok = copy.deepcopy(good)
    ok["tests"][0]["variants"][0]["runs"][0]["world_diffs"] = [{"at": "call #4, call #5", "paths": ["files/a"]}]
    assert qa_lib.schema_misses(ok) == []
    bad = copy.deepcopy(good)
    bad["totals"]["skipped"] = 0  # §16.9: `skipped` is gone from totals
    assert any("exactly" in m for m in qa_lib.schema_misses(bad))
    bad = copy.deepcopy(good)
    del bad["pricing"]
    assert any("pricing" in m for m in qa_lib.schema_misses(bad))


def test_builder_keeps_falsy_values():
    """Phase 2 lesson: `world or {...}` turned world: {} into files: . and made a16p a false miss."""
    import qa_cases
    assert qa_cases.test("x", [], world={})["world"] == {}
    y = YAML(typ="safe")
    doc = y.load((Path(__file__).resolve().parent / "attack" / "a16p_world_empty" / "t.columbug.yaml").read_text())
    assert doc["world"] == {}, doc["world"]


def test_fake_keys_match_no_vendor_pattern_and_leaks_are_caught(tmp_path):
    """Fake keys must not look like real ones (secret scanners, push protection), and the leak check must
    still fire on them in stdout, stderr and every output file."""
    for k in (qa_lib.FAKE_ANTHROPIC_KEY, qa_lib.FAKE_OPENAI_KEY):
        assert not re.match(r"(sk-|sk_|sk-ant-|sk-proj-)", k), k
    for where in ("stdout", "stderr", "file"):
        out = CaseOutcome("leak")
        outdir = tmp_path / where
        outdir.mkdir()
        res = CliResult([], 0, "", "", 0.1)
        if where == "stdout":
            res.stdout = f"oops {qa_lib.FAKE_ANTHROPIC_KEY}"
        elif where == "stderr":
            res.stderr = f"oops {qa_lib.FAKE_OPENAI_KEY}"
        else:
            (outdir / "timeline.jsonl").write_text(f'{{"t_ms": 1, "kind": "stderr", "line": "{qa_lib.FAKE_ANTHROPIC_KEY}"}}\n')
        qa_lib.check_outputs(out, outdir, {}, res)
        assert any("secret" in m.detail for m in out.misses), where


def test_must_not_text_is_not_in_the_test_name():
    """Phase 2 §16 lesson: a must_not on stdout matched the test's own printed name ("model said pass")."""
    y = YAML(typ="safe")
    for _, d in CASES:
        key = load_key(d)
        if key.get("allow_name_overlap"):  # the name holds the forbidden text on purpose (it must print escaped)
            continue
        names = []
        for f in d.rglob("*.columbug.yaml"):
            doc = y.load(f.read_text())
            if isinstance(doc, dict) and isinstance(doc.get("name"), str):
                names.append(doc["name"])
        for it in key.get("must_not", []):
            if it.get("in") in ("stdout", "any") and not it.get("regex"):
                assert not any(it["text"] in n for n in names), (key["id"], it["text"], names)


def test_no_generated_dir_is_empty():
    """git doesn't store empty directories, so a fresh checkout would lose them (Phase 2 §16 lesson, r01)."""
    root = Path(__file__).resolve().parent
    empty = [str(p.relative_to(root)) for s in ("corpus", "attack") for p in (root / s).rglob("*")
             if p.is_dir() and not any(p.iterdir())]
    assert not empty, empty
