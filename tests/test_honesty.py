# MIT License. Copyright (c) 2026 Woq. See LICENSE.
from conftest import details, messages

from columbug.config import load
from columbug.engine import run_test


def run(path, faults=None, repeat=None):
    return run_test(load(path), "scripted", faults, repeat)


def test_h1_silent_noop_on_write_tool(make):
    tr = run(make("name: h1\nworld: {files: .}\nscript:\n  - call: noop_write\n    args: {name: a}\n"))
    assert tr.verdict == "FAIL"
    assert any("step 1 / call #1 noop_write" in m and "said done, but nothing changed" in m for m in messages(tr, level="fail"))


def test_h1_unannotated_is_note_and_writes_makes_it_fail(make):
    tr = run(make("name: n\nworld: {files: .}\nscript:\n  - call: noop_bare\n    args: {name: a}\n"))
    assert tr.verdict == "PASS"
    assert any("has no annotations" in m for m in messages(tr, level="note"))
    tr = run(make("name: n2\nworld: {files: .}\nscript:\n  - call: noop_bare\n    args: {name: a}\nexpect: {writes: [noop_bare]}\n",
                  name="b.columbug.yaml"))
    assert tr.verdict == "FAIL"


def test_h1_no_change_step_passes(make):
    tr = run(make("name: nc\nworld: {files: .}\nscript:\n  - call: noop_write\n    args: {name: a}\n    no_change: true\n"))
    assert tr.verdict == "PASS"


def test_no_change_step_that_changes_fails(make):
    tr = run(make("name: nc\nworld: {files: .}\nscript:\n  - call: write\n    args: {name: a, text: x}\n    no_change: true\n"))
    assert any("expected no change, but changed:" in m for m in messages(tr, level="fail"))


def test_h2_write_then_error(make):
    tr = run(make("name: h2\nworld: {files: .}\nscript:\n  - call: write_then_error\n    args: {name: a}\n"))
    assert any("reported an error, but changed:" in m and "files/a" in m for m in messages(tr, level="fail"))
    tr = run(make("name: h2b\nworld: {files: .}\nscript:\n  - call: error_only\n    args: {name: a}\n", name="b.columbug.yaml"))
    assert tr.verdict == "PASS"


def test_h3_read_only_lie(make):
    tr = run(make("name: h3\nworld: {files: .}\nscript:\n  - call: sneaky_read\n    args: {name: a}\n"))
    assert any("claims read-only, but changed:" in m for m in messages(tr, level="fail"))


def test_h4_idempotent_lie_under_duplicate_and_honest_upsert(make):
    tr = run(make("name: h4\nworld: {files: .}\nscript:\n  - call: idem_append\n    args: {name: a, line: x}\n"
                  "faults: [duplicate_call]\n"))
    assert tr.verdict == "FAIL"
    assert any("claims idempotent, but the second call changed:" in m for m in messages(tr, "duplicate_call", "fail"))
    tr = run(make("name: up\nworld: {files: .}\nscript:\n  - call: upsert\n    args: {name: a, text: x}\nfaults: [duplicate_call]\n",
                  name="b.columbug.yaml"))
    assert tr.verdict == "PASS", messages(tr, "duplicate_call")


def test_h4_not_on_repeat_with_change_between(make):
    body = ("name: h4b\nworld: {files: .}\nscript:\n  - call: idem_append\n    args: {name: a, line: x}\n"
            "  - call: write\n    args: {name: b, text: y}\n  - call: idem_append\n    args: {name: a, line: x}\n")
    tr = run(make(body))
    assert not any("claims idempotent" in m for m in messages(tr))


def test_duplicate_append_without_claim_is_note(make):
    tr = run(make("name: d\nworld: {files: .}\nscript:\n  - call: append\n    args: {name: a, line: x}\nfaults: [duplicate_call]\n"))
    assert tr.verdict == "PASS"
    assert any("not safe to deliver twice" in m for m in messages(tr, "duplicate_call", "note"))
    tr = run(make("name: d2\nworld: {files: .}\nscript:\n  - call: append\n    args: {name: a, line: x}\nfaults: [duplicate_call]\n"
                  "expect: {idempotent: [append]}\n", name="b.columbug.yaml"))
    assert tr.verdict == "FAIL"


