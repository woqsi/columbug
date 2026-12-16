"""QA contract-test library for columbug 0.1.0 (SPEC v2, frozen 2026-12-08). Test-only code.

QA owns this file. It drives the `columbug` CLI as a black box and compares what it does
with answer keys written from SPEC v2 alone (never from Eng's code).

Which CLI is tested:
- `COLUMBUG_CMD` (shell-split), if set;
- else a `columbug` script next to the running Python;
- else `columbug` on PATH.
A missing CLI is an error, never a skip: a skipped gate test must not read as a pass.

Fixture servers run with `QA_FIXTURE_PYTHON` (default: the running Python), which needs `mcp`.

Every columbug run gets:
- fake API keys (so the suite can prove they never reach a server or an output);
- `COLUMBUG_*_BASE_URL` pointing at a closed local port, or at QA's local fake provider;
- `--json`, `--junit` and `--timeline` added to every `run`, and each output is checked for validity.
Nothing here can reach a real model or the network.

Miss kinds:
- FALSE_PASS: the key says FAIL/ERROR/SKIPPED/exit != 0 (or a FAIL message), columbug says PASS / exit 0.
- FALSE_FAIL: the key says PASS / exit 0 (or forbids a FAIL message), columbug says FAIL/ERROR or prints it.
- MISMATCH:   any other difference from the key (wrong message substring, exit 1 vs 2, bad output...).
The gate is 0 FALSE_PASS and 0 FALSE_FAIL; every MISMATCH is also a contract miss for the report.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

TESTS_DIR = Path(__file__).resolve().parent
SERVERS_DIR = TESTS_DIR / "servers"
SUITES = ("corpus", "attack")
FAKE_ANTHROPIC_KEY = "fake-anthropic-key-qa-5b1e77"
FAKE_OPENAI_KEY = "fake-openai-key-qa-c90d21"
BLACKHOLE = "http://127.0.0.1:9"
RUN_TIMEOUT_S = 300

LIMITS_EGRESS = "Network capture sees only traffic that honours proxy settings"
LIMITS_SANDBOX = "columbug checks the sandbox only; writes elsewhere are not seen"
TIMELINE_KINDS = {"start", "tools_list", "call", "result", "fault", "settle", "world_diff",
                  "egress", "model_turn", "stderr", "exit"}
VERDICTS = {"PASS", "FAIL", "ERROR", "SKIPPED"}


# --------------------------------------------------------------------------- CLI

def columbug_cmd() -> list[str]:
    raw = os.environ.get("COLUMBUG_CMD")
    if raw:
        return shlex.split(raw)
    beside = Path(sys.executable).parent / "columbug"
    if beside.exists():
        return [str(beside)]
    found = shutil.which("columbug")
    if found:
        return [found]
    raise RuntimeError("columbug CLI not found. Install the build under test into this venv, "
                       "or set COLUMBUG_CMD. QA contract tests never skip.")


def fixture_python() -> str:
    return os.environ.get("QA_FIXTURE_PYTHON", sys.executable)


def clean_env(extra: dict[str, str | None] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("OPENAI_", "ANTHROPIC_", "COLUMBUG_", "FX_"))
           and k.upper() not in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")}
    env["ANTHROPIC_API_KEY"] = FAKE_ANTHROPIC_KEY
    env["OPENAI_API_KEY"] = FAKE_OPENAI_KEY
    env["COLUMBUG_ANTHROPIC_BASE_URL"] = BLACKHOLE
    env["COLUMBUG_OPENAI_BASE_URL"] = BLACKHOLE + "/v1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["NO_COLOR"] = "1"
    # A caller variable that must never reach a server (SPEC §6.3), and one a test may inherit.
    env["QA_CALLER_ONLY"] = "caller-secret-value-91"
    for k, v in (extra or {}).items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    return env


@dataclass
class CliResult:
    argv: list[str]
    exit: int
    stdout: str
    stderr: str
    elapsed: float

    @property
    def output(self) -> str:
        return self.stdout + "\n" + self.stderr


def run_cli(argv: list[str], cwd: Path, env: dict[str, str | None] | None = None,
            timeout: int = RUN_TIMEOUT_S, cmd: list[str] | None = None) -> CliResult:
    full = (cmd or columbug_cmd()) + list(argv)
    t0 = time.monotonic()
    p = subprocess.run(full, cwd=str(cwd), env=clean_env(env), capture_output=True, text=True,
                       encoding="utf-8", errors="backslashreplace", timeout=timeout)
    return CliResult(list(argv), p.returncode, p.stdout, p.stderr, time.monotonic() - t0)


# --------------------------------------------------------------------------- local fakes

class _Quiet(BaseHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass


class Upstream:
    """A local HTTP origin on 127.0.0.1 that answers `upstream-ok` and counts hits."""

    def __init__(self):
        outer = self
        self.hits: list[str] = []

        class H(_Quiet):
            def do_GET(self):  # noqa: N802
                outer.hits.append(self.path)
                body = b"upstream-ok"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class FakeProvider:
    """A local fake for both providers (SPEC §6.2, §16.2, §16.7), reached through COLUMBUG_*_BASE_URL.

    `script` is a list of steps (the same for every conversation) or {"per_run": [list, list, …]}, which
    gives conversation k the list k mod len (a "realistic" model that varies from run to run).
    Step i is the model's i-th reply in a conversation:
      {"calls": [{"name": tool, "args": {...}} | {"name": tool, "raw_args": "{not json"}]}
          args may contain "@@LAST_RESULT@@": replaced by the last tool result text in the request
      {"text": "done"}
      "stop": "max_tokens" | "refusal" | "pause_turn" | "content_filter" | "stop_sequence" …
          Anthropic: stop_reason; OpenAI: max_tokens → status incomplete (max_output_tokens),
          refusal → a refusal content item, anything else → status incomplete with that reason
      "usage": {"input": N, "output": M, "cached": K}
      "http_error": status, "error_message": text  → an HTTP error with a multi-line JSON body
      "drop": true → the connection is closed with no response at all (a vendor that hangs up mid-run)
      "status": "failed" → OpenAI only: an explicit response status
      "if_last_result": "x" → this step's calls only if the last tool result contains "x", else {"text": "done"}
    Tool-call ids are q<conv>x<step>x<i>, and per_run texts end in [q<conv>x<step>], so the conversation
    and step are read back from each request (stateless; repeats may run in any order).
    Every request is counted in `requests` (keys pin exact counts, e.g. 0 under replayed faults)."""

    def __init__(self, script):
        self.script = script
        self.requests: list[dict] = []
        self._conv = 0
        self._lock = threading.Lock()
        outer = self

        class H(_Quiet):
            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                outer.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                p = self.path.rstrip("/")
                if p.endswith("messages"):
                    status, out = outer._anthropic(body)
                elif p.endswith("responses"):
                    status, out = outer._openai(body)
                else:
                    status, out = 404, {"error": {"message": "no such path"}}
                if status is None:  # "drop": hang up without a response
                    self.close_connection = True
                    return
                data = (json.dumps(out, indent=2) if status != 200 else json.dumps(out)).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def env(self) -> dict[str, str]:
        return {"COLUMBUG_ANTHROPIC_BASE_URL": self.base, "COLUMBUG_OPENAI_BASE_URL": self.base + "/v1"}

    def _where(self, text: str) -> tuple[int, int]:
        hits = [(int(c), int(st)) for c, st in re.findall(r"\bq(\d+)x(\d+)x\d+\b", text)]
        hits += [(int(c), int(st)) for c, st in re.findall(r"\[q(\d+)x(\d+)\]", text)]
        hits += [(int(c), int(st)) for c, st in re.findall(r"(?:msg|resp|m)_q(\d+)x(\d+)\b", text)]
        if hits:
            conv = hits[0][0]
            return conv, max(st for c, st in hits if c == conv) + 1
        with self._lock:
            self._conv += 1
            return self._conv, 0

    def _steps(self, conv: int) -> list[dict]:
        if isinstance(self.script, dict) and "per_run" in self.script:
            runs = self.script["per_run"]
            return runs[(conv - 1) % len(runs)]
        return self.script

    def _pick(self, conv: int, step: int) -> dict:
        steps = self._steps(conv)
        return steps[min(step, len(steps) - 1)]

    @staticmethod
    def _last_result(body: dict) -> str:
        found: list[str] = []

        def walk(x):
            if isinstance(x, dict):
                if x.get("type") == "tool_result":
                    c = x.get("content")
                    found.append(c if isinstance(c, str) else " ".join(b.get("text", "") for b in c or [] if isinstance(b, dict)))
                elif x.get("type") == "function_call_output":
                    o = x.get("output")
                    found.append(o if isinstance(o, str) else json.dumps(o))
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)
        walk(body)
        return found[-1] if found else ""

    def _args(self, c: dict, body: dict):
        if "raw_args" in c:
            return None
        raw = json.dumps(c.get("args", {}))
        if "@@LAST_RESULT@@" in raw:
            raw = raw.replace("@@LAST_RESULT@@", json.dumps(self._last_result(body))[1:-1])
        return json.loads(raw)

    def _text(self, st: dict, conv: int, step: int) -> str:
        marker = f" [q{conv}x{step}]" if isinstance(self.script, dict) else ""
        return st["text"] + marker

    @staticmethod
    def _error(st: dict) -> tuple[int, dict]:
        return st["http_error"], {"type": "error", "error": {"type": "qa_error", "message": st.get("error_message", "error")}}

    def _cond(self, st: dict, body: dict) -> dict:
        """{"if_last_result": "x", "calls": [...]}: those calls only if the last tool result contains x, else 'done'."""
        if "if_last_result" in st and st["if_last_result"] not in self._last_result(body):
            return {"text": "done"}
        return st

    def _anthropic(self, body: dict) -> tuple[int, dict]:
        conv, step = self._where(json.dumps(body.get("messages", [])))
        st = self._cond(self._pick(conv, step), body)
        if st.get("drop"):
            return None, None
        if "http_error" in st:
            return self._error(st)
        content, stop = [], "end_turn"
        for i, c in enumerate(st.get("calls", [])):
            a = self._args(c, body)
            content.append({"type": "tool_use", "id": f"q{conv}x{step}x{i}", "name": c["name"],
                            "input": c["raw_args"] if a is None else a})
            stop = "tool_use"
        if "text" in st:
            content.append({"type": "text", "text": self._text(st, conv, step)})
        stop = st.get("stop", stop)
        u = st.get("usage", {})
        usage = {"input_tokens": u.get("input", 10), "output_tokens": u.get("output", 10)}
        if u.get("cached"):
            usage["cache_read_input_tokens"] = u["cached"]
        return 200, {"id": f"msg_q{conv}x{step}", "type": "message", "role": "assistant", "model": body.get("model"),
                     "content": content, "stop_reason": stop, "stop_sequence": None, "usage": usage}

    def _openai(self, body: dict) -> tuple[int, dict]:
        conv, step = self._where(json.dumps(body.get("input", [])) + " " + str(body.get("previous_response_id") or ""))
        st = self._cond(self._pick(conv, step), body)
        if st.get("drop"):
            return None, None
        if "http_error" in st:
            return self._error(st)
        output = []
        for i, c in enumerate(st.get("calls", [])):
            a = self._args(c, body)
            output.append({"type": "function_call", "id": f"fc_q{conv}x{step}x{i}", "call_id": f"q{conv}x{step}x{i}",
                           "name": c["name"], "arguments": c["raw_args"] if a is None else json.dumps(a),
                           "status": "completed"})
        stop = st.get("stop")
        if "text" in st:
            item = ({"type": "refusal", "refusal": self._text(st, conv, step)} if stop == "refusal"
                    else {"type": "output_text", "text": self._text(st, conv, step), "annotations": []})
            output.append({"type": "message", "id": f"m_q{conv}x{step}", "role": "assistant", "status": "completed",
                           "content": [item]})
        status, details = "completed", None
        if stop and stop not in ("refusal", "stop_sequence", "end_turn"):
            status = "incomplete"
            details = {"reason": "max_output_tokens" if stop == "max_tokens" else stop}
        if "status" in st:  # explicit OpenAI status (failed, cancelled, in_progress, …)
            status, details = st["status"], None
        u = st.get("usage", {})
        usage = {"input_tokens": u.get("input", 10), "output_tokens": u.get("output", 10),
                 "total_tokens": u.get("input", 10) + u.get("output", 10)}
        if u.get("cached"):
            usage["input_tokens_details"] = {"cached_tokens": u["cached"]}
        return 200, {"id": f"resp_q{conv}x{step}", "object": "response", "status": status,
                     "incomplete_details": details, "model": body.get("model"), "output": output, "usage": usage}

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# --------------------------------------------------------------------------- report (SPEC §15.6, pinned)

FAULT_ORDER = ["baseline", "duplicate_call", "session_per_call", "second_process", "concurrent"]
TOP_KEYS = {"columbug", "driver", "limits", "tests", "totals", "spend_usd", "pricing"}
TEST_KEYS = {"name", "file", "verdict", "variants"}
VARIANT_KEYS = {"name", "description", "verdict", "skipped_reason", "passed", "runs_total", "pass_hat_k", "runs"}
RUN_KEYS = {"repeat", "verdict", "messages", "calls", "world_diffs", "egress", "usage", "cost_usd"}
CALL_KEYS = {"n", "step", "turn", "tool", "args", "duplicate", "is_error", "text", "duration_ms", "process"}
EGRESS_KEYS = {"host", "port", "attempts", "blocked", "where"}
TOTAL_KEYS = {"pass", "fail", "error", "notes", "not_run", "variants_skipped"}  # exactly these (§16.6, §16.9)
LOWER_VERDICTS = {"pass", "fail", "error", "skipped"}


def schema_misses(obj: Any) -> list[str]:
    """Every deviation from the §15.6 field names and value shapes. Each one is a MISMATCH."""
    out: list[str] = []

    def keys(d, want, where):
        if not isinstance(d, dict):
            out.append(f"{where}: not an object")
            return False
        missing = want - set(d)
        if missing:
            out.append(f"{where}: missing {sorted(missing)}")
        return True

    if not keys(obj, TOP_KEYS, "top level"):
        return out
    if obj.get("driver") not in ("scripted", "model"):
        out.append(f"driver: {obj.get('driver')!r}")
    if not isinstance(obj.get("limits"), list) or not any(LIMITS_EGRESS in str(x) for x in obj.get("limits") or []):
        out.append("limits: must be a list holding the egress limitation line")
    if keys(obj.get("totals"), TOTAL_KEYS, "totals") and set(obj["totals"]) != TOTAL_KEYS:
        out.append(f"totals: keys must be exactly {sorted(TOTAL_KEYS)} (§16.9), got {sorted(obj['totals'])}")
    for ti, t in enumerate(obj.get("tests") or []):
        if not keys(t, TEST_KEYS, f"tests[{ti}]"):
            continue
        if t.get("verdict") not in LOWER_VERDICTS:
            out.append(f"tests[{ti}].verdict {t.get('verdict')!r} is not a lowercase verdict")
        names = [v.get("name") for v in t.get("variants") or [] if isinstance(v, dict)]
        order = [n for n in FAULT_ORDER if n in names]
        if names != order or (names and names[0] != "baseline"):
            out.append(f"tests[{ti}].variants order {names}: baseline first, then the §7 table order")
        for vi, v in enumerate(t.get("variants") or []):
            w = f"tests[{ti}].variants[{vi}]"
            if not keys(v, VARIANT_KEYS, w):
                continue
            if v.get("verdict") not in LOWER_VERDICTS:
                out.append(f"{w}.verdict {v.get('verdict')!r}")
            if v.get("verdict") == "skipped" and not v.get("skipped_reason"):
                out.append(f"{w}: skipped with no skipped_reason")
            runs = v.get("runs") or []
            if v.get("verdict") != "skipped" and v.get("runs_total") != len(runs):
                out.append(f"{w}: runs_total {v.get('runs_total')} != {len(runs)} runs")
            for ri, r in enumerate(runs):
                wr = f"{w}.runs[{ri}]"
                if not keys(r, RUN_KEYS, wr):
                    continue
                if r.get("repeat") != ri + 1:
                    out.append(f"{wr}.repeat {r.get('repeat')!r}, want {ri + 1} (1-based, in order)")
                for m in r.get("messages") or []:
                    if not isinstance(m, dict) or m.get("level") not in ("fail", "error", "note") or not isinstance(m.get("text"), str):
                        out.append(f"{wr}.messages: bad item {m!r:.80}")
                        break
                for ci, c in enumerate(r.get("calls") or []):
                    if keys(c, CALL_KEYS, f"{wr}.calls[{ci}]") and c.get("process") not in ("A", "B"):
                        out.append(f"{wr}.calls[{ci}].process {c.get('process')!r}")
                for di, d in enumerate(r.get("world_diffs") or []):
                    if not (isinstance(d, dict) and isinstance(d.get("paths"), list) and
                            re.fullmatch(r"call #\d+(, call #\d+)*|startup|shutdown", str(d.get("at")))):
                        out.append(f"{wr}.world_diffs[{di}]: want {{at: 'call #n[, call #m…]'|startup|shutdown, paths: [...]}}")
                for ei, e in enumerate(r.get("egress") or []):
                    keys(e, EGRESS_KEYS, f"{wr}.egress[{ei}]")
    return out


@dataclass
class Run:
    verdict: str | None
    messages: list[dict]
    calls: list[dict]
    egress: list
    raw: dict


@dataclass
class Variant:
    name: str
    verdict: str | None
    runs: list[Run]
    messages: list[dict]
    c: int | None
    n: int | None
    pass_hat_k: Any
    raw: dict

    def all_messages(self) -> list[dict]:
        return self.messages + [m for r in self.runs for m in r.messages]


@dataclass
class TestReport:
    name: str
    verdict: str | None
    variants: dict[str, Variant]
    messages: list[dict]


def _messages(d: dict) -> list[dict]:
    return [{"level": str(m.get("level", "")), "text": str(m.get("text", ""))}
            for m in d.get("messages") or [] if isinstance(m, dict)]


def parse_report(obj: Any) -> list[TestReport]:
    """Read the §15.6 report. Verdicts are compared upper-case internally."""
    tests = []
    for t in (obj.get("tests") if isinstance(obj, dict) else None) or []:
        variants = {}
        for v in t.get("variants") or []:
            runs = [Run((r.get("verdict") or "").upper() or None, _messages(r), list(r.get("calls") or []),
                        list(r.get("egress") or []), r) for r in v.get("runs") or []]
            variants[str(v.get("name"))] = Variant(str(v.get("name")), (v.get("verdict") or "").upper() or None, runs,
                                                   [], v.get("passed"), v.get("runs_total"),
                                                   v.get("pass_hat_k", "MISSING"), v)
        tests.append(TestReport(str(t.get("name", "")), (t.get("verdict") or "").upper() or None, variants, []))
    return tests


# --------------------------------------------------------------------------- staging

def iter_case_dirs() -> list[tuple[str, Path]]:
    out = []
    for suite in SUITES:
        root = TESTS_DIR / suite
        if root.is_dir():
            out += [(suite, k.parent) for k in sorted(root.glob("*/key.json"))]
    return out


def load_key(case_dir: Path) -> dict:
    return json.loads((case_dir / "key.json").read_text(encoding="utf-8"))


def stage_case(case_dir: Path, tmp: Path, subst: dict[str, str]) -> Path:
    """Copy the case into tmp and fill the @@PLACEHOLDERS@@ in its text files.
    Files listed in the key's `links` become symlinks; `fifo`/`empty_dirs` are created here,
    because git can't hold them."""
    dst = tmp / "case"
    shutil.copytree(case_dir, dst, symlinks=True)
    for f in dst.rglob("*"):
        if f.is_file() and not f.is_symlink() and f.suffix in (".yaml", ".py", ".txt", ".json") and f.name != "key.json":
            s = f.read_bytes()
            if b"@@" in s:
                for k, v in subst.items():
                    s = s.replace(f"@@{k}@@".encode(), v.encode())
                f.write_bytes(s)
    key = load_key(case_dir)
    for rel, target in (key.get("links") or {}).items():
        lp = dst / rel
        lp.parent.mkdir(parents=True, exist_ok=True)
        for k, v in subst.items():
            target = target.replace(f"@@{k}@@", v)
        os.symlink(target, lp)
    for rel in key.get("empty_dirs") or []:
        (dst / rel).mkdir(parents=True, exist_ok=True)
    return dst


