# MIT License. Copyright (c) 2026 Woq. See LICENSE.
import http.server
import json
import threading

import pytest
from conftest import messages

from columbug.cli import main
from columbug.config import load
from columbug.engine import run_test
from columbug.model import CostTracker, driver_factory


class Fake:
    """A fake provider: replies with one tool call, then a final text."""

    def __init__(self, kind):
        self.kind = kind
        self.requests = []
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"path": self.path, "body": body, "headers": dict(self.headers)})
                out = fake.reply(body)
                data = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def reply(self, body):
        first = len(self.requests) % 2 == 1
        if self.kind == "anthropic":
            if first:
                return {"content": [{"type": "tool_use", "id": "t1", "name": "write", "input": {"name": "a", "text": "x"}}],
                        "stop_reason": "tool_use", "usage": {"input_tokens": 10, "output_tokens": 5}}
            return {"content": [{"type": "text", "text": "Done."}], "stop_reason": "end_turn",
                    "usage": {"input_tokens": 12, "output_tokens": 3}}
        if first:
            return {"output": [{"type": "function_call", "call_id": "c1", "name": "write",
                                "arguments": json.dumps({"name": "a", "text": "x"})}], "status": "completed", "usage": {"input_tokens": 10, "output_tokens": 5}}
        return {"output": [{"type": "message", "content": [{"type": "output_text", "text": "Done."}]}], "status": "completed",
                "usage": {"input_tokens": 12, "output_tokens": 3}}


@pytest.mark.parametrize("kind,provider,env", [("anthropic", "anthropic_messages", "COLUMBUG_ANTHROPIC_BASE_URL"),
                                               ("openai", "openai_responses", "COLUMBUG_OPENAI_BASE_URL")])
def test_model_driver_with_fake_provider(make, monkeypatch, kind, provider, env):
    fake = Fake(kind)
    monkeypatch.setenv(env, fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake-key-123")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-key-123")
    body = (f"name: m\nworld: {{files: .}}\nprompt: write x to a\nmodel: {{provider: {provider}, name: columbug-test-model}}\n"
            "expect:\n  called: [write]\n  not_called: [die]\n  world: [\"after.files['a'] == b'x'\"]\n")
    cost = CostTracker(1.0)
    tr = run_test(load(make(body)), "model", None, None, driver_factory(cost))
    assert tr.verdict == "PASS", messages(tr)
    assert len(fake.requests) == 2
    assert cost.spent == pytest.approx((22 + 8) / 1e6)
    run = tr.variants[0].runs[0]
    assert run.calls[0].turn == 1 and run.calls[0].ref().startswith("turn 1 / call #1 write")
    sent = json.dumps(fake.requests[1]["body"])
    assert "written" in sent
    fake.srv.shutdown()


def test_cost_cap_sends_nothing(make, monkeypatch, capsys):
    fake = Fake("anthropic")
    monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake-key-123")
    body = "name: m\nworld: {files: .}\nprompt: hi\nmodel: {provider: anthropic_messages, name: columbug-test-model}\nrepeat: 2\n"
    p = make(body)
    code = main(["run", str(p), "--driver", "model", "--max-usd", "0.0001"])
    out = capsys.readouterr().out
    assert code == 2
    assert out.count("cost cap reached") >= 1
    assert fake.requests == []
    assert "sk-fake-key-123" not in out
    fake.srv.shutdown()


def test_unknown_model_price_is_error(make, monkeypatch):
    monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    body = "name: m\nworld: {files: .}\nprompt: hi\nmodel: {provider: anthropic_messages, name: some-new-model}\n"
    tr = run_test(load(make(body)), "model", None, None, driver_factory(CostTracker(1.0)))
    assert tr.verdict == "ERROR"
    assert any("no price known for some-new-model" in m for m in messages(tr, level="error"))


