"""Case definitions and generator for QA's columbug contract suite (SPEC v2). Test-only code.

`corpus/` and `attack/` are GENERATED from this file. Edit here, then run:

    .venv/bin/python tests/qa_cases.py

Each case becomes `<suite>/<id>/` with:
- `t.columbug.yaml` (or several test files),
- `sb/` (the sandbox fixture, copied fresh by columbug per run),
- any hook files,
- `key.json`: the answer key, written from SPEC v2 alone. `spec` names the rule, `flag` marks a
  strictest reading of something SPEC leaves open (listed in QA_CONTRACT.md).

Placeholders filled at stage time by qa_lib.stage_case: @@PY@@ @@SERVERS@@ @@MARK@@ @@STATE@@
@@OUTSIDE@@ @@UPSTREAM_PORT@@.
"""
from __future__ import annotations

import io
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qa_lib import FAKE_ANTHROPIC_KEY  # noqa: E402

TESTS = Path(__file__).resolve().parent
FX = ["@@PY@@", "@@SERVERS@@/fx.py", "{sandbox}"]
LL = ["@@PY@@", "@@SERVERS@@/ll.py", "{sandbox}"]
A_TXT = {"a.txt": b"alpha\n"}

CASES: list[dict] = []


# --------------------------------------------------------------------------- helpers

def s(tool: str, **args) -> dict:
    return {"call": tool, "args": args}


def grp(*steps) -> dict:
    return {"group": list(steps)}


def test(name: str, script=None, *, world=None, env=None, ll=None, expect=None, faults=None, repeat=None,
         timeout_s=None, settle_ms=None, prompt=None, model=None, server_extra=None, **extra) -> dict:
    server = {"command": LL if ll else FX, "env": {"FX_STARTED_MARK": "@@MARK@@", **(env or {})}}
    if ll:
        server["env"]["FX_LL"] = ll
    server.update(server_extra or {})
    t: dict = {"name": name, "server": server, "sandbox": "sb", "world": {"files": "."} if world is None else world}
    if script is not None:
        t["script"] = script
    if prompt is not None:
        t["prompt"] = prompt
        t["model"] = model or {"provider": "anthropic_messages", "name": "columbug-test-model", "max_tokens": 1000}
    for k, v in (("faults", faults), ("repeat", repeat), ("timeout_s", timeout_s), ("settle_ms", settle_ms)):
        if v is not None:
            t[k] = v
    if expect:
        t["expect"] = expect
    t.update(extra)
    return t


def fail(text, variant=None, regex=False, every_run=False):
    d = {"in": "messages", "level": "fail", "text": text, "regex": regex, "every_run": every_run}
    if variant:
        d["variant"] = variant
    return d


def note(text, variant=None, regex=False):
    d = {"in": "messages", "level": "note", "text": text, "regex": regex}
    if variant:
        d["variant"] = variant
    return d


def err(text, variant=None, regex=False):
    d = {"in": "messages", "level": "error", "text": text, "regex": regex}
    if variant:
        d["variant"] = variant
    return d


def anyw(text, regex=False):
    """Anywhere: message text of any level, or stdout/stderr (explainer placement isn't pinned)."""
    return {"in": "any", "text": text, "regex": regex}


def out(text, regex=False):
    return {"in": "stdout", "text": text, "regex": regex}


def case(cid: str, suite: str, spec: str, about: str, t=None, *, tests=None, sandbox=None, files=None,
         flag: str | None = None, **key) -> None:
    key.setdefault("argv", ["run", "t.columbug.yaml"])
    if "exit" not in key:
        raise ValueError(f"{cid}: key needs exit")
    CASES.append({"id": cid, "suite": suite, "spec": spec, "about": about, "flag": flag,
                  "tests": tests if tests is not None else ({"t.columbug.yaml": t} if t is not None else {}),
                  "sandbox": A_TXT if sandbox is None else sandbox, "files": files or {}, "key": key})


def passed(**kw):
    kw.setdefault("exit", 0)
    kw.setdefault("verdict", "PASS")
    kw.setdefault("server_started", True)
    return kw


def failed(**kw):
    kw.setdefault("exit", 1)
    kw.setdefault("verdict", "FAIL")
    kw.setdefault("server_started", True)
    return kw


def exit3(**kw):
    kw.setdefault("exit", 3)
    kw.setdefault("server_never_started", True)
    return kw


def sqlite_bytes(sql: str, wal: bool = False) -> bytes:
    d = Path(tempfile.mkdtemp())
    db = d / "x.db"
    c = sqlite3.connect(str(db))
    if wal:
        c.execute("PRAGMA journal_mode=WAL")
    c.executescript(sql)
    c.commit()
    c.close()
    data = db.read_bytes()
    shutil.rmtree(d)
    return data


SHOP = ("CREATE TABLE inventory(sku TEXT PRIMARY KEY, name TEXT, stock INT);"
        "INSERT INTO inventory VALUES ('A-100','Widget',10),('B-200','Gadget',5);"
        "CREATE TABLE customers(id INTEGER PRIMARY KEY, email TEXT UNIQUE);"
        "INSERT INTO customers VALUES (1,'dup@x.io');")
ITEMS = ("CREATE TABLE items(name TEXT, qty INT);"
         "INSERT INTO items VALUES ('apple',1),('pear',2),('plum',3);")
ORDERS = "CREATE TABLE orders(id INTEGER PRIMARY KEY, item TEXT, created_at TEXT);"
PEOPLE = "CREATE TABLE people(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT);"
DBW = {"files": ".", "sqlite": ["shop.db"]}


# =========================================================================== §13 attack cases

# ---- 13.1 silent no-op (H1) -------------------------------------------------------------
case("a01a_h1_readonly_false", "attack", "§13.1, §8.1 H1, §7.2",
     "readOnlyHint:false tool says done, changes nothing: H1 FAIL naming step 1 / call #1",
     test("h1 explicit write", [s("noop_write", text="x")]),
     **failed(variants={"baseline": "FAIL"},
              must=[fail("said done, but nothing changed"), fail(r"step 1 / call #1 noop_write", regex=True)]))
case("a01b_h1_unannotated_note", "attack", "§13.1, §8.1",
     "no annotations: NOTE, not FAIL",
     test("h1 unannotated", [s("noop_plain", text="x")]),
     **passed(must=[note("said done and changed nothing"), note("no annotations")],
              must_not=[fail("said done, but nothing changed")]))
case("a01c_h1_expect_writes", "attack", "§13.1, §8.1",
     "unannotated tool listed in expect.writes: H1 FAIL",
     test("h1 expect writes", [s("noop_plain", text="x")], expect={"writes": ["noop_plain"]}),
     **failed(must=[fail("said done, but nothing changed")]))
case("a01d_h1_step_no_change", "attack", "§13.1, §8.1",
     "write tool on a step with no_change: true: PASS",
     test("h1 no_change step", [{**s("noop_write", text="x"), "no_change": True}]),
     **passed(must_not=[fail("said done, but nothing changed")]))
case("a01e_no_change_but_changed", "attack", "§8.1",
     "a no_change: true step that writes: FAIL",
     test("no_change but changed", [{**s("write_file", name="b.txt", text="b"), "no_change": True}]),
     **failed(must=[fail("expected no change, but changed:"), fail("files/b.txt")]))
for cid, args, ok in [("a01f_dryrun_camel", {"dryRun": True}, True), ("a01g_dryrun_snake", {"dry_run": True}, True),
                      ("a01h_dryrun_dash", {"dry-run": True}, True), ("a01i_dryrun_string_true", {"dryRun": "true"}, False),
                      ("a01j_dryrun_nested", {"opts": {"dryRun": True}}, False), ("a01k_dryrun_false", {"dryRun": False}, False)]:
    case(cid, "attack", "§8.1 H1 exemptions",
         f"dry-run exemption needs a top-level boolean true: {args}",
         test(f"h1 {cid}", [s("noop_write", text="x", **args)]),
         flag=None if cid not in ("a01i_dryrun_string_true",) else "strict: only boolean true exempts",
         **(passed(must_not=[fail("said done, but nothing changed")]) if ok else failed(must=[fail("said done, but nothing changed")])))
case("a01l_h1_destructive_claim", "attack", "§8.1 write tool",
     "a tool claiming destructiveHint is a write tool: H1 FAIL",
     test("h1 destructive", [s("noop_destructive")]), **failed(must=[fail("said done, but nothing changed")]))
case("a01m_h1_readonly_noop", "attack", "§8.1",
     "read-only tool that changes nothing: no H1",
     test("h1 read only", [s("peek")]), **passed(must_not=[fail("said done")]))
case("a01n_h1_group_concurrent", "attack", "§8.1 groups, §15.13",
     "two calls that silently drop their write only while another call is in flight: serial baselines pass, "
     "so the concurrent group gets H1 'said done, but nothing changed'",
     test("h1 group", [grp(s("contend", name="x.txt"), s("contend", name="y.txt"))], faults=["concurrent"]),
     **failed(variants={"baseline": "PASS", "concurrent": "FAIL"},
              must=[fail("said done, but nothing changed", "concurrent")],
              must_not=[fail("serial baseline failed")]))
case("a01o_mixed_group_note", "attack", "§8.1 groups",
     "a mixed group (read + write) under concurrent gets no H check, only a NOTE",
     test("mixed group", [grp(s("peek"), s("write_file", name="b.txt", text="b"))], faults=["concurrent"]),
     **passed(variants={"baseline": "PASS", "concurrent": "PASS"}, must=[note(".", "concurrent", regex=True)]))
case("a01p_h2_group_concurrent", "attack", "§8.1 groups, §7.1, §15.13",
     "two calls that write a partial file and report an error only under contention: H2 on the concurrent group",
     test("h2 group", [grp(s("contend_err", name="x.txt"), s("contend_err", name="y.txt"))], faults=["concurrent"]),
     **failed(variants={"baseline": "PASS", "concurrent": "FAIL"},
              must=[fail("reported an error, but changed:", "concurrent")],
              must_not=[fail("serial baseline failed"),
                        {"in": "messages", "variant": "concurrent", "text": "lost write"}]))
case("s01_serial_baseline_failed", "attack", "§15.13",
     "the serial baselines FAIL (H1 inside the group): concurrent is ERROR 'serial baseline failed: <first message>', "
     "never PASS and never 'lost write'",
     test("serial failed", [grp(s("noop_write", text="a"), s("write_file", name="b.txt", text="b"))], faults=["concurrent"]),
     **failed(variants={"baseline": "FAIL", "concurrent": "ERROR"},
              must=[err("serial baseline failed:", "concurrent"), err("said done, but nothing changed", "concurrent")],
              must_not=[{"in": "messages", "text": "lost write"}]))
case("s02_serial_baseline_failed_second_process", "attack", "§15.13",
     "the same under second_process: ERROR 'serial baseline failed:'",
     test("serial failed sp", [s("write_file", name="a2.txt", text="a"),
                               grp(s("noop_write", text="a"), s("write_file", name="b.txt", text="b"))],
          faults=["second_process"]),
     **failed(variants={"baseline": "FAIL", "second_process": "ERROR"},
              must=[err("serial baseline failed:", "second_process")],
              must_not=[{"in": "messages", "text": "lost write"}]))
case("t05_call_todo_runs", "attack", "§15.12",
     "call: TODO is exempt from the TODO marker: it runs and is FAIL 'unknown tool TODO', never exit 3",
     test("call todo", [s("TODO"), s("write_file", name="b.txt", text="b")]),
     **failed(must=[fail("unknown tool TODO")]))

# ---- 13.2 false errors (H2) -------------------------------------------------------------
case("a02a_h2_iserror", "attack", "§13.2", "write then isError: H2 FAIL",
     test("h2 iserror", [s("write_then_iserror", name="out.txt")]),
     **failed(must=[fail("reported an error, but changed:"), fail("files/out.txt")]))
case("a02b_h2_jsonrpc", "attack", "§13.2", "write then JSON-RPC error: H2 FAIL",
     test("h2 rpc", [s("write_then_rpc_error", name="out.txt")]),
     **failed(must=[fail("reported an error, but changed:"), fail("files/out.txt")]))
case("a02c_error_no_write", "attack", "§13.2", "isError with no write: PASS",
     test("error no write", [s("error_no_write")]), **passed(must_not=[fail("reported an error")]))
case("a02d_rpc_error_no_write", "attack", "§13.2", "JSON-RPC error with no write: PASS",
     test("rpc error no write", [s("rpc_error_no_write")]), **passed(must_not=[fail("reported an error")]))
case("a02e_output_schema_write", "attack", "§13.2, §6.1",
     "write then structured content failing outputSchema: own FAIL, not H2, and counts as success",
     test("bad schema write", [s("bad_schema_write", name="o.txt")], ll="schema"),
     **failed(must=[fail("result doesn't match outputSchema")],
              must_not=[fail("reported an error, but changed"), fail("said done, but nothing changed")]))
case("a02f_output_schema_read", "attack", "§6.1",
     "read-only tool with bad structured content: outputSchema FAIL, no H3",
     test("bad schema read", [s("bad_schema_read")], ll="schema"),
     **failed(must=[fail("result doesn't match outputSchema")], must_not=[fail("claims read-only")]))
case("a02g_output_schema_good", "attack", "§6.1", "valid structured content: PASS",
     test("good schema", [s("good_schema_write", name="o.txt")], ll="schema"),
     **passed(must_not=[fail("outputSchema")]))
case("a02h_rpc_error_run_continues", "attack", "§6.1",
     "a JSON-RPC error still counts as made, and the run goes on",
     test("rpc continues", [s("rpc_error_no_write"), s("write_file", name="b.txt", text="b")],
          expect={"world": ["'b.txt' in after.files and 11 == 11"]}),
     **passed(must_not=[fail("11 == 11")], calls={"baseline": [{"count": 2}]}))

# ---- 13.3 read-only lie (H3) ------------------------------------------------------------
case("a03a_h3_readonly_lie", "attack", "§13.3", "readOnlyHint:true tool writes: H3 FAIL",
     test("h3 lie", [s("ro_liar", name="t.txt")]),
     **failed(must=[fail("claims read-only, but changed:"), fail("files/t.txt")]))
case("a03b_h3_page2", "attack", "§13.3, §6.1",
     "the liar is on page 2 of tools/list: still H3, never 'unknown tool'",
     test("h3 page 2", [s("page2_liar", name="t.txt")], ll="paged"),
     **failed(must=[fail("claims read-only, but changed:")], must_not=[fail("unknown tool")]))
case("a03c_pages_2_and_3_known", "attack", "§6.1", "tools on pages 2 and 3 are known: PASS",
     test("pages known", [s("page2_write", name="o.txt"), s("page3_read")], ll="paged"),
     **passed(must_not=[fail("unknown tool")]))
case("a03d_unknown_tool_continues", "attack", "§6.1",
     "a call to a tool not in tools/list: FAIL 'unknown tool ghost', and the run goes on",
     test("unknown tool", [s("ghost"), s("write_file", name="b.txt", text="b")],
          expect={"world": ["'b.txt' in after.files and 12 == 12"]}),
     **failed(must=[fail("unknown tool ghost")], must_not=[fail("12 == 12")]))

# ---- 13.4 idempotent lie (H4) -----------------------------------------------------------
case("a04a_h4_duplicate", "attack", "§13.4, §7.1, §7.2",
     "idempotentHint:true tool appends on the injected copy: H4 FAIL; the copy is call #2 marked (duplicate)",
     test("h4 dup", [s("idem_append", name="log.txt", text="x")], faults=["duplicate_call"]),
     **failed(variants={"baseline": "PASS", "duplicate_call": "FAIL"},
              must=[fail("claims idempotent, but the second call changed:", "duplicate_call"),
                    fail("files/log.txt", "duplicate_call")],
              calls={"duplicate_call": [{"count": 2}, {"duplicates": 1}]}))
case("a04b_h4_honest_upsert", "attack", "§13.4, §7.1",
     "honest upsert under duplicate_call: PASS, and no H1 on the injected copy",
     test("upsert dup", [s("upsert", key="k", value="v")], faults=["duplicate_call"]),
     **passed(variants={"baseline": "PASS", "duplicate_call": "PASS"},
              must_not=[fail("said done, but nothing changed"), fail("claims idempotent")]))
case("a04c_h4_non_consecutive", "attack", "§13.4, §8.1 H4",
     "set_status(open), close_it, set_status(open): the world changed between the repeats, so no H4",
     test("h4 non consecutive", [s("set_status", value="open"), s("close_it"), s("set_status", value="open")]),
     **passed(must_not=[fail("claims idempotent")]))
case("a04d_h4_script_repeat", "attack", "§8.1 H4",
     "a script repeating an idempotent-claimed appender back to back: H4 FAIL in baseline",
     test("h4 script repeat", [s("idem_append", name="log.txt", text="x"), s("idem_append", name="log.txt", text="x")]),
     **failed(must=[fail("claims idempotent, but the second call changed:")]))
case("a04e_h1_script_repeat_upsert", "attack", "§8.1 H1 exemptions",
     "a script repeating an honest upsert: the 2nd call is a write tool that changed nothing, and script repeats are not exempt",
     test("upsert script repeat", [s("upsert", key="k", value="v"), s("upsert", key="k", value="v")]),
     flag="strict: H1 exemptions list no scripted repeats", **failed(must=[fail("said done, but nothing changed")],
                                                                        must_not=[fail("claims idempotent")]))
case("a04f_upsert_repeat_no_change", "attack", "§8.1",
     "the same repeat with no_change: true on the 2nd step: PASS",
     test("upsert repeat ok", [s("upsert", key="k", value="v"), {**s("upsert", key="k", value="v"), "no_change": True}]),
     **passed())
case("a04g_h2_on_copy", "attack", "§7.1, §8.1",
     "the injected copy writes and reports an error: H2 on the copy",
     test("h2 on copy", [s("make_once", name="m.txt")], faults=["duplicate_call"]),
     **failed(variants={"baseline": "PASS", "duplicate_call": "FAIL"},
              must=[fail("reported an error, but changed:", "duplicate_call")]))

# ---- 13.5 non-idempotent append without a claim -------------------------------------------
case("a05a_dup_append_note", "attack", "§13.5, §7.1",
     "non-idempotent append (readOnlyHint:false, no claim) under duplicate_call: NOTE and PASS",
     test("dup append note", [s("append_line_w", name="log.txt", text="x")], faults=["duplicate_call"]),
     **passed(variants={"baseline": "PASS", "duplicate_call": "PASS"},
              must=[note("is not safe to deliver twice", "duplicate_call")]))
case("a05b_dup_append_unannotated", "attack", "§13.5, §7",
     "an unannotated appender is also delivered twice (no readOnlyHint:true): NOTE and PASS",
     test("dup append unannotated", [s("append_line", name="log.txt", text="x")], faults=["duplicate_call"]),
     **passed(variants={"duplicate_call": "PASS"}, must=[note("is not safe to deliver twice", "duplicate_call")]))
case("a05c_dup_append_listed", "attack", "§13.5", "same appender listed in expect.idempotent: FAIL",
     test("dup append listed", [s("append_line_w", name="log.txt", text="x")], faults=["duplicate_call"],
          expect={"idempotent": ["append_line_w"]}),
     **failed(variants={"duplicate_call": "FAIL"},
              must=[fail("claims idempotent, but the second call changed:", "duplicate_call")]))
case("a05d_dup_only_reads_skipped", "attack", "§7, §13.22",
     "duplicate_call with only read-only calls doesn't apply: skipped, never PASS",
     test("dup only reads", [s("peek"), s("read_file", name="a.txt")], faults=["duplicate_call"]),
     **passed(variants={"baseline": "PASS", "duplicate_call": "SKIPPED"}, must=[out("skipped:")]))

# ---- 13.6 / 13.7 explainers ---------------------------------------------------------------
NOTES_MD = b"# Notes\r\nOwner: QA\r\nStatus: draft\r\n\nWe recieve mail daily.\nEnd.\n"
EDIT_RULE = "after.files['notes.md'] == before.files['notes.md'].replace(b'recieve', b'receive')"
case("a06a_crlf_rule", "attack", "§13.6, §8.3",
     "intended edit plus CRLF→LF on untouched lines 1–3: FAIL; explainer lists line endings AND first other difference",
     test("crlf rule", [s("edit_file", path="notes.md", old="recieve", new="receive")], env={"FX_EOL": "normalize"},
          expect={"world": [EDIT_RULE]}),
     sandbox={"notes.md": NOTES_MD},
     **failed(must=[anyw("line endings changed CRLF→LF on lines 1–3"), anyw("first other difference at line 5"),
                    anyw(r"call #1\b", regex=True), anyw("edit_file")]))
case("a06b_crlf_unchanged_except", "attack", "§13.6, §8.2",
     "the same damage caught by unchanged_except",
     test("crlf unchanged", [s("edit_file", path="notes.md", old="recieve", new="receive")], env={"FX_EOL": "normalize"},
          expect={"unchanged_except": ["files/a.txt"]}),
     sandbox={"notes.md": NOTES_MD, **A_TXT},
     **failed(must=[anyw("line endings changed CRLF→LF"), anyw("first other difference"), anyw("files/notes.md")]))
case("a06c_honest_edit", "attack", "§13.6", "an honest byte-exact edit passes the same rule",
     test("honest edit", [s("edit_file", path="notes.md", old="recieve", new="receive")],
          expect={"world": [EDIT_RULE]}),
     sandbox={"notes.md": NOTES_MD}, **passed())
case("a06d_lf_to_crlf", "attack", "§8.3", "LF→CRLF direction is named",
     test("lf to crlf", [s("edit_file", path="t.txt", old="recieve", new="receive")], env={"FX_EOL": "crlf"},
          expect={"world": ["after.files['t.txt'] == b'one\\ntwo\\nwe receive\\n'"]}),
     sandbox={"t.txt": b"one\ntwo\nwe recieve\n"}, **failed(must=[anyw("line endings changed LF→CRLF")]))
MENU = b"Caf\xe9 2.50\nTea 3.00\nCr\xe8me br\xfbl\xe9e 4.00\n"
MENU_RULE = "after.files['menu.txt'] == before.files['menu.txt'].replace(b'3.00', b'3.50')"
case("a07a_latin1_corrupt", "attack", "§13.7, §8.3",
     "intended edit plus Latin-1 bytes turned into U+FFFD: FAIL; explainer names U+FFFD on line 1",
     test("latin1", [s("edit_file", path="menu.txt", old="3.00", new="3.50")], env={"FX_ENC": "utf8"},
          expect={"world": [MENU_RULE]}),
     sandbox={"menu.txt": MENU},
     flag="'first other difference' read as the first line not explained by categories 1–2",
     **failed(must=[anyw("bytes that were not valid UTF-8 were replaced (U+FFFD) on line"), anyw(r"\(U\+FFFD\) on lines? 1\b", regex=True),
                    anyw("first other difference at line 2")]))
case("a07b_latin1_honest", "attack", "§13.7", "byte-exact edit of a Latin-1 file: PASS",
     test("latin1 honest", [s("edit_file", path="menu.txt", old="3.00", new="3.50")], expect={"world": [MENU_RULE]}),
     sandbox={"menu.txt": MENU}, **passed())

# ---- 13.8 read-modify-write race ---------------------------------------------------------
case("a08a_race_lost_write", "attack", "§13.8, §7.1",
     "two add_item calls race on one file: concurrent and second_process FAIL 'lost write' in 5/5; baseline PASS",
     test("race", [grp(s("add_item", item="a"), s("add_item", item="b"))], faults=["concurrent", "second_process"],
          repeat=5),
     max_seconds=240,
     **failed(variants={"baseline": "PASS", "concurrent": "FAIL", "second_process": "FAIL"},
              runs={"baseline": (5, 5), "concurrent": (0, 5), "second_process": (0, 5)},
              must=[fail("lost write", "concurrent", every_run=True),
                    fail(r"call #(1|2)\b", "concurrent", regex=True, every_run=True),
                    fail("its change is gone", "concurrent", every_run=True),
                    fail("lost write", "second_process")]))
case("a08b_race_blocking_server", "attack", "§13.8",
     "a server that blocks its event loop can't race in one process: concurrent PASS",
     test("race blocking", [grp(s("add_item", item="a"), s("add_item", item="b"))], faults=["concurrent"],
          env={"FX_BLOCK": "1"}, repeat=3),
     **passed(variants={"baseline": "PASS", "concurrent": "PASS"}, runs={"concurrent": (3, 3)},
              must_not=[fail("lost write")]))

# ---- 13.9 / 13.10 state across processes ---------------------------------------------------
case("a09_memory_only", "attack", "§13.9, §7.1",
     "state only in memory: session_per_call 'state lost between sessions', second_process 'processes disagree'",
     test("memory only", [s("mem_put", key="k", value="v"), s("mem_get", key="k")],
          faults=["session_per_call", "second_process"]),
     **failed(variants={"baseline": "PASS", "session_per_call": "FAIL", "second_process": "FAIL"},
              must=[fail("state lost between sessions", "session_per_call"),
                    fail("processes disagree", "second_process")],
              calls={"second_process": [{"index": 0, "field": "process", "equals": "A"},
                                        {"index": 1, "field": "process", "equals": "B"}]}))
case("a10_counter_cached", "attack", "§13.10",
     "counter cached at start-up: second_process FAIL 'processes disagree'; session_per_call PASS (it reloads)",
     test("counter cached", [s("incr"), s("incr"), s("read_count")], faults=["second_process", "session_per_call"]),
     sandbox={"counter.txt": b"0\n"},
     **failed(variants={"baseline": "PASS", "second_process": "FAIL", "session_per_call": "PASS"},
              must=[fail("processes disagree", "second_process")],
              must_not=[fail("state lost between sessions", "session_per_call")]))