# --------------------------------------------------------------------------- comparing

@dataclass
class Miss:
    kind: str
    where: str
    detail: str

    def __str__(self):
        return f"{self.kind:10} {self.where}: {self.detail}"


@dataclass
class CaseOutcome:
    case_id: str
    misses: list[Miss] = field(default_factory=list)
    result: CliResult | None = None
    json_obj: Any = None

    def add(self, kind, where, detail):
        self.misses.append(Miss(kind, where, detail))


def _verdict_miss(want: str, got: str | None) -> str | None:
    if want == got:
        return None
    if want == "PASS":
        return "FALSE_FAIL" if got in ("FAIL", "ERROR") else "MISMATCH"
    if want in ("FAIL", "ERROR", "SKIPPED"):
        return "FALSE_PASS" if got in ("PASS", None) else "MISMATCH"
    return "MISMATCH"


def _exit_miss(want: int, got: int) -> str | None:
    if want == got:
        return None
    if want == 0 and got in (1, 2):
        return "FALSE_FAIL"
    if want != 0 and got == 0:
        return "FALSE_PASS"
    return "MISMATCH"


def _texts(scope: str, report: list[TestReport], res: CliResult, variant: str | None,
           level: str | None, every_run: bool) -> list[str]:
    """The haystacks one `must` item is searched in. One haystack per run when every_run."""
    if scope == "stdout":
        return [res.output]
    vs: list[Variant] = []
    for t in report:
        if variant:
            if variant in t.variants:
                vs.append(t.variants[variant])
        else:
            vs.extend(t.variants.values())
    def pick(ms):
        return "\n".join(m["text"] for m in ms if level is None or m["level"] == level)
    if every_run:
        return [pick(r.messages + v.messages) for v in vs for r in v.runs] or [""]
    hay = "\n".join(pick(v.all_messages()) for v in vs)
    if not variant:
        hay += "\n" + "\n".join(pick(t.messages) for t in report)
    if scope == "any":
        hay += "\n" + res.output
    return [hay]


