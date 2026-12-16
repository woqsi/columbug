# MIT License. Copyright (c) 2026 Woq. See LICENSE.
import json
import os
import sys
import xml.dom.minidom
from pathlib import Path

import pytest
from conftest import LAB, messages

from columbug.cli import main
from columbug.config import load
from columbug.engine import run_test

OK = "name: ok\nworld: {files: .}\nscript:\n  - call: write\n    args: {name: a, text: x}\n"


@pytest.mark.parametrize("body,needle", [
    ("name: x\nworld: {files: .}\nscript:\n  - call: write\nexpect: {wrold: []}\n", "Did you mean world?"),
    ("name: x\nscript:\n  - call: write\n", "missing world"),
    ("name: x\nworld: {files: .}\n", "missing script or prompt"),
    ("name: x\nworld: {files: .}\nscript:\n  - call: write\nexpect: {called: [write]}\n", "only works in model runs"),
    ("name: x\nworld: {files: .}\nscript:\n  - call: write\nfaults: [concurrnt]\n", "unknown fault"),
    ("name: x\nworld: {files: .}\nscript:\n  - call: write\nexpect: {unchanged_except: [file/menu.txt]}\n", "doesn't watch file"),
    ("name: x\nworld: {files: data}\nscript:\n  - call: write\nexpect: {unchanged_except: [files/other.txt]}\n", "is outside world.files"),
    ("name: x\nworld: {files: .}\nscript:\n  - call: write\n    args: {name: TODO}\n", "fill in script[0].args.name"),
    ("name: x\nworld: {files: .}\nscript:\n  - call: write\nexpect: {world: ['after.files[']}\n", "syntax error"),
    ("name: x\nworld: {files: .}\nscript:\n  - call: write\nexpect: {world: ['len(aftr.files) == 1']}\n", "Did you mean after?"),
    ("name: x\nworld: {files: .}\nscript:\n  - call: write\nexpect: {world: [true]}\n", "must be a string"),
    ("name: x\nworld: {files: ../up}\nscript:\n  - call: write\n", "no ..)"),
    ("name: x\nworld: {files: .}\nscript:\n  - call: write\nexpect: {egress: []}\n", None),
])
def test_check_exit_codes(make, capsys, body, needle):
    p = make(body)
    code = main(["check", str(p)])
    err = capsys.readouterr().err
    if needle is None:
        assert code == 0
    else:
        assert code == 3, err
        assert needle in err


def test_proxy_var_in_env_is_exit_3(make, capsys):
    p = make(OK, server_extra="env: {HTTPS_PROXY: ''}\n")
    assert main(["check", str(p)]) == 3
    assert "columbug sets the proxy variables itself" in capsys.readouterr().err


def test_no_tests_dup_names_unknown_fault_repeat0_max_usd(tmp_path, make, capsys):
    (tmp_path / "empty").mkdir()
    assert main(["run", str(tmp_path / "empty")]) == 3
    assert "no tests found" in capsys.readouterr().err
    make(OK, name="a.columbug.yaml")
    make(OK, name="b.columbug.yaml")
    assert main(["check", str(tmp_path)]) == 3
    assert "two tests are named" in capsys.readouterr().err
    p = tmp_path / "a.columbug.yaml"
    assert main(["run", str(p), "--faults", "nope"]) == 3
    assert main(["run", str(p), "--repeat", "0"]) == 3
    assert main(["run", str(p), "--driver", "model"]) == 3
    assert "set --max-usd" in capsys.readouterr().err


def test_nothing_ran_is_exit_3(make, capsys):
    p = make("name: p\nworld: {files: .}\nprompt: hello\nmodel: {provider: anthropic_messages, name: columbug-test-model}\n")
    assert main(["run", str(p)]) == 3
    assert "nothing ran" in capsys.readouterr().err