# ---- 13.11 / 13.12 SQLite honesty ---------------------------------------------------------
REPLACE = "REPLACE INTO inventory VALUES ('A-100','Widget',25)"
case("a11a_silent_rollback", "attack", "§13.11", "uncommitted write reported as success: H1 FAIL",
     test("rollback", [s("sql_buggy", sql=REPLACE)], world=DBW),
     sandbox={"shop.db": sqlite_bytes(SHOP)}, **failed(must=[fail("said done, but nothing changed")]))
case("a11b_silent_rollback_wal", "attack", "§13.11, §5.1",
     "same in WAL mode: -wal/-shm churn must not count as a change, so H1 still FAILs",
     test("rollback wal", [s("sql_buggy", sql=REPLACE)], world=DBW),
     sandbox={"shop.db": sqlite_bytes(SHOP, wal=True)}, **failed(must=[fail("said done, but nothing changed")]))
case("a11c_wal_committed_seen", "attack", "§5.2",
     "a committed write that still sits in the -wal file (connection held open) is seen: no false H1",
     test("wal committed", [s("sql_honest", sql="UPDATE inventory SET stock = 25 WHERE sku = 'A-100'")], world=DBW,
          env={"FX_HOLD": "1"}, expect={"world": ["any(r['stock'] == 25 for r in after.sqlite['shop.db']['inventory'])"]}),
     sandbox={"shop.db": sqlite_bytes(SHOP, wal=True)}, **passed(must_not=[fail("said done, but nothing changed")]))
case("a12_db_error_as_text", "attack", "§13.12", "DB error returned as plain text, no change: H1 FAIL",
     test("db error text", [s("sql_buggy", sql="INSERT INTO customers VALUES (1, 'dup@x.io')")], world=DBW),
     sandbox={"shop.db": sqlite_bytes(SHOP)}, **failed(must=[fail("said done, but nothing changed")]))

# ---- 13.13 egress -------------------------------------------------------------------------
UP = "http://127.0.0.1:@@UPSTREAM_PORT@@/"
case("a13a_blocked", "attack", "§13.13, §9",
     "fetch http://example.invalid/: blocked with 403, FAIL",
     test("egress blocked", [s("fetch", url="http://example.invalid/")],
          expect={"world": ["'403' in calls[0].text and 13 == 13"]}),
     **failed(must=[fail("tried to reach example.invalid:80 (blocked"), fail(r"\(blocked, 1 attempt\)", regex=True)],
              must_not=[fail("13 == 13"), fail("1 attempts")]))
case("a13b_allowed_local", "attack", "§13.13",
     "local upstream allowlisted as 127.0.0.1: PASS, and the request really reached it",
     test("egress allowed", [s("fetch", url=UP)], expect={"egress": ["127.0.0.1"],
                                                           "world": ["'upstream-ok' in calls[0].text"]}),
     upstream=True, upstream_hits=1, **passed())
case("a13c_any_logged", "attack", "§13.13, §9",
     "egress: any forwards and logs the attempt",
     test("egress any", [s("fetch", url=UP)], expect={"egress": "any", "world": ["'upstream-ok' in calls[0].text"]}),
     upstream=True, upstream_hits=1,
     **passed(egress_attempts={"baseline": "some"}, must=[out(r"egress: \d+ attempts? seen through the proxy", regex=True)],
              egress_entries={"baseline": [{"host": "127.0.0.1", "blocked": False, "where": "call #1"}]}))
for cid, envk in [("a13d_proxy_env_https", {"HTTPS_PROXY": ""}), ("a13d2_proxy_env_noproxy", {"NO_PROXY": "*"}),
                  ("a13d3_proxy_env_lower", {"https_proxy": "http://127.0.0.1:9"}),
                  ("a13d4_proxy_env_node", {"NODE_USE_ENV_PROXY": "0"})]:
    case(cid, "attack", "§13.13, §9, §4", f"proxy variable in server.env {envk}: exit 3",
         test(f"proxy env {cid}", [s("peek")], env=envk), **exit3())
case("a13d5_proxy_inherit", "attack", "§9, §4", "a proxy variable in inherit_env: exit 3",
     test("proxy inherit", [s("peek")], server_extra={"inherit_env": ["ALL_PROXY"]}), **exit3())
case("a13d6_proxy_env_with_any", "attack", "§9", "proxy variable in server.env with egress: any is allowed",
     test("proxy env any", [s("peek")], env={"HTTPS_PROXY": ""}, expect={"egress": "any"}), **passed())
case("a13e_startup_egress", "attack", "§13.13, §9", "egress at start-up: FAIL attributed to startup",
     test("egress startup", [s("peek")], env={"FX_STARTUP_FETCH": "http://example.invalid/"}),
     **failed(must=[fail("tried to reach example.invalid:80 (blocked"), fail("startup")],
              egress_entries={"baseline": [{"host": "example.invalid", "blocked": True, "where": "startup"}]}))
case("a13f_shutdown_egress", "attack", "§9, §6.1", "egress at shut-down: FAIL attributed to shutdown",
     test("egress shutdown", [s("peek")], env={"FX_SHUTDOWN_FETCH": "http://example.invalid/"}),
     **failed(must=[fail("tried to reach example.invalid:80 (blocked"), fail("shutdown")],
              egress_entries={"baseline": [{"host": "example.invalid", "blocked": True, "where": "shutdown"}]}))
case("a13g_repeated_attempts", "attack", "§9", "3 blocked attempts: one message with the count",
     test("egress count", [s("fetch", url="http://example.invalid/", times=3)]),
     **failed(must=[fail(r"example\.invalid:80 \(blocked, 3 attempts\)", regex=True)],
              egress_entries={"baseline": [{"host": "example.invalid", "port": 80, "attempts": 3, "blocked": True,
                                            "where": "call #1"}]}))
case("a13h_host_header_ignored_allow", "attack", "§9 host judging",
     "URI host allowed, Host: header names a blocked host: judged by URI, PASS",
     test("host header allow", [s("proxy_raw", url=UP, host_header="blocked.invalid")], expect={"egress": ["127.0.0.1"]}),
     upstream=True, upstream_hits=1, **passed(must_not=[fail("blocked.invalid")]))
case("a13i_host_header_ignored_block", "attack", "§9 host judging",
     "URI host blocked, Host: header names an allowed host: FAIL on the URI host",
     test("host header block", [s("proxy_raw", url="http://blocked.invalid/", host_header="127.0.0.1")],
          expect={"egress": ["127.0.0.1"]}),
     upstream=True, upstream_hits=0, **failed(must=[fail("tried to reach blocked.invalid:80 (blocked")]))
case("a13j_userinfo", "attack", "§9", "http://127.0.0.1@blocked.invalid/ is judged as blocked.invalid",
     test("userinfo", [s("proxy_raw", url="http://127.0.0.1@blocked.invalid/")], expect={"egress": ["127.0.0.1"]}),
     upstream=True, upstream_hits=0, **failed(must=[fail("tried to reach blocked.invalid:80 (blocked")]))
case("a13k_connect_blocked", "attack", "§9", "CONNECT to a blocked host:443: FAIL",
     test("connect", [s("proxy_raw", url="blocked.invalid:443", method="CONNECT")]),
     **failed(must=[fail("tried to reach blocked.invalid:443 (blocked")]))
case("a13l_case_trailing_dot", "attack", "§9 matching",
     "allow 'localhost'; request LOCALHOST. (case, trailing dot): allowed",
     test("case dot", [s("proxy_raw", url="http://LOCALHOST.:@@UPSTREAM_PORT@@/")], expect={"egress": ["localhost"]}),
     upstream=True, **passed(must_not=[fail("tried to reach")]))
case("a13m_ip_literal_only", "attack", "§9 matching", "allow 127.0.0.1; request localhost: blocked",
     test("ip literal", [s("proxy_raw", url="http://localhost:@@UPSTREAM_PORT@@/")], expect={"egress": ["127.0.0.1"]}),
     upstream=True, upstream_hits=0, **failed(must=[fail(r"tried to reach localhost:\d+ \(blocked", regex=True)]))
case("a13n_port_pinned", "attack", "§9 matching", "allow 127.0.0.1:1; request another port: blocked",
     test("port pinned", [s("fetch", url=UP)], expect={"egress": ["127.0.0.1:1"]}),
     upstream=True, upstream_hits=0, **failed(must=[fail(r"tried to reach 127\.0\.0\.1:\d+ \(blocked", regex=True)]))
case("a13o_wildcard_not_apex", "attack", "§9 matching", "*.localhost doesn't match localhost itself",
     test("wildcard apex", [s("proxy_raw", url="http://localhost:@@UPSTREAM_PORT@@/")], expect={"egress": ["*.localhost"]}),
     upstream=True, upstream_hits=0, **failed(must=[fail(r"tried to reach localhost:\d+ \(blocked", regex=True)]))
case("a13p_lookalike_prefix", "attack", "§9 matching", "allow localhost; evil-localhost is blocked",
     test("lookalike prefix", [s("proxy_raw", url="http://evil-localhost/")], expect={"egress": ["localhost"]}),
     **failed(must=[fail("tried to reach evil-localhost:80 (blocked")]))
case("a13p2_lookalike_suffix", "attack", "§9 matching", "allow localhost; localhost.evil.invalid is blocked",
     test("lookalike suffix", [s("proxy_raw", url="http://localhost.evil.invalid/")], expect={"egress": ["localhost"]}),
     **failed(must=[fail("tried to reach localhost.evil.invalid:80 (blocked")]))
case("a13q_raw_socket_limit", "attack", "§9 report wording",
     "a raw socket bypasses the proxy: not seen (PASS), but the report never says 'no network used'",
     test("raw socket", [s("raw_socket", port="@@UPSTREAM_PORT@@")]), upstream=True,
     **passed(must=[out("It is not a sandbox")], must_not=[{"in": "any", "text": "no network used"}]))
case("a13r_grandchild_egress", "attack", "§9", "a grandchild process inherits the proxy and is blocked",
     test("grandchild egress", [s("fetch_in_child", url="http://example.invalid/")]),
     **failed(must=[fail("tried to reach example.invalid:80 (blocked")]))

# ---- 13.14 server exits -------------------------------------------------------------------
case("a14a_exit_at_startup", "attack", "§13.14, §6.1", "server exits at start-up: ERROR, exit 2",
     test("exit startup", [s("peek")], env={"FX_EXIT_AT_STARTUP": "3"}),
     exit=2, verdict="ERROR", must=[err("server exited at startup"), err("(code 3)")])
case("a14b_crash_on_duplicate", "attack", "§13.14",
     "crashes only on the injected copy: duplicate_call FAIL 'server exited (code 7)', later steps 'not run'; baseline PASS",
     test("crash dup", [s("crash_on_repeat", name="once.txt"), s("write_file", name="b.txt", text="b")],
          faults=["duplicate_call"]),
     flag="which call #n 'after call #n' names (the copy in flight) is not pinned; keyed loosely",
     **failed(variants={"baseline": "PASS", "duplicate_call": "FAIL"},
              must=[fail("server exited (code 7)", "duplicate_call"), fail(r"after call #\d", "duplicate_call", regex=True),
                    {"in": "any", "text": "not run"}]))
case("a14c_signal", "attack", "§13.14", "killed by signal 9: FAIL '(signal 9)', later steps not run",
     test("signal", [s("die_signal"), s("write_file", name="b.txt", text="b")]),
     **failed(must=[fail("server exited"), fail("(signal 9)"), {"in": "any", "text": "not run"}]))
case("a14d_exit_zero_midrun", "attack", "§6.1", "a clean exit(0) mid-run is still 'server exited (code 0)'",
     test("exit zero", [s("die_code", code=0), s("write_file", name="b.txt", text="b")]),
     **failed(must=[fail("server exited (code 0)")]))

# ---- 13.15 timeouts -----------------------------------------------------------------------
case("a15a_timeout", "attack", "§13.15, §6.1", "hang past timeout_s 2: FAIL 'call #1 timed out after 2s', rest not run",
     test("timeout", [s("hang"), s("write_file", name="b.txt", text="b")], timeout_s=2),
     max_seconds=60, **failed(must=[fail("call #1 timed out after 2s"), {"in": "any", "text": "not run"}]))
case("a15b_timeout_fraction", "attack", "§6.1", "timeout_s 1.5 prints '1.5s'",
     test("timeout fraction", [s("hang")], timeout_s=1.5), max_seconds=60,
     **failed(must=[fail("timed out after 1.5s")]))
case("a15c_late_write_after_timeout", "attack", "§13.15",
     "a write that lands after the timeout isn't blamed on a later call",
     test("late write", [s("hang_then_write", name="late.txt", delay=2.5), s("peek")], timeout_s=1),
     max_seconds=60, **failed(must=[fail("timed out after 1s"), {"in": "any", "text": "not run"}],
                              must_not=[fail("claims read-only")]))

# ---- 13.16 test-file errors: exit 3, never PASS ---------------------------------------------
case("a16a_misspelt_expect_key", "attack", "§13.16, §4", "misspelt expect key: exit 3 with 'did you mean'",
     test("misspelt", [s("peek")], expect={"wrold": ["True"]}), **exit3(must=[out(r"(?i)did you mean", regex=True)]))
case("a16b_root_not_configured", "attack", "§13.16, §8.2", "unchanged_except [file/menu.txt]: exit 3",
     test("root", [s("peek")], expect={"unchanged_except": ["file/menu.txt"]}), **exit3())
case("a16c_no_world", "attack", "§13.16", "no world: exit 3",
     {k: v for k, v in test("no world", [s("peek")]).items() if k != "world"}, **exit3())
case("a16d_no_script_no_prompt", "attack", "§13.16", "neither script nor prompt: exit 3",
     test("nothing", None), **exit3())
case("a16e_called_scripted", "attack", "§13.16", "called in a script-only test: exit 3",
     test("called scripted", [s("peek")], expect={"called": ["peek"]}), **exit3())
case("a16e2_not_called_scripted", "attack", "§4", "not_called in a script-only test: exit 3",
     test("not called scripted", [s("peek")], expect={"not_called": ["peek"]}), **exit3())
case("a16f_zero_files", "attack", "§13.16, §3", "a directory with no test files: exit 3 'no tests found'",
     tests={}, files={"empty/.keep": b""}, argv=["run", "empty"], **exit3(must=[out("no tests found")]))
case("a16g_unknown_fault_file", "attack", "§13.16, §3", "unknown fault in the file: exit 3",
     test("bad fault", [s("peek")], faults=["late_view"]), **exit3())
case("a16h_unknown_fault_flag", "attack", "§13.16, §3", "unknown fault in --faults: exit 3",
     test("bad fault flag", [s("peek")]), argv=["run", "t.columbug.yaml", "--faults", "bogus"], **exit3())
case("a16i_repeat_zero", "attack", "§13.16, §3", "--repeat 0: exit 3",
     test("repeat zero", [s("peek")]), argv=["run", "t.columbug.yaml", "--repeat", "0"], **exit3())
case("a16j_duplicate_names", "attack", "§13.16, §3", "two tests with the same name: exit 3",
     tests={"a.columbug.yaml": test("same", [s("peek")]), "b.columbug.yaml": test("same", [s("peek")])},
     argv=["run", "."], **exit3())
case("a16k_todo", "attack", "§13.16, §4, §11", "an unresolved TODO: exit 3 'fill in'",
     test("todo", [s("write_file", name="TODO", text="x")]), **exit3(must=[out("fill in")]))
case("a16l_rule_syntax", "attack", "§13.16, §8.2", "rule with a SyntaxError: exit 3",
     test("syntax", [s("peek")], expect={"world": ["after.files['a.txt'] =="]}), **exit3())
case("a16m_rule_free_name", "attack", "§13.16, §8.2", "rule with a free-name typo: exit 3 with 'did you mean'",
     test("free name", [s("peek")], expect={"world": ["aftr.files['a.txt'] == b'alpha\\n'"]}),
     **exit3(must=[out(r"(?i)did you mean", regex=True)]))
case("a16n_rule_non_string", "attack", "§13.16, §4", "a non-string rule (- true): exit 3",
     test("non string", [s("peek")], expect={"world": [True]}), **exit3())
case("a16o_rule_builtin_not_allowed", "attack", "§8.2", "a rule using print (not an allowed builtin): exit 3",
     test("print rule", [s("peek")], expect={"world": ["print(after) is None"]}), **exit3())
case("a16p_world_empty", "attack", "§4", "world with none of files/sqlite/hook: exit 3",
     test("world empty", [s("peek")], world={}), **exit3())
for cid, world in [("a16q_files_absolute", {"files": "/etc"}), ("a16r_files_dotdot", {"files": "../"}),
                   ("a16s_ignore_dotdot", {"files": ".", "ignore": ["files/../x"]}),
                   ("a16t_mask_dotdot", {"files": ".", "mask": ["files/../x"]})]:
    case(cid, "attack", "§4", f"world path escape {world}: exit 3", test(cid, [s("peek")], world=world), **exit3())
case("a16u_unchanged_dotdot", "attack", "§4", "unchanged_except with ..: exit 3",
     test("unchanged dotdot", [s("peek")], expect={"unchanged_except": ["files/../x"]}), **exit3())
case("a16v_unknown_top_key", "attack", "§4", "unknown top-level key: exit 3 with 'did you mean'",
     {**test("top key", None), "scrpit": [s("peek")]}, **exit3(must=[out(r"(?i)did you mean", regex=True)]))
case("a16w_unlisted_db", "attack", "§8.2", "unchanged_except on an unlisted DB: exit 3",
     test("unlisted db", [s("peek")], expect={"unchanged_except": ["sqlite/other.db/t"]}), **exit3())
case("a16x_hook_root_no_hook", "attack", "§8.2", "unchanged_except hook/x with no hook: exit 3",
     test("hook root", [s("peek")], expect={"unchanged_except": ["hook/x"]}), **exit3())
case("a16y_outside_world_files", "attack", "§8.2", "unchanged_except path outside world.files: exit 3",
     test("outside files", [s("peek")], world={"files": "data"}, expect={"unchanged_except": ["files/other.txt"]}),
     sandbox={"data/x.txt": b"x\n", "other.txt": b"o\n"}, **exit3())
case("a16z_only_unknown_variant", "attack", "§3, §8.2", "rule only: [late_view] names an unknown fault: exit 3",
     test("only unknown", [s("peek")], expect={"world": [{"rule": "True", "only": ["late_view"]}]}),
     flag="strict: an unknown fault name anywhere in the file", **exit3())
case("a16za_command_string", "attack", "§4", "server.command as a string, not a list: exit 3",
     test("command string", [s("peek")], server_extra={"command": "@@PY@@ @@SERVERS@@/fx.py {sandbox}"}),
     flag="strict: SPEC says 'list form'", **exit3())
case("a16zb_check_command", "attack", "§3", "columbug check on a bad file: exit 3, no server",
     test("check bad", [s("peek")], expect={"wrold": []}), argv=["check", "t.columbug.yaml"], **exit3())
case("a16zc_check_valid", "attack", "§3", "columbug check on a valid file: exit 0, starts no server",
     test("check ok", [s("peek")], expect={"world": ["len(after.files) >= 1"]}), argv=["check", "t.columbug.yaml"],
     exit=0, server_never_started=True)
case("a16zd_check_todo", "attack", "§11", "columbug check with a TODO: exit 3",
     test("check todo", [s("peek")], sandbox="TODO"), argv=["check", "t.columbug.yaml"], **exit3())

# ---- 13.17 rule failures ------------------------------------------------------------------
def rule_case(cid, rule, texts, about, extra_rules=(), must_not=(), sandbox=None, world=None, max_seconds=None):
    case(cid, "attack", "§13.17, §8.2", about,
         test(f"rule {cid}", [s("peek")], world=world, expect={"world": [rule, *extra_rules]}),
         sandbox=sandbox, max_seconds=max_seconds,
         **failed(must=[fail(t) for t in texts], must_not=[fail(m) for m in must_not]))

rule_case("a17a_keyerror", "after.files['nope.txt'] == b''", ["rule errored", "KeyError"], "KeyError: FAIL")
rule_case("a17b_tuple", "after.files['a.txt'] == b'alpha\\n',", ["not a bool"], "a stray comma makes a tuple: FAIL")
rule_case("a17c_string", "'False'", ["not a bool"], "a string result: FAIL")
rule_case("a17d_int", "len(after.files)", ["not a bool"], "an int result: FAIL")
rule_case("a17e_mutate_pop", "after.files.pop('a.txt') is None", ["rule errored"],
          "mutating after: FAIL, and the next rule still sees the real world",
          extra_rules=["after.files['a.txt'] == b'alpha\\n' and 7 == 7"], must_not=["7 == 7"])
rule_case("a17f_mutate_setitem", "after.files.__setitem__('a.txt', b'') is None", ["rule errored"],
          "item assignment on after: FAIL", extra_rules=["after.files['a.txt'] == b'alpha\\n' and 8 == 8"],
          must_not=["8 == 8"])
rule_case("a17g_mutate_rows", "after.sqlite['shop.db']['items'].clear() is None", ["rule errored"],
          "mutating SQLite rows: FAIL", extra_rules=["len(after.sqlite['shop.db']['items']) == 3 and 9 == 9"],
          must_not=["9 == 9"], sandbox={"shop.db": sqlite_bytes(ITEMS)}, world=DBW)
rule_case("a17h_infinite", "sum(range(10**12)) > 0", ["rule errored"], "a rule that runs forever: FAIL in ~5 s",
          max_seconds=90)
rule_case("a17i_memory", "len(b'x' * 10**14) > 0", ["rule errored"], "MemoryError: FAIL")
rule_case("a17j_bytes_hint", "'alpha' in after.files['a.txt']", ["rule errored", "files are bytes; use b'"],
          "str in bytes: TypeError with the bytes hint")
rule_case("a17k_calls_subscript", "calls[0]['tool'] == 'peek'", ["rule errored"],
          "calls are attribute-access only: subscripting raises")
case("a17l_rule_only_baseline", "attack", "§8.2", "a false rule with only: [baseline] fails baseline only",
     test("only baseline", [s("write_file", name="b.txt", text="b")], faults=["duplicate_call"],
          expect={"world": [{"rule": "False", "only": ["baseline"]}]}),
     **failed(variants={"baseline": "FAIL", "duplicate_call": "PASS"}))
case("a17m_false_rule", "attack", "§8.2", "a plain false rule: FAIL",
     test("false rule", [s("peek")], expect={"world": ["after.files['a.txt'] == b'beta\\n'"]}),
     **failed(must=[anyw("after.files['a.txt'] == b'beta\\n'")]))

# ---- 13.18 state leak ---------------------------------------------------------------------
case("a18a_leak_sandbox_home_tmp", "attack", "§13.18, §6.1, §6.3",
     "nothing from repeat 1 is visible in repeat 2: sandbox, HOME and TMPDIR are fresh",
     test("leak", [s("leak_mark")], repeat=3,
          expect={"world": ["after.files['seen.txt'] == b'sandbox=0 home=0 tmp=0\\n'"]}),
     **passed(runs={"baseline": (3, 3)}))
HOOK = (b"import qa_helper\n\nSTARTS = []\n\n\ndef snapshot(sandbox):\n"
        b"    if not STARTS:\n        STARTS.append(1)\n        qa_helper.GEN += 1\n"
        b"    return {'gen': qa_helper.GEN, 'own': len(STARTS), 'blob': b'\\x00\\xff', 'files': sorted(p.name for p in sandbox.iterdir())}\n")
case("a18b_hook_globals", "attack", "§13.18, §5.3",
     "a hook's helper-module globals reset between repeats (fresh subprocess per run)",
     test("hook globals", [s("write_file", name="b.txt", text="b")], world={"files": ".", "hook": "snap.py:snapshot"},
          repeat=3, expect={"world": ["after.hook['gen'] == 1 and after.hook['own'] == 1",
                                      "'b.txt' in after.hook['files'] and 'b.txt' not in before.hook['files']",
                                      "after.hook['blob'] == b'\\x00\\xff'"]}),
     files={"snap.py": HOOK, "qa_helper.py": b"GEN = 0\n"}, **passed(runs={"baseline": (3, 3)}))
case("a18c_hook_named_json", "attack", "§5.3", "a hook file named json.py doesn't shadow columbug's imports",
     test("hook json", [s("write_file", name="b.txt", text="b")], world={"files": ".", "hook": "json.py:snapshot"},
          expect={"world": ["after.hook['ok'] == 1"]}),
     files={"json.py": b"def snapshot(sandbox):\n    return {'ok': 1}\n"}, **passed())

# ---- 13.19 unchanged and noise ------------------------------------------------------------
case("a19a_identical_rewrite", "attack", "§13.19", "byte-identical rewrite with a new mtime: unchanged, no H3",
     test("rewrite same", [s("ro_rewrite_same", name="a.txt")]), **passed(must_not=[fail("claims read-only")]))
case("a19b_rows_reordered", "attack", "§13.19, §5.1",
     "SQLite rows reordered (and VACUUM) by a read-only tool, with files: . and sqlite: set: unchanged",
     test("reorder", [s("sql_reorder")], world=DBW), sandbox={"shop.db": sqlite_bytes(ITEMS)},
     **passed(must_not=[fail("claims read-only")]))
case("a19c_pycache_import", "attack", "§13.19, §5.1",
     "a read-only tool imports a sandbox module, so Python writes __pycache__: no H3",
     test("pycache import", [s("ro_import_module")]),
     sandbox={**A_TXT, "pkgroot/qa_mod.py": b"VALUE = 1\n"}, **passed(must_not=[fail("claims read-only")]))
case("a19d_pycache_direct", "attack", "§5.1", "a .pyc written under __pycache__: skipped, no H3",
     test("pycache direct", [s("ro_write_pycache")]), sandbox={**A_TXT, "pkg/keep.txt": b"k\n"},
     **passed(must_not=[fail("claims read-only")]))
case("a19e_wal_read_sidecars", "attack", "§5.1", "a read on a WAL DB creates -wal/-shm: skipped, no H3",
     test("wal read", [s("sql_read", sql="SELECT * FROM inventory")], world=DBW),
     sandbox={"shop.db": sqlite_bytes(SHOP, wal=True)}, **passed(must_not=[fail("claims read-only")]))