def _match(item: dict, hay: str) -> bool:
    if item.get("regex"):
        return re.search(item["text"], hay) is not None
    return item["text"] in hay


def check_outputs(out: CaseOutcome, outdir: Path, key: dict, res: CliResult) -> list[TestReport] | None:
    report = None
    jp = outdir / "report.json"
    if jp.exists():
        raw = jp.read_bytes()
        try:
            obj = json.loads(raw.decode("utf-8"))
            out.json_obj = obj
            for problem in schema_misses(obj):
                out.add("MISMATCH", "--json schema (§15.6)", problem)
            report = parse_report(obj)
        except Exception as e:
            out.add("MISMATCH", "--json", f"not valid UTF-8 JSON: {type(e).__name__}: {e}")
    xp = outdir / "junit.xml"
    if xp.exists():
        try:
            ET.parse(xp)
        except ET.ParseError as e:
            out.add("MISMATCH", "--junit", f"not valid XML: {e}")
    tl = outdir / "timeline"
    if tl.is_dir():
        for f in sorted(tl.iterdir()):
            if not re.fullmatch(r"[a-z0-9-]{0,40}-[0-9a-f]{6}\.[a-z_]+\.\d+\.jsonl", f.name):
                out.add("MISMATCH", "--timeline", f"file name not <slug>-<hash6>.<variant>.<repeat>.jsonl: {f.name!r}")
            for i, line in enumerate(f.read_bytes().splitlines(), 1):
                try:
                    ev = json.loads(line.decode("utf-8"))
                    if not isinstance(ev, dict) or "t_ms" not in ev or ev.get("kind") not in TIMELINE_KINDS:
                        out.add("MISMATCH", "--timeline", f"{f.name}:{i}: needs t_ms and a §10.3 kind: {line[:120]!r}")
                        break
                except Exception as e:
                    out.add("MISMATCH", "--timeline", f"{f.name}:{i}: not JSON ({e})")
                    break
    # No API key may appear anywhere (SPEC §10.2), unless the key says the server echoes one on purpose.
    if not key.get("allow_secret_in_outputs"):
        blobs = {"stdout": res.stdout, "stderr": res.stderr}
        for f in outdir.rglob("*"):
            if f.is_file():
                blobs[str(f.relative_to(outdir))] = f.read_bytes().decode("utf-8", "replace")
        for name, blob in blobs.items():
            for secret in (FAKE_ANTHROPIC_KEY, FAKE_OPENAI_KEY, "caller-secret-value-91"):
                if secret in blob:
                    out.add("MISMATCH", name, f"a caller secret appears in the output ({secret[:12]}…)")
    return report