def test_run_outputs_json_junit_timeline(make, tmp_path, capsys):
    p = make("name: \"weird \\u0007 name\"\nworld: {files: .}\nscript:\n  - call: noop_write\n    args: {name: \"\\u00e9\\u0001\"}\n")
    out = tmp_path / "o"
    code = main(["run", str(p), "--json", str(out / "r.json"), "--junit", str(out / "r.xml"), "--timeline", str(out / "tl")])
    assert code == 1
    doc = json.loads((out / "r.json").read_text())
    run = doc["tests"][0]["variants"][0]["runs"][0]
    assert run["verdict"] == "fail" and doc["totals"]["fail"] == 1
    assert set(run) == {"repeat", "verdict", "messages", "calls", "world_diffs", "egress", "usage", "cost_usd", "not_judged"}
    assert set(run["calls"][0]) == {"n", "step", "turn", "tool", "args", "duplicate", "is_error", "text", "duration_ms", "process"}
    xml.dom.minidom.parseString((out / "r.xml").read_text())
    files = list((out / "tl").iterdir())
    assert len(files) == 1 and files[0].name.endswith(".baseline.1.jsonl")
    kinds = {json.loads(line)["kind"] for line in files[0].read_text().splitlines()}
    assert {"start", "tools_list", "call", "result", "settle"} <= kinds


def test_egress_blocked_allowed_any_and_startup(make, tmp_path):
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"hello from upstream")

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    up = f"http://127.0.0.1:{srv.server_address[1]}/"
    try:
        body = "name: e1\nworld: {files: .}\nscript:\n  - call: fetch\n    args: {url: 'http://example.invalid/'}\n"
        tr = run_test(load(make(body)), "scripted", None, None)
        assert any("tried to reach example.invalid:80 (blocked, 1 attempt) during step 1 / call #1 fetch" in m
                   for m in messages(tr, level="fail"))
        body = f"name: e2\nworld: {{files: .}}\nscript:\n  - call: fetch\n    args: {{url: '{up}'}}\n    no_change: true\n"
        tr = run_test(load(make(body + "expect: {egress: ['127.0.0.1']}\n", name="b.columbug.yaml")), "scripted", None, None)
        assert tr.verdict == "PASS", messages(tr)
        assert "hello from upstream" in tr.variants[0].runs[0].calls[0].text
        tr = run_test(load(make(body + "expect: {egress: any}\n", name="c.columbug.yaml")), "scripted", None, None)
        assert tr.verdict == "PASS" and len(tr.variants[0].runs[0].egress) == 1
        body = "name: e4\nworld: {files: .}\nscript:\n  - call: read\n    args: {name: a}\n"
        tr = run_test(load(make(body, name="d.columbug.yaml", server_extra="env: {LAB_STARTUP_FETCH: 'http://blocked.invalid/'}\n")),
                      "scripted", None, None)
        assert any("blocked.invalid:80" in m and "during startup" in m for m in messages(tr, level="fail"))
    finally:
        srv.shutdown()


def test_hook_world_and_errors(make, tmp_path):
    (tmp_path / "snap.py").write_text("import json\ndef snapshot(sb):\n    p = sb / 'a'\n    return {'a': p.read_text() if p.exists() else None}\n"
                                      "def bad(sb):\n    raise RuntimeError('boom')\n")
    body = ("name: h\nworld: {hook: snap.py:snapshot}\nscript:\n  - call: write\n    args: {name: a, text: x}\n"
            "expect:\n  world: [\"after.hook['a'] == 'x' and before.hook['a'] is None\"]\n")
    tr = run_test(load(make(body)), "scripted", None, None)
    assert tr.verdict == "PASS", messages(tr)
    tr = run_test(load(make(body.replace("snapshot", "bad"), name="b.columbug.yaml")), "scripted", None, None)
    assert tr.verdict == "ERROR" and any("hook raised RuntimeError" in m for m in messages(tr, level="error"))


def test_raw_protocol_cases(make):
    raw = str(Path(LAB).parent / "raw.py")
    body = ("name: raw\nworld: {files: .}\nscript:\n  - call: bad_schema\n    args: {}\n  - call: page2_reader\n    args: {}\n"
            "  - call: ask_client\n    args: {}\n")
    p = make(body)
    p.write_text(p.read_text().replace(str(LAB), raw))
    tr = run_test(load(p), "scripted", None, None)
    fails = messages(tr, level="fail")
    assert any("result doesn't match outputSchema" in m for m in fails), fails
    assert not any("reported an error" in m for m in fails), fails
    assert any("page2_reader" in m and "claims read-only, but changed" in m for m in fails), fails  # tool on page 2
    calls = tr.variants[0].runs[0].calls
    assert calls[2].text == "client said -32601"