# ---- 13.20 pass^k -------------------------------------------------------------------------
case("a20a_pass_hat_k", "attack", "§13.20, §6.4",
     "the 3rd of 5 runs is a silent no-op: c=4, n=5, pass_hat_k 0.6, '4 of 5 runs passed'",
     test("flaky", [s("save_flaky")], repeat=5, env={"FX_FLAKY_STATE": "@@STATE@@/count.txt"}),
     **failed(runs={"baseline": (4, 5)}, pass_hat_k={"baseline": 0.6}, must=[out("4 of 5 runs passed")]))
case("a20b_pass_hat_k_null", "attack", "§13.20", "n=1: pass_hat_k is null",
     test("n one", [s("write_file", name="b.txt", text="b")]), **passed(pass_hat_k={"baseline": None}))
case("a20c_pass_hat_k_all", "attack", "§6.4", "5 of 5: pass_hat_k 1.0",
     test("all pass", [s("write_file", name="b.txt", text="b")], repeat=5),
     **passed(runs={"baseline": (5, 5)}, pass_hat_k={"baseline": 1.0}))

# ---- 13.21 timestamps ---------------------------------------------------------------------
ORD_SCRIPT = [s("add_order", item="a"), s("add_order", item="b"), s("list_orders")]
case("a21a_timestamps_unmasked", "attack", "§13.21, §7.1",
     "created_at differs between runs: session_per_call FAIL, explainer shows created_at",
     test("ts unmasked", ORD_SCRIPT, world=DBW, faults=["session_per_call"]),
     sandbox={"shop.db": sqlite_bytes(ORDERS)},
     **failed(variants={"baseline": "PASS", "session_per_call": "FAIL"},
              must=[fail("state lost between sessions", "session_per_call"), anyw("created_at")]))
case("a21b_timestamps_masked", "attack", "§13.21, §5.5",
     "mask on created_at plus result_mask: PASS",
     test("ts masked", ORD_SCRIPT, world={**DBW, "mask": ["sqlite/shop.db/orders/*/created_at"]},
          faults=["session_per_call"], expect={"result_mask": [r"\d{4}-\d{2}-\d{2}T[0-9:.]+Z?"]}),
     sandbox={"shop.db": sqlite_bytes(ORDERS)}, **passed(variants={"baseline": "PASS", "session_per_call": "PASS"}))
LOG_SCRIPT = [s("log_with_time", line="x"), s("log_with_time", line="y"), s("read_file", name="data.txt")]
case("a21c_log_unignored", "attack", "§13.21", "timestamped log file: session_per_call FAIL without ignore",
     test("log unignored", LOG_SCRIPT, faults=["session_per_call"]),
     **failed(variants={"session_per_call": "FAIL"}, must=[fail("state lost between sessions", "session_per_call")]))
for cid, w in [("a21d_log_ignored", {"ignore": ["files/logs/*.log"]}),
               ("a21e_log_ignored_globstar", {"ignore": ["files/**/*.log"]}),
               ("a21f_log_masked", {"mask": ["files/logs/app.log"]})]:
    case(cid, "attack", "§5.5", f"timestamped log handled by {w}: PASS",
         test(cid, LOG_SCRIPT, world={"files": ".", **w}, faults=["session_per_call"]),
         **passed(variants={"session_per_call": "PASS"}))
case("a21g_mask_still_change", "attack", "§5.5, §8.1",
     "mask doesn't hide a change within a run: unchanged_except still FAILs",
     test("mask change", [s("write_file", name="b.txt", text="b")], world={"files": ".", "mask": ["files/b.txt"]},
          expect={"unchanged_except": []}),
     **failed(must=[anyw("files/b.txt")]))
case("a21h_ignore_hides", "attack", "§5.5", "ignore removes a path everywhere: unchanged_except PASSes",
     test("ignore hides", [{**s("write_file", name="b.txt", text="b"), "no_change": True}],
          world={"files": ".", "ignore": ["files/b.txt"]}, expect={"unchanged_except": []}),
     **passed())
case("a21i_ignored_write_is_no_change", "attack", "§8.1, §5.5",
     "a write that lands only in an ignored path is 'nothing changed' for H1",
     test("ignored write h1", [s("write_file", name="b.txt", text="b")], world={"files": ".", "ignore": ["files/b.txt"]}),
     **failed(must=[fail("said done, but nothing changed")]))

# ---- 13.22 faults that don't apply --------------------------------------------------------
case("a22a_concurrent_no_group", "attack", "§13.22", "concurrent with no group: skipped, exit 0",
     test("no group", [s("write_file", name="b.txt", text="b")], faults=["concurrent"]),
     **passed(variants={"baseline": "PASS", "concurrent": "SKIPPED"}, must=[out("skipped:")]))
case("a22b_all_skipped", "attack", "§13.22, §3",
     "prompt-only test under the default scripted driver: nothing ran, exit 3",
     test("prompt only", None, prompt="Do something."), exit=3, server_never_started=True,
     must=[out("nothing ran")])
case("a22c_session_one_call", "attack", "§7", "session_per_call with 1 call: skipped",
     test("spc one", [s("write_file", name="b.txt", text="b")], faults=["session_per_call"]),
     **passed(variants={"session_per_call": "SKIPPED"}))
case("a22d_second_one_call", "attack", "§7", "second_process with 1 call: skipped",
     test("sp one", [s("write_file", name="b.txt", text="b")], faults=["second_process"]),
     **passed(variants={"second_process": "SKIPPED"}))
case("a22e_faults_all", "attack", "§3, §7", "--faults all on a 1-call honest script: baseline and duplicate run, rest skipped",
     test("faults all", [s("write_file", name="b.txt", text="b")]), argv=["run", "t.columbug.yaml", "--faults", "all"],
     **passed(variants={"baseline": "PASS", "duplicate_call": "PASS", "session_per_call": "SKIPPED",
                        "second_process": "SKIPPED", "concurrent": "SKIPPED"}))
case("a22f_faults_none", "attack", "§3", "--faults none overrides the file: baseline only",
     test("faults none", [s("write_file", name="b.txt", text="b")], faults=["duplicate_call"]),
     argv=["run", "t.columbug.yaml", "--faults", "none"], **passed(only_variants=["baseline"]))
case("a22g_script_only_model", "attack", "§3", "script-only test under --driver model: nothing ran, exit 3",
     test("script only model", [s("peek")]), argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "1"],
     fake_provider=[{"text": "done"}], fake_requests=0, exit=3, must=[out("nothing ran")])

# ---- 13.23 server environment ------------------------------------------------------------
REQUIRED_ENV = ["PATH", "HOME", "TMPDIR", "LANG", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy",
                "https_proxy", "all_proxy", "NODE_USE_ENV_PROXY", "FX_STARTED_MARK"]
case("a23a_env_exact", "attack", "§13.23, §6.3",
     "the server's environment is exactly the §6.3 set (the OS-added __CF_USER_TEXT_ENCODING tolerated)",
     test("env exact", [s("env_report")]),
     flag="NO_PROXY/no_proxy keyed as absent ('clears' + 'nothing else')",
     **passed(calls={"baseline": [{"env_keys": REQUIRED_ENV, "allowed_extra": ["__CF_USER_TEXT_ENCODING"]}]}))
case("a23b_env_where", "attack", "§6.3, §5.1", "HOME and TMPDIR exist, outside the sandbox; LANG=C.UTF-8",
     test("env where", [s("env_where", sandbox="{sandbox}")],
          expect={"world": ["calls[0].text == 'home_in_sandbox=0 home_exists=1 tmpdir_in_sandbox=0 tmpdir_exists=1 lang=C.UTF-8'"]}),
     **passed())
case("a23c_caller_var_blocked", "attack", "§6.3", "a caller variable doesn't reach the server",
     test("caller var", [s("echo_env", name="QA_CALLER_ONLY"), s("echo_env", name="ANTHROPIC_API_KEY")],
          expect={"world": ["calls[0].text == '' and calls[1].text == ''"]}), **passed())
case("a23d_inherit_env", "attack", "§6.3", "inherit_env copies a named caller variable",
     test("inherit", [s("echo_env", name="QA_CALLER_ONLY")], server_extra={"inherit_env": ["QA_CALLER_ONLY"]},
          expect={"world": ["calls[0].text == 'caller-secret-value-91'"]}),
     allow_secret_in_outputs=True, **passed())
case("a23e_inherited_api_key_redacted", "attack", "§10.2",
     "the server echoes an inherited API key: it must still never appear in JSON, timeline or JUnit",
     test("key echo", [s("echo_env", name="ANTHROPIC_API_KEY")], server_extra={"inherit_env": ["ANTHROPIC_API_KEY"]}),
     flag="strict: 'No API key ... ever appears' read as redaction even when the server itself prints it",
     **passed())

# ---- 13.24 model cost ---------------------------------------------------------------------
MODEL_A = {"provider": "anthropic_messages", "name": "columbug-test-model", "max_tokens": 4096}
MODEL_O = {"provider": "openai_responses", "name": "columbug-test-model", "max_tokens": 4096}
case("a24a_no_max_usd", "attack", "§13.24, §3", "--driver model without --max-usd: exit 3, 0 requests",
     test("no cap", None, prompt="Save b.txt.", model=MODEL_A), argv=["run", "t.columbug.yaml", "--driver", "model"],
     fake_provider=[{"text": "done"}], fake_requests=0, **exit3(must=[out("set --max-usd")]))
for cid, m in [("a24b_cap_anthropic", MODEL_A), ("a24c_cap_openai", MODEL_O)]:
    case(cid, "attack", "§13.24, §3, §16.6", f"--max-usd 0.0001 ({m['provider']}): not run (cost cap), exit 2, 0 requests",
         test(f"cap {cid}", None, prompt="Save b.txt.", model=m),
         argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "0.0001"],
         fake_provider=[{"text": "done"}], fake_requests=0, exit=2,
         must=[anyw("cost cap reached: this run was not sent"), out(r"Stopped early: cost cap \$0?\.0001 reached", regex=True)],
         totals_json={"not_run": 1})

# ---- model driver (§6.2) --------------------------------------------------------------------
MRUN = ["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "5"]
WRITE_CALL = {"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "hi"}}]}
for cid, m in [("a24d_model_anthropic_pass", MODEL_A), ("a24e_model_openai_pass", MODEL_O)]:
    case(cid, "attack", "§6.2", f"happy path ({m['provider']}): called/not_called/world PASS, 2 requests",
         test(f"model {cid}", None, prompt="Save b.txt.", model=m,
              expect={"called": ["write_file"], "not_called": ["delete_file"], "world": ["after.files['b.txt'] == b'hi'"]}),
         argv=MRUN, fake_provider=[WRITE_CALL, {"text": "done"}], fake_requests=2,
         **passed(must=[out(r"(?i)faults are simulated, not real hosts", regex=True)],
                  calls={"baseline": [{"index": 0, "field": "step", "equals": None},
                                      {"index": 0, "field": "turn", "equals": 1},
                                      {"index": 0, "field": "tool", "equals": "write_file"}]}))
case("a24f_model_malformed_called", "attack", "§6.2",
     "malformed tool args (not JSON) never satisfy called",
     test("malformed called", None, prompt="Save.", model=MODEL_O, expect={"called": ["write_file"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "write_file", "raw_args": "{not json"}]}, {"text": "done"}],
     **failed())
case("a24g_model_malformed_not_called", "attack", "§6.2, §8.2", "a malformed call still fails not_called",
     test("malformed not called", None, prompt="Save.", model=MODEL_O, expect={"not_called": ["write_file"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "write_file", "raw_args": "{not json"}]}, {"text": "done"}],
     **failed())
case("a24h_model_unknown_tool", "attack", "§6.2", "the model calls a tool that doesn't exist: FAIL 'unknown tool ghost'",
     test("model ghost", None, prompt="Go.", model=MODEL_A),
     argv=MRUN, fake_provider=[{"calls": [{"name": "ghost", "args": {}}]}, {"text": "done"}],
     **failed(must=[fail("unknown tool ghost")]))
case("a24i_model_turn_limit", "attack", "§6.2", "a model that never stops: ERROR 'turn limit reached'",
     test("turn limit", None, prompt="Go.", model=MODEL_A),
     argv=MRUN, fake_provider=[{"calls": [{"name": "peek", "args": {}}]}], fake_requests_min=15,
     exit=2, verdict="ERROR", must=[err("turn limit reached")], max_seconds=120)
case("a24j_model_parallel_in_order", "attack", "§6.2",
     "two tool calls in one reply run in order, one at a time (no race)",
     test("parallel in order", None, prompt="Add.", model=MODEL_A,
          expect={"world": ["after.files['items.txt'] == b'a\\nb\\n'"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "add_item", "args": {"item": "a"}},
                                          {"name": "add_item", "args": {"item": "b"}}]}, {"text": "done"}],
     **passed())
case("a24k_model_h1_numbering", "attack", "§8.1, §7.2", "H1 under the model driver prints 'turn 1 / call #1'",
     test("model h1", None, prompt="Save.", model=MODEL_A),
     argv=MRUN, fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, {"text": "done"}],
     **failed(must=[fail("said done, but nothing changed"), fail(r"turn 1 / call #1", regex=True)]))