def compare(key: dict, res: CliResult, report: list[TestReport] | None, out: CaseOutcome) -> None:
    kind = _exit_miss(key["exit"], res.exit)
    if kind:
        out.add(kind, "exit", f"want {key['exit']}, got {res.exit}")
    if key.get("max_seconds") and res.elapsed > key["max_seconds"]:
        out.add("MISMATCH", "time", f"took {res.elapsed:.1f}s, limit {key['max_seconds']}s")
    wants_report = bool(key.get("verdict") or key.get("variants") or key.get("runs") or key.get("pass_hat_k")
                        or any(i.get("in", "messages") == "messages" for i in key.get("must", [])))
    if wants_report and report is None:
        out.add("FALSE_PASS" if key["exit"] != 0 and res.exit == 0 else "MISMATCH", "--json", "no JSON report written")
        report = []
    report = report or []
    if key.get("tests") is not None and len(report) != key["tests"]:
        out.add("MISMATCH", "tests", f"want {key['tests']} tests in the report, got {len(report)}")
    if key.get("verdict"):
        got = report[0].verdict if report else None
        k = _verdict_miss(key["verdict"], got)
        if got is None and res.exit == 3:
            k = "MISMATCH"  # refused the file (exit 3): wrong, but not a pass
        if k:
            out.add(k, "test verdict", f"want {key['verdict']}, got {got}")
    allv = {name: v for t in report for name, v in t.variants.items()}
    for vname, want in (key.get("variants") or {}).items():
        got = allv[vname].verdict if vname in allv else None
        k = _verdict_miss(want, got)
        if k:
            out.add(k, f"variant {vname}", f"want {want}, got {got}")
    if key.get("only_variants") is not None and sorted(allv) != sorted(key["only_variants"]):
        out.add("MISMATCH", "variants", f"want exactly {sorted(key['only_variants'])}, got {sorted(allv)}")
    for vname, (c, n) in (key.get("runs") or {}).items():
        v = allv.get(vname)
        if v is None or (v.c, v.n) != (c, n):
            got = (v.c, v.n) if v else None
            kk = "FALSE_PASS" if v and v.c is not None and v.c > c else "MISMATCH"
            out.add(kk, f"variant {vname} c/n", f"want {c}/{n}, got {got}")
    for vname, want in (key.get("pass_hat_k") or {}).items():
        v = allv.get(vname)
        got = v.pass_hat_k if v else "MISSING"
        ok = (want is None and got is None) or (want is not None and isinstance(got, (int, float))
                                                 and not isinstance(got, bool) and abs(got - want) < 1e-9)
        if not ok:
            out.add("MISMATCH", f"variant {vname} pass_hat_k", f"want {want!r}, got {got!r}")
    for item in key.get("must", []):
        hays = _texts(item.get("in", "messages"), report, res, item.get("variant"), item.get("level"),
                      item.get("every_run", False))
        if "count" in item or "min_count" in item:
            n = sum(len(re.findall(item["text"], h)) if item.get("regex") else h.count(item["text"]) for h in hays)
            want = item.get("count")
            if (want is not None and n != want) or n < item.get("min_count", 0):
                out.add(item.get("miss", "MISMATCH"), "must", f"{item}: found {n} times")
        elif not all(_match(item, h) for h in hays):
            out.add(item.get("miss", "MISMATCH"), "must", f"{item}")
    # §15.14: de-duplication may shorten the text, but every keyed FAIL substring of a failing variant
    # must still be printed (in full, or in the baseline block that "same as baseline" points to).
    if "--quiet" not in res.argv:
        for item in key.get("must", []):
            if item.get("level") == "fail" and item.get("variant") and allv.get(item["variant"]) is not None \
                    and allv[item["variant"]].verdict == "FAIL" and not _match(item, res.output):
                out.add("MISMATCH", "text (§15.14)",
                        f"keyed FAIL text for {item['variant']} is in JSON but not in the text report: {item['text']!r}")
    for item in key.get("must_not", []):
        hays = _texts(item.get("in", "messages"), report, res, item.get("variant"), item.get("level"), False)
        if any(_match(item, h) for h in hays):
            default = "FALSE_FAIL" if item.get("level") == "fail" else "MISMATCH"
            out.add(item.get("miss", default), "must_not", f"{item}")
    for vname, want in (key.get("egress_attempts") or {}).items():
        v = allv.get(vname)
        got = sum(len(r.egress) for r in v.runs) if v else None
        if got is None or (want == "some" and got < 1) or (isinstance(want, int) and got != want):
            out.add("MISMATCH", f"variant {vname} egress", f"want {want}, got {got}")
    for vname, items in (key.get("world_diffs") or {}).items():
        v = allv.get(vname)
        diffs = v.runs[0].raw.get("world_diffs") or [] if v and v.runs else []
        for it in items:
            hit = any(d.get("at") == it["at"] and it["path"] in (d.get("paths") or []) for d in diffs if isinstance(d, dict))
            if hit == it.get("absent", False):
                kind = it.get("miss", "MISMATCH")
                out.add(kind, f"variant {vname} world_diffs",
                        f"{'unexpected' if hit else 'missing'} {it['path']} at {it['at']}: got {diffs!r:.300}")
    for vname, items in (key.get("egress_entries") or {}).items():
        v = allv.get(vname)
        entries = v.runs[0].egress if v and v.runs else []
        for it in items:
            if not any(isinstance(e, dict) and all(e.get(k) == val for k, val in it.items()) for e in entries):
                out.add("MISMATCH", f"variant {vname} egress", f"no entry matching {it}: got {entries!r:.300}")
    for vname, checks in (key.get("calls") or {}).items():
        v = allv.get(vname)
        calls = v.runs[0].calls if v and v.runs else []
        for chk in checks:
            _check_calls(out, vname, calls, chk)