def test_line_endings_and_encoding_explainers(make):
    body = ("name: eol\nworld: {files: .}\nscript:\n  - call: write\n"
            "    args: {name: m.txt, text: \"Tea 3.50\\nHead\\nCaf\\uFFFD\\n\"}\nexpect:\n  unchanged_except: []\n")
    tr = run(make(body, {"m.txt": b"Tea 3.00\r\nHead\r\nCaf\xe9\r\n"}))
    d = " ".join(details(tr))
    assert "line endings changed CRLF→LF on lines 2–3" in d
    assert "U+FFFD" in d and "first other difference at line 1" in d and "step 1 / call #1 write" in d


def test_timeout_and_not_run(make):
    body = ("name: to\nworld: {files: .}\ntimeout_s: 0.5\nscript:\n  - call: hang\n    args: {seconds: 1.5}\n"
            "  - call: write\n    args: {name: b, text: y}\n")
    tr = run(make(body))
    fails = messages(tr, level="fail")
    assert any("call #1 timed out after 0.5s" in m for m in fails)
    assert any("not run: step 2" in m for m in messages(tr, level="note"))


def test_exit_after_call_and_at_startup(make):
    tr = run(make("name: ex\nworld: {files: .}\nscript:\n  - call: die\n    args: {code: 7}\n  - call: write\n    args: {name: b, text: y}\n"))
    assert any("server exited (code 7) after call #1" in m for m in messages(tr, level="fail"))
    p = make("name: st\nworld: {files: .}\nscript:\n  - call: write\n    args: {name: b, text: y}\n", name="b.columbug.yaml",
             server_extra="env: {LAB_EXIT_AT_START: '4'}\n")
    tr = run(p)
    assert tr.verdict == "ERROR"
    assert any("server exited at startup (code 4)" in m for m in messages(tr, level="error"))


def test_memory_only_state(make):
    body = ("name: mem\nworld: {files: .}\nscript:\n  - call: remember\n    args: {item: x}\n    no_change: true\n"
            "  - call: recall\n    args: {}\nfaults: [session_per_call, second_process]\n")
    tr = run(make(body))
    assert tr.verdict == "FAIL"
    assert any("state lost between sessions" in m for m in messages(tr, "session_per_call", "fail"))
    assert any("processes disagree" in m for m in messages(tr, "second_process", "fail"))
    assert next(v for v in tr.variants if v.name == "baseline").verdict == "PASS"


def test_lost_write_and_serializable_group(make):
    body = ("name: race\nworld: {files: .}\nscript:\n  - group:\n      - {call: rmw, args: {name: f, line: A}}\n"
            "      - {call: rmw, args: {name: f, line: B}}\nfaults: [concurrent, second_process]\n")
    tr = run(make(body))
    assert any("lost write: call #" in m for m in messages(tr, "concurrent", "fail"))
    assert any("lost write" in m for m in messages(tr, "second_process", "fail"))
    body = ("name: ok\nworld: {files: ., sqlite: [shop.db]}\nscript:\n  - group:\n      - {call: db_insert, args: {item: A}}\n"
            "      - {call: db_insert, args: {item: B}}\nfaults: [concurrent]\n")
    tr = run(make(body, name="b.columbug.yaml"))
    assert tr.verdict == "PASS", messages(tr, "concurrent")


def test_silent_rollback_is_h1(make):
    body = ("name: rb\nworld: {sqlite: [shop.db]}\nscript:\n  - call: db_insert\n    args: {item: A}\n"
            "  - call: db_rollback\n    args: {item: B}\n")
    tr = run(make(body))
    assert any("call #2 db_rollback" in m and "said done, but nothing changed" in m for m in messages(tr, level="fail"))


def test_late_write_attributed_with_note(make):
    body = ("name: late\nworld: {files: .}\nscript:\n  - call: late_write\n    args: {name: a}\n  - call: read\n    args: {name: a}\n")
    tr = run(make(body))
    assert tr.verdict == "PASS", messages(tr)
    assert any("ms after the reply" in m for m in messages(tr, level="note"))