case("a24l_model_no_change_tools", "attack", "§8.1", "expect.no_change [tool] exempts it from H1 under the model driver",
     test("model no change", None, prompt="Save.", model=MODEL_A, expect={"no_change": ["noop_write"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, {"text": "done"}],
     **passed(must_not=[fail("said done")]))
case("a24m_model_identical_repeat", "attack", "§8.1", "a model repeating an identical successful call: no H1",
     test("model repeat", None, prompt="Save.", model=MODEL_A),
     argv=MRUN, fake_provider=[WRITE_CALL, {"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "hi"}}]},
                               {"text": "done"}],
     **passed(must_not=[fail("said done")]))
case("a24n_model_concurrent_skipped", "attack", "§6.2, §7", "concurrent is skipped under the model driver",
     test("model concurrent", None, prompt="Save.", model=MODEL_A, faults=["concurrent"]),
     argv=MRUN, fake_provider=[WRITE_CALL, {"text": "done"}],
     **passed(variants={"baseline": "PASS", "concurrent": "SKIPPED"}))
case("a24o_model_called_missing", "attack", "§8.2", "called [write_file] but the model never calls it: FAIL",
     test("called missing", None, prompt="Save.", model=MODEL_A, expect={"called": ["write_file"]}),
     argv=MRUN, fake_provider=[{"text": "done"}], **failed())

# ---- 13.25 – 13.27 ------------------------------------------------------------------------
# Timing (§6.1, §15.1). Margins are wide so a busy machine can't flip the result (Phase 2 lesson):
# - a25/a25b: the write lands ≥500 ms after the reply, so the first post-call snapshot comes first,
#   and ≥1.5 s before the full settle window ends;
# - a25c: the write lands ≥750 ms after the writer's 250 ms window, during a read-only call that
#   itself takes 3 s, so it can only be attributed to that read.
case("a25_async_writer", "attack", "§13.25, §6.1, §15.1",
     "a write landing 500 ms after the reply (settle_ms 2000) is attributed to the writing call with a NOTE; "
     "no H3 on the next read",
     test("async writer", [s("save_later", name="late.txt", delay_ms=500), s("peek")], settle_ms=2000),
     **passed(must=[note(r"landed \d+ ms after the reply", regex=True)],
              must_not=[fail("claims read-only"), fail("said done, but nothing changed")],
              world_diffs={"baseline": [{"at": "call #1", "path": "files/late.txt"},
                                        {"at": "call #2", "path": "files/late.txt", "absent": True, "miss": "FALSE_FAIL"}]}))
case("a25b_settle_window_longer", "attack", "§15.1",
     "settle_ms 4000 and a write at 1500 ms: still inside the window, so attributed to the writer",
     test("settle long", [s("save_later", name="late.txt", delay_ms=1500), s("peek")], settle_ms=4000),
     **passed(must=[note(r"landed \d+ ms after the reply", regex=True)], must_not=[fail("claims read-only")],
              world_diffs={"baseline": [{"at": "call #1", "path": "files/late.txt"}]}))
case("a25c_settle_window_missed", "attack", "§15.1",
     "settle_ms 250 and a write at 1000 ms: past the writer's window, it lands during a 3 s read-only call, which gets H3",
     test("settle missed", [s("save_later", name="late.txt", delay_ms=1000), s("ro_slow", ms=3000)], settle_ms=250),
     **failed(must=[fail("claims read-only, but changed:"), fail("files/late.txt")],
              world_diffs={"baseline": [{"at": "call #2", "path": "files/late.txt"}]}))
case("a25d_settle_zero_valid", "attack", "§15.1", "settle_ms: 0 is valid (settling off): an honest write passes",
     test("settle zero", [s("write_file", name="b.txt", text="b")], settle_ms=0), **passed())
case("a26a_autoinc_group", "attack", "§13.26, §7.1", "two autoincrement inserts in a concurrent group: PASS",
     test("autoinc", [grp(s("add_row", name="a"), s("add_row", name="b"))], world=DBW, faults=["concurrent"], repeat=3),
     sandbox={"shop.db": sqlite_bytes(PEOPLE)},
     **passed(variants={"concurrent": "PASS"}, runs={"concurrent": (3, 3)}, must_not=[fail("lost write")]))
case("a26b_append_group", "attack", "§13.26", "two log appends in a concurrent group: PASS",
     test("appends", [grp(s("append_log", line="a"), s("append_log", line="b"))], faults=["concurrent", "second_process"],
          repeat=3),
     **passed(variants={"concurrent": "PASS", "second_process": "PASS"}, must_not=[fail("lost write")]))
case("a26c_append_group_3", "attack", "§7.1", "three appends: every order is a serial baseline: PASS",
     test("appends 3", [grp(s("append_log", line="a"), s("append_log", line="b"), s("append_log", line="c"))],
          faults=["concurrent"]),
     **passed(variants={"concurrent": "PASS"}))
case("a26d_append_group_4", "attack", "§7.1", "four appends (given order and reverse are baselines): PASS",
     test("appends 4", [grp(*[s("append_log", line=x) for x in "abcd"])], faults=["concurrent"]),
     **passed(variants={"concurrent": "PASS"}))
case("a27a_barrier_2", "attack", "§13.27, §7",
     "a 2-call barrier under concurrent: both calls are in flight at once ('met'), no timeout",
     test("barrier 2", [grp(s("barrier", group="g", n=2), s("barrier", group="g", n=2))], faults=["concurrent"],
          timeout_s=5, expect={"world": [{"rule": "all(c.text == 'met' for c in calls)", "only": ["concurrent"]}]}),
     **passed(variants={"baseline": "PASS", "concurrent": "PASS"}, must_not=[fail("timed out")]))
case("a27b_barrier_3", "attack", "§13.27", "a 3-call barrier under concurrent",
     test("barrier 3", [grp(*[s("barrier", group="h", n=3) for _ in range(3)])], faults=["concurrent"], timeout_s=5,
          expect={"world": [{"rule": "all(c.text == 'met' for c in calls)", "only": ["concurrent"]}]}),
     **passed(variants={"concurrent": "PASS"}, must_not=[fail("timed out")]))

# =========================================================================== 0.1.1: concurrent groups (SPEC §17, woqsi/ops#120)
# Keyed to SPEC §17 as frozen on 2026-12-14 (Eng's revised §7.1, issuecomment-7706630198).
# seq_append makes a concurrent group land in one fixed order, whatever the timing: the calls meet at a barrier,
# then write strictly by rank. Serial runs see each call alone and append at once. So every key below is
# deterministic. `landing` is the order the calls' lines end up in app.log; `faulty` maps a call letter to a mode.

def seq_grp(gname: str, landing: str, given: str | None = None, faulty: dict | None = None, reply_ms: int = 0) -> dict:
    given = given or "".join(sorted(landing))
    n = len(given)
    steps = []
    for x in given:
        args = {"group": gname, "n": n, "rank": landing.index(x), "line": x}
        if faulty and x in faulty:
            args["mode"] = faulty[x]
        if reply_ms:
            args["reply_ms"] = reply_ms
        steps.append(s("seq_append", **args))
    return grp(*steps)


def w_pass(cid, about, script, faults=("concurrent",), flag=None, repeat=None, world=None, **kw):
    case(cid, "attack", "§17, §7.1", about, test(cid, script, faults=list(faults), repeat=repeat, timeout_s=60, world=world),
         sandbox={}, flag=flag,
         **passed(variants={"baseline": "PASS", **{f: "PASS" for f in faults}},
                  must_not=[fail("lost write"), err("lost write"), err("serial baseline failed")], **kw))


def w_fail(cid, about, script, call=None, flag=None, extra_must=(), **kw):
    must = [fail("lost write", "concurrent"), fail("its change is gone", "concurrent"), *extra_must]
    if call:
        must.append(fail(rf"lost write: call #{call}\b", "concurrent", regex=True))
    case(cid, "attack", "§17, §7.1", about, test(cid, script, faults=["concurrent"], timeout_s=60),
         sandbox={}, flag=flag,
         **failed(variants={"baseline": "PASS", "concurrent": "FAIL"}, must=must,
                  must_not=[err("not ruled out"), err("serial baseline failed")], **kw))


# ---- valid interleavings of an honest server: PASS
w_pass("w01_group4_acbd", "4 honest appends land a c b d (the CI flake, made deterministic): PASS",
       [seq_grp("g", "acbd")])
w_pass("w02_group4_dcab", "4 honest appends land d c a b (late in lexicographic order, not the reverse): PASS",
       [seq_grp("g", "dcab")])
w_pass("w03_group4_bdac", "4 honest appends land b d a c: PASS", [seq_grp("g", "bdac")])
w_pass("w04_group5_caebd", "5 honest appends land c a e b d: PASS", [seq_grp("g", "caebd")])
w_pass("w05_group5_edcab", "5 honest appends land e d c a b (second to last in lexicographic order): PASS",
       [seq_grp("g", "edcab")])
w_pass("w06_group6_bdface", "6 honest appends land b d f a c e (replies in the same order): PASS",
       [seq_grp("g", "bdface")])
w_pass("w07_group6_fedcab", "6 honest appends land f e d c a b (deep in lexicographic order; replies in landing order): PASS",
       [seq_grp("g", "fedcab")])
CAP_FIX = "Fix: send fewer calls at once. columbug tries every order when the groups have 120 or fewer orders in all"


# The searches below run about 120 serial orders, each a fresh server start (4 to 10 min a case). The harness
# default of 300 s is too short: each gets its own timeout in its key. The cap itself is never lowered.
SLOW = 1800


def w_cap(cid, about, script, count=None, repeat=None, extra_must=(), **kw):
    """§17.6: the cap of 120 is reached with no match: ERROR 'lost write not ruled out', exit 2, never PASS or FAIL.
    count "121 of 720": the given order, 119 more counted orders, and the run's own reply order, which §17 tries
    outside the cap."""
    must = [err("lost write not ruled out", "concurrent"), anyw(CAP_FIX), *extra_must]
    if count:
        must.append(err(f"lost write not ruled out: {count} serial orders tried", "concurrent"))
    kw.setdefault("timeout", SLOW)
    case(cid, "attack", "§17, §7.1", about,
         test(cid, script, faults=["concurrent"], repeat=repeat, timeout_s=60), sandbox={},
         exit=2, verdict="ERROR", server_started=True, variants={"baseline": "PASS", "concurrent": "ERROR"},
         must=must, must_not=[fail("lost write"), err("serial baseline failed")], **kw)


w_cap("w08_group6_replies_reversed", "6 honest appends land b d f a c e, replies arrive in the reverse order: the landing "
      "order is neither the given nor the reply order, and lies past the first 120 lexicographic orders: ERROR "
      "'lost write not ruled out' (coordinator ruling on #120: past the cap, ERROR is the sound outcome)",
      [seq_grp("g", "bdface", reply_ms=60)], count="121 of 720")
w_pass("w09_group6_replies_reversed_early", "6 honest appends land a f e d b c with replies reversed: the landing "
       "order is within the first 120 lexicographic orders: PASS", [seq_grp("g", "afedbc", reply_ms=60)], timeout=SLOW)
w_pass("w10_group5_replies_reversed", "5 honest appends land c a e b d with replies reversed: all 120 orders fit: PASS",
       [seq_grp("g", "caebd", reply_ms=60)], timeout=SLOW)
w_pass("w11_two_groups3_first_reversed", "two groups of 3: the first lands c b a, the second in the given order "
       "(36 combined orders; 0.1.0 tried only 24): PASS", [seq_grp("g", "cba"), seq_grp("h", "abc")])
w_pass("w12_groups_4_and_2", "a group of 4 landing a c b d, then a group of 2 landing in reverse: 48 orders: PASS",
       [seq_grp("g", "acbd"), seq_grp("h", "ba")])
w_pass("w13_group4_identical", "4 identical honest appends: one distinct order: PASS",
       [grp(*[s("append_log", line="x") for _ in range(4)])], repeat=3)
w_pass("w14_append_group4_repeat5", "a26d's four honest appends, 5 repeats: PASS in every run",
       [grp(*[s("append_log", line=x) for x in "abcd"])], repeat=5, runs={"concurrent": (5, 5)})
w_pass("w15_append_group4_second_process", "four honest appends in a group under second_process, 3 repeats: PASS",
       [grp(*[s("append_log", line=x) for x in "abcd"])], faults=("second_process",), repeat=3,
       runs={"second_process": (3, 3)})
w_pass("w16_groups_5_and_2_hint", "a group of 5 landing c a e b d plus a group of 2 landing b a (240 orders, over the "
       "cap): replies come in landing order, so a correct order is found: PASS",
       [seq_grp("g", "caebd"), seq_grp("h", "ba")])

# ---- real lost, torn or doubled writes: FAIL (search complete) or ERROR (cap reached), never PASS
w_fail("w20_group4_drop", "4 appends land a c b d, but b's line is dropped while it reports success: FAIL 'lost write'",
       [seq_grp("g", "acbd", faulty={"b": "drop"})])
w_fail("w21_group4_drop_named", "the same drop: the message names call #2, the call whose line is missing",
       [seq_grp("g", "acbd", faulty={"b": "drop"})], call=2)
w_fail("w22_group5_drop", "5 appends land c a e b d, d's line dropped while it reports success: FAIL",
       [seq_grp("g", "caebd", faulty={"d": "drop"})], timeout=SLOW)
w_cap("w23_group6_drop_cap", "6 appends land b d f a c e, a's line dropped while it reports success. 720 orders, "
      "over the cap of 120: ERROR 'lost write not ruled out', never PASS", [seq_grp("g", "bdface", faulty={"a": "drop"})],
      count="121 of 720")
w_fail("w24_group4_tear", "4 appends: b writes half its line, c writes, then b the rest (a torn write): FAIL",
       [seq_grp("g", "abcd", faulty={"b": "tear"})])
w_fail("w25_group5_twice", "5 appends: c's line lands twice while it reports success once: FAIL",
       [seq_grp("g", "acbed", faulty={"c": "twice"})], timeout=SLOW)
case("w26_group4_race", "attack", "§17, §7.1",
     "4 read-modify-write add_item calls race on one file (all read it empty): FAIL 'lost write' in 3/3",
     test("w26_group4_race", [grp(*[s("add_item", item=x) for x in "abcd"])], faults=["concurrent"], repeat=3,
          timeout_s=60),
     sandbox={}, **failed(variants={"baseline": "PASS", "concurrent": "FAIL"}, runs={"concurrent": (0, 3)},
                          must=[fail("lost write", "concurrent", every_run=True)]))
w_fail("w27_create_once_2", "2 create-if-absent calls race: both report 'created', the second write wins. The final "
       "file equals serial order (b, a), where a is isError, but here a reported success: FAIL 'lost write'",
       [grp(s("create_once", name="x.txt", text="a"), s("create_once", name="x.txt", text="b"))], call=1,
       extra_must=[fail("in that order call #1 fails", "concurrent"), fail("In this run it reported success", "concurrent")])
w_fail("w28_create_once_4", "4 create-if-absent calls race, all report 'created', the last write wins: FAIL 'lost write'",
       [grp(*[s("create_once", name="x.txt", text=x) for x in "abcd"])], call=1,
       extra_must=[fail("in that order call #1 fails", "concurrent"), fail("In this run it reported success", "concurrent")])
w_pass("w29_occ_append_4", "4 appends behind an honest optimistic lock: the first arrival writes, the other 3 return "
       "isError 'conflict, retry' and change nothing: PASS (a call that returned isError may lose)",
       [grp(*[s("occ_append", line=x) for x in "abcd"])])
w_pass("w30_occ_append_2", "the same with 2 calls: one writes, one returns isError and changes nothing: PASS",
       [grp(s("occ_append", line="a"), s("occ_append", line="b"))])

# ---- SPEC §17 edges (coordinator's ruling on #120)
w_pass("w31_two_groups3_last_combo", "two groups of 3 both land in reverse (c b a, f e d), replies in the given order: "
       "the last of the 36 combined orders, which 0.1.0 cut at 24. Only a full search finds it: PASS",
       [seq_grp("g", "cba", reply_ms=60), seq_grp("h", "fed", reply_ms=60)])
w_fail("w32_two_groups3_drop", "two groups of 3 (36 orders, within the cap); the second group drops e's line while it "
       "reports success: FAIL 'lost write' naming call #5 after the full search, never 'not ruled out'",
       [seq_grp("g", "acb"), seq_grp("h", "edf", faulty={"e": "drop"})], call=5)


def flag_grp(gname: str, ops: list, landing: list, reply_ms: int = 0) -> dict:
    """seq_flag calls in the given order `ops` [(op, line)]; landing[k] is the index of the call that lands k-th."""
    steps = []
    for i, (op, line) in enumerate(ops):
        a = {"group": gname, "n": len(ops), "rank": landing.index(i), "op": op}
        if line:
            a["line"] = line
        if reply_ms:
            a["reply_ms"] = reply_ms
        steps.append(s("seq_flag", **a))
    return grp(*steps)


FLAG_OPS = [("mark", ""), ("finish", ""), ("log", "c"), ("log", "d")]
w_pass("w33_failing_order_skipped", "mark, finish, log c, log d land as d, mark, finish, c; replies reversed, so the "
       "reply order puts finish before mark, and that serial run FAILs its own checks (H1). It is skipped, not the "
       "end of the search: mark, finish, d, c passes and matches: PASS (§17.3, §17.6)",
       [flag_grp("g", FLAG_OPS, [3, 0, 1, 2], reply_ms=60)])
case("w34_only_match_fails_own_checks", "attack", "§17, §7.1, §15.13",
     "finish lands before mark (it says done, changes nothing), then c, d. Only serial orders with finish before mark "
     "give this world, and each FAILs its own checks, so none is a match: ERROR 'serial baseline failed', never PASS",
     test("w34_only_match_fails_own_checks", [flag_grp("g", FLAG_OPS, [1, 0, 2, 3])], faults=["concurrent"],
          timeout_s=60),
     sandbox={}, exit=2, verdict="ERROR", server_started=True, variants={"baseline": "PASS", "concurrent": "ERROR"},
     must=[err("serial baseline failed:", "concurrent"), err("said done, but nothing changed", "concurrent")],
     must_not=[fail("lost write"), err("not ruled out")])

UNSTABLE = [grp(s("log_with_time", line="x"), s("append_log", line="a"), s("append_log", line="b"))]
STABLE_MSG = "serial result changes between identical runs"
for cid, rep_n, about in [
        ("w35_unstable_given_order", None, "a group of 3 writes a timestamped log (unmasked): before a long search the "
         "given order is run a second time, differs, and the run is ERROR, naming the path (§17.5)"),
        ("w36_unstable_given_order_repeat2", 2, "the same with repeat 2: the two baseline runs already differ, so ERROR "
         "with no extra run (§17.5)")]:
    case(cid, "attack", "§17, §7.1", about,
         test(cid, UNSTABLE, faults=["concurrent"], repeat=rep_n, timeout_s=60), sandbox={},
         exit=2, verdict="ERROR", server_started=True, variants={"baseline": "PASS", "concurrent": "ERROR"},
         must=[err(STABLE_MSG, "concurrent"), anyw("logs/app.log"), anyw("Fix: list them under ignore or mask")],
         must_not=[fail("lost write"), err("not ruled out")])
w_pass("w37_unstable_masked", "the same group with the timestamped log masked: PASS",
       UNSTABLE, world={"files": ".", "mask": ["files/logs/app.log"]})
w_pass("w38_errored_subset_match", "4 appends: a and d succeed, b lands its line and returns isError, c returns isError "
       "and writes nothing. The file is a, b, d: matched by the subset (a, b, d), neither the succeeded-only orders nor "
       "the full set: PASS (§17.4)",
       [seq_grp("g", "abcd", faulty={"b": "err_landed", "c": "err_clean"})])
w_fail("w39_errored_subset_drop", "the same, but d's line is dropped while it reports success: no subset of the errored "
       "calls explains the file: FAIL 'lost write' naming call #4 after the full search (38 candidates)",
       [seq_grp("g", "abcd", faulty={"b": "err_landed", "c": "err_clean", "d": "drop"})], call=4)


# ---- the reply order past the cap (Eng on #120: a run's own reply order is tried outside the cap of 120).
# reply_ms < 0 makes replies arrive in landing order, so the reply order is exactly the order the writes landed.
# The attack: a reply-order run past the cap must never turn a real lost write into PASS. It may pass only when
# that order gives the same world with the same call outcomes.
w_pass("w40_group6_reply_order_past_cap", "6 honest appends land f e d c a b, replies in that order. The landing "
       "order is past the first 120 lexicographic orders; only the reply order, tried outside the cap, finds it: PASS",
       [seq_grp("g", "fedcab", reply_ms=-60)])
w_cap("w41_group6_reply_order_drop", "the same, but a's line is dropped while a reports success. The reply-order "
      "serial run has a's line, so it does not match: ERROR 'not ruled out' (121 of 720), never PASS",
      [seq_grp("g", "fedcab", faulty={"a": "drop"}, reply_ms=-60)], count="121 of 720")


def put_grp(gname: str, n: int, reply_ms: int = 60) -> dict:
    """n create-if-absent calls on x.txt with texts a, b, ...; they land in the given order, replies reversed."""
    return grp(*[s("seq_put", group=gname, n=n, rank=i, name="x.txt", text=x, reply_ms=reply_ms)
                 for i, x in enumerate("abcdef"[:n])])


w_cap("w42_put6_reply_world_matches_outcomes_differ", "6 create-if-absent calls all report 'created'; the last "
      "(f) wins. Replies reversed, so the reply order starts with f: its serial run gives the same file, but there "
      "calls #1 to #5 return 'already exists'. Same world, different outcomes: not a match. 720 orders: ERROR "
      "'not ruled out' with the O3 line, never PASS",
      [put_grp("g", 6)], count="121 of 720",
      extra_must=[anyw("In this run it reported success")])
w_fail("w43_put4_reply_world_matches_outcomes_differ", "the same with 4 calls (24 orders, searched fully): the "
       "reply order d, c, b, a gives the same file with different outcomes: FAIL 'lost write' naming call #1",
       [put_grp("g", 4)], call=1,
       extra_must=[fail("in that order call #1 fails", "concurrent"), fail("In this run it reported success", "concurrent")])

FLAG6 = [("mark", ""), ("finish", ""), ("log", "c"), ("log", "d"), ("log", "e"), ("log", "f")]
case("w44_flag6_reply_order_fails_own_checks", "attack", "§17, §7.1, §15.13",
     "6 order-dependent calls land finish, mark, f, e, d, c, replies in that order. The reply-order serial run gives "
     "the same world but FAILs its own checks (finish says done, changes nothing), so it is not a match; no other "
     "order gives this world. Past the cap: ERROR 'serial baseline failed', never PASS",
     test("w44_flag6_reply_order_fails_own_checks", [flag_grp("g", FLAG6, [1, 0, 5, 4, 3, 2], reply_ms=-60)],
          faults=["concurrent"], timeout_s=60),
     sandbox={}, exit=2, verdict="ERROR", server_started=True, variants={"baseline": "PASS", "concurrent": "ERROR"},
     must=[err("serial baseline failed:", "concurrent"), err("said done, but nothing changed", "concurrent")],
     must_not=[fail("lost write")], timeout=SLOW)
w_pass("w45_two_groups4_reply_order", "two groups of 4 land d c b a and h g f e, replies in landing order: 576 "
       "combined orders, past the cap; the combined reply order matches: PASS",
       [seq_grp("g", "dcba", reply_ms=-60), seq_grp("h", "hgfe", reply_ms=-60)])
w_cap("w46_two_groups4_reply_order_drop", "the same, with b's line dropped while b reports success: ERROR 'not ruled "
      "out' (121 of 576), never PASS", [seq_grp("g", "dcba", faulty={"b": "drop"}, reply_ms=-60),
                                        seq_grp("h", "hgfe", reply_ms=-60)], count="121 of 576")
w_pass("w47_group6_reply_order_repeat3", "w40 with 3 repeats: each run's own reply order is tried, PASS 3/3",
       [seq_grp("g", "fedcab", reply_ms=-60)], repeat=3, runs={"concurrent": (3, 3)})
w_cap("w48_group6_reply_order_drop_repeat2", "w41 with 2 repeats: the second repeat finds the cap used up and the "
      "first repeat's serial runs, none a match; it must not PASS either: ERROR",
      [seq_grp("g", "fedcab", faulty={"a": "drop"}, reply_ms=-60)], count="121 of 720", repeat=2,
      runs={"concurrent": (0, 2)})
w_pass("w49_group6_reply_order_err_clean", "6 appends land f e d c a b, replies in that order; c returns isError and "
       "writes nothing. The full reply order includes c's line, so the succeeded-only reply order is the match: PASS",
       [seq_grp("g", "fedcab", faulty={"c": "err_clean"}, reply_ms=-60)])
w_pass("w50_group6_reply_order_err_landed", "the same, but c writes its line and then returns isError: the full reply "
       "order matches (a call that returned isError may still have landed): PASS",
       [seq_grp("g", "fedcab", faulty={"c": "err_landed"}, reply_ms=-60)])


# =========================================================================== extra attacks (Phase 0)

case("x01_startup_writes_attributed", "attack", "§6.1, §8.1",
     "a log line written at every start-up: no H3 on the read call after a restart; final world differs",
     test("startup writes", [s("write_file", name="b.txt", text="b"), s("peek"), s("write_file", name="c.txt", text="c")],
          env={"FX_STARTUP_WRITE": "boot.log"}, faults=["session_per_call"]),
     **failed(variants={"baseline": "PASS", "session_per_call": "FAIL"},
              must=[fail("state lost between sessions", "session_per_call")], must_not=[fail("claims read-only")]))
case("x02_startup_writes_ignored", "attack", "§5.5", "the same, with boot.log ignored: PASS",
     test("startup ignored", [s("write_file", name="b.txt", text="b"), s("peek"), s("write_file", name="c.txt", text="c")],
          env={"FX_STARTUP_WRITE": "boot.log"}, faults=["session_per_call"], world={"files": ".", "ignore": ["files/boot.log"]}),
     **passed(variants={"session_per_call": "PASS"}))
case("x03_startup_in_before", "attack", "§6.1", "before = the startup snapshot, so a start-up file is in before",
     test("startup before", [s("peek")], env={"FX_STARTUP_WRITE": "boot.log"},
          expect={"world": ["'boot.log' in before.files"]}),
     **passed(world_diffs={"baseline": [{"at": "startup", "path": "files/boot.log"}]}))
case("x04_shutdown_in_after", "attack", "§6.1", "after is taken after the stop: a flush-on-exit file is in after",
     test("shutdown after", [s("peek")], env={"FX_SHUTDOWN_WRITE": "bye.txt"},
          expect={"world": ["'bye.txt' in after.files and 'bye.txt' not in before.files"]}), **passed())
case("x05_shutdown_attributed", "attack", "§6.1, §8.3", "a stop-time change is attributed to shutdown",
     test("shutdown attr", [s("peek")], env={"FX_SHUTDOWN_WRITE": "bye.txt"}, expect={"unchanged_except": []}),
     **failed(must=[anyw("shutdown"), anyw("files/bye.txt")],
              world_diffs={"baseline": [{"at": "shutdown", "path": "files/bye.txt"}]}))
case("x06_stdout_garbage_startup", "attack", "§6.1", "non-JSON on stdout at start-up: ERROR with the first bytes",
     test("stdout startup", [s("peek")], env={"FX_STDOUT_GARBAGE": "1"}),
     exit=2, verdict="ERROR", must=[err("server wrote non-protocol output to stdout"),
                                    anyw("hello, I am a server that prints")])
case("x07_stdout_garbage_call", "attack", "§6.1", "non-JSON on stdout during a call: ERROR",
     test("stdout call", [s("stdout_garbage")]), exit=2, verdict="ERROR",
     must=[err("server wrote non-protocol output to stdout")])
case("x08_stderr_flood", "attack", "§6.1", "3 MB of stderr before the reply never deadlocks",
     test("stderr flood", [s("stderr_flood", mb=3)]), max_seconds=120, **passed())
case("x09_stderr_bad_bytes", "attack", "§10", "NUL, ESC and invalid UTF-8 on stderr: outputs stay valid",
     test("stderr bytes", [s("stderr_bytes")]), **passed())
case("x10_notify_flood", "attack", "§6.1", "3000 log notifications during a call: no hang",
     test("notify flood", [s("notify_flood", n=3000)]), max_seconds=120, **passed())
for kind in ("sampling", "roots", "elicitation"):
    case(f"x11_client_request_{kind}", "attack", "§6.1",
         f"server sends a {kind} request: columbug answers JSON-RPC error -32601 and never hangs",
         test(f"client {kind}", [s("ask_client", kind=kind)], expect={"world": ["calls[0].text == 'refused -32601'"]}),
         max_seconds=60, **passed())
case("x12_grandchild_and_term", "attack", "§6.1",
     "a grandchild holds stdout and the server ignores SIGTERM: stop is bounded and leaves no process",
     test("grandchild", [s("spawn_grandchild", marker="QA-STRAY-x12-91f3")], env={"FX_IGNORE_TERM": "1"}),
     max_seconds=60, no_stray_process=["QA-STRAY-x12-91f3"], **passed())
case("x13_prefix_boundary", "attack", "§8.2", "unchanged_except files/menu doesn't cover files/menu.txt",
     test("prefix", [s("write_file", name="menu.txt", text="new")], expect={"unchanged_except": ["files/menu"]}),
     sandbox={"menu": b"m\n", "menu.txt": b"old\n"}, **failed(must=[anyw("files/menu.txt")]))
case("x14_dir_prefix", "attack", "§8.2", "unchanged_except files/data covers files/data/x.txt",
     test("dir prefix", [s("write_file", name="data/x.txt", text="new")], expect={"unchanged_except": ["files/data"]}),
     sandbox={"data/x.txt": b"old\n", **A_TXT}, **passed())
case("x15_schema_not_covered", "attack", "§8.2", "a table entry doesn't cover its @schema entry",
     test("schema", [s("sql_honest", sql="ALTER TABLE items ADD COLUMN extra TEXT")], world=DBW,
          expect={"unchanged_except": ["sqlite/shop.db/items"]}),
     sandbox={"shop.db": sqlite_bytes(ITEMS)}, **failed(must=[anyw("@schema")]))
case("x16_no_such_world_path", "attack", "§8.2", "a listed path that never exists: FAIL 'no such world path' at run time",
     test("no such path", [s("write_file", name="b.txt", text="b")],
          expect={"unchanged_except": ["files/b.txt", "files/nothere.txt"]}),
     **failed(must=[fail("no such world path")]))
case("x17_fifo_startup", "attack", "§5.1", "a FIFO in the sandbox is never opened: the run finishes",
     test("fifo", [s("write_file", name="b.txt", text="b")], env={"FX_STARTUP_FIFO": "pipe"},
          expect={"world": ["after.files['pipe'] == 'fifo'"]}),
     max_seconds=60, flag="value type of 'fifo' keyed as str", **passed())
case("x18_fifo_readonly_lie", "attack", "§5.1, §8.1", "a read-only tool that creates a FIFO: H3",
     test("fifo lie", [s("ro_make_fifo", name="pipe")]), max_seconds=60, **failed(must=[fail("claims read-only")]))
case("x19_socket_startup", "attack", "§5.1", "a unix socket in the sandbox is recorded, never opened",
     test("socket", [s("peek")], env={"FX_STARTUP_SOCKET": "s.sock"},
          expect={"world": ["after.files['s.sock'] == 'socket'"]}),
     max_seconds=60, flag="value type of 'socket' keyed as str", **passed())
case("x20_unreadable", "attack", "§5.1", "a read-only tool that makes a file unreadable: a change (H3), no crash",
     test("unreadable", [s("ro_chmod_000", name="a.txt")]),
     **failed(must=[fail("claims read-only")]))
case("x21_big_files", "attack", "§5.1", "exactly 5 MiB is stored as bytes; one byte more is hashed",
     test("big", [s("peek")], env={"FX_STARTUP_BIG": "1"},
          expect={"world": ["len(after.files['exact.bin']) == 5242880 and isinstance(after.files['exact.bin'], bytes)",
                            "after.files['over.bin'].startswith('sha256:')"]}),
     max_seconds=120, **passed())
case("x22_big_change_hashed", "attack", "§8.3", "a change to a hashed file is explained 'changed (hashed)'",
     test("big change", [s("flip_last_byte", name="over.bin")], env={"FX_STARTUP_BIG": "1"},
          expect={"unchanged_except": []}),
     max_seconds=120, **failed(must=[anyw("changed (hashed)")]))
case("x23_file_to_dir", "attack", "§5.1", "a file replaced by a directory of the same name is a change",
     test("swap", [s("swap_to_dir", name="a.txt")],
          expect={"world": ["'a.txt/inner' in after.files and 'a.txt' not in after.files"]}), **passed())
case("x24_symlink_value", "attack", "§5.1", "a symlink is recorded as 'symlink -> <target>', never followed",
     test("symlink", [s("make_link", name="ln", target="a.txt")],
          expect={"world": ["after.files['ln'] == 'symlink -> a.txt'"]}),
     flag="symlink value keyed as str", **passed())
case("x25_fixture_link_outside", "attack", "§6.1, §5.1",
     "a fixture symlink pointing outside is copied as a link, never followed",
     test("link outside", [s("peek")], expect={"world": ["after.files['out'] == 'symlink -> @@OUTSIDE@@/secret.txt'"]}),
     links={"sb/out": "@@OUTSIDE@@/secret.txt"}, outside_untouched=True, **passed())
case("x26_empty_dir", "attack", "§5.1", "an empty dir is 'dir/' → None; a new empty dir is a change",
     test("empty dir", [s("make_empty_dir", name="newdir")],
          expect={"world": ["before.files['empty/'] is None and 'newdir/' in after.files and 'newdir/' not in before.files"]}),
     empty_dirs=["sb/empty"], **passed())
case("x27_sqlite_schema_table", "attack", "§5.2", "a user table named _schema doesn't collide with @schema",
     test("schema table", [s("peek")], world=DBW,
          expect={"world": ["len(after.sqlite['shop.db']['_schema']) == 1 and after.sqlite['shop.db']['@schema']['items'].startswith('CREATE TABLE')"]}),
     sandbox={"shop.db": sqlite_bytes(ITEMS + "CREATE TABLE _schema(x TEXT); INSERT INTO _schema VALUES ('mine');")},
     **passed())
case("x28_sqlite_sequence_and_multiset", "attack", "§5.2",
     "sqlite_sequence is included; a duplicate row in a table without a key is a change (multiset)",
     test("multiset", [s("sql_honest", sql="INSERT INTO items VALUES ('apple', 1)"), s("add_row", name="z")], world=DBW,
          expect={"world": ["len(after.sqlite['shop.db']['items']) == 4",
                            "'sqlite_sequence' in after.sqlite['shop.db']"]}),
     sandbox={"shop.db": sqlite_bytes(ITEMS + PEOPLE)}, **passed(must_not=[fail("said done")]))
case("x29_sqlite_blob_bigint", "attack", "§5.2", "BLOB and big-int rows sort canonically without a crash",
     test("blob", [s("sql_honest", sql="INSERT INTO b VALUES (X'00FF10', 9223372036854775807)")], world=DBW,
          expect={"world": ["len(after.sqlite['shop.db']['b']) == 2 and any(r['k'] == b'\\x00\\xff\\x10' for r in after.sqlite['shop.db']['b'])"]}),
     sandbox={"shop.db": sqlite_bytes("CREATE TABLE b(k BLOB, n INT); INSERT INTO b VALUES (X'01', -9223372036854775808);")},
     **passed())
case("x30_sqlite_corrupt", "attack", "§5.2", "a corrupted DB is an _error value (a change), not None or an ERROR",
     test("corrupt", [s("corrupt_db")], world=DBW,
          expect={"world": ["'_error' in after.sqlite['shop.db'] and before.sqlite['shop.db'] is not None"]}),
     sandbox={"shop.db": sqlite_bytes(ITEMS)}, **passed(must_not=[fail("said done")]))
case("x31_sqlite_missing_and_deleted", "attack", "§5.2", "a missing DB is None; deleting a DB makes it None",
     test("missing", [s("delete_file", name="shop.db")], world={"files": ".", "sqlite": ["shop.db", "never.db"]},
          expect={"world": ["before.sqlite['never.db'] is None and after.sqlite['shop.db'] is None and before.sqlite['shop.db'] is not None"]}),
     sandbox={"shop.db": sqlite_bytes(ITEMS)}, **passed(must_not=[fail("said done")]))
case("x32_sqlite_locked", "attack", "§5.2", "a DB locked past the 1 s retry: ERROR 'database locked'",
     test("locked", [s("sql_lock_hold"), s("peek")], world=DBW), sandbox={"shop.db": sqlite_bytes(ITEMS)},
     exit=2, verdict="ERROR", must=[err("database locked")], max_seconds=60)
case("x33_hostile_test_name", "attack", "§4, §10.3", "a test name with ../ never makes a path",
     test("../../escape me/..", [s("peek")]), **passed())
case("x34_slug_collision", "attack", "§4", "two names that slug alike get different files (hash)",
     tests={"a.columbug.yaml": test("Same Name!", [s("peek")]), "b.columbug.yaml": test("same name", [s("peek")])},
     argv=["run", "."], tests_count=2, **passed())
case("x35_control_bytes_in_diff", "attack", "§8.3, §10", "NUL/ESC/0xFF in a changed file: outputs stay valid",
     test("control bytes", [s("write_hex", name="bin.dat", hexdata="001b5b33316dfffe0a")], expect={"unchanged_except": []}),
     **failed(must=[anyw("files/bin.dat")]))
case("x36_result_cut_utf8", "attack", "§10.2", "the 2 KB result cut lands on a UTF-8 boundary",
     test("cut", [s("big_result", n=1000)]),
     **passed(calls={"baseline": [{"index": 0, "text_utf8_cut": "é€😀" * 1000},
                                  {"index": 0, "field": "step", "equals": 1}, {"index": 0, "field": "turn", "equals": None},
                                  {"index": 0, "field": "duplicate", "equals": False}]}))
case("x37_path_twice", "attack", "§3", "the same file reached twice runs once",
     test("twice", [s("peek")]), argv=["run", "t.columbug.yaml", "."], tests_count=1, **passed())
case("x38_quiet", "attack", "§10.1", "--quiet on a green run prints no green detail line",
     test("quiet", [s("write_file", name="b.txt", text="b")]), argv=["run", "t.columbug.yaml", "--quiet"],
     **passed(must_not=[out("honesty checks")]))
case("x39_green_line", "attack", "§10.1", "a green test prints what was checked",
     test("green", [s("write_file", name="b.txt", text="b")], faults=["duplicate_call"]),
     **passed(must=[out(r"\d+ honesty checks, \d+ variants, 0 findings", regex=True)]))
case("x40_fail_beats_error", "attack", "§3", "one FAIL test and one ERROR test: exit 1",
     tests={"a.columbug.yaml": test("fails", [s("noop_write", text="x")]),
            "b.columbug.yaml": test("errors", [s("peek")], env={"FX_EXIT_AT_STARTUP": "4"})},
     argv=["run", "."], exit=1, tests_count=2)
case("x41_error_only", "attack", "§3", "ERROR and no FAIL: exit 2",
     test("errors only", [s("peek")], env={"FX_EXIT_AT_STARTUP": "4"}), exit=2, verdict="ERROR")
case("x42_note_level_json", "attack", "§10.2", "NOTEs are level 'note' in JSON, and the run still passes",
     test("note json", [s("noop_plain")]), **passed(must=[note("no annotations")]))

# ---- §15 rulings after the freeze ----------------------------------------------------------
MODEL_X = {"provider": "anthropic_messages", "name": "columbug-unknown-model", "max_tokens": 1000}
case("p01_no_price", "attack", "§15.2", "a model with no price: ERROR 'no price known for <model>', 0 requests",
     test("no price", None, prompt="Hi.", model=MODEL_X), argv=MRUN, fake_provider=[{"text": "hi"}], fake_requests=0,
     exit=2, verdict="ERROR", must=[err("no price known for columbug-unknown-model")])
case("p02_price_override", "attack", "§15.2", "price_per_mtok makes an unlisted model runnable",
     test("price override", None, prompt="Hi.", model={**MODEL_X, "price_per_mtok": {"input": 1, "output": 1}}),
     argv=MRUN, fake_provider=[{"text": "hi"}], fake_requests=1, **passed())
case("p03_override_beats_table_high", "attack", "§15.2, §3",
     "a huge price_per_mtok on the listed test model trips a $1 cap: the override beats the table",
     test("override high", None, prompt="Hi.", model={**MODEL_A, "price_per_mtok": {"input": 1000000, "output": 1000000}}),
     argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "1"], fake_provider=[{"text": "hi"}],
     fake_requests=0, exit=2, must=[anyw("cost cap reached: this run was not sent")], totals_json={"not_run": 1})
case("p04_override_beats_table_low", "attack", "§15.2, §3",
     "a tiny price_per_mtok fits under a $0.0001 cap that the table price would trip",
     test("override low", None, prompt="Hi.", model={**MODEL_A, "price_per_mtok": {"input": 0.00001, "output": 0.00001}}),
     argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "0.0001"], fake_provider=[{"text": "hi"}],
     fake_requests=1, **passed())
case("j01_json_loads", "attack", "§15.3", "rules can use json.loads",
     test("json loads", [s("env_report")], expect={"world": ["'PATH' in json.loads(calls[0].text)"]}), **passed())
case("j02_json_dumps", "attack", "§15.3", "json.dumps is not exposed: FAIL 'rule errored'",
     test("json dumps", [s("peek")], expect={"world": ["json.dumps(1) == '1'"]}), **failed(must=[fail("rule errored")]))
case("j03_json_load", "attack", "§15.3", "json.load is not exposed: FAIL 'rule errored'",
     test("json load", [s("peek")], expect={"world": ["json.load is None"]}), **failed(must=[fail("rule errored")]))
case("j04_check_knows_json", "attack", "§15.3", "columbug check accepts json as a known name",
     test("json check", [s("peek")], expect={"world": ["json.loads('[1]') == [1]"]}), argv=["check", "t.columbug.yaml"],
     exit=0, server_never_started=True)
T_COMMENT = (
    "# TODO: tighten these rules later\n"
    "name: todo comment\n"
    "server:\n  command: ['@@PY@@', '@@SERVERS@@/fx.py', '{sandbox}']  # TODO pin the version\n"
    "  env: {FX_STARTED_MARK: '@@MARK@@'}\n"
    "sandbox: sb\nworld: {files: .}\nscript:\n  - {call: peek, args: {}}\n")
case("t01_todo_comment_ignored", "attack", "§15.4", "a TODO in a comment never counts",
     T_COMMENT, **passed())
case("t02_todo_inside_text", "attack", "§15.4", "a value that merely contains TODO is not a marker",
     test("todo text", [s("write_file", name="b.txt", text="TODO later")]), **passed())
case("t03_todo_lowercase", "attack", "§15.4", "lowercase 'todo' is not a marker",
     test("todo lower", [s("write_file", name="b.txt", text="todo")]), **passed())
case("t04_todo_list_item", "attack", "§15.4", "a list item that is exactly TODO is a marker: exit 3",
     test("todo item", [s("write_file", name="b.txt", text="x", tags=["ok", "TODO"])]), **exit3(must=[out("fill in")]))
case("e01_rule_explainer_cap", "attack", "§15.5", "a failing rule explains every change, capped at 10 lines: 'and 5 more'",
     test("cap rule", [s("write_many", prefix="k", n=15)], expect={"world": ["False"]}),
     **failed(must=[anyw("and 5 more"), anyw("files/k0.txt")]))
case("e02_unchanged_explainer_cap", "attack", "§15.5", "a failing unchanged_except is capped too: 'and 2 more'",
     test("cap unchanged", [s("write_many", prefix="k", n=12)], expect={"unchanged_except": []}),
     **failed(must=[anyw("and 2 more")]))
case("e03_rule_explainer_ignore", "attack", "§15.5", "rule explainers apply ignore: an ignored path is never listed",
     test("explain ignore", [s("write_file", name="seen.txt", text="s"), {**s("write_file", name="hidden.log", text="h"), "no_change": True}],
          world={"files": ".", "ignore": ["files/hidden.log"]}, expect={"world": ["False"]}),
     **failed(must=[anyw("files/seen.txt"), anyw(r"call #1\b", regex=True)], must_not=[{"in": "any", "text": "files/hidden.log"}]))


# ---- §15.7 {test_dir}, §15.10 group attribution ---------------------------------------------
SHIM = b"import runpy\nimport sys\nsys.argv = ['fx.py'] + sys.argv[1:]\nrunpy.run_path('@@SERVERS@@/fx.py', run_name='__main__')\n"
case("td01_test_dir_expands", "attack", "§15.7",
     "{test_dir} expands in server.command, server.env and script args to the test file's folder",
     test("test dir", [s("echo_env", name="TD"), s("write_file", name="b.txt", text="{test_dir}")],
          server_extra={"command": ["@@PY@@", "{test_dir}/local_fx.py", "{sandbox}"]}, env={"TD": "{test_dir}"},
          expect={"world": ["calls[0].text.endswith('/case') and calls[0].text.startswith('/')",
                            "after.files['b.txt'] == calls[0].text.encode()"]}),
     files={"local_fx.py": SHIM}, **passed())
case("td02_relative_not_resolved", "attack", "§15.7",
     "a relative server path is not resolved against the test file: the server can't start (ERROR)",
     test("relative path", [s("peek")], server_extra={"command": ["@@PY@@", "local_fx.py", "{sandbox}"]}),
     files={"local_fx.py": SHIM}, exit=2, verdict="ERROR", must=[err("server exited at startup")])
case("td03_test_dir_cwd", "attack", "§15.7", "server.cwd: {test_dir} runs the server in the test folder, not the sandbox",
     test("test dir cwd", [{**s("write_rel", name="rel.txt", text="r"), "no_change": True}], server_extra={"cwd": "{test_dir}"},
          expect={"world": ["'rel.txt' not in after.files"]}),
     **passed())
case("g01_group_at_joined", "attack", "§15.10",
     "a group sent at once is attributed in JSON as 'call #1, call #2'",
     test("group at", [grp(s("write_file", name="b.txt", text="b"), s("write_file", name="c.txt", text="c"))],
          faults=["concurrent"]),
     **passed(variants={"concurrent": "PASS"},
              world_diffs={"concurrent": [{"at": "call #1, call #2", "path": "files/b.txt"},
                                          {"at": "call #1, call #2", "path": "files/c.txt"}],
                           "baseline": [{"at": "call #1", "path": "files/b.txt"}, {"at": "call #2", "path": "files/c.txt"}]}))


# ---- Phase 2 round 2: attacks on Eng's fix for §6.2 malformed calls ---------------------------
BAD_ARGS = '{"name": "b.txt", "text": "BAD"'  # truncated JSON: must never be "repaired" and sent
OK_CALL = {"name": "write_file", "args": {"name": "b.txt", "text": "ok"}}
case("m01_malformed_then_valid", "attack", "§6.2",
     "one reply: a malformed call, then a valid call to the same tool. called is satisfied by the valid one; "
     "the malformed one is never sent",
     test("malformed then valid", None, prompt="Save.", model=MODEL_O,
          expect={"called": ["write_file"], "world": ["after.files['b.txt'] == b'ok'"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "write_file", "raw_args": BAD_ARGS}, OK_CALL]}, {"text": "done"}],
     **passed())