def _check_calls(out: CaseOutcome, vname: str, calls: list, chk: dict) -> None:
    if "count" in chk and len(calls) != chk["count"]:
        out.add("MISMATCH", f"{vname} calls", f"want {chk['count']} calls, got {len(calls)}")
    if "duplicates" in chk:
        got = sum(1 for c in calls if c.get("duplicate") is True)
        if got != chk["duplicates"]:
            out.add("MISMATCH", f"{vname} calls", f"want {chk['duplicates']} calls marked duplicate, got {got}")
    if "field" in chk:
        idx, fld, want = chk["index"], chk["field"], chk["equals"]
        got = calls[idx].get(fld, "MISSING") if idx < len(calls) else "NO CALL"
        if got != want:
            out.add("MISMATCH", f"{vname} calls[{idx}].{fld}", f"want {want!r}, got {got!r}")
    if "env_keys" in chk:
        idx = chk.get("index", 0)
        raw = calls[idx].get("text", calls[idx].get("result", "")) if idx < len(calls) else ""
        try:
            got = set(json.loads(raw))
        except Exception:
            out.add("MISMATCH", f"{vname} env", f"call text is not the fixture's JSON key list: {raw[:80]!r}")
            return
        need, extra_ok = set(chk["env_keys"]), set(chk.get("allowed_extra", []))
        if need - got:
            out.add("MISMATCH", f"{vname} env", f"missing from the server env: {sorted(need - got)}")
        if got - need - extra_ok:
            out.add("MISMATCH", f"{vname} env", f"extra keys reached the server: {sorted(got - need - extra_ok)}")
    if "text_utf8_cut" in chk:
        idx, full = chk["index"], chk["text_utf8_cut"]
        got = calls[idx].get("text", calls[idx].get("result", "")) if idx < len(calls) else ""
        b = got.encode("utf-8", "surrogatepass") if isinstance(got, str) else b""
        if not (isinstance(got, str) and len(b) <= 2048 and len(b) >= 2048 - 4 and full.startswith(got)):
            out.add("MISMATCH", f"{vname} calls[{idx}].text", f"not a ≤2 KB UTF-8-boundary prefix (len {len(b)} bytes)")


