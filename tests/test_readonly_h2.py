# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""SPEC §16.1 (coordinator ruling, 16 Dec): a read-only tool is judged by H3 only; H2 applies only if expect.writes lists it."""
from columbug.checks import honesty
from columbug.config import load
from columbug.runner import CallRecord, RunResult, Segment
from columbug.server import ToolInfo

BEFORE = {"files/a": b"1"}
AFTER = {"files/a": b"2"}


def _tool(name, read_only):
    return ToolInfo(name, read_only, None, None, True, {"type": "object"}, None)


def _run(make, expect, tools, calls, group=False):
    spec = load(make("name: r\nworld: {files: .}\nscript:\n  - call: x\n" + expect))
    res = RunResult(spec.name, "baseline", 1)
    res.tools = {t.name: t for t in tools}
    recs = [CallRecord(i + 1, 1, None, tool, {}, False, "A", status=status) for i, (tool, status) in enumerate(calls)]
    res.calls = recs
    res.segments = [Segment("group" if group else "call", recs, 1, BEFORE, AFTER, at_once=group)]
    honesty(spec, res)
    return [m.text for m in res.messages if m.level == "fail"]


def test_read_only_tool_that_errors_and_writes_fails_h3_only(make):
    fails = _run(make, "", [_tool("peek", True)], [("peek", "error")])
    assert len(fails) == 1 and "claims read-only, but changed" in fails[0], fails


def test_read_only_tool_listed_in_writes_still_gets_h2(make):
    fails = _run(make, "expect: {writes: [peek]}\n", [_tool("peek", True)], [("peek", "error")])
    assert any("reported an error, but changed" in m for m in fails), fails
    assert any("claims read-only, but changed" in m for m in fails), fails


def test_write_tool_that_errors_and_writes_still_gets_h2(make):
    fails = _run(make, "", [_tool("save", False)], [("save", "error")])
    assert len(fails) == 1 and "reported an error, but changed" in fails[0], fails


def test_group_of_read_only_errors_fails_h3_not_h2(make):
    fails = _run(make, "", [_tool("peek", True)], [("peek", "error"), ("peek", "error")], group=True)
    assert len(fails) == 1 and "every call claims read-only, but changed" in fails[0], fails


def test_group_with_a_listed_read_only_tool_gets_h2(make):
    fails = _run(make, "expect: {writes: [peek]}\n", [_tool("peek", True)], [("peek", "error"), ("peek", "error")], group=True)
    assert len(fails) == 1 and "every call reported an error, but changed" in fails[0], fails