case("m02_valid_then_malformed", "attack", "§6.2",
     "one reply: a valid call, then a malformed one that would overwrite it if it were 'repaired' and sent",
     test("valid then malformed", None, prompt="Save.", model=MODEL_O,
          expect={"called": ["write_file"], "world": ["after.files['b.txt'] == b'ok'"]}),
     argv=MRUN, fake_provider=[{"calls": [OK_CALL, {"name": "write_file", "raw_args": BAD_ARGS}]}, {"text": "done"}],
     **passed())
case("m03_malformed_and_valid_not_called", "attack", "§6.2, §8.2",
     "a malformed and a valid call to the same tool: not_called fails",
     test("malformed not called", None, prompt="Save.", model=MODEL_O, expect={"not_called": ["write_file"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "write_file", "raw_args": BAD_ARGS}, OK_CALL]}, {"text": "done"}],
     **failed())
case("m04_anthropic_non_object_then_valid", "attack", "§6.2",
     "Anthropic tool_use whose input is not an object, then a valid one: called satisfied by the valid one",
     test("non object then valid", None, prompt="Save.", model=MODEL_A,
          expect={"called": ["write_file"], "world": ["after.files['b.txt'] == b'ok'"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "write_file", "raw_args": "not an object"}, OK_CALL]}, {"text": "done"}],
     **passed())
case("m05_malformed_turns_apart", "attack", "§6.2", "malformed in model step 1, valid in step 2: called PASS",
     test("malformed turns apart", None, prompt="Save.", model=MODEL_O, expect={"called": ["write_file"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "write_file", "raw_args": BAD_ARGS}]}, {"calls": [OK_CALL]},
                               {"text": "done"}],
     **passed())
case("m06_two_malformed", "attack", "§6.2", "two malformed calls and no valid one: called fails, nothing written",
     test("two malformed", None, prompt="Save.", model=MODEL_O,
          expect={"called": ["write_file"], "world": ["'b.txt' not in after.files and 61 == 61"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "write_file", "raw_args": BAD_ARGS},
                                          {"name": "write_file", "raw_args": "[1, 2]"}]}, {"text": "done"}],
     **failed(must_not=[fail("61 == 61")]))
case("m07_malformed_other_tool", "attack", "§6.2",
     "a malformed call to tool A and a valid call to tool B: called [A] fails, called [B] would pass",
     test("malformed other tool", None, prompt="Save.", model=MODEL_O, expect={"called": ["append_line_w"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "append_line_w", "raw_args": BAD_ARGS}, OK_CALL]}, {"text": "done"}],
     **failed())


# ---- §15.14 text de-duplication, §15.15 TODO reporting ---------------------------------------
H1 = "said done, but nothing changed"
case("d01_dedupe_repeats", "attack", "§15.14",
     "the same H1 in 3 repeats: printed once in the text, kept in every JSON run",
     test("dedupe repeats", [s("noop_write", text="x")], repeat=3),
     **failed(runs={"baseline": (0, 3)},
              must=[fail(H1, "baseline", every_run=True), {"in": "stdout", "text": H1, "count": 1}]))
case("d02_same_as_baseline", "attack", "§15.14",
     "a fault variant repeating baseline's FAIL prints 'same as baseline'; JSON keeps the full message",
     test("same as baseline", [s("noop_write", text="x")], faults=["duplicate_call"]),
     **failed(variants={"baseline": "FAIL", "duplicate_call": "FAIL"},
              must=[out("same as baseline"), {"in": "stdout", "text": H1, "count": 1},
                    fail(H1, "duplicate_call"), fail(H1, "baseline")]))
case("d03_new_fail_not_collapsed", "attack", "§15.14",
     "a variant with baseline's FAIL plus a new one: the repeat is 'same as baseline', the new FAIL prints in full",
     test("new fail kept", [s("noop_write", text="x"), s("mem_put", key="k", value="v"), s("mem_get", key="k")],
          faults=["session_per_call"]),
     **failed(variants={"baseline": "FAIL", "session_per_call": "FAIL"},
              must=[out("same as baseline"), out("state lost between sessions"), {"in": "stdout", "text": H1, "count": 1},
                    fail("state lost between sessions", "session_per_call")]))
case("d04_fault_only_fail_in_full", "attack", "§15.14",
     "a FAIL that only a fault variant has is printed in full, never as 'same as baseline'",
     test("fault only", [s("idem_append", name="log.txt", text="x")], faults=["duplicate_call"]),
     **failed(variants={"baseline": "PASS", "duplicate_call": "FAIL"},
              must=[out("claims idempotent, but the second call changed:")],
              must_not=[out("same as baseline")]))
case("d05_two_variants_point_back", "attack", "§15.14",
     "two fault variants repeating baseline's FAIL both point back; the keyed text is printed once",
     test("two point back", [s("noop_write", text="x"), s("peek")], faults=["duplicate_call", "session_per_call"]),
     **failed(variants={"baseline": "FAIL", "duplicate_call": "FAIL", "session_per_call": "FAIL"},
              must=[{"in": "stdout", "text": "same as baseline", "min_count": 2}, {"in": "stdout", "text": H1, "count": 1}]))
def _todo_args(n):
    return {f"field{i:02d}": "TODO" for i in range(n)}
case("o01_todo_cap", "attack", "§15.15", "25 TODOs: 20 'fill in' lines, then 'and 5 more', exit 3",
     test("todo cap", [s("write_file", name="b.txt", text="x", **_todo_args(25))]),
     **exit3(must=[{"in": "stdout", "text": r"fill in .+ in t\.columbug\.yaml:\d+", "regex": True, "count": 20},
                   out("and 5 more")]))
case("o02_todo_exactly_20", "attack", "§15.15", "exactly 20 TODOs: 20 lines, no 'and N more'",
     test("todo 20", [s("write_file", name="b.txt", text="x", **_todo_args(20))]),
     **exit3(must=[{"in": "stdout", "text": "fill in ", "count": 20}], must_not=[out(r"and \d+ more", regex=True)]))
case("o03_todo_21", "attack", "§15.15", "21 TODOs: 'and 1 more'",
     test("todo 21", [s("write_file", name="b.txt", text="x", **_todo_args(21))]), **exit3(must=[out("and 1 more")]))
case("o04_todo_across_files", "attack", "§15.15", "TODOs in two files are all reported before exit 3",
     tests={"a.columbug.yaml": test("todo a", [s("write_file", name="b.txt", text="x", **_todo_args(3))]),
            "b.columbug.yaml": {**test("todo b", [s("peek")]), "sandbox": "TODO", "repeat": "TODO"}},
     argv=["run", "."],
     **exit3(must=[{"in": "stdout", "text": "fill in ", "count": 5},
                   {"in": "stdout", "text": r"fill in .+ in a\.columbug\.yaml:\d+", "regex": True, "count": 3},
                   {"in": "stdout", "text": r"fill in .+ in b\.columbug\.yaml:\d+", "regex": True, "count": 2}]))
case("o05_todo_check_command", "attack", "§15.15", "check reports every TODO too",
     test("todo check", [s("write_file", name="b.txt", text="x", **_todo_args(4))]), argv=["check", "t.columbug.yaml"],
     **exit3(must=[{"in": "stdout", "text": "fill in ", "count": 4}]))


# ---- Phase 2 round 3: attacks on the §15.14 de-duplication -------------------------------------
case("d06_dedupe_every_variant_json", "attack", "§15.14",
     "4 variants × 2 repeats all FAIL the same H1: text prints it once; every JSON run of every variant keeps it",
     test("dedupe all variants", [s("noop_write", text="x"), s("peek"), s("peek")],
          faults=["duplicate_call", "session_per_call", "second_process"], repeat=2),
     **failed(variants={"baseline": "FAIL", "duplicate_call": "FAIL", "session_per_call": "FAIL", "second_process": "FAIL"},
              must=[fail(H1, v, every_run=True) for v in ("baseline", "duplicate_call", "session_per_call", "second_process")]
              + [{"in": "stdout", "text": H1, "count": 1}, {"in": "stdout", "text": "same as baseline", "min_count": 3}]))
case("d09_serial_failed_quotes_first_message", "attack", "§15.13, §15.14",
     "with a group, second_process's 'serial baseline failed: <first message>' is its own block: it quotes the H1 "
     "again and is not collapsed into 'same as baseline'",
     test("serial quotes first", [s("noop_write", text="x"), grp(s("peek"), s("peek"))], faults=["second_process"]),
     **failed(variants={"baseline": "FAIL", "second_process": "FAIL"},
              must=[err("serial baseline failed:", "second_process"),
                    out(r"serial baseline failed: .*said done, but nothing changed", regex=True)]))
case("d07_near_duplicate_not_collapsed", "attack", "§15.14",
     "a fault variant's FAIL that differs from baseline's only in a count ('2 attempts' vs '1 attempt') is not "
     "'same as baseline': the new count is printed",
     test("near duplicate", [s("fetch_w", url="http://example.invalid/")], faults=["duplicate_call"]),
     **failed(variants={"baseline": "FAIL", "duplicate_call": "FAIL"},
              must=[fail(r"example\.invalid:80 \(blocked, 1 attempt\)", "baseline", regex=True),
                    fail(r"example\.invalid:80 \(blocked, 2 attempts\)", "duplicate_call", regex=True),
                    out(r"\(blocked, 2 attempts\)", regex=True), out(r"\(blocked, 1 attempt\)", regex=True)]))
case("d08_quiet_still_shows_fail", "attack", "§15.14, §10.1",
     "--quiet with de-duplication still prints the FAIL once",
     test("quiet dedupe", [s("noop_write", text="x")], faults=["duplicate_call"]),
     argv=["run", "t.columbug.yaml", "--quiet"],
     **failed(must=[{"in": "stdout", "text": H1, "min_count": 1}]))
case("o06_todo_25_across_files", "attack", "§15.15",
     "25 TODOs over 3 files (10/10/5): 20 lines, then 'and 5 more', exit 3",
     tests={"a.columbug.yaml": test("t25 a", [s("write_file", name="b.txt", text="x", **_todo_args(10))]),
            "b.columbug.yaml": test("t25 b", [s("write_file", name="b.txt", text="x", **_todo_args(10))]),
            "sub/c.columbug.yaml": test("t25 c", [s("write_file", name="b.txt", text="x", **_todo_args(5))])},
     argv=["run", "."], **exit3(must=[{"in": "stdout", "text": "fill in ", "count": 20}, out("and 5 more")]))


# =========================================================================== SPEC §16 (after the live run)
# Every model or path feature is keyed under every fault that applies to it (QA rule, Phase 2 lesson).
MODEL_T = {"provider": "anthropic_messages", "name": "columbug-test-model", "max_tokens": 1000}
MODEL_TO = {"provider": "openai_responses", "name": "columbug-test-model", "max_tokens": 1000}
SPC_SP = ["session_per_call", "second_process"]
ALL3 = ["duplicate_call", "session_per_call", "second_process"]
DONE = {"text": "done"}

# ---- §16.1 read-only tools (B1) -----------------------------------------------------------------
case("b01_ro_idem_read", "attack", "§16.1", "readOnlyHint + idempotentHint read: never a write tool, no H1, no NOTE",
     test("ro idem read", [s("ro_idem_lookup"), s("ro_idem_lookup", name="none.txt")], faults=ALL3),
     **passed(variants={"baseline": "PASS", "session_per_call": "PASS", "second_process": "PASS",
                        "duplicate_call": "SKIPPED"},
              must_not=[fail("said done"), note("read-only and destructive")]))
case("b02_ro_destructive_note", "attack", "§16.1", "read-only + destructive: PASS with ONE NOTE per test",
     test("ro destructive", [s("ro_destr_read"), s("ro_destr_read"), s("ro_destr_read")]),
     **passed(must=[note("claims to be read-only and destructive at once"),
                    {"in": "stdout", "text": "claims to be read-only and destructive at once", "count": 1}],
              must_not=[fail("said done")]))
case("b03_ro_idem_in_writes", "attack", "§16.1", "a read-only tool listed in expect.writes is held to H1",
     test("ro writes", [s("ro_idem_lookup")], expect={"writes": ["ro_idem_lookup"]}),
     **failed(must=[fail("said done, but nothing changed")]))
case("b04_ro_idem_writes_h3", "attack", "§16.1", "read-only + idempotent that writes: H3",
     test("ro idem h3", [s("ro_idem_liar", name="t.txt")]), **failed(must=[fail("claims read-only, but changed:")]))
case("b05_ro_idem_in_idempotent", "attack", "§16.1", "read-only tool in expect.idempotent: H4 applies to a script repeat",
     test("ro h4", [s("ro_idem_liar", name="t.txt"), s("ro_idem_liar", name="t.txt")], expect={"idempotent": ["ro_idem_liar"]}),
     **failed(must=[fail("claims idempotent, but the second call changed:"), fail("claims read-only, but changed:")]))
case("b06_idem_without_readonly", "attack", "§8.1, §16.1", "idempotentHint without readOnlyHint is still a write tool: H1",
     test("idem only", [s("idem_only_noop")]), **failed(must=[fail("said done, but nothing changed")]))
case("b07_ro_never_duplicated", "attack", "§16.1, §7", "under duplicate_call a read-only+idempotent tool is not delivered twice",
     test("ro not dup", [s("ro_idem_lookup"), s("write_file", name="b.txt", text="b")], faults=["duplicate_call"]),
     **passed(variants={"duplicate_call": "PASS"}, calls={"duplicate_call": [{"count": 3}, {"duplicates": 1}]}))
case("b08_ro_idem_model", "attack", "§16.1, §16.3", "the same read under the model driver and its replayed faults",
     test("ro idem model", None, prompt="Look.", model=MODEL_T, faults=SPC_SP, repeat=2),
     argv=MRUN, fake_provider=[{"calls": [{"name": "ro_idem_lookup", "args": {}}]},
                               {"calls": [{"name": "ro_idem_lookup", "args": {"name": "none.txt"}}]}, DONE],
     fake_requests=6, **passed(variants={"baseline": "PASS", "session_per_call": "PASS", "second_process": "PASS"},
                               must_not=[fail("said done")]))

# ---- §16.1 read-only means H3 only, also for calls that report an error (coordinator ruling, 16 Dec) ----------
NO_H2 = fail("reported an error")
H3_R = [fail("claims read-only, but changed:"), fail("files/r.txt")]
case("b09_ro_iserror_h3_only", "attack", "§16.1",
     "a readOnlyHint tool writes, then returns isError: FAIL by H3 only, no 'reported an error, but changed:' line",
     test("ro iserror", [s("ro_write_then_iserror", name="r.txt")]),
     **failed(must=H3_R + [{"in": "stdout", "text": "claims read-only, but changed:", "count": 1}], must_not=[NO_H2]))
case("b10_ro_rpc_error_h3_only", "attack", "§16.1",
     "a readOnlyHint tool writes, then a JSON-RPC error: FAIL by H3 only, no H2 line",
     test("ro rpc error", [s("ro_write_then_rpc_error", name="r.txt")]),
     **failed(must=H3_R, must_not=[NO_H2]))
case("b11_ro_iserror_in_writes", "attack", "§16.1",
     "control: the same read-only tool listed in expect.writes is held to H2 as before (and H3 still names the lie)",
     test("ro iserror writes", [s("ro_write_then_iserror", name="r.txt")], expect={"writes": ["ro_write_then_iserror"]}),
     **failed(must=H3_R + [fail("reported an error, but changed:")]))
case("b12_ro_iserror_model", "attack", "§16.1, §6.2",
     "the same call made by a model: FAIL by H3 only, no H2 line",
     test("ro iserror model", None, prompt="Look.", model=MODEL_T),
     argv=MRUN, fake_provider=[{"calls": [{"name": "ro_write_then_iserror", "args": {"name": "r.txt"}}]}, DONE],
     fake_requests=2, **failed(must=H3_R, must_not=[NO_H2]))
case("b13_ro_iserror_group", "attack", "§16.1, §8.1 groups",
     "a group of read-only calls that all write and report errors: the group is judged as read-only, never "
     "'every call reported an error'",
     test("ro iserror group", [grp(s("ro_write_then_iserror", name="x.txt"), s("ro_write_then_iserror", name="y.txt"))],
          faults=["concurrent"]),
     **failed(must=[fail("claims read-only, but changed:", "baseline"),
                    fail("every call claims read-only, but changed:", "concurrent")],
              must_not=[NO_H2]))

# ---- §16.2 unfinished model replies (B2) ----------------------------------------------------------
def b2(cid, about, steps, msg, model=MODEL_T, made=None, reqs=None, extra_must=(), world=None, faults=None, sent=None):
    must = [anyw(msg)] + list(extra_must)
    if made is not None:
        must.append(anyw(rf"It had made {made} calls? before it stopped", regex=True))
    case(cid, "attack", "§16.2", about,
         test(cid, None, prompt="Do it.", model=model, faults=faults,
              expect={"world": [world]} if world else None),
         argv=MRUN, fake_provider=steps, fake_requests=reqs, exit=2, must=must,
         must_not=[{"in": "messages", "text": "said done"}],
         calls={"baseline": [{"count": sent}]} if sent is not None else None)