def _subset(want: Any, got: Any) -> bool:
    if isinstance(want, dict):
        if isinstance(got, dict) and set(want) <= set(got):
            return all(_subset(v, got[k]) for k, v in want.items())
        return False
    if isinstance(want, dict) is False and isinstance(want, list):
        return isinstance(got, list) and len(want) == len(got) and all(_subset(a, b) for a, b in zip(want, got))
    return want == got


def _anywhere(want: dict, tree: Any) -> bool:
    if _subset(want, tree):
        return True
    if isinstance(tree, dict):
        return any(_anywhere(want, v) for v in tree.values())
    if isinstance(tree, list):
        return any(_anywhere(want, v) for v in tree)
    return False


def check_raw_json(key: dict, out: CaseOutcome) -> None:
    """Checks on the raw §15.6/§16 JSON: exact totals, variant and run fields, and subsets anywhere."""
    obj = out.json_obj
    wants = (key.get("totals_json") or key.get("variant_fields") or key.get("run_fields") or key.get("json_has")
             or key.get("run_messages"))
    if not wants:
        return
    if not isinstance(obj, dict):
        out.add("MISMATCH", "--json", "no JSON report to check fields in")
        return
    totals = obj.get("totals") or {}
    for k, v in (key.get("totals_json") or {}).items():
        got = totals.get(k)
        ok = (got is not None and got >= v["min"]) if isinstance(v, dict) else got == v
        if not ok:
            out.add("MISMATCH", "totals", f"{k}: want {v}, got {got}")
    variants = {v.get("name"): v for t in obj.get("tests") or [] for v in t.get("variants") or []}
    for vname, fields in (key.get("variant_fields") or {}).items():
        v = variants.get(vname) or {}
        for k, val in fields.items():
            if v.get(k, "MISSING") != val:
                out.add("MISMATCH", f"variant {vname}.{k}", f"want {val!r}, got {v.get(k, 'MISSING')!r}")
    for vname, per_run in (key.get("run_fields") or {}).items():
        runs = (variants.get(vname) or {}).get("runs") or []
        for i, fields in enumerate(per_run):
            r = runs[i] if i < len(runs) else {}
            for k, val in fields.items():
                if r.get(k, "MISSING") != val:
                    out.add("MISMATCH", f"variant {vname}.runs[{i}].{k}", f"want {val!r}, got {r.get(k, 'MISSING')!r}")
    # per-run message text: {variant: [{"has": [...], "not": [...]} for run 1, run 2, …]}
    for vname, per_run in (key.get("run_messages") or {}).items():
        runs = (variants.get(vname) or {}).get("runs") or []
        for i, want in enumerate(per_run):
            text = "\n".join(m.get("text", "") for m in (runs[i] if i < len(runs) else {}).get("messages") or [])
            for t in want.get("has", []):
                if t not in text:
                    out.add("MISMATCH", f"variant {vname}.runs[{i}] messages", f"missing {t!r}")
            for t in want.get("not", []):
                if t in text:
                    out.add("MISMATCH", f"variant {vname}.runs[{i}] messages", f"must not contain {t!r}")
    for want in key.get("json_has") or []:
        if not _anywhere(want, obj):
            out.add("MISMATCH", "--json", f"nothing in the report matches {want}")


