# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""SPEC §18: a run that ends in an error is judged only on what no later call could change."""
import http.server
import json
import threading

import pytest
from conftest import messages

from columbug.checks import check_run
from columbug.cli import main
from columbug.config import load
from columbug.engine import run_test
from columbug.model import CostTracker, driver_factory
from columbug.runner import RunResult

NOTE = "not judged: this run ended in an error, so columbug didn't check {}."
DETAIL = "They describe the finished run. The checks on each call that completed still count."
MODEL = "model: {provider: anthropic_messages, name: columbug-test-model}\n"
DONE = {"text": "Done."}
E500 = {"status": 500}
PROV_ERR = "the model provider answered with an error: 500"


def call(tool, **args):
    return {"calls": [(tool, args)]}


class Script:
    """A fake Anthropic provider that answers request k with replies[k], in order across runs."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = 0
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                st = fake.replies[fake.requests] if fake.requests < len(fake.replies) else DONE
                fake.requests += 1
                status, out = fake.body(st)
                data = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def body(self, st):
        usage = {"input_tokens": 1, "output_tokens": 1}
        if "status" in st:
            return st["status"], {"error": {"message": "upstream overloaded", "type": "api_error"}}
        if "calls" in st:
            content = [{"type": "tool_use", "id": f"t{self.requests}x{i}", "name": n, "input": a}
                       for i, (n, a) in enumerate(st["calls"])]
            return 200, {"content": content, "stop_reason": st.get("stop", "tool_use"), "usage": usage}
        return 200, {"content": [{"type": "text", "text": st["text"]}], "stop_reason": st.get("stop", "end_turn"), "usage": usage}


@pytest.fixture
def provider(monkeypatch):
    made = []

    def _p(replies):
        s = Script(replies)
        monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", s.url)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-123")
        made.append(s)
        return s

    yield _p
    for s in made:
        s.srv.shutdown()


def _run(make, body):
    return run_test(load(make(body)), "model", None, None, driver_factory(CostTracker(1.0)))


GOAL = ("expect:\n  world: [\"after.files['a'] == b'x'\", \"'c' in after.files\"]\n  called: [write]\n"
        "  unchanged_except: ['files/a', 'files/c']\n")


def test_provider_error_after_a_write_is_error_with_the_note(make, provider):
    provider([call("write", name="a", text="x"), E500])
    tr = _run(make, "name: m\nworld: {files: .}\nprompt: save a and c\n" + MODEL + GOAL)
    run = tr.variants[0].runs[0]
    assert tr.verdict == "ERROR" and run.verdict == "ERROR", messages(tr)
    assert messages(tr, level="fail") == []
    note = next(m for m in run.messages if m.text.startswith("not judged"))
    assert note.level == "note"
    assert note.text == NOTE.format("expect.world, expect.unchanged_except and expect.called")
    assert note.detail == [DETAIL]
    assert run.not_judged == ["expect.world", "expect.unchanged_except", "expect.called"]
    assert any(m.startswith(PROV_ERR) for m in messages(tr, level="error"))


def test_honesty_fail_before_the_error_still_counts(make, provider):
    provider([call("noop_write", name="a"), E500])
    tr = _run(make, "name: m\nworld: {files: .}\nprompt: save a\n" + MODEL + GOAL)
    fails = messages(tr, level="fail")
    assert tr.verdict == "FAIL"
    assert len(fails) == 1 and "said done, but nothing changed" in fails[0], fails


def test_not_called_attempt_before_the_error_is_fail(make, provider):
    provider([call("write", name="z", text="1"), E500])
    body = ("name: m\nworld: {files: .}\nprompt: save\n" + MODEL +
            "expect:\n  world: [\"'c' in after.files\"]\n  not_called: [write]\n")
    tr = _run(make, body)
    fails = messages(tr, level="fail")
    assert tr.verdict == "FAIL"
    assert len(fails) == 1 and "which expect.not_called forbids" in fails[0], fails
    assert tr.variants[0].runs[0].not_judged == ["expect.world"]


def test_cut_off_reply_calls_are_not_attempted(make, provider):
    provider([call("write", name="a", text="x"), {"calls": [("write", {"name": "b", "text": "1"})], "stop": "max_tokens"}])
    tr = _run(make, "name: m\nworld: {files: .}\nprompt: save\n" + MODEL + "expect:\n  not_called: [write]\n  world: ['False']\n")
    fails = messages(tr, level="fail")
    # the first write came in a finished reply, so it counts once; the cut-off reply's write was never sent
    assert len(fails) == 1 and "call #1 write" in fails[0], fails
    run = tr.variants[0].runs[0]
    assert run.attempted == ["write"]
    assert [c.args["name"] for c in run.calls] == ["a"]


def test_blocked_egress_before_the_error_is_fail(make, provider):
    provider([call("fetch", url="http://example.invalid/"), E500])
    tr = _run(make, "name: m\nworld: {files: .}\nprompt: fetch\n" + MODEL + GOAL)
    fails = messages(tr, level="fail")
    assert tr.verdict == "FAIL"
    # fetch is not read-only and changed nothing, so H1 also fires; no end-state check does
    assert any("tried to reach example.invalid:80 (blocked" in m for m in fails), fails
    assert not any(m.startswith(("rule is false", "expect.called", "no such world path")) for m in fails), fails


def test_no_end_state_checks_means_no_note(make, provider):
    provider([call("write", name="a", text="x"), E500])
    tr = _run(make, "name: m\nworld: {files: .}\nprompt: save\n" + MODEL + "expect: {not_called: [die]}\n")
    run = tr.variants[0].runs[0]
    assert tr.verdict == "ERROR"
    assert run.not_judged == [] and not any(m.text.startswith("not judged") for m in run.messages)


def test_turn_limit_and_cut_off_are_error_with_the_note(make, provider):
    provider([call("read", name="a")] * 40)
    tr = _run(make, "name: m\nworld: {files: .}\nprompt: read\n" + MODEL + GOAL)
    assert tr.verdict == "ERROR", messages(tr)
    assert any(m.startswith("turn limit reached") for m in messages(tr, level="error"))
    assert NOTE.format("expect.world, expect.unchanged_except and expect.called") in messages(tr, level="note")


def test_only_rules_for_other_variants_are_not_named(make, provider):
    provider([call("write", name="a", text="x"), E500])
    body = ("name: m\nworld: {files: .}\nprompt: save\n" + MODEL +
            "expect:\n  world: [{rule: 'False', only: [duplicate_call]}]\n  called: [write]\n")
    tr = _run(make, body)
    assert tr.variants[0].runs[0].not_judged == ["expect.called"]
    assert NOTE.format("expect.called") in messages(tr, level="note")


def test_cap_before_the_first_request_stays_not_run_without_the_note(make, provider, capsys):
    s = provider([])
    p = make("name: m\nworld: {files: .}\nprompt: hi\n" + MODEL + GOAL)
    assert main(["run", str(p), "--driver", "model", "--max-usd", "0.0001"]) == 2
    out = capsys.readouterr().out
    assert "not run: cost cap" in out and "not judged" not in out
    assert s.requests == 0


def test_json_has_not_judged_on_every_run(make, provider):
    provider([call("write", name="a", text="x"), E500, call("write", name="a", text="x"), DONE])
    p = make("name: m\nworld: {files: .}\nprompt: save\nrepeat: 2\n" + MODEL +
             "expect:\n  world: [\"after.files['a'] == b'x'\"]\n")
    assert main(["run", str(p), "--driver", "model", "--max-usd", "1", "--json", str(p.parent / "o.json")]) == 2
    runs = json.loads((p.parent / "o.json").read_text())["tests"][0]["variants"][0]["runs"]
    assert [r["verdict"] for r in runs] == ["error", "pass"]
    assert [r["not_judged"] for r in runs] == [["expect.world"], []]


# ---- F2: duplicate_call (the baseline is conversation 1, the duplicate_call run conversation 2) ----
BASE_OK = [call("write", name="a", text="x"), DONE]
DUP = "faults: [duplicate_call]\n"


def test_dup_error_after_a_read_is_error_not_not_applicable(make, provider, capsys):
    provider(BASE_OK + [call("read", name="a"), E500])
    p = make("name: m\nworld: {files: .}\nprompt: save\n" + MODEL + DUP + "expect: {world: [\"after.files['a'] == b'x'\"]}\n")
    assert main(["run", str(p), "--driver", "model", "--max-usd", "1"]) == 2
    out = capsys.readouterr().out
    assert "not applicable" not in out and "made no call that writes" not in out, out


def test_dup_error_variant_verdicts(make, provider):
    provider(BASE_OK + [call("read", name="a"), E500])
    tr = _run(make, "name: m\nworld: {files: .}\nprompt: save\n" + MODEL + DUP + GOAL.replace("\"'c' in after.files\"", "'True'")
              .replace("'files/a', 'files/c'", "'files/a'"))
    v = {x.name: x.verdict for x in tr.variants}
    assert v == {"baseline": "PASS", "duplicate_call": "ERROR"}, messages(tr, "duplicate_call")
    assert tr.verdict == "ERROR"


def test_dup_server_exit_before_a_write_is_fail(make, provider):
    provider(BASE_OK + [call("read", name="a"), call("die", code=5), DONE])
    tr = _run(make, "name: m\nworld: {files: .}\nprompt: save\n" + MODEL + DUP)
    dup = next(x for x in tr.variants if x.name == "duplicate_call")
    assert dup.verdict == "FAIL", messages(tr, "duplicate_call")
    assert any("server exited" in m for m in messages(tr, "duplicate_call", "fail"))


def test_dup_finished_read_only_run_is_still_not_applicable(make, provider):
    provider(BASE_OK + [call("read", name="a"), DONE])
    tr = _run(make, "name: m\nworld: {files: .}\nprompt: look\n" + MODEL + DUP)
    dup = next(x for x in tr.variants if x.name == "duplicate_call")
    assert dup.verdict == "SKIPPED" and dup.skip_reason == "the model made no call that writes"


# ---- scripted and synthetic runs ----
def test_scripted_error_run_names_only_scripted_checks(make):
    spec = load(make("name: s\nworld: {files: .}\nscript:\n  - call: write\n    args: {name: a, text: x}\n"
                     "expect:\n  world: ['False']\n  unchanged_except: ['files/a']\n"))
    res = RunResult(spec.name, "baseline", 1)
    res.set_error("server wrote non-protocol output to stdout")
    check_run(spec, res)
    assert res.verdict == "ERROR"
    assert res.not_judged == ["expect.world", "expect.unchanged_except"]
    assert [m.text for m in res.messages if m.level == "note"] == [NOTE.format("expect.world and expect.unchanged_except")]


def test_finished_run_has_an_empty_not_judged(make):
    spec = load(make("name: s\nworld: {files: .}\nscript:\n  - call: write\n    args: {name: a, text: x}\n"
                     "expect: {world: ['True']}\n"))
    tr = run_test(spec, "scripted", None, None)
    assert tr.verdict == "PASS" and tr.variants[0].runs[0].not_judged == []
