# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""SPEC §16.11: untrusted text never reaches the terminal with raw C0/C1 controls or line separators."""
import http.server
import json
import sys
import threading
from pathlib import Path

from conftest import LAB

from columbug.cli import main
from columbug.textsafe import escape, escape_cut

HOSTILE = str(Path(LAB).parent / "hostile.py")
RAW = ("\x1b", "\x9b", " ", "\x85")


def clean(text: str) -> bool:
    return not any(ch in text for ch in RAW)


def test_escape_helper():
    s = "\x1b[2J\x9b31m\tA\r\nB C\x85D\x7f"
    out = escape(s)
    assert out == "\\x1b[2J\\u009b31m\\tA\\r\\nB\\u2028C\\u0085D\\x7f"
    assert clean(out) and "\n" not in out
    assert escape_cut("x" * 298 + "\x9b", 300) == "x" * 297 + "…"  # the "…" counts toward the limit (§16.12)


def _hostile_test(make, extra=""):
    p = make("name: h\nworld: {files: .}\nscript:\n  - call: peek\n    args: {}\n  - call: \"evil\\e[2J\\x9b31mX\\u2028Y\\x85Z\"\n"
             "    args: {v: \"\\e[2J\\x9b\"}\n  - call: \"ghost\\e[2J\"\n    args: {v: \"\\x9b\\u2028\"}\n" + extra)
    p.write_text(p.read_text().replace(str(LAB), HOSTILE))
    return p


def test_tool_names_args_and_results_are_escaped(make, capsys, tmp_path):
    # peek is read-only and its text differs per process count, so session_per_call prints result excerpts.
    p = _hostile_test(make, "faults: [session_per_call]\n")
    main(["run", str(p), "--json", str(tmp_path / "r.json")])
    out = capsys.readouterr()
    assert clean(out.out) and clean(out.err), out.out
    assert 'ghost\\x1b[2J(v="\\u009b\\u2028") unknown tool ghost\\x1b[2J.' in out.out
    assert 'evil\\x1b[2J\\u009b31mX\\u2028Y\\u0085Z(v="\\u001b[2J\\u009b")' in out.out
    json.loads((tmp_path / "r.json").read_text())  # JSON stays valid; json.dumps escapes controls itself


def test_stderr_tail_is_escaped_in_run_and_init(make, capsys, tmp_path):
    p = _hostile_test(make, "", )
    p.write_text(p.read_text().replace("server:\n", "server:\n  env: {HOSTILE_DIE: '1'}\n", 1))
    main(["run", str(p)])
    out = capsys.readouterr()
    assert "Last lines from the server's stderr:" in out.out and clean(out.out)
    code = main(["init", "--out", str(tmp_path / "o"), "--", sys.executable, HOSTILE])
    out = capsys.readouterr()
    assert code == 0 and clean(out.out) and clean(out.err)
    assert "evil\\x1b[2J\\u009b31mX\\u2028Y\\u0085Z" in out.out  # the init table cell


def test_provider_error_text_is_escaped(make, monkeypatch, capsys):
    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({"error": {"message": "bad \x1b[2J\x9b31m model name"}}).encode()
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("COLUMBUG_ANTHROPIC_BASE_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key-123")
    p = make("name: m\nworld: {files: .}\nprompt: hi\nmodel: {provider: anthropic_messages, name: columbug-test-model}\n")
    main(["run", str(p), "--driver", "model", "--max-usd", "1"])
    out = capsys.readouterr().out
    assert "the model provider answered with an error: 404 bad \\x1b[2J" in out and clean(out)
    srv.shutdown()


def test_bidi_controls_are_escaped():
    """§16.12: U+200E, U+200F, U+202A-202E and U+2066-2069."""
    bidi = "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
    out = escape("a" + bidi + "b")
    assert not any(ch in out for ch in bidi)
    assert out == "a\\u200e\\u200f\\u202a\\u202b\\u202c\\u202d\\u202e\\u2066\\u2067\\u2068\\u2069b"


def test_summaries_are_cut_after_escaping_never_inside_an_escape():
    """§16.12: the args summary (60), the model said text (300) and any cut_escaped text keep escapes whole."""
    import re

    from columbug.runner import args_summary
    from columbug.textsafe import cut_escaped

    half = re.compile(r"\\(?:x[0-9a-fA-F]?|u[0-9a-fA-F]{0,3})…$")
    for n in range(40, 62):
        s = args_summary({"path": "a" * n + "\x1b[2J\u202e\x9b" + "tail" * 10})
        assert len(s) <= 60 and not half.search(s), s
        assert clean(s) and "\u202e" not in s
    for n in range(280, 300):
        s = escape_cut("y" * n + "\u2028\x1b" * 10, 300)
        assert len(s.encode()) <= 300 and not half.search(s), s
    assert cut_escaped("ab\\u001bcd", 5) == "ab…"
    assert cut_escaped("é" * 10, 7, unit="bytes") == "éé…"