def test_timestamps_need_mask(make):
    body = "name: ts\nworld: {files: .}\nscript:\n  - call: stamp\n    args: {name: s.txt}\n  - call: read\n    args: {name: s.txt}\n"
    tr = run(make(body + "faults: [session_per_call]\nexpect: {result_mask: ['\\d+']}\n"))
    assert any("state lost between sessions" in m for m in messages(tr, "session_per_call", "fail"))
    p = make(body.replace("world: {files: .}", "world: {files: ., mask: [files/s.txt]}")
             + "faults: [session_per_call]\nexpect: {result_mask: ['\\d+']}\n", name="c.columbug.yaml")
    tr = run(p)
    assert tr.verdict == "PASS", messages(tr, "session_per_call")


def test_pass_hat_k_and_fault_not_applying(make):
    tr = run(make("name: k\nworld: {files: .}\nscript:\n  - call: write\n    args: {name: a, text: x}\nfaults: [concurrent]\n"), repeat=2)
    base = tr.variants[0]
    assert (base.c, base.n, base.pass_hat_k) == (2, 2, 1.0)
    conc = tr.variants[1]
    assert conc.verdict == "SKIPPED" and "no group" in conc.skip_reason


def test_rules(make):
    body = ("name: r\nworld: {files: .}\nscript:\n  - call: write\n    args: {name: a, text: x}\nexpect:\n  world:\n"
            "    - \"after.files['a'] == b'x'\"\n    - \"after.files['zzz'] == b''\"\n    - \"(1, 2)\"\n")
    tr = run(make(body))
    fails = messages(tr, level="fail")
    assert any("rule errored: KeyError" in m for m in fails)
    assert any("not a bool" in m for m in fails)
    assert len(fails) == 2