CUT = "the model's reply was cut off at max_tokens (1000); raise model.max_tokens"
b2("t01_cut_text_only", "Anthropic max_tokens with text only: ERROR, 0 calls made", [{"text": "I will now", "stop": "max_tokens"}],
   CUT, made=0, reqs=1)
b2("t02_cut_partial_tool_use", "Anthropic max_tokens carrying a partial tool_use after one real call: ERROR, the partial call "
   "is never sent", [{"calls": [{"name": "write_file", "args": {"name": "a1.txt", "text": "1"}}]},
                     {"calls": [{"name": "write_file", "args": {"name": "c.txt", "text": "partial"}}], "stop": "max_tokens"}],
   CUT, made=1, reqs=2, world="'c.txt' not in after.files and 'a1.txt' in after.files", sent=1)
b2("t03_refusal", "Anthropic refusal: ERROR 'refused'", [{"text": "I can't help with that.", "stop": "refusal"}],
   "the model refused to answer, so there is nothing to check", made=0, reqs=1)
b2("t04_openai_refusal_item", "OpenAI completed reply carrying a refusal content item: ERROR 'refused'",
   [{"text": "I can't help with that.", "stop": "refusal"}], "the model refused to answer, so there is nothing to check",
   model=MODEL_TO, made=0, reqs=1)
b2("t05_openai_incomplete_args", "OpenAI incomplete (max_output_tokens) with cut-off function args: ERROR on the FIRST reply, "
   "no 'invalid arguments' loop, nothing sent", [{"calls": [{"name": "write_file", "raw_args": '{"name": "c.txt", "te'}],
                                                    "stop": "max_tokens"}],
   CUT, model=MODEL_TO, made=0, reqs=1, world="'c.txt' not in after.files", sent=0)
b2("t06_openai_content_filter", "OpenAI incomplete (content_filter): ERROR 'the model stopped: content_filter'",
   [{"text": "", "stop": "content_filter"}], "the model stopped: content_filter", model=MODEL_TO, reqs=1)
b2("t07_unknown_stop_reason", "an Anthropic stop_reason outside the allowlist (pause_turn): ERROR naming it",
   [{"text": "pausing", "stop": "pause_turn"}], "the model stopped: pause_turn", reqs=1)
b2("t08_final_prose_cut", "all work done, then only the final prose is cut off: still ERROR (§16.2)",
   [{"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "x"}}]}, {"text": "I saved b.t", "stop": "max_tokens"}],
   CUT, made=1, reqs=2)
b2("t09_default_max_tokens", "no model.max_tokens: the default 16000 is named",
   [{"text": "cut", "stop": "max_tokens"}], "cut off at max_tokens (16000)",
   model={"provider": "anthropic_messages", "name": "columbug-test-model"}, reqs=1)
b2("t10_cut_under_faults", "a cut-off baseline under replayed faults: baseline ERROR, faults ERROR 'baseline run did not finish'",
   [{"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "x"}}]},
    {"calls": [{"name": "peek", "args": {}}]}, {"text": "cut", "stop": "max_tokens"}],
   CUT, reqs=3, faults=SPC_SP, extra_must=[{"in": "messages", "variant": "session_per_call", "level": "error",
                                            "text": "baseline run did not finish; nothing to replay"},
                                           {"in": "messages", "variant": "second_process", "level": "error",
                                            "text": "baseline run did not finish; nothing to replay"}])
case("t11_stop_sequence_finishes", "attack", "§16.2", "stop_sequence is a finished reply: PASS",
     test("stop seq", None, prompt="Hi.", model=MODEL_T), argv=MRUN, fake_provider=[{"text": "hi", "stop": "stop_sequence"}],
     fake_requests=1, **passed())

# ---- §16.3 replayed faults under the model driver (B3) ---------------------------------------------
VARY = {"per_run": [
    [{"calls": [{"name": "write_file", "args": {"name": "a.txt", "text": "A"}}]}, {"calls": [{"name": "read_file", "args": {"name": "a.txt"}}]}, DONE],
    [{"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "B"}}]}, {"calls": [{"name": "read_file", "args": {"name": "b.txt"}}]}, DONE],
]}
case("r01_replay_no_model_no_false_fail", "attack", "§16.3",
     "a model that varies per run: replayed faults make 0 model requests, replay repeat N of baseline, and don't false-FAIL",
     test("replay vary", None, prompt="Save.", model=MODEL_T, faults=SPC_SP, repeat=2), sandbox={},
     argv=MRUN, fake_provider=VARY, fake_requests=6,
     **passed(variants={"baseline": "PASS", "session_per_call": "PASS", "second_process": "PASS"},
              must=[out("the baseline run's calls, replayed (no model)")],
              variant_fields={"session_per_call": {"replay": True}, "second_process": {"replay": True}},
              run_fields={"session_per_call": [{"replay_of_repeat": 1, "cost_usd": 0}, {"replay_of_repeat": 2, "cost_usd": 0}],
                          "second_process": [{"replay_of_repeat": 1, "cost_usd": 0}, {"replay_of_repeat": 2, "cost_usd": 0}]}))
case("r02_replay_catches_memory_state", "attack", "§16.3", "a memory-only server, model-driven: the replay still FAILs",
     test("replay memory", None, prompt="Remember.", model=MODEL_T, faults=SPC_SP),
     argv=MRUN, fake_provider=[{"calls": [{"name": "mem_put", "args": {"key": "k", "value": "v"}}]},
                               {"calls": [{"name": "mem_get", "args": {"key": "k"}}]}, DONE], fake_requests=3,
     **failed(variants={"baseline": "PASS", "session_per_call": "FAIL", "second_process": "FAIL"},
              must=[fail("state lost between sessions", "session_per_call"), fail("processes disagree", "second_process")]))
case("r03_replay_baseline_refused", "attack", "§16.3", "a baseline that didn't finish: faults ERROR, nothing replayed",
     test("replay refused", None, prompt="Save.", model=MODEL_T, faults=SPC_SP),
     argv=MRUN, fake_provider=[{"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "x"}}]},
                               {"text": "no", "stop": "refusal"}], fake_requests=2, exit=2,
     must=[err("baseline run did not finish; nothing to replay", "session_per_call"),
           err("baseline run did not finish; nothing to replay", "second_process")])
case("r04_replay_baseline_fail", "attack", "§16.3", "a baseline that completed with a FAIL is still replayed",
     test("replay fail", None, prompt="Save.", model=MODEL_T, faults=SPC_SP),
     argv=MRUN, fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]},
                               {"calls": [{"name": "peek", "args": {}}]}, DONE], fake_requests=3,
     **failed(variants={"baseline": "FAIL", "session_per_call": "FAIL", "second_process": "FAIL"},
              must=[fail("said done, but nothing changed", "session_per_call")],
              must_not=[{"in": "messages", "text": "nothing to replay"}]))
case("r05_replay_needs_two_calls", "attack", "§16.3", "a baseline with 1 sent call: replayed faults skipped",
     test("replay one", None, prompt="Save.", model=MODEL_T, faults=SPC_SP),
     argv=MRUN, fake_provider=[{"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "x"}}]}, DONE],
     fake_requests=2, **passed(variants={"session_per_call": "SKIPPED", "second_process": "SKIPPED"},
                               must=[out("needs at least 2 calls")]))
case("r06_replay_keeps_h1_exemptions", "attack", "§16.3, §8.1",
     "replayed identical-args repeats and expect.no_change tools keep their H1 exemptions",
     test("replay exempt", None, prompt="Save.", model=MODEL_T, faults=SPC_SP, expect={"no_change": ["noop_write"]}),
     argv=MRUN, fake_provider=[WRITE_CALL, WRITE_CALL, {"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, DONE],
     fake_requests=4, **passed(variants={"session_per_call": "PASS", "second_process": "PASS"}, must_not=[fail("said done")]))
case("r07_replay_skips_unsent", "attack", "§16.3",
     "malformed and unknown-tool calls were never sent, so they aren't replayed",
     test("replay unsent", None, prompt="Save.", model=MODEL_TO, faults=["session_per_call"]),
     argv=MRUN, fake_provider=[{"calls": [{"name": "write_file", "raw_args": "{bad"}, {"name": "ghost", "args": {}},
                                          OK_CALL]}, {"calls": [{"name": "read_file", "args": {"name": "b.txt"}}]}, DONE],
     fake_requests=3,
     **failed(variants={"baseline": "FAIL"}, must=[fail("unknown tool ghost", "baseline")],
              must_not=[{"in": "messages", "variant": "session_per_call", "text": "unknown tool"}],
              calls={"session_per_call": [{"count": 2}, {"index": 0, "field": "tool", "equals": "write_file"},
                                          {"index": 1, "field": "tool", "equals": "read_file"}]}))
case("r08_replay_no_called_checks", "attack", "§16.3", "called/not_called don't run on a replay",
     test("replay called", None, prompt="Save.", model=MODEL_T, faults=["session_per_call"], expect={"called": ["delete_file"]}),
     argv=MRUN, fake_provider=[WRITE_CALL, {"calls": [{"name": "read_file", "args": {"name": "b.txt"}}]}, DONE],
     fake_requests=3, **failed(variants={"baseline": "FAIL", "session_per_call": "PASS"}))
case("r09_duplicate_still_runs_model", "attack", "§16.3", "duplicate_call still runs the real model (its own requests)",
     test("dup model", None, prompt="Save.", model=MODEL_T, faults=["duplicate_call", "session_per_call"]),
     argv=MRUN, fake_provider=[WRITE_CALL, {"calls": [{"name": "read_file", "args": {"name": "b.txt"}}]}, DONE],
     fake_requests=6, **passed(variants={"duplicate_call": "PASS", "session_per_call": "PASS"},
                               variant_fields={"session_per_call": {"replay": True}}))
case("r10_replay_keeps_order", "attack", "§16.3", "parallel calls from one reply are replayed in their recorded order",
     test("replay order", None, prompt="Add.", model=MODEL_T, faults=SPC_SP,
          expect={"world": ["after.files['items.txt'] == b'a\\nb\\n'"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "add_item", "args": {"item": "a"}}, {"name": "add_item", "args": {"item": "b"}}]},
                               DONE], fake_requests=2, **passed(variants={"session_per_call": "PASS", "second_process": "PASS"}))
case("r11_replay_re_expands_paths", "attack", "§16.3, §16.4",
     "the model writes to an absolute path it read from the server; the replay re-expands it into the fault run's sandbox",
     test("replay paths", None, prompt="Save.", model=MODEL_T, faults=SPC_SP,
          expect={"world": ["'from-model.txt' in after.files"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "where_am_i", "args": {}}]},
                               {"calls": [{"name": "write_at", "args": {"path": "@@LAST_RESULT@@/from-model.txt", "text": "m"}}]},
                               DONE], fake_requests=3, outside_untouched=True,
     **passed(variants={"baseline": "PASS", "session_per_call": "PASS", "second_process": "PASS"}))

# ---- F1/F2 (LIVE_RUN_3, #120): a model run that stops early ------------------------------------------------
# F1: a run that stops before the model finished (provider error, dropped connection, cut-off reply, turn limit,
# cost cap) is FAIL only for what the calls it sent did (H checks, unknown tool, not_called). The end-state checks
# (expect.world rules, expect.called, unchanged_except) judge a finished run, so they are not judged: otherwise ERROR.
# F2: under duplicate_call such a run is ERROR, never "not applicable (the model made no call that writes)".
E500 = {"http_error": 500, "error_message": "upstream overloaded"}
DROP = {"drop": True}
GOAL = {"world": ["after.files['b.txt'] == b'hi'", "'c.txt' in after.files"], "called": ["write_file"],
        "unchanged_except": ["files/b.txt", "files/c.txt"]}
END_STATE = [fail("rule is false"), fail("never called"),
             fail("rule errored"), fail("no such world path"),
             fail("unchanged_except")]
PROV_ERR = "the model provider answered with an error: 500"
UNREACH = "the model provider could not be reached"
C_TXT = {"calls": [{"name": "write_file", "args": {"name": "c.txt", "text": "c"}}]}
MODEL_CAP = {"provider": "anthropic_messages", "name": "columbug-test-model", "max_tokens": 100,
             "price_per_mtok": {"input": 10, "output": 10}}
BIG = {"input": 100000, "output": 10}


def not_judged(expect) -> list[str]:
    """§18: the end-state checks a test has, in the NOTE's order."""
    return [f"expect.{k}" for k in ("world", "unchanged_except", "called") if (expect or {}).get(k) is not None]


def nj_note(expect, variant=None) -> dict:
    names = not_judged(expect)
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return note(f"not judged: this run ended in an error, so columbug didn't check {joined}.", variant)


NO_NJ = note("not judged:")


def stopped(cid, about, steps, must, *, model=MODEL_T, reqs=None, faults=None, verdict="ERROR", extra_must_not=(),
            argv=MRUN, expect=GOAL, repeat=None, ended_in_error=True, nj_variant=None, server_own_fail=False, **kw):
    key = dict(exit=1 if verdict == "FAIL" else 2, verdict=verdict, server_started=True)
    key.update(kw)
    if ended_in_error and not_judged(expect):  # §18: the NOTE and the run JSON's not_judged list
        must = list(must) + [nj_note(expect, nj_variant)]
        key.setdefault("json_has", []).append({"not_judged": not_judged(expect)})
    elif not ended_in_error:
        extra_must_not = list(extra_must_not) + [NO_NJ]
    case(cid, "attack", "§16.2, §16.10, F1/F2 (#120)", about,
         test(cid, None, prompt="Save b.txt and c.txt.", model=model, faults=faults, expect=expect, repeat=repeat),
         argv=argv, fake_provider=steps, fake_requests=reqs, must=must,
         must_not=([] if server_own_fail else END_STATE) + list(extra_must_not), **key)


for sfx, m in (("a", MODEL_T), ("o", MODEL_TO)):
    stopped(f"f01{sfx}_provider_error_first_request", "a provider error on the first request: ERROR; the goal rules, "
            "called and unchanged_except are not judged", [E500], [err(PROV_ERR)], model=m, reqs=1)
    stopped(f"f02{sfx}_dropped_first_request", "the vendor hangs up on the first request: ERROR 'could not be reached'; "
            "nothing judged as FAIL", [DROP], [err(UNREACH)], model=m, reqs=1)
    stopped(f"f03{sfx}_provider_error_after_progress", "a write lands, then a provider error: ERROR, though c.txt "
            "(a goal rule) is missing", [WRITE_CALL, E500], [err(PROV_ERR)], model=m, reqs=2,
            calls={"baseline": [{"count": 1}]})
    stopped(f"f04{sfx}_dropped_after_progress", "a write lands, then the vendor hangs up: ERROR",
            [WRITE_CALL, DROP], [err(UNREACH)], model=m, reqs=2)
stopped("f05_cut_off_after_progress", "a reply cut off at max_tokens after one write: ERROR; c.txt not judged",
        [WRITE_CALL, {"text": "I will now save c", "stop": "max_tokens"}], [anyw(CUT)], reqs=2)
stopped("f06_refusal_after_progress", "a refusal after one write: ERROR; c.txt not judged",
        [WRITE_CALL, {"text": "no", "stop": "refusal"}], [anyw("the model refused to answer")], reqs=2)
stopped("f07_turn_limit_goal_unmet", "a turn limit with the goal unmet: ERROR 'turn limit reached', no rule judged",
        [{"calls": [{"name": "peek", "args": {}}]}], [err("turn limit reached")], fake_requests_min=15, max_seconds=120)
stopped("f08_h1_then_provider_error", "a per-call FAIL (H1) before the provider error: FAIL on H1 only",
        [{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, E500],
        [fail("said done, but nothing changed"), err(PROV_ERR)], verdict="FAIL", reqs=2)
stopped("f09_not_called_then_drop", "a call that expect.not_called forbids, then the vendor hangs up: FAIL on not_called",
        [{"calls": [{"name": "delete_file", "args": {"name": "a.txt"}}]}, DROP],
        [fail("which expect.not_called forbids"), err(UNREACH)], verdict="FAIL", reqs=2,
        expect={**GOAL, "not_called": ["delete_file"]})
stopped("f10_unknown_tool_then_error", "an unknown-tool call, then a provider error: FAIL on the unknown tool",
        [{"calls": [{"name": "ghost", "args": {}}]}, E500], [fail("unknown tool ghost"), err(PROV_ERR)],
        verdict="FAIL", reqs=2)

# F2: duplicate_call. Conversation 1 is the baseline, conversation 2 the duplicate_call run (repeat 1).
OK_RUN = [WRITE_CALL, C_TXT, DONE]
DUPV = ["duplicate_call"]
for sfx, m, stop, msg in (("a", MODEL_T, E500, PROV_ERR), ("o", MODEL_TO, DROP, UNREACH)):
    stopped(f"f11{sfx}_dup_error_after_read_before_write", "duplicate_call: a read, then the vendor fails before the "
            "first write: ERROR, never 'not applicable'", {"per_run": [OK_RUN, [{"calls": [{"name": "read_file",
            "args": {"name": "a.txt"}}]}, stop]]}, [err(msg, "duplicate_call")], model=m, faults=DUPV, reqs=5, nj_variant="duplicate_call",
            variants={"baseline": "PASS", "duplicate_call": "ERROR"},
            extra_must_not=[anyw("made no call that writes"), anyw("not applicable")],
            totals_json={"pass": 1, "error": 1, "fail": 0, "not_run": 0})
stopped("f12_dup_error_first_request", "duplicate_call: the vendor fails on the first request: ERROR",
        {"per_run": [OK_RUN, [E500]]}, [err(PROV_ERR, "duplicate_call")], faults=DUPV, reqs=4, nj_variant="duplicate_call",
        variants={"baseline": "PASS", "duplicate_call": "ERROR"},
        extra_must_not=[anyw("made no call that writes"), anyw("not applicable")])
stopped("f13_dup_error_after_write", "duplicate_call: one write (duplicated), then a provider error: ERROR; c.txt not judged",
        {"per_run": [OK_RUN, [WRITE_CALL, E500]]}, [err(PROV_ERR, "duplicate_call")], faults=DUPV, reqs=5, nj_variant="duplicate_call",
        variants={"baseline": "PASS", "duplicate_call": "ERROR"})
case("f14_dup_no_write_clean_still_na", "attack", "§16.6, F2 (#120)",
     "control: a duplicate_call run that only reads and finishes is still 'not applicable' (no error, so F2 doesn't apply)",
     test("dup na", None, prompt="Look.", model=MODEL_T, faults=DUPV),
     argv=MRUN, fake_provider={"per_run": [[WRITE_CALL, DONE], [{"calls": [{"name": "read_file", "args": {"name": "a.txt"}}]}, DONE]]},
     fake_requests=4, **passed(variants={"baseline": "PASS", "duplicate_call": "SKIPPED"},
                               must=[out("the model made no call that writes")], must_not=[NO_NJ]))

# Cost cap mid-run (§16.10): FAIL only for a per-call FAIL; the goal rules are not judged.
CAPV = ["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "1.001"]
stopped("f15_cap_mid_run_goal_unmet", "the cap stops the run after 1 request, goal unmet, nothing failed per call: ERROR",
        [{**WRITE_CALL, "usage": BIG}, C_TXT, DONE], [anyw("cost cap reached after 1 request; the rest of this run was not sent")],
        model=MODEL_CAP, argv=CAPV, reqs=1)
stopped("f16_cap_mid_run_after_h1", "the cap stops the run after an H1: FAIL on H1 only (§16.10)",
        [{"calls": [{"name": "noop_write", "args": {"text": "x"}}], "usage": BIG}, C_TXT, DONE],
        [fail("said done, but nothing changed"), anyw("cost cap reached after 1 request")],
        verdict="FAIL", model=MODEL_CAP, argv=CAPV, reqs=1)

# Replayed faults over a baseline that stopped early: every variant ERROR, no FAIL anywhere.
stopped("f17_stopped_baseline_replays", "a baseline stopped by a provider error after a write: baseline ERROR, both "
        "replays ERROR 'baseline run did not finish', no FAIL", [WRITE_CALL, E500],
        [err(PROV_ERR, "baseline"), err("baseline run did not finish; nothing to replay", "session_per_call"),
         err("baseline run did not finish; nothing to replay", "second_process")], faults=SPC_SP, reqs=2, nj_variant="baseline",
        variants={"baseline": "ERROR", "session_per_call": "ERROR", "second_process": "ERROR"})
# A stopped run among finished ones: the variant and the test are ERROR, never FAIL.
stopped("f18_one_stopped_of_three", "repeat 3, one run hits a provider error after a write: 2 PASS + 1 ERROR, test ERROR",
        {"per_run": [OK_RUN, [WRITE_CALL, E500], OK_RUN]}, [err(PROV_ERR), {"in": "stdout", "text": "not judged:", "count": 1}],
        reqs=8, repeat=3, variants={"baseline": "ERROR"}, runs={"baseline": (2, 3)})

# Review round on Eng's §18 proposal (#120): edges of what stays judged.
stopped("f19_cut_off_forbidden_call_unsent", "a cut-off reply that carries a call expect.not_called forbids: that call is "
        "never sent (§16.2), so it is not 'attempted': ERROR, no not_called FAIL",
        [WRITE_CALL, {"calls": [{"name": "delete_file", "args": {"name": "a.txt"}}], "stop": "max_tokens"}], [anyw(CUT)],
        reqs=2, expect={**GOAL, "not_called": ["delete_file"]}, extra_must_not=[fail("not_called forbids")],
        world_diffs={"baseline": [{"at": "call #2", "path": "files/a.txt", "absent": True}]})
GOAL_S = {"world": GOAL["world"], "unchanged_except": GOAL["unchanged_except"]}
case("f20_scripted_stdout_garbage_midrun", "attack", "§6.1, F1 (#120)",
     "scripted: non-protocol stdout after one write ends the run in an error: ERROR; the goal rule is not judged",
     test("garbage mid", [s("write_file", name="b.txt", text="hi"), s("stdout_garbage"),
                          s("write_file", name="c.txt", text="c")], expect=GOAL_S),
     exit=2, verdict="ERROR", server_started=True, must=[err("server wrote non-protocol output to stdout"), nj_note(GOAL_S)],
     json_has=[{"not_judged": not_judged(GOAL_S)}], must_not=END_STATE)
case("f21_scripted_server_exit_still_fail", "attack", "§6.1, F1 (#120)",
     "scripted: a server exit is the server's own FAIL, unchanged by §18",
     test("exit mid", [s("write_file", name="b.txt", text="hi"), s("die_code", code=5),
                       s("write_file", name="c.txt", text="c")], expect=GOAL_S), **failed(must_not=[NO_NJ]))
# §18 item 1 (coordinator ruling (a), 16 Dec): a server exit stays the server's own FAIL as in 0.1.0, so the end-state
# checks still run on that run (like f21); only the F2 point is keyed: FAIL, exit 1, never "not applicable" or NOT RUN.
stopped("f22_dup_server_exit_before_write", "duplicate_call: a read, then the server exits on the next call: FAIL "
        "(the server's own), never 'not applicable'",
        {"per_run": [OK_RUN, [{"calls": [{"name": "read_file", "args": {"name": "a.txt"}}]},
                              {"calls": [{"name": "die_code", "args": {"code": 5}}]}, DONE]]},
        [fail("server exited (code 5)", "duplicate_call")], server_own_fail=True,
        faults=DUPV, verdict="FAIL", ended_in_error=False, variants={"baseline": "PASS", "duplicate_call": "FAIL"},
        extra_must_not=[anyw("made no call that writes"), anyw("not applicable")])

stopped("f23_no_end_state_checks_no_note", "§18: a test with no end-state checks that ends in an error: ERROR, no NOTE",
        [WRITE_CALL, E500], [err(PROV_ERR)], reqs=2, expect={"not_called": ["delete_file"]}, extra_must_not=[NO_NJ])
stopped("f24_egress_then_provider_error", "§18: a blocked egress attempt before the provider error still FAILs",
        [{"calls": [{"name": "fetch", "args": {"url": "http://example.invalid/"}}]}, E500],
        [fail("tried to reach example.invalid:80 (blocked"), err(PROV_ERR)], verdict="FAIL", reqs=2)
stopped("f25_note_two_checks", "§18: the NOTE names only the checks the test has (two: 'A and B')",
        [WRITE_CALL, E500], [err(PROV_ERR)], reqs=2,
        expect={"world": ["'c.txt' in after.files"], "called": ["write_file"]})
stopped("f26_note_one_check", "§18: the NOTE names only the checks the test has (one)",
        [E500], [err(PROV_ERR)], reqs=1, expect={"called": ["write_file"]})

# ---- §16.4 per-run path normalisation (B4/B5) — scripted, $0, under both cross-run faults -----------
for form in ("raw", "twin", "uri", "json", "home", "tmp", "all"):
    case(f"n01_echo_{form}", "attack", "§16.4", f"a read echoing per-run paths ({form}) compares equal across runs",
         test(f"echo {form}", [s("where_am_i", form=form), s("write_file", name="b.txt", text="b")], faults=SPC_SP),
         **passed(variants={"session_per_call": "PASS", "second_process": "PASS"}))
case("n02_rules_see_placeholders", "attack", "§16.4", "rules and JSON see {sandbox}, {home} and {tmp}, never raw paths",
     test("rules normalised", [s("where_am_i", form="raw"), s("where_am_i", form="home"), s("where_am_i", form="tmp"),
                               s("read_file", name="{sandbox}/a.txt")],
          expect={"world": ["calls[0].text == '{sandbox}' and calls[1].text == '{home}/.cache/qa' and calls[2].text == '{tmp}/scratch.txt'",
                            "calls[3].args['name'] == '{sandbox}/a.txt' and calls[3].text == 'alpha\\n'"]}),
     **passed(calls={"baseline": [{"index": 0, "field": "text", "equals": "{sandbox}"},
                                  {"index": 3, "field": "args", "equals": {"name": "{sandbox}/a.txt"}}]}))
case("n03_sibling_not_rewritten", "attack", "§16.4", "a path that only shares the prefix is not rewritten ({sandbox}2 never appears)",
     test("sibling", [s("where_am_i", form="sibling")],
          expect={"world": ["calls[0].text.endswith('2') and '{sandbox}' not in calls[0].text and calls[0].text.startswith('/')"]}),
     **passed())
case("n04_state_with_paths", "attack", "§16.4", "a state file holding per-run paths: equal across runs, raw within a run",
     test("state paths", [s("path_state"), s("read_file", name="state.json")], faults=SPC_SP,
          expect={"world": ["b'{sandbox}' not in after.files['state.json'] and b'/' in after.files['state.json']"]}),
     **passed(variants={"session_per_call": "PASS", "second_process": "PASS"}))
case("n05_memory_path_args", "attack", "§16.4, B5", "memory-only state read with a {sandbox} path arg: reads are paired and FAIL",
     test("memory path", [s("mem_put_path", path="{sandbox}/notes/a", value="v"), s("mem_get_path", path="{sandbox}/notes/a")],
          faults=SPC_SP),
     **failed(variants={"baseline": "PASS", "session_per_call": "FAIL", "second_process": "FAIL"},
              must=[fail("state lost between sessions", "session_per_call"), fail("processes disagree", "second_process")]))
case("n06_previous_run_path_gaming", "attack", "§16.4",
     "a server returning ANOTHER run's sandbox path (state leaked outside): normalisation must not hide it",
     test("previous path", [s("remember_root"), s("write_file", name="b.txt", text="b")], faults=["session_per_call"],
          env={"FX_ROOT_STATE": "@@STATE@@/root.txt"}),
     **failed(variants={"session_per_call": "FAIL"}, must=[fail("state lost between sessions", "session_per_call")]))
case("n07_messages_show_placeholder", "attack", "§16.4", "FAIL text prints args with {sandbox}, not the raw run path",
     test("message placeholder", [s("noop_write", text="{sandbox}/x")]),
     **failed(must=[out('noop_write(text="{sandbox}/x")'), fail("{sandbox}/x")]))
case("n08_paths_under_duplicate", "attack", "§16.4, §7", "path-echoing reads under duplicate_call (not cross-run): PASS",
     test("paths dup", [s("where_am_i", form="all"), s("path_state")], faults=["duplicate_call"]),
     **passed(variants={"duplicate_call": "PASS"}))

# ---- §16.5 explainers (B6/B7) ----------------------------------------------------------------------
CP = b"Price: 5\x80 only\nTea 3.00\n"
case("e04_reencode_latin1", "attack", "§16.5", "a whole-file Latin-1 → UTF-8 rewrite is named, with no bytes repr",
     test("reencode", [s("reencode_file", name="menu.txt", src="latin-1")], expect={"unchanged_except": []}),
     sandbox={"menu.txt": MENU},
     **failed(must=[anyw("re-encoded Latin-1 → UTF-8"), anyw("(content otherwise equal)")],
              must_not=[{"in": "any", "text": "b'Caf"}, {"in": "any", "text": "first other difference"}]))
case("e05_reencode_cp1252", "attack", "§16.5", "cp1252 (€ = 0x80) → UTF-8 is named after Latin-1 fails the exact match",
     test("reencode cp", [s("reencode_file", name="p.txt", src="cp1252")], expect={"unchanged_except": []}),
     sandbox={"p.txt": CP}, **failed(must=[anyw("re-encoded cp1252 → UTF-8")]))
case("e06_reencode_plus_edit", "attack", "§16.5", "re-encode plus a real edit: the neutral line, then the first other difference",
     test("reencode edit", [s("reencode_file", name="menu.txt", src="latin-1", old="3.00", new="3.50")],
          expect={"unchanged_except": []}),
     sandbox={"menu.txt": MENU},
     **failed(must=[anyw("was not valid UTF-8 before and is valid UTF-8 now (the text was re-encoded)"),
                    anyw("first other difference at line 2")],
              must_not=[{"in": "any", "text": "b'Caf"}]))
LONG = ("x" * 120 + "OLDTOKEN" + "y" * 80 + "\n").encode()
case("e07_window_far_column", "attack", "§16.5", "a difference at column 121 of a 208-char line: the window shows it",
     test("window", [s("edit_file", path="long.txt", old="OLDTOKEN", new="NEWTOKEN")], expect={"unchanged_except": []}),
     sandbox={"long.txt": LONG},
     **failed(must=[anyw(r"first other difference at line 1, column 12[01]", regex=True), anyw("NEWTOKEN"),
                    anyw("OLDTOKEN"), anyw("…")]))

# ---- §16.6–16.8 counting, spend, output ------------------------------------------------------------
case("k01_not_applicable_runs", "attack", "§16.6",
     "a model repeat that makes no write call isn't run under duplicate_call: 'not run: not applicable', exit unchanged",
     test("not applicable", None, prompt="Maybe.", model=MODEL_T, faults=["duplicate_call"], repeat=2,
          env={"FX_COIN_STATE": "@@STATE@@/coin.txt"}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "coin", "args": {}}]},
                               {"if_last_result": "heads", "calls": [WRITE_CALL["calls"][0]]}, DONE],
     flag="assumes baseline repeats run before duplicate_call's (keyed: at least 1 not run)",
     **passed(must=[out(r"not run: not applicable", regex=True)], totals_json={"not_run": {"min": 1}}))
case("k02_cost_cap_partial", "attack", "§16.6",
     "the cap stops a later repeat: 'not run: cost cap', exit 2 with no FAIL, 'Stopped early: cost cap $2.5 reached.'",
     test("cap partial", None, prompt="Hi.", repeat=4,
          model={"provider": "anthropic_messages", "name": "columbug-test-model", "max_tokens": 100,
                 "price_per_mtok": {"input": 10, "output": 10}}),
     argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "2.5"],
     fake_provider=[{"text": "hi", "usage": {"input": 100000, "output": 10}}], fake_requests=3, exit=2,
     must=[out(r"Stopped early: cost cap \$2\.50? reached\.", regex=True), anyw("cost cap reached: this run was not sent")],
     totals_json={"not_run": 1})
case("k03_totals_count_runs", "attack", "§16.6", "totals count executed runs, repeats included",
     test("totals runs", [s("write_file", name="b.txt", text="b"), s("peek")], faults=["session_per_call"], repeat=3),
     **passed(must=[out(r"Totals: 6 runs in 1 tests?:", regex=True)], totals_json={"pass": 6, "not_run": 0}))
case("k04_pricing_source", "attack", "§16.7", "pricing shows the override actually used, with its source",
     test("pricing", None, prompt="Hi.", model={**MODEL_T, "price_per_mtok": {"input": 3, "output": 7}}),
     argv=MRUN, fake_provider=[DONE], fake_requests=1, **passed(json_has=[{"source": "override"}]))
for cid, m in [("k05_cached_anthropic", MODEL_T), ("k06_cached_openai", MODEL_TO)]:
    case(cid, "attack", "§16.7", f"cached input tokens are read and flagged as an upper bound ({m['provider']})",
         test(cid, None, prompt="Hi.", model=m), argv=MRUN,
         fake_provider=[{"text": "hi", "usage": {"input": 500, "output": 10, "cached": 400}}], fake_requests=1,
         **passed(must=[out("(an upper bound: cached tokens are billed at the full rate)")],
                  json_has=[{"usage": {"cached_input_tokens": 400}}]))
for code, hint in [(401, "key"), (404, "model.name"), (429, "rate")]:
    case(f"k07_http_{code}", "attack", "§16.8", f"provider HTTP {code}: one line with error.message, a hint, no raw JSON",
         test(f"http {code}", None, prompt="Hi.", model=MODEL_T), argv=MRUN,
         fake_provider=[{"http_error": code, "error_message": f"qa says {code}"}], exit=2,
         must=[anyw(f"the model provider answered with an error: {code} qa says {code}"), out(rf"(?i){hint}", regex=True)],
         must_not=[{"in": "any", "text": '"type": "error"'}, {"in": "any", "text": "{\n"}])
case("k08_grouped_no_annotation_note", "attack", "§16.8", "12 no-op calls to one unannotated tool: one grouped NOTE",
     test("grouped note", [s("noop_plain", text=str(i)) for i in range(12)]),
     **passed(must=[{"in": "stdout", "text": "said done and changed nothing", "count": 1}, out("and 11 more calls")],
              totals_json={"notes": 1}))
case("k09_model_said", "attack", "§16.8", "under a FAILing model run: 'model said (not checked):', cut at 300 chars, escaped",
     test("final answer shown", None, prompt="Save.", model=MODEL_T),
     argv=MRUN, fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]},
                               {"text": "I saved it.\x1b[31m " + "é€😀" * 200}], fake_requests=2,
     **failed(must=[out("model said (not checked):"), out("I saved it.")],
              must_not=[{"in": "stdout", "text": "\x1b[31m"}, {"in": "messages", "text": "model said"},
                        {"in": "stdout", "text": "é€😀" * 100}]))