def test_price_per_mtok_overrides_the_table(make, monkeypatch):
    fake = Fake("anthropic")
    monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake-key-123")
    body = ("name: m\nworld: {files: .}\nprompt: write x to a\n"
            "model: {provider: anthropic_messages, name: some-new-model, price_per_mtok: {input: 2, output: 10}}\n")
    cost = CostTracker(1.0)
    tr = run_test(load(make(body)), "model", None, None, driver_factory(cost))
    assert tr.verdict == "PASS", messages(tr)
    assert cost.spent == pytest.approx((22 * 2 + 8 * 10) / 1e6)
    fake.srv.shutdown()


def test_malformed_args_never_satisfy_called(make, monkeypatch):
    fake = Fake("openai")
    fake.reply = lambda body: ({"output": [{"type": "function_call", "call_id": "c1", "name": "write", "arguments": "{not json"}],
                                "status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1}} if len(fake.requests) == 1 else
                               {"output": [{"type": "message", "content": [{"type": "output_text", "text": "Done."}]}],
                                "status": "completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
    monkeypatch.setenv("COLUMBUG_OPENAI_BASE_URL", fake.url)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-key-123")
    body = ("name: m\nworld: {files: .}\nprompt: write\nmodel: {provider: openai_responses, name: columbug-test-model}\n"
            "expect: {called: [write], not_called: [write]}\n")
    tr = run_test(load(make(body)), "model", None, None, driver_factory(CostTracker(1.0)))
    fails = messages(tr, level="fail")
    assert any("expect.called wanted write" in m for m in fails), fails
    assert any("which expect.not_called forbids" in m for m in fails), fails
    assert tr.variants[0].runs[0].calls == []
    fake.srv.shutdown()


@pytest.mark.parametrize("kind,provider,env,reply,needle", [
    ("anthropic", "anthropic_messages", "COLUMBUG_ANTHROPIC_BASE_URL",
     {"content": [{"type": "tool_use", "id": "t1", "name": "write", "input": {"name": "a", "text": "x"}}],
      "stop_reason": "max_tokens", "usage": {"input_tokens": 3, "output_tokens": 5}},
     "the model's reply was cut off at max_tokens (16000); raise model.max_tokens"),
    ("anthropic", "anthropic_messages", "COLUMBUG_ANTHROPIC_BASE_URL",
     {"content": [], "stop_reason": "refusal", "usage": {"input_tokens": 3, "output_tokens": 0}},
     "the model refused to answer, so there is nothing to check"),
    ("openai", "openai_responses", "COLUMBUG_OPENAI_BASE_URL",
     {"output": [{"type": "function_call", "call_id": "c1", "name": "write", "arguments": json.dumps({"name": "a", "text": "x"})}],
      "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "usage": {"input_tokens": 3, "output_tokens": 5}},
     "the model's reply was cut off at max_tokens (16000)"),
    ("openai", "openai_responses", "COLUMBUG_OPENAI_BASE_URL",
     {"output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}], "status": "completed",
      "usage": {"input_tokens": 3, "output_tokens": 1}},
     "the model refused to answer"),
    ("anthropic", "anthropic_messages", "COLUMBUG_ANTHROPIC_BASE_URL",
     {"content": [], "stop_reason": "pause_turn", "usage": {"input_tokens": 3, "output_tokens": 0}},
     "the model stopped: pause_turn"),
])
def test_unfinished_replies_are_error_and_never_sent(make, monkeypatch, kind, provider, env, reply, needle):
    fake = Fake(kind)
    fake.reply = lambda body: reply
    monkeypatch.setenv(env, fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-123")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key-123")
    body = f"name: m\nworld: {{files: .}}\nprompt: write\nmodel: {{provider: {provider}, name: columbug-test-model}}\n"
    tr = run_test(load(make(body)), "model", None, None, driver_factory(CostTracker(1.0)))
    assert tr.verdict == "ERROR"
    run = tr.variants[0].runs[0]
    assert run.calls == []  # the cut-off reply's tool calls were never sent
    err = next(m for m in run.messages if m.level == "error")
    assert needle in err.text and err.detail[0] == "It had made 0 calls before it stopped."
    had_calls = bool(reply.get("content") or [o for o in reply.get("output", []) if o.get("type") == "function_call"])
    assert ("The calls in that reply were not sent." in err.detail) == had_calls
    assert len(fake.requests) == 1
    fake.srv.shutdown()


class TwoWrites(Fake):
    """Replies with two write calls in one turn, then a final text."""

    def reply(self, body):
        if len(self.requests) % 2 == 1:
            return {"content": [{"type": "tool_use", "id": "t1", "name": "remember", "input": {"item": "a"}},
                                {"type": "tool_use", "id": "t2", "name": "recall", "input": {}}],
                    "stop_reason": "tool_use", "usage": {"input_tokens": 10, "output_tokens": 5}}
        return {"content": [{"type": "text", "text": "Done."}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 12, "output_tokens": 3}}


def test_faults_replay_the_baseline_without_the_model(make, monkeypatch):
    fake = TwoWrites("anthropic")
    monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-123")
    body = ("name: m\nworld: {files: .}\nprompt: remember a\nmodel: {provider: anthropic_messages, name: columbug-test-model}\n"
            "faults: [session_per_call, second_process]\nrepeat: 2\nexpect: {no_change: [remember], called: [nope]}\n")
    tr = run_test(load(make(body)), "model", None, None, driver_factory(CostTracker(1.0)))
    assert len(fake.requests) == 4  # 2 baseline repeats x 2 requests; the faults made none
    spc = next(v for v in tr.variants if v.name == "session_per_call")
    assert spc.replay and spc.description.endswith("; the baseline run's calls, replayed (no model)")
    assert [r.replay_of_repeat for r in spc.runs] == [1, 2]
    assert all(r.usage["cost_usd"] == 0 for r in spc.runs)
    assert [c.turn for c in spc.runs[0].calls] == [1, 1]
    assert any("state lost between sessions" in m for m in messages(tr, "session_per_call", "fail"))
    assert not any("expect.called" in m for m in messages(tr, "session_per_call"))  # called/not_called don't run
    assert any("expect.called wanted nope" in m for m in messages(tr, "baseline", "fail"))
    fake.srv.shutdown()


def test_replay_needs_a_finished_baseline(make, monkeypatch):
    fake = Fake("anthropic")
    fake.reply = lambda body: {"content": [], "stop_reason": "max_tokens", "usage": {"input_tokens": 1, "output_tokens": 1}}
    monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-123")
    body = ("name: m\nworld: {files: .}\nprompt: x\nmodel: {provider: anthropic_messages, name: columbug-test-model}\n"
            "faults: [session_per_call]\n")
    tr = run_test(load(make(body)), "model", None, None, driver_factory(CostTracker(1.0)))
    assert any(m == "baseline run did not finish; nothing to replay" for m in messages(tr, "session_per_call", "error"))
    fake.srv.shutdown()


def test_replay_with_one_call_is_skipped(make, monkeypatch):
    fake = Fake("anthropic")
    monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-123")
    body = ("name: m\nworld: {files: .}\nprompt: x\nmodel: {provider: anthropic_messages, name: columbug-test-model}\n"
            "faults: [second_process]\n")
    tr = run_test(load(make(body)), "model", None, None, driver_factory(CostTracker(1.0)))
    v = next(v for v in tr.variants if v.name == "second_process")
    assert v.verdict == "SKIPPED" and v.skip_reason == "needs at least 2 calls"
    fake.srv.shutdown()


def test_cost_cap_is_not_run_with_exit_2(make, monkeypatch, capsys):
    fake = Fake("anthropic")
    monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-123")
    p = make("name: m\nworld: {files: .}\nprompt: hi\nmodel: {provider: anthropic_messages, name: columbug-test-model}\nrepeat: 3\n")
    assert main(["run", str(p), "--driver", "model", "--max-usd", "0.0001"]) == 2
    out = capsys.readouterr().out
    assert "cost cap reached: 3 runs were not sent (the next request could pass --max-usd 0.0001)" in out
    assert "(0 of 0 runs passed; 3 not run: cost cap)" in out
    assert "0 PASS, 0 FAIL, 0 ERROR, 3 not run. Variants skipped: 0." in out
    assert "Stopped early: cost cap $0.0001 reached." in out and "skipped as ERROR" not in out
    fake.srv.shutdown()


def test_provider_error_is_one_line_with_a_hint(make, monkeypatch):
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({"error": {"message": "The model `gpt-9`\n   does not exist", "type": "invalid_request_error"}},
                              indent=2).encode()
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("COLUMBUG_OPENAI_BASE_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key-123")
    body = "name: m\nworld: {files: .}\nprompt: hi\nmodel: {provider: openai_responses, name: columbug-test-model}\n"
    tr = run_test(load(make(body)), "model", None, None, driver_factory(CostTracker(1.0)))
    err = next(m for m in tr.variants[0].runs[0].messages if m.level == "error")
    assert err.text == "the model provider answered with an error: 404 The model `gpt-9` does not exist"
    assert err.detail == ["Check model.name."]
    srv.shutdown()


def test_model_said_shows_once_under_a_failing_variant(make, monkeypatch, capsys):
    fake = Fake("anthropic")
    monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-123")
    p = make("name: m\nworld: {files: .}\nprompt: write\nmodel: {provider: anthropic_messages, name: columbug-test-model}\n"
             "repeat: 2\nexpect: {world: [\"len(after.files) == 99\"]}\n")
    assert main(["run", str(p), "--driver", "model", "--max-usd", "1", "--json", str(p.parent / "o.json")]) == 1
    out = capsys.readouterr().out
    assert out.count('model said (not checked): "Done."') == 1
    doc = json.loads((p.parent / "o.json").read_text())
    run = doc["tests"][0]["variants"][0]["runs"][0]
    assert run["model_final_text"] == "Done." and not any("model said" in m["text"] for m in run["messages"])
    fake.srv.shutdown()


def test_cap_after_a_request_counts_as_executed(make, monkeypatch, capsys):
    """§16.10 / M2: a run stopped after >=1 request is executed (ERROR here); a zero-request run is not run; real repeats."""
    fake = Fake("anthropic")
    fake.reply = lambda body: {"content": [{"type": "tool_use", "id": "t1", "name": "write", "input": {"name": "a", "text": "x"}}],
                               "stop_reason": "tool_use", "usage": {"input_tokens": 60000, "output_tokens": 1}}
    monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-123")
    p = make("name: m\nworld: {files: .}\nprompt: hi\nrepeat: 2\n"
             "model: {provider: anthropic_messages, name: columbug-test-model, max_tokens: 100000, "
             "price_per_mtok: {input: 10, output: 10}}\n")
    assert main(["run", str(p), "--driver", "model", "--max-usd", "1.5"]) == 2
    out = capsys.readouterr().out
    assert "cost cap reached after 1 request; the rest of this run was not sent (the next request could pass --max-usd 1.5) (run 1)" in out
    assert "cost cap reached: this run was not sent (the next request could pass --max-usd 1.5) (run 2)" in out
    assert "(0 of 1 runs passed; 1 not run: cost cap)" in out
    assert "1 run in 1 test: 0 PASS, 0 FAIL, 1 ERROR, 1 not run." in out
    assert "Stopped early: cost cap $1.50 reached." in out
    assert len(fake.requests) == 1
    fake.srv.shutdown()


def test_model_said_is_one_line(make, monkeypatch, capsys):
    """§16.10 / M3."""
    fake = Fake("anthropic")
    fake.reply = lambda body: {"content": [{"type": "text", "text": "Line one.\nLine two."}], "stop_reason": "end_turn",
                               "usage": {"input_tokens": 1, "output_tokens": 1}}
    monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-123")
    p = make("name: m\nworld: {files: .}\nprompt: hi\nmodel: {provider: anthropic_messages, name: columbug-test-model}\n"
             "expect: {world: [\"len(after.files) == 99\"]}\n")
    main(["run", str(p), "--driver", "model", "--max-usd", "1"])
    out = capsys.readouterr().out
    assert 'model said (not checked): "Line one.\\nLine two."' in out
    fake.srv.shutdown()