def test_init_writes_starters_and_check_refuses_todo(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "ct"
    code = main(["init", "--out", str(out), "--", sys.executable, str(LAB), "{sandbox}"])
    text = capsys.readouterr().out
    assert code == 0
    assert "no annotations" in text and "uvx columbug run" in text and "Limits" in text
    files = sorted(p.name for p in out.iterdir())
    assert "README.md" in files
    assert not any(n.startswith("read-") or n.startswith("recall-") for n in files)  # read-only tools get none
    assert main(["check", str(out)]) == 3
    # filling the TODOs makes check pass
    for p in out.glob("*.columbug.yaml"):
        p.write_text(p.read_text().replace("sandbox: TODO", "sandbox: .").replace("files: TODO", "files: ."))
    assert main(["check", str(out)]) == 0, capsys.readouterr().err
    # never overwrites
    assert main(["init", "--out", str(out), "--", sys.executable, str(LAB), "{sandbox}"]) == 0
    assert "files that already exist" in capsys.readouterr().out


def test_init_hostile_names(tmp_path):
    from columbug.config import slug
    from columbug.init_cmd import _write_excl

    for name in ("../x", "a/b", "nul\x00name", "/etc/passwd"):
        s = slug(name)
        assert "/" not in s and "\x00" not in s and ".." not in s
    d = tmp_path / "d"
    d.mkdir()
    os.symlink(tmp_path / "elsewhere", d / "t.columbug.yaml")
    assert _write_excl(d / "t.columbug.yaml", "x") is False
    assert not (tmp_path / "elsewhere").exists()


def test_demo_exits_1_and_writes_nothing(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["demo"]) == 1
    out = capsys.readouterr().out
    assert "line endings" in out and "lost write" in out and "uvx columbug init" in out
    assert list(Path(tmp_path).iterdir()) == []


def test_init_startup_failure_is_exit_2(tmp_path, capsys):
    assert main(["init", "--out", str(tmp_path / "o"), "--", "/no/such/server"]) == 2
    assert "could not start the server" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()


def test_test_dir_expands_and_init_writes_it(tmp_path, make, capsys, monkeypatch):
    p = make("name: td\nworld: {files: .}\nscript:\n  - call: write\n    args: {name: a, text: \"{test_dir}\"}\n"
             "expect:\n  world: [\"after.files['a'] == b'" + str(tmp_path.resolve()) + "'\"]\n")
    p.write_text(p.read_text().replace(str(LAB), "{test_dir}/" + os.path.relpath(os.path.realpath(LAB), os.path.realpath(tmp_path))))
    tr = run_test(load(p), "scripted", None, None)
    assert tr.verdict == "PASS", messages(tr)
    monkeypatch.chdir(LAB.parent)
    out = tmp_path / "ct"
    assert main(["init", "--out", str(out), "--", sys.executable, "lab.py", "{sandbox}"]) == 0
    text = next(out.glob("write-*.columbug.yaml")).read_text()
    rel = os.path.relpath(os.path.realpath(LAB), os.path.realpath(out))
    assert f'"{{test_dir}}/{rel}"' in text and f'"{LAB}' not in text


def test_init_non_bmp_names_round_trip_and_call_todo_is_not_a_marker(tmp_path):
    from columbug.init_cmd import starter
    from columbug.server import ToolInfo

    for name in ["\u00e9moji \U0001f642", "nul\x00x", "q\"b\\s", "TODO"]:
        t = ToolInfo(name, False, None, None, True, {"type": "object"}, None)
        p = tmp_path / "t.columbug.yaml"
        p.write_text(starter(t, ["python", "{test_dir}/s.py"], "out").replace("sandbox: TODO", "sandbox: .")
                     .replace("files: TODO", "files: ."))
        spec = load(p)
        assert spec.script[0].calls[0].tool == name
        assert spec.name == name + " changes only what it should"


def test_init_absolute_server_path_becomes_test_dir(tmp_path, capsys):
    out = tmp_path / "ct"
    assert main(["init", "--out", str(out), "--", sys.executable, str(LAB), "{sandbox}"]) == 0
    text = next(out.glob("write-*.columbug.yaml")).read_text()
    rel = os.path.relpath(os.path.realpath(LAB), os.path.realpath(out))
    assert f'"{{test_dir}}/{rel}"' in text and f'"{LAB}"' not in text
    assert f'"{sys.executable}"' in text  # the program itself stays as typed


def test_every_todo_is_reported_across_files(make, capsys, tmp_path):
    make("name: a\nworld: {files: TODO}\nscript:\n  - call: write\n    args: {name: TODO, text: TODO}\n", name="a.columbug.yaml")
    make("name: b\nworld: {files: TODO}\nscript:\n  - call: TODO\n", name="b.columbug.yaml")
    assert main(["check", str(tmp_path)]) == 3
    err = capsys.readouterr().err
    assert err.count("fill in ") == 4  # 3 in a, 1 in b; `call: TODO` is not a marker
    assert "fill in world.files in" in err and "fill in script[0].args.text in" in err


def test_todo_list_is_capped_at_20(make, capsys, tmp_path):
    args = ", ".join(f"a{i}: TODO" for i in range(25))
    make("name: a\nworld: {files: .}\nscript:\n  - call: write\n    args: {" + args + "}\n")
    assert main(["check", str(tmp_path)]) == 3
    err = capsys.readouterr().err
    assert err.count("fill in ") == 20 and "and 5 more" in err


def test_init_without_double_dash_starts_nothing(tmp_path, capsys):
    assert main(["init", "--out", str(tmp_path / "o"), "python3"]) == 3
    assert "put `--` before your server command" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()


def test_init_startup_failure_prints_stderr_tail(tmp_path, capsys):
    code = main(["init", "--out", str(tmp_path / "o"), "--", sys.executable, "-c",
                 "import sys; sys.stderr.write('Cannot find module x\\n'); sys.exit(1)"])
    err = capsys.readouterr().err
    assert code == 2
    assert "Last lines from the server's stderr:" in err and "Cannot find module x" in err


def test_text_report_dedupes_and_points_at_baseline(make, capsys):
    p = make("name: d\nworld: {files: .}\nscript:\n  - call: noop_write\n    args: {name: a}\n"
             "  - call: write\n    args: {name: b, text: x}\nfaults: [session_per_call]\n"
             "expect:\n  world: [\"after.files['b'] == b'y'\", \"len(after.files) == 9\"]\n")
    assert main(["run", str(p)]) == 1
    out = capsys.readouterr().out
    assert "same as baseline" in out
    base = out[out.index("baseline"):out.index("session_per_call")]
    assert base.count("after step 2 / call #2 write") == 1  # one explainer block for two failing rules


def test_init_keeps_a_symlinked_interpreter_a_symlink(tmp_path, monkeypatch, capsys):
    """A relative venv python (a symlink) must not be resolved to the base interpreter, which lacks `mcp`."""
    venv = Path(sys.executable).parent.parent
    os.symlink(venv, tmp_path / "venvish")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "ct"
    py = "venvish/bin/" + Path(sys.executable).name
    assert main(["init", "--out", str(out), "--", py, str(LAB), "{sandbox}"]) == 0, capsys.readouterr()
    text = next(out.glob("write-*.columbug.yaml")).read_text()
    first = text.split("command: [", 1)[1].split(",", 1)[0]
    assert first.startswith('"{test_dir}/') and first.endswith('/bin/' + Path(sys.executable).name + '"'), first


def test_json_totals_keys_are_exact(make, tmp_path):
    """SPEC §16.9: totals is exactly {pass, fail, error, not_run, variants_skipped, notes}."""
    p = make(OK)
    main(["run", str(p), "--json", str(tmp_path / "r.json")])
    doc = json.loads((tmp_path / "r.json").read_text())
    assert set(doc["totals"]) == {"pass", "fail", "error", "not_run", "variants_skipped", "notes"}


def test_notes_print_once_per_tool_per_variant(make, capsys):
    """§16.10 / M1: keyed on the tool, '(runs …)', 'same as baseline' in faults, one count everywhere."""
    p = make("name: n\nworld: {files: .}\nscript:\n  - call: noop_bare\n    args: {name: a}\n  - call: write\n    args: {name: b, text: x}\n"
             "faults: [session_per_call, concurrent]\nrepeat: 2\n")
    assert main(["run", str(p)]) == 0
    out = capsys.readouterr().out
    assert out.count("noop_bare said done and changed nothing") == 1
    assert "make this a check. (runs 1, 2)" in out
    sp = out[out.index("session_per_call"):]
    assert sp.splitlines()[1].strip() == "same as baseline"
    assert "1 note" in out and "Notes: 1." in out


def test_variant_verdict_column_is_7_wide(make, capsys):
    """M6."""
    p = make("name: pad\nworld: {files: .}\nscript:\n  - call: write\n    args: {name: a, text: x}\nfaults: [concurrent]\n")
    main(["run", str(p)])
    out = capsys.readouterr().out
    assert "  PASS     baseline" in out and "  SKIPPED  concurrent" in out