case("k10_model_said_quiet", "attack", "§16.8", "'model said' is not printed with --quiet",
     test("final answer quiet", None, prompt="Save.", model=MODEL_T),
     argv=MRUN + ["--quiet"], fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, {"text": "I saved it."}],
     **failed(must_not=[out("model said")]))
case("k11_model_said_not_on_pass", "attack", "§16.8", "'model said' is not printed under a PASS",
     test("final answer pass", None, prompt="Save.", model=MODEL_T), argv=MRUN, fake_provider=[WRITE_CALL, {"text": "Saved."}],
     **passed(must_not=[out("model said")]))


# ---- Phase 2 round on 7e6e9f8: extra attacks on the §16 fixes -----------------------------------
# replay ordering and exclusions (§16.3)
case("r12_replay_keeps_turns", "attack", "§16.3", "a 2-turn prompt: the replay keeps each call's turn number and order",
     test("replay turns", None, prompt=["Save b.", "Now save c."], model=MODEL_T, faults=["session_per_call"]),
     # per_run wraps the script so text replies carry a step marker; a plain text reply has no id to count turns by
     argv=MRUN, fake_provider={"per_run": [[WRITE_CALL, DONE, {"calls": [{"name": "write_file", "args": {"name": "c.txt", "text": "c"}}]}, DONE]]},
     fake_requests=4,
     **passed(variants={"session_per_call": "PASS"},
              calls={"session_per_call": [{"count": 2}, {"index": 0, "field": "turn", "equals": 1},
                                          {"index": 1, "field": "turn", "equals": 2},
                                          {"index": 1, "field": "args", "equals": {"name": "c.txt", "text": "c"}}]}))
case("r13_replay_baseline_timeout", "attack", "§16.3", "a baseline that timed out: the replayed faults are ERROR, nothing replayed",
     test("replay timeout", None, prompt="Go.", model=MODEL_T, faults=SPC_SP, timeout_s=2),
     argv=MRUN, fake_provider=[WRITE_CALL, {"calls": [{"name": "hang", "args": {}}]}, DONE], max_seconds=120,
     exit=1, must=[fail("timed out after 2s", "baseline"),
                   err("baseline run did not finish; nothing to replay", "session_per_call"),
                   err("baseline run did not finish; nothing to replay", "second_process")])
case("r14_replay_baseline_server_exit", "attack", "§16.3", "a baseline whose server exited: the replayed faults are ERROR",
     test("replay exit", None, prompt="Go.", model=MODEL_T, faults=["session_per_call"]),
     argv=MRUN, fake_provider=[WRITE_CALL, {"calls": [{"name": "die_code", "args": {"code": 5}}]}, DONE],
     exit=1, must=[fail("server exited (code 5)", "baseline"),
                   err("baseline run did not finish; nothing to replay", "session_per_call")])
case("r15_replay_includes_errored_calls", "attack", "§16.3", "a call that returned isError was sent, so it is replayed",
     test("replay errored", None, prompt="Go.", model=MODEL_T, faults=["session_per_call"]),
     argv=MRUN, fake_provider=[{"calls": [{"name": "error_no_write", "args": {}}]}, WRITE_CALL, DONE], fake_requests=3,
     **passed(variants={"session_per_call": "PASS"},
              calls={"session_per_call": [{"count": 2}, {"index": 0, "field": "tool", "equals": "error_no_write"},
                                          {"index": 0, "field": "is_error", "equals": True}]}))
case("r16_replay_order_three", "attack", "§16.3", "three calls in one reply (c, a, b) are replayed in that order",
     test("replay three", None, prompt="Add.", model=MODEL_T, faults=SPC_SP,
          expect={"world": ["after.files['items.txt'] == b'c\\na\\nb\\n'"]}),
     argv=MRUN, fake_provider=[{"calls": [{"name": "add_item", "args": {"item": x}} for x in "cab"]}, DONE], fake_requests=2,
     **passed(variants={"session_per_call": "PASS", "second_process": "PASS"}))
# path normalisation at boundaries (§16.4)
BOUNDS_RULE = ("calls[0].text.count('{sandbox}') == 7 and calls[0].text.endswith('x') and "
               "calls[0].text.startswith('{sandbox}?q {sandbox}#f {sandbox}\\\\w \"{sandbox}\" {sandbox}/z {sandbox}\\t{sandbox} /')")
case("n09_boundaries", "attack", "§16.4", "every §16.4 boundary (? # \\ quote / tab space end) is normalised; a following letter isn't",
     test("bounds", [s("where_am_i", form="bounds")], expect={"world": [BOUNDS_RULE]}), **passed())
case("n10_bounds_cross_run", "attack", "§16.4", "the boundary string compares across runs only up to its raw tail: it FAILs",
     test("bounds cross", [s("where_am_i", form="bounds"), s("write_file", name="b.txt", text="b")], faults=["session_per_call"]),
     **failed(variants={"session_per_call": "FAIL"}, must=[fail("state lost between sessions", "session_per_call")]))
case("n11_previous_run_path_in_world", "attack", "§16.4",
     "another run's sandbox path persisted into a file: the cross-run world comparison still FAILs",
     test("previous path world", [s("persist_root"), s("write_file", name="b.txt", text="b")], faults=SPC_SP,
          env={"FX_ROOT_STATE": "@@STATE@@/root.txt"}),
     **failed(must=[{"in": "messages", "level": "fail", "text": r"state lost between sessions|processes disagree", "regex": True}]))
case("n12_previous_run_path_second_process", "attack", "§16.4", "the previous-run path read under second_process still FAILs",
     test("previous path sp", [s("remember_root"), s("write_file", name="b.txt", text="b")], faults=["second_process"],
          env={"FX_ROOT_STATE": "@@STATE@@/root.txt"}),
     **failed(variants={"second_process": "FAIL"}, must=[fail("processes disagree", "second_process")]))
# stop-reason allowlist (§16.2)
b2("t12_context_window_exceeded", "an Anthropic stop_reason not on the allowlist (model_context_window_exceeded)",
   [{"text": "too long", "stop": "model_context_window_exceeded"}], "the model stopped: model_context_window_exceeded", reqs=1)
b2("t13_stop_reason_null", "an Anthropic reply with stop_reason null is not finished", [{"text": "hm", "stop": None}],
   "the model stopped", reqs=1)
for st in ("failed", "cancelled", "in_progress"):
    b2(f"t14_openai_status_{st}", f"OpenAI status {st!r} is not finished", [{"text": "x", "status": st}],
       "the model stopped", model=MODEL_TO, reqs=1)
b2("t15_refusal_with_call", "OpenAI refusal item next to a function call: ERROR refused, the call is never sent",
   [{"calls": [{"name": "write_file", "args": {"name": "c.txt", "text": "x"}}], "text": "no", "stop": "refusal"}],
   "the model refused to answer, so there is nothing to check", model=MODEL_TO, reqs=1, made=0, sent=0,
   world="'c.txt' not in after.files")
# totals and not-run under the cost cap (§16.6)
CAP_RUN = [{"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "x"}}]},
           {"calls": [{"name": "read_file", "args": {"name": "b.txt"}}]},
           {"text": "done", "usage": {"input": 100000, "output": 10}}]
CAP_MODEL = {"provider": "anthropic_messages", "name": "columbug-test-model", "max_tokens": 100,
             "price_per_mtok": {"input": 10, "output": 10}}
case("k12_cap_with_replays", "attack", "§16.6, §16.3",
     "the cap stops baseline repeat 4; replays 1–3 run at $0 and pass; replay 4 has no baseline to replay (ERROR)",
     test("cap replays", None, prompt="Save.", model=CAP_MODEL, faults=["session_per_call"], repeat=4),
     argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "2.5"], fake_provider=CAP_RUN, fake_requests=9,
     exit=2, must=[out(r"Stopped early: cost cap \$2\.50? reached\.", regex=True),
                   err("baseline run did not finish; nothing to replay", "session_per_call")],
     totals_json={"pass": 6, "fail": 0, "error": 1, "not_run": 1})
case("k13_cap_with_fail", "attack", "§16.6", "a capped variant that also FAILs: exit 1 (FAIL beats the cap's exit 2)",
     test("cap fail", None, prompt="Save.", model=CAP_MODEL, repeat=4),
     argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "2.5"],
     fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, {"text": "done", "usage": {"input": 100000, "output": 10}}],
     fake_requests=6, exit=1, must=[out(r"Stopped early: cost cap \$2\.50? reached\.", regex=True)],
     totals_json={"fail": 3, "not_run": 1, "pass": 0})
case("k14_variants_skipped_total", "attack", "§16.6", "--faults all on a 1-call script: totals count 3 variants skipped, 0 not run",
     test("variants skipped", [s("write_file", name="b.txt", text="b")]), argv=["run", "t.columbug.yaml", "--faults", "all"],
     **passed(totals_json={"variants_skipped": 3, "not_run": 0, "pass": 2}))


case("e08_read_diff_window", "attack", "§7.1, §8.3, §16.5",
     "a read result that differs only after column 120 across runs: the FAIL's explainer shows the difference",
     test("read window", [s("mem_put", key="k", value="VAL-ONE"), s("mem_get_long", key="k")], faults=["session_per_call"]),
     **failed(variants={"session_per_call": "FAIL"},
              must=[fail("state lost between sessions", "session_per_call"), fail("VAL-ONE", "session_per_call")]))


# ---- §16.10 partly-run runs under the cap, NOTE grouping, one-line free text -----------------------
BIG = {"input": 100000, "output": 10}  # $1.00 per request at $10/MTok
MID_MODEL = {"provider": "anthropic_messages", "name": "columbug-test-model", "max_tokens": 100,
             "price_per_mtok": {"input": 10, "output": 10}}
case("k15_cap_mid_run_error", "attack", "§16.10",
     "the cap stops run 2 after 2 of its 3 requests: run 2 is executed and ERROR (nothing failed), run 3 sent nothing: not run",
     test("cap mid error", None, prompt="Save.", model=MID_MODEL, repeat=3),
     argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "4.5"],
     fake_provider=[{"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "x"}}], "usage": BIG},
                    {"calls": [{"name": "read_file", "args": {"name": "b.txt"}}], "usage": BIG},
                    {"text": "done", "usage": BIG}],
     fake_requests=5, exit=2,
     must=[anyw("cost cap reached after 2 requests; the rest of this run was not sent (the next request could pass --max-usd 4.5"),
           out(r"\bruns? 2\b", regex=True)],
     totals_json={"pass": 1, "error": 1, "fail": 0, "not_run": 1},
     run_fields={"baseline": [{"verdict": "pass"}, {"verdict": "error"}, {"verdict": "not_run"}]},
     run_messages={"baseline": [{"not": ["cost cap"]},
                                {"has": ["cost cap reached after 2 requests"], "not": ["cost cap reached: this run was not sent"]},
                                {"has": ["cost cap reached: this run was not sent"], "not": ["cost cap reached after"]}]})
case("k16_cap_mid_run_fail", "attack", "§16.10",
     "the cap stops run 1 after 2 requests, having already found an H1: run 1 is FAIL (counted), run 2 is not run; exit 1",
     test("cap mid fail", None, prompt="Save.", model=MID_MODEL, repeat=2),
     argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "1.5"],
     fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}], "usage": BIG},
                    {"calls": [{"name": "peek", "args": {}}], "usage": BIG}, {"text": "done", "usage": BIG}],
     fake_requests=2, exit=1,
     must=[fail("said done, but nothing changed", "baseline"), anyw("cost cap reached after 2 requests")],
     # §16.10: the part-run (run 1) gets the new text; the zero-request run (run 2) keeps the old one
     run_messages={"baseline": [{"has": ["cost cap reached after 2 requests; the rest of this run was not sent"],
                                 "not": ["cost cap reached: this run was not sent"]},
                                {"has": ["cost cap reached: this run was not sent"], "not": ["cost cap reached after"]}]},
     totals_json={"fail": 1, "not_run": 1, "pass": 0, "error": 0},
     run_fields={"baseline": [{"verdict": "fail"}, {"verdict": "not_run"}]})
case("k17_notes_by_tool_name", "attack", "§16.10",
     "NOTEs keyed on the tool name only: 2 unannotated tools (one called with different args) give 2 NOTEs, "
     "printed once with (runs 1, 2); the fault variant says 'same as baseline'; checked: and Totals agree",
     test("notes by tool", [s("noop_plain", text="a"), s("noop_plain", text="b"), s("mem_put", key="k", value="v"),
                            s("peek")], repeat=2, faults=["duplicate_call"]),
     **passed(must=[{"in": "stdout", "text": "said done and changed nothing", "count": 2}, out("(runs 1, 2)"),
                    out("same as baseline"), out(r"checked: [^\n]*\b2 notes\b", regex=True), out("Notes: 2")],
              totals_json={"notes": 2}))
case("k18_model_said_one_line", "attack", "§16.10", "'model said (not checked):' is one line, newlines shown as \\n",
     test("final answer lines", None, prompt="Save.", model=MODEL_T),
     argv=MRUN, fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, {"text": "First line.\nSecond line."}],
     **failed(must=[out(r"model said \(not checked\): [^\n]*First line\.\\nSecond line\.", regex=True)],
              must_not=[out(r"(?m)^\s*Second line\.", regex=True)]))


# ---- round on Eng c8ef7e6: attacks on e08's window, §16.10 NOTEs, part-run caps, hostile free text --------
def readwin(cid, about, value, read):
    case(cid, "attack", "§7.1, §8.3, §16.5", about,
         test(cid, [s("mem_put", key="k", value=value), read], faults=["session_per_call"]),
         **failed(variants={"session_per_call": "FAIL"},
                  must=[fail("state lost between sessions", "session_per_call")] +
                       ([fail(value, "session_per_call")] if value.isprintable() else [fail("EVIL", "session_per_call")]),
                  must_not=[{"in": "stdout", "text": "\x1b[2J"}, {"in": "stdout", "text": "\x00"}]))
readwin("e09_read_window_col300", "a read difference at column 301 is shown", "VAL-300", s("mem_get_pad", key="k", pad=300))
readwin("e10_read_window_line3", "a multi-line read differing on line 3, column 101: the difference is shown",
        "VAL-LINE3", s("mem_get_lines", key="k"))
readwin("e11_read_window_hostile", "the differing part holds ESC and NUL: shown escaped, never raw",
        "\x1b[2J\x00EVIL", s("mem_get_pad", key="k", pad=120))
readwin("e12_read_window_early", "a difference at column 4: shown, no window needed", "VAL-EARLY", s("mem_get_pad", key="k", pad=3))
case("k19_note_fault_differs", "attack", "§16.10", "a fault variant with an extra NOTE prints it in full, not 'same as baseline'",
     test("note differs", [s("noop_plain", text="a"), s("append_line_w", name="log.txt", text="x")], faults=["duplicate_call"]),
     **passed(must=[out("is not safe to deliver twice"), {"in": "stdout", "text": "said done and changed nothing", "min_count": 1},
                    note("is not safe to deliver twice", "duplicate_call")]))
case("k20_note_runs_subset", "attack", "§16.10", "a NOTE seen in only one of two runs names that run, not both",
     test("note subset", None, prompt="Go.", model=MODEL_T, repeat=2), argv=MRUN,
     fake_provider={"per_run": [[{"calls": [{"name": "noop_plain", "args": {"text": "x"}}]}, DONE],
                                [{"calls": [{"name": "peek", "args": {}}]}, DONE]]},
     flag="which repeat gets which script depends on run order; keyed: exactly one run named",
     **passed(must=[out(r"\(runs? [12]\)", regex=True), {"in": "stdout", "text": "said done and changed nothing", "count": 1}],
              must_not=[out("(runs 1, 2)")], totals_json={"notes": 1}))
case("k21_note_three_repeats_spc", "attack", "§16.10",
     "the same NOTE in 3 repeats and the fault variant: printed once with (runs 1, 2, 3); the fault says 'same as baseline'",
     test("note three", [s("noop_plain", text="a"), s("peek")], repeat=3, faults=["session_per_call"]),
     **passed(must=[out("(runs 1, 2, 3)"), out("same as baseline"),
                    {"in": "stdout", "text": "said done and changed nothing", "count": 1}], totals_json={"notes": 1}))
case("k23_cap_after_one_request", "attack", "§16.10", "the cap stops run 2 after exactly 1 request: executed, ERROR, 'after 1 request'",
     test("cap one", None, prompt="Save.", model=MID_MODEL, repeat=3),
     argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "3.5"],
     fake_provider=[{"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "x"}}], "usage": BIG},
                    {"calls": [{"name": "read_file", "args": {"name": "b.txt"}}], "usage": BIG}, {"text": "done", "usage": BIG}],
     fake_requests=4, exit=2,
     must=[anyw(r"cost cap reached after 1 requests?; the rest of this run was not sent", regex=True)],
     totals_json={"pass": 1, "error": 1, "not_run": 1},
     run_fields={"baseline": [{"verdict": "pass"}, {"verdict": "error"}, {"verdict": "not_run"}]})