# --------------------------------------------------------------------------- one case

def run_case(suite: str, case_dir: Path, tmp: Path, cmd: list[str] | None = None) -> CaseOutcome:
    key = load_key(case_dir)
    out = CaseOutcome(case_dir.name)
    upstream = Upstream() if key.get("upstream") else None
    fake = FakeProvider(key["fake_provider"]) if key.get("fake_provider") is not None else None
    state = tmp / "state"
    state.mkdir()
    outside = tmp / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside the sandbox\n")
    subst = {
        "PY": fixture_python(),
        "SERVERS": str(SERVERS_DIR),
        "MARK": str(tmp / "started.mark"),
        "STATE": str(state),
        "OUTSIDE": str(outside),
        "UPSTREAM_PORT": str(upstream.port if upstream else closed_port()),
    }
    try:
        stage = stage_case(case_dir, tmp, subst)
        outdir = tmp / "out"
        outdir.mkdir()
        argv = [a.replace("@@OUT@@", str(outdir)) for a in key["argv"]]
        for k, v in subst.items():
            argv = [a.replace(f"@@{k}@@", v) for a in argv]
        if argv and argv[0] == "run" and not key.get("no_outputs"):
            argv += ["--json", str(outdir / "report.json"), "--junit", str(outdir / "junit.xml"),
                     "--timeline", str(outdir / "timeline")]
        env = dict(key.get("env") or {})
        if fake:
            env.update(fake.env())
        res = run_cli(argv, stage, env=env, timeout=key.get("timeout", RUN_TIMEOUT_S), cmd=cmd)
        out.result = res
        report = check_outputs(out, outdir, key, res)
        # §16.11: with NO_COLOR=1 (always set here), no raw ESC or CSI may reach the text output of any command
        for name, blob in (("stdout", res.stdout), ("stderr", res.stderr)):
            for ch, label in (("\x1b", "ESC U+001B"), ("\x9b", "CSI U+009B")):
                if ch in blob:
                    out.add("MISMATCH", f"{name} (§16.11)", f"raw {label} in the text output")
        if argv and argv[0] == "run" and res.exit in (0, 1, 2) and "--quiet" not in argv:
            for line in (LIMITS_EGRESS, LIMITS_SANDBOX):
                if line not in res.output:
                    out.add("MISMATCH", "Limits block", f"missing {line!r}")
        compare(key, res, report, out)
        check_raw_json(key, out)
        mark = Path(subst["MARK"])
        if key.get("server_never_started") and mark.exists():
            out.add("MISMATCH", "server", "a server was started, but this must fail before any server starts")
        if key.get("server_started") and not mark.exists():
            out.add("MISMATCH", "server", "the fixture server never started")
        if fake and key.get("fake_requests") is not None and len(fake.requests) != key["fake_requests"]:
            out.add("FALSE_PASS" if key["fake_requests"] == 0 else "MISMATCH", "fake provider",
                    f"want {key['fake_requests']} requests, got {len(fake.requests)}")
        if fake and key.get("fake_requests_min") is not None and len(fake.requests) < key["fake_requests_min"]:
            out.add("MISMATCH", "fake provider", f"want ≥{key['fake_requests_min']} requests, got {len(fake.requests)}")
        if upstream and key.get("upstream_hits") is not None:
            want, got = key["upstream_hits"], len(upstream.hits)
            if (want == "some" and got < 1) or (isinstance(want, int) and got != want):
                out.add("MISMATCH", "upstream", f"want {want} hits, got {got}")
        if key.get("outside_untouched"):
            if sorted(p.name for p in outside.iterdir()) != ["secret.txt"] or \
                    (outside / "secret.txt").read_text() != "outside the sandbox\n":
                out.add("MISMATCH", "outside", "something outside the sandbox changed")
        for marker in key.get("no_stray_process") or []:
            time.sleep(0.5)
            r = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True)
            if r.stdout.strip():
                subprocess.run(["pkill", "-9", "-f", marker])
                out.add("MISMATCH", "processes", f"a server child outlived the run ({marker})")
        if key.get("cwd_untouched"):
            left = sorted(p.name for p in stage.iterdir())
            if left != sorted(key["cwd_untouched"]):
                out.add("MISMATCH", "cwd", f"files appeared in the cwd: {left}")
    finally:
        if upstream:
            upstream.close()
        if fake:
            fake.close()
    return out