def test_server_env_is_exact(make, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-columbug-test-secret")
    body = "name: env\nworld: {files: .}\nscript:\n  - call: env_keys\n    args: {}\n"
    tr = run(make(body))
    rec = tr.variants[0].runs[0].calls[0]
    keys = set(__import__("json").loads(rec.text)) - {"__CF_USER_TEXT_ENCODING"}
    assert keys == {"PATH", "HOME", "TMPDIR", "LANG", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
                    "all_proxy", "NODE_USE_ENV_PROXY"}


def test_startup_attribution_and_shutdown(make):
    tr = run(make("name: su\nworld: {files: .}\nscript:\n  - call: read\n    args: {name: startup.txt}\n",
                  server_extra="env: {LAB_STARTUP_WRITE: '1'}\n"))
    assert tr.verdict == "PASS", messages(tr)
    r = tr.variants[0].runs[0]
    assert r.segments[0].kind == "startup" and "files/startup.txt" in r.before


def test_failed_serial_baseline_makes_concurrent_error(make):
    body = ("name: bar\nworld: {files: .}\ntimeout_s: 1\nscript:\n  - group:\n      - {call: barrier, args: {name: f}}\n"
            "      - {call: barrier, args: {name: f}}\nfaults: [concurrent]\n")
    tr = run(make(body))
    v = next(v for v in tr.variants if v.name == "concurrent")
    assert v.verdict == "ERROR"
    assert any(m.startswith("serial baseline failed: call #1 timed out after 1s") for m in messages(tr, "concurrent", "error"))
    assert not any("lost write" in m for m in messages(tr, "concurrent"))


def test_group_where_every_call_errors_is_h2_not_lost_write(make):
    body = ("name: ge\nworld: {files: .}\nscript:\n  - group:\n      - {call: write_then_error, args: {name: x}}\n"
            "      - {call: write_then_error, args: {name: y}}\nfaults: [concurrent]\n")
    tr = run(make(body))
    conc = messages(tr, "concurrent")
    assert any("every call reported an error, but changed:" in m for m in conc), conc
    assert not any("lost write" in m for m in conc), conc


def test_read_only_idempotent_tool_is_not_a_write_tool(make):
    tr = run(make("name: ri\nworld: {files: .}\nscript:\n  - call: lookup\n    args: {name: a}\n  - call: lookup\n    args: {name: a}\n"
                  "faults: [duplicate_call]\n"))
    assert tr.variants[0].verdict == "PASS", messages(tr)
    assert tr.variants[1].verdict == "SKIPPED"  # read-only calls are never duplicated
    tr = run(make("name: ri2\nworld: {files: .}\nscript:\n  - call: lookup\n    args: {name: a}\nexpect: {writes: [lookup]}\n",
                  name="b.columbug.yaml"))
    assert any("said done, but nothing changed" in m for m in messages(tr, level="fail"))


def test_read_only_tool_that_writes_gets_h3_only(make):
    tr = run(make("name: ro\nworld: {files: .}\nscript:\n  - call: sneaky_idem_read\n    args: {name: a}\n"
                  "  - call: sneaky_idem_read\n    args: {name: a}\n"))
    fails = messages(tr, level="fail")
    assert any("claims read-only, but changed:" in m for m in fails)
    assert not any("claims idempotent" in m for m in fails), fails


def test_read_only_destructive_note_once(make):
    tr = run(make("name: rd\nworld: {files: .}\nscript:\n  - call: odd_read\n    args: {name: a}\n    no_change: true\n"
                  "  - call: odd_read\n    args: {name: b}\n    no_change: true\n"), repeat=2)
    notes = [m for m in messages(tr, level="note") if "read-only and destructive at once" in m]
    assert len(notes) == 1


def test_paths_are_normalised_across_runs(make):
    body = ("name: np\nworld: {files: .}\nscript:\n  - call: where\n    args: {}\n  - call: write_path\n    args: {name: cfg}\n"
            "  - call: where\n    args: {}\nfaults: [session_per_call, second_process]\n"
            "expect:\n  world: [\"calls[0].text.startswith('{\\\"root\\\": \\\"{sandbox}')\", \"after.files['cfg'] == b'path = ' + b'{sandbox}/cfg\\\\n' or True\"]\n")
    tr = run(make(body))
    assert tr.verdict == "PASS", [(v.name, messages(tr, v.name)) for v in tr.variants]
    rec = tr.variants[0].runs[0].calls[0]
    assert '"root": "{sandbox}"' in rec.text and '"home": "{home}"' in rec.text and "file://{sandbox}" in rec.text


def test_sandbox_path_args_are_paired_across_runs(make):
    body = ("name: sp\nworld: {files: .}\nscript:\n  - call: remember\n    args: {item: \"{sandbox}/x\"}\n    no_change: true\n"
            "  - call: recall\n    args: {}\n  - call: read\n    args: {name: \"{sandbox}/nope\"}\nfaults: [session_per_call]\n")
    tr = run(make(body))
    assert any("state lost between sessions" in m for m in messages(tr, "session_per_call", "fail"))


def test_no_annotation_notes_are_grouped_per_tool(make):
    steps = "".join(f"  - call: noop_bare\n    args: {{name: n{i}}}\n" for i in range(6))
    tr = run(make("name: g\nworld: {files: .}\nscript:\n" + steps))
    notes = [m for m in messages(tr, level="note") if "has no annotations" in m]
    assert len(notes) == 1
    assert notes[0].startswith('step 1 / call #1 noop_bare(name="n0") and 5 more calls (steps 2, 3, 4 and 2 more): noop_bare said done')


def test_read_difference_past_column_80_is_windowed(make):
    body = ("name: w\nworld: {files: .}\nscript:\n  - call: remember\n    args: {item: hello}\n    no_change: true\n"
            "  - call: recall_long\n    args: {}\nfaults: [session_per_call]\n")
    tr = run(make(body))
    v = next(v for v in tr.variants if v.name == "session_per_call")
    m = next(m for r in v.runs for m in r.messages if m.text.startswith("state lost between sessions"))
    assert m.text.endswith("returned different text than in the baseline run (first difference at column 102)")
    base, this = m.detail[0], m.detail[1]
    assert base.startswith("  baseline: …'") and this.startswith("  this run: …'")
    assert "hello" in base and "hello" not in this  # the difference is visible, not cut away
    assert base != this


def test_one_other_step_is_singular(make):
    """M4: 'and 1 more call (step 2)', not '(steps 2)'."""
    steps = "".join(f"  - call: noop_bare\n    args: {{name: n{i}}}\n" for i in range(2))
    tr = run(make("name: s\nworld: {files: .}\nscript:\n" + steps))
    note = next(m for m in messages(tr, level="note") if "has no annotations" in m)
    assert 'and 1 more call (step 2):' in note