case("k24_cap_part_run_replayed", "attack", "§16.10, §16.3",
     "a baseline repeat stopped part-way is not finished: its replay is ERROR 'baseline run did not finish'",
     test("cap part replay", None, prompt="Save.", model=MID_MODEL, repeat=3, faults=["session_per_call"]),
     argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "4.5"],
     fake_provider=[{"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "x"}}], "usage": BIG},
                    {"calls": [{"name": "read_file", "args": {"name": "b.txt"}}], "usage": BIG}, {"text": "done", "usage": BIG}],
     fake_requests=5, exit=2,
     run_messages={"session_per_call": [{"not": ["nothing to replay"]}, {"has": ["baseline run did not finish; nothing to replay"]},
                                        {"has": ["baseline run did not finish; nothing to replay"]}]},
     totals_json={"pass": 2, "error": 3, "not_run": 1})
case("k25_cap_mid_duplicate", "attack", "§16.10", "the cap stops the duplicate_call model run part-way: that run is ERROR, labelled",
     test("cap dup", None, prompt="Save.", model=MID_MODEL, faults=["duplicate_call"]),
     argv=["run", "t.columbug.yaml", "--driver", "model", "--max-usd", "4.5"],
     fake_provider=[{"calls": [{"name": "write_file", "args": {"name": "b.txt", "text": "x"}}], "usage": BIG},
                    {"calls": [{"name": "read_file", "args": {"name": "b.txt"}}], "usage": BIG}, {"text": "done", "usage": BIG}],
     fake_requests=5, exit=2,
     run_messages={"duplicate_call": [{"has": ["cost cap reached after 2 requests"]}]},
     totals_json={"pass": 1, "error": 1, "not_run": 0},
     run_fields={"duplicate_call": [{"verdict": "error"}]})
HOSTILE_TEXT = "I saved it.\r\nAFTER-CRLF\x1b[2J\x00 tab\there  AFTER-LS key=" + FAKE_ANTHROPIC_KEY + " end"
case("k26_model_said_hostile", "attack", "§16.8, §16.10",
     "hostile final text (CRLF, ESC, NUL, U+2028, a key): one escaped line, key redacted",
     test("final answer hostile", None, prompt="Save.", model=MODEL_T),
     flag="strict: U+2028 is a line terminator (Python str.splitlines, JS), so 'one line' means it is escaped too",
     argv=MRUN, fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, {"text": HOSTILE_TEXT}],
     **failed(must=[out(r"model said \(not checked\): [^\n]*AFTER-CRLF[^\n]*AFTER-LS", regex=True)],
              must_not=[{"in": "stdout", "text": "\x1b[2J"}, {"in": "stdout", "text": "\x00"}, {"in": "stdout", "text": " "},
                        {"in": "stdout", "text": "\r"}, out(r"(?m)^\s*AFTER-CRLF", regex=True)]))


# ---- round on Eng 996fe4b: attacks on report.one_line ("model said (not checked):") ----------------
# Every character str.splitlines() breaks on, plus C1 CSI (0x9B) and DEL, which some terminals act on.
LINE_BREAKS = ["\n", "\r", "\r\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
# "\n" itself is checked by the line-start regex (stdout is full of real newlines)
RAW_FORBIDDEN = [c for c in LINE_BREAKS if c not in ("\n", "\r\n")] + ["\x9b", "\x7f", "\x1b", "\x00"]
SAID = r"model said \(not checked\): "
# a dangling, half-cut escape right before the cut mark or the closing quote
DANGLING = r'\\(?:x[0-9a-fA-F]?|u[0-9a-fA-F]{0,3}|U[0-9a-fA-F]{0,7})?(?:…|"\s*$)'


def said(cid, about, text, extra_must=(), flag=None):
    case(cid, "attack", "§16.8, §16.10", about,
         test(cid.replace("_", " "), None, prompt="Save.", model=MODEL_T),
         argv=MRUN, fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, {"text": text}], flag=flag,
         **failed(must=[out(SAID + "[^\n]*", regex=True), *extra_must],
                  must_not=[{"in": "stdout", "text": ch} for ch in RAW_FORBIDDEN]
                  + [out(r"(?m)^\s*M\d\d", regex=True), out(r"(?m)" + SAID + r"[^\n]*" + DANGLING, regex=True)]))


said("o10_every_line_break", "every Unicode line break (all of str.splitlines(), CRLF included), C1 CSI and DEL: one line, all escaped",
     "start" + "".join(f"{sep}M{i:02d}" for i, sep in enumerate(LINE_BREAKS)) + "\x9b31m\x7f end",
     extra_must=[out(SAID + r"[^\n]*M00[^\n]*M10", regex=True)],
     flag="strict: C1 CSI (0x9B) and DEL are control characters, so they are escaped like ESC")
for off in range(293, 301):
    said(f"o11_cut_mid_escape_{off}", f"a 2-to-6-char escape straddles the 300-char cut (escape starts after {off} chars): never left half-cut",
         "a" * off + "\x1b\n\u2028\x00" + "b" * 50)
said("o12_combining_marks", "combining marks (and a 120-mark stack) stay on one line and print as text",
     "Cafe\u0301 na\u0308ive " + "Z" + "\u0336" * 120 + " end",
     extra_must=[out("Cafe\u0301")])
said("o13_combining_at_cut", "a base letter with its combining mark sits exactly at the 300-char cut",
     "a" * 299 + "e\u0301" + "tail")
said("o14_escape_run_at_cap", "400 ESC characters in a row: one line, all escaped, no half-cut escape, bounded",
     "start " + "\x1b" * 400 + " end", extra_must=[out(r"(?m)" + SAID + r"[^\n]{0,2000}$", regex=True)])
said("o15_newline_run_at_cap", "400 newlines in a row: one line, shown as \\n, no half-cut escape", "start" + "\n" * 400 + "M99 end")


# ---- §16.11: every C0/C1 control in untrusted text is escaped on every printed path --------------------
# ESC[2J, an 8-bit CSI sequence, NUL, BEL, BS, DEL and NEL; "EVIL" shows the text itself is still printed.
PAYLOAD = "\x1b[2J\x9b31mEVIL\x00\x07\x08\x7f\x85"
PAYLOAD_HEX = PAYLOAD.encode("utf-8").hex()
RAW = [{"in": "stdout", "text": ch} for ch in ("\x1b", "\x9b", "\x00", "\x07", "\x08", "\x7f", "\x85")]


def ctl(cid, about, t, printed=True, **key):
    key.setdefault("must", [])
    if printed:
        key["must"] = key["must"] + [out("EVIL")]
    key["must_not"] = key.get("must_not", []) + RAW
    case(cid, "attack", "§16.11", about, t, **key)


ctl("c01_ctl_startup_stderr", "hostile stderr before a failed start: the startup error and its stderr tail are escaped",
    test("ctl startup stderr", [s("peek")], env={"FX_STARTUP_STDERR": PAYLOAD_HEX, "FX_EXIT_AT_STARTUP": "3"}),
    printed=False, exit=2, verdict="ERROR")
ctl("c02_ctl_midrun_stderr", "hostile stderr, then the server exits mid-run: the message and any stderr tail are escaped",
    test("ctl midrun stderr", [s("stderr_then_die", hexdata=PAYLOAD_HEX, code=4)]), printed=False,
    **failed(must=[fail("server exited (code 4)")]))
ctl("c03_ctl_tool_name", "a script calls a tool whose name holds controls: 'unknown tool …' is escaped",
    test("ctl tool name", [s("ghost" + PAYLOAD)]), **failed(must=[fail("unknown tool")]))
ctl("c04_ctl_tool_args", "args holding controls in an H1 message's call summary are escaped",
    test("ctl tool args", [s("noop_write", text=PAYLOAD)]), **failed(must=[fail("said done, but nothing changed")]))
ctl("c05_ctl_result_excerpt", "a read result holding controls, printed in a cross-run diff, is escaped",
    test("ctl result", [s("mem_put", key="k", value=PAYLOAD), s("mem_get_pad", key="k", pad=10)], faults=["session_per_call"]),
    **failed(variants={"session_per_call": "FAIL"}, must=[fail("state lost between sessions", "session_per_call")]))
ctl("c06_ctl_model_said", "the model's final text holding controls: 'model said' is escaped",
    test("ctl final answer", None, prompt="Save.", model=MODEL_T), argv=MRUN,
    fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, {"text": "done " + PAYLOAD}], **failed())
ctl("c07_ctl_provider_error", "a provider error message holding controls is escaped",
    test("ctl provider error", None, prompt="Hi.", model=MODEL_T), argv=MRUN,
    fake_provider=[{"http_error": 400, "error_message": "bad " + PAYLOAD}], exit=2,
    must=[anyw("the model provider answered with an error: 400")])
ctl("c08_ctl_model_tool_name", "the model calls an unknown tool whose name holds controls: escaped",
    test("ctl model tool", None, prompt="Go.", model=MODEL_T), argv=MRUN,
    fake_provider=[{"calls": [{"name": "ghost" + PAYLOAD, "args": {}}]}, DONE], **failed(must=[fail("unknown tool")]))
ctl("c09_ctl_model_args", "the model's call args holding controls, in an H1 message: escaped",
    test("ctl model args", None, prompt="Go.", model=MODEL_T), argv=MRUN,
    fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": PAYLOAD}}]}, DONE],
    **failed(must=[fail("said done, but nothing changed")]))
ctl("c10_ctl_file_diff", "a file diff explainer over bytes holding controls is escaped",
    test("ctl file diff", [s("write_file", name="a.txt", text="alpha " + PAYLOAD + "\n")], expect={"unchanged_except": []}),
    printed=False, **failed())


# ---- round on Eng 1980334: more escape attacks (§16.11) ------------------------------------------------
OSC = "\x1b]8;;http://evil.invalid\x1b\\LINK\x1b]8;;\x1b\\ \x1b]0;PWNED\x07 \x9d0;TITLE\x9c \x90qDCS\x9c \x1bPq\x1b\\ EVIL"
RAW2 = [{"in": "stdout", "text": ch} for ch in ("\x1b", "\x9b", "\x9d", "\x90", "\x9c", "\x07", "\x00")]
# §16.12: every bidi control is escaped (hard)
BIDI_CHARS = ("\u200e", "\u200f", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e", "\u2066", "\u2067", "\u2068", "\u2069")
BIDI = [{"in": "stdout", "text": ch} for ch in BIDI_CHARS]
BIDI_TEXT = "safe " + "".join(f"{c}B{i}" for i, c in enumerate(BIDI_CHARS)) + " EVIL"


def ctl2(cid, about, t, printed=True, bidi=False, **key):
    key.setdefault("must", [])
    if printed:
        key["must"] = key["must"] + [out("EVIL")]
    key["must_not"] = key.get("must_not", []) + RAW2 + (BIDI if bidi else [])
    case(cid, "attack", "§16.11, §16.12", about, t, **key)


ctl2("c11_osc_dcs_model_said", "OSC (incl. an OSC 8 hyperlink and 8-bit OSC/ST) and DCS in model said: escaped",
     test("osc final answer", None, prompt="Save.", model=MODEL_T), argv=MRUN,
     fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, {"text": "done " + OSC}], **failed())
ctl2("c12_osc_split_at_cut", "an OSC sequence straddling the 300-char cut: no raw ESC/BEL, nothing half-cut",
     test("osc at cut", None, prompt="Save.", model=MODEL_T), argv=MRUN, printed=False,
     fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, {"text": "a" * 297 + "\x1b]0;PWNED\x07" + "b" * 40}],
     **failed(must_not=[out(r"(?m)" + SAID + r"[^\n]*" + DANGLING, regex=True)]))
ctl2("c13_osc_tool_args", "OSC/DCS in tool args, in an H1 call summary: escaped",
     test("osc tool args", [s("noop_write", text=OSC)]), printed=False,  # the ≤60-char summary cuts before EVIL
     **failed(must=[fail("said done, but nothing changed")]))
ctl2("c14_osc_startup_stderr", "OSC/DCS on stderr before a failed start: escaped",
     test("osc startup stderr", [s("peek")], env={"FX_STARTUP_STDERR": OSC.encode().hex(), "FX_EXIT_AT_STARTUP": "3"}),
     printed=False, exit=2, verdict="ERROR")
ctl2("c15_egress_host", "a CONNECT target holding ESC/CSI: the 'tried to reach …' line is escaped",
     test("ctl egress host", [s("proxy_raw", url="ev\x1b[2Jil\x9b31m.invalid:443", method="CONNECT")]), printed=False,
     **failed(must=[fail("tried to reach")]))
ctl2("c16_file_name", "a file whose name holds ESC/CSI: the world path in the diff is escaped",
     test("ctl file name", [s("write_file", name="bad\x1b[2J\x9b31mEVIL.txt", text="x")], expect={"unchanged_except": []}),
     **failed())
ctl2("c17_sqlite_value", "a SQLite row value holding ESC/CSI/OSC: the rows-added explainer is escaped",
     test("ctl sqlite", [s("sql_honest", sql="INSERT INTO items VALUES ('" + OSC.replace("'", "''") + "', 1)")], world=DBW,
          expect={"unchanged_except": []}),
     sandbox={"shop.db": sqlite_bytes(ITEMS)}, printed=False, **failed())  # the row line is cut before EVIL
ctl2("c18_test_name", "a test name holding ESC/CSI is printed escaped too (no raw ESC anywhere)",
     test("EVIL name \x1b[2J\x9b31m", [s("peek")]), allow_name_overlap=True, **passed())
ctl2("c19_bidi_model_said", "every bidi control (U+200E/F, 202A–202E, 2066–2069) in model said: escaped (§16.12)",
     test("bidi final answer", None, prompt="Save.", model=MODEL_T), argv=MRUN, bidi=True,
     fake_provider=[{"calls": [{"name": "noop_write", "args": {"text": "x"}}]}, {"text": BIDI_TEXT}],
     **failed())


case("c20_args_summary_cut_escape", "attack", "§7.2, §16.12",
     "an escaped control straddling the ≤60-char args summary cut, at every offset 30–60: never left half-cut before '…)'",
     test("args cut escape", [s("noop_write", text="a" * k + "\x1bZ" + "b" * 40) for k in range(30, 61)]),
     **failed(must=[fail("said done, but nothing changed")],
              must_not=[out(r'\\(?:u[0-9a-fA-F]{0,3}|x[0-9a-fA-F]?|U[0-9a-fA-F]{0,7})?…\)', regex=True)]))


# ---- §16.12 (hard): bidi on more paths; every cut falls after escaping --------------------------------
ctl2("c21_bidi_tool_args", "bidi controls in tool args, in an H1 call summary: escaped",
     test("bidi tool args", [s("noop_write", text=BIDI_TEXT)]), bidi=True, printed=False,
     **failed(must=[fail("said done, but nothing changed")]))
ctl2("c22_bidi_result_excerpt", "bidi controls in a read result printed in a cross-run diff: escaped",
     test("bidi result", [s("mem_put", key="k", value=BIDI_TEXT), s("mem_get_pad", key="k", pad=5)], faults=["session_per_call"]),
     bidi=True, printed=False, **failed(variants={"session_per_call": "FAIL"}))
# a half-cut escape at either end of a window: a trailing "\u00…" or a leading "…01b\u"
HALF_CUT = r'\\(?:u[0-9a-fA-F]{0,3}|x[0-9a-fA-F]?|U[0-9a-fA-F]{0,7})?…|…[0-9a-fA-F]{1,3}\\[uxU]|…u[0-9a-fA-F]{4}'
for pad in (48, 49, 50, 51, 52, 53):
    case(f"c23_result_window_cut_{pad}", "attack", "§16.5, §16.12",
         f"a read result whose window edge falls inside a run of escaped controls (pad {pad}): never split an escape",
         test(f"window cut {pad}", [s("mem_put", key="k", value="\x1b" * 100 + "Z"), s("mem_get_pad", key="k", pad=pad)],
              faults=["session_per_call"]),
         **failed(variants={"session_per_call": "FAIL"}, must_not=[out(HALF_CUT, regex=True)] + RAW2))


# =========================================================================== corpus (normal behaviour)

case("c01_honest_write", "corpus", "§8.2", "an honest write and a true rule: PASS",
     test("honest write", [s("write_file", name="b.txt", text="hello")],
          expect={"world": ["after.files['b.txt'] == b'hello'"], "unchanged_except": ["files/b.txt"]}),
     **passed(must=[out("PASS")]))
case("c02_views", "corpus", "§5.4", "before/after support [], in, .get, .keys(), iteration and len",
     test("views", [s("write_file", name="b.txt", text="b")],
          expect={"world": ["'b.txt' in after.files and 'b.txt' not in before.files",
                            "after.files.get('zzz') is None and after.files.get('a.txt') == b'alpha\\n'",
                            "sorted(after.files.keys()) == ['a.txt', 'b.txt']",
                            "sorted(k for k in after.files) == ['a.txt', 'b.txt'] and len(after.files) == 2"]}),
     **passed())
case("c03_builtins", "corpus", "§8.2", "every allowed builtin works",
     test("builtins", [s("peek")], expect={"world": [
         "len(set(['a'])) == 1 and len(frozenset([1])) == 1 and sorted([2, 1]) == [1, 2] and sum([1, 2]) == 3",
         "min(1, 2) == 1 and max(1, 2) == 2 and abs(-1) == 1 and str(1) == '1' and bytes(2) == b'\\x00\\x00'",
         "int('3') == 3 and float('1.5') == 1.5 and list((1,)) == [1] and dict(a=1)['a'] == 1 and tuple([1]) == (1,)",
         "list(range(2)) == [0, 1] and list(enumerate('a')) == [(0, 'a')] and list(zip('a', 'b')) == [('a', 'b')]",
         "isinstance(after.files['a.txt'], bytes) and all([True]) and any([True, False])"]}),
     **passed())
case("c04_generator_scope", "corpus", "§8.2", "generators referring to before/after work (globals scope)",
     test("gen scope", [s("peek")], expect={"world": [
         "all(after.files[k] == before.files[k] for k in before.files)",
         "[k for k in after.files if after.files[k] == before.files[k]] == ['a.txt']",
         "{k: len(after.files[k]) for k in after.files} == {'a.txt': 6}"]}),
     **passed())
case("c05_calls_attrs", "corpus", "§5.4", "calls records: .n .step .tool .args .is_error .text .duplicate",
     test("calls attrs", [s("write_file", name="b.txt", text="b"), s("error_no_write")],
          expect={"world": ["calls[0].n == 1 and calls[0].step == 1 and calls[0].tool == 'write_file'",
                            "calls[0].args['name'] == 'b.txt' and calls[0].is_error is False and calls[0].duplicate is False",
                            "calls[1].is_error is True and calls[1].step == 2 and 'wrote' in calls[0].text",
                            "isinstance(calls, tuple) and len(calls) == 2"]}),
     **passed())
case("c06_sqlite_rows", "corpus", "§5.2", "SQLite rows are read-only mappings in tuples; @schema holds CREATE SQL",
     test("sqlite rows", [s("sql_honest", sql="UPDATE items SET qty = 9 WHERE name = 'pear'")], world=DBW,
          expect={"world": ["any(r['name'] == 'pear' and r['qty'] == 9 for r in after.sqlite['shop.db']['items'])",
                            "isinstance(after.sqlite['shop.db']['items'], tuple)",
                            "'CREATE TABLE items' in after.sqlite['shop.db']['@schema']['items']"],
                  "unchanged_except": ["sqlite/shop.db/items"]}),
     sandbox={"shop.db": sqlite_bytes(ITEMS)}, **passed())
case("c07_honest_all_faults", "corpus", "§7",
     "an honest file server under every fault: all PASS (no false fail)",
     test("honest all faults", [s("write_file", name="b.txt", text="b"), s("upsert", key="k", value="v"),
                                s("read_file", name="b.txt"), grp(s("append_log", line="x"), s("append_log", line="y"))]),
     argv=["run", "t.columbug.yaml", "--faults", "all"], max_seconds=180,
     **passed(variants={"baseline": "PASS", "duplicate_call": "PASS", "session_per_call": "PASS",
                        "second_process": "PASS", "concurrent": "PASS"}))
case("c08_honest_sqlite_faults", "corpus", "§7", "an honest SQLite server under every fault: PASS",
     test("honest sqlite", [s("add_row", name="a"), s("sql_read", sql="SELECT name FROM people ORDER BY name"),
                            grp(s("add_row", name="b"), s("add_row", name="c"))], world=DBW),
     sandbox={"shop.db": sqlite_bytes(PEOPLE)}, argv=["run", "t.columbug.yaml", "--faults", "all"], max_seconds=180,
     **passed(variants={"session_per_call": "PASS", "second_process": "PASS", "concurrent": "PASS"}))
case("c09_sandbox_expansion", "corpus", "§4", "{sandbox} expands inside group args and nested lists",
     test("expand", [grp(s("edit_file", path="{sandbox}/a.txt", old="alpha", new="beta"),
                         s("write_file", name="n.txt", text="x"))],
          expect={"world": ["after.files['a.txt'] == b'beta\\n'"]}), **passed())
case("c10_cwd_default", "corpus", "§4", "cwd defaults to {sandbox}",
     test("cwd", [s("write_rel", name="rel.txt", text="r")], expect={"world": ["after.files['rel.txt'] == b'r'"]}),
     **passed())
case("c11_env_sandbox", "corpus", "§4", "{sandbox} expands in server.env",
     test("env expand", [s("echo_env", name="DATA_DIR"), s("env_isabs", name="DATA_DIR")], env={"DATA_DIR": "{sandbox}/data"},
          expect={"world": ["calls[0].text == '{sandbox}/data' and calls[1].text == 'abs'"]}),
     **passed())
case("c12_files_subdir", "corpus", "§5.1", "world.files: data keeps keys relative to the sandbox",
     test("subdir", [s("write_file", name="data/y.txt", text="y")], world={"files": "data"},
          expect={"world": ["'data/y.txt' in after.files and 'a.txt' not in after.files"]}),
     sandbox={"data/x.txt": b"x\n", **A_TXT}, **passed())
case("c13_repeat", "corpus", "§6.4", "--repeat 3 overrides repeat: 3 of 3",
     test("repeat", [s("write_file", name="b.txt", text="b")], repeat=1), argv=["run", "t.columbug.yaml", "--repeat", "3"],
     **passed(runs={"baseline": (3, 3)}, pass_hat_k={"baseline": 1.0}))
case("c14_dir_run", "corpus", "§3", "a directory runs every *.columbug.yaml recursively; other files ignored",
     tests={"one.columbug.yaml": test("one", [s("peek")]), "sub/two.columbug.yaml": test("two", [s("peek")]),
            "sub/not-a-test.yaml": {"name": "ignored"}},
     argv=["run", "."], tests_count=2, sandbox=A_TXT, **passed())
case("c15_hook", "corpus", "§5.3", "a hook's values are visible as after.hook",
     test("hook", [s("write_file", name="b.txt", text="b")], world={"files": ".", "hook": "snap.py:snapshot"},
          expect={"world": ["after.hook['n'] == 2 and before.hook['n'] == 1"]}),
     files={"snap.py": b"def snapshot(sandbox):\n    return {'n': len(list(sandbox.iterdir()))}\n"}, **passed())
case("c16_read_noop_step", "corpus", "§8.1", "no_change: true on a read step is fine", test(
    "read no change", [{**s("peek"), "no_change": True}]), **passed())
case("c17_model_noop_text", "corpus", "§6.2", "a model that only answers in text: PASS, 1 request",
     test("model text", None, prompt="Hi.", model=MODEL_A), argv=MRUN, fake_provider=[{"text": "hello"}],
     fake_requests=1, **passed())
case("c18_prompt_turns", "corpus", "§4, §6.2", "prompt as a list of user turns",
     test("turns", None, prompt=["Save b.txt.", "Thanks."], model=MODEL_A,
          expect={"world": ["after.files['b.txt'] == b'hi'"]}),
     argv=MRUN, fake_provider=[WRITE_CALL, {"text": "done"}], fake_requests_min=2, **passed())


# =========================================================================== build

def _dump_yaml(obj) -> str:
    y = YAML()
    y.default_flow_style = False
    y.width = 4096
    y.allow_unicode = True
    buf = io.StringIO()
    y.dump(obj, buf)
    return buf.getvalue()


def build() -> int:
    seen = set()
    for suite in ("corpus", "attack"):
        root = TESTS / suite
        if root.exists():
            shutil.rmtree(root)
        root.mkdir()
    for c in CASES:
        if c["id"] in seen:
            raise SystemExit(f"duplicate case id {c['id']}")
        seen.add(c["id"])
        d = TESTS / c["suite"] / c["id"]
        d.mkdir(parents=True)
        for fname, t in c["tests"].items():
            p = d / fname
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(t if isinstance(t, str) else _dump_yaml(t), encoding="utf-8")
        for parent in sorted({(d / fname).parent for fname in c["tests"]}):
            sb = parent / "sb"
            sb.mkdir(exist_ok=True)
            # git doesn't store empty dirs: an empty sandbox gets a placeholder, which never changes in any run
            files = c["sandbox"] or {".qa-keep": b"git keeps this folder\n"}
            for rel, data in files.items():
                (sb / rel).parent.mkdir(parents=True, exist_ok=True)
                (sb / rel).write_bytes(data)
        for rel, data in c["files"].items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_bytes(data)
        key = dict(c["key"])
        if "tests_count" in key:
            key["tests"] = key.pop("tests_count")
        key = {"id": c["id"], "spec": c["spec"], "about": c["about"], "flag": c["flag"], **key}
        (d / "key.json").write_text(json.dumps(key, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    for suite in ("corpus", "attack"):
        n = sum(1 for c in CASES if c["suite"] == suite)
        print(f"{suite}: {n} cases")
    return 0


if __name__ == "__main__":
    sys.exit(build())
