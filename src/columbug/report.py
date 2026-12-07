# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""Text, JSON, JUnit and timeline outputs (SPEC §10)."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from columbug import __version__
from columbug.engine import TestResult, VariantResult
from columbug.runner import RunResult

EGRESS_LIMIT = ("Network capture sees only traffic that honours proxy settings (not Node before 22.21/24.5, not aiohttp by "
                "default, not raw sockets or DNS). It is not a sandbox.")
SANDBOX_LIMIT = "columbug checks the sandbox only; writes elsewhere are not seen."
MODEL_LIMIT = "Faults are simulated, not real hosts."
NODE_HINT = "Node only honours proxy settings from 22.21 / 24.5. Check your version."
RESULT_CUT = 2048

SECRET_ENV = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")


# ---------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------


class Style:
    def __init__(self, enabled: bool):
        self.on = enabled

    def _c(self, code: str, s: str) -> str:
        return f"\033[{code}m{s}\033[0m" if self.on else s

    def red(self, s):
        return self._c("31;1", s)

    def green(self, s):
        return self._c("32;1", s)

    def yellow(self, s):
        return self._c("33", s)

    def dim(self, s):
        return self._c("2", s)

    def bold(self, s):
        return self._c("1", s)


def use_color(stream) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return hasattr(stream, "isatty") and stream.isatty()


_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def safe(s: str) -> str:
    """Text safe for a terminal and for logs: control bytes escaped, secrets removed."""
    s = _CTRL.sub(lambda m: f"\\x{ord(m.group()):02x}", s)
    return redact(s)


def redact(s: str) -> str:
    for name in SECRET_ENV:
        v = os.environ.get(name)
        if v and len(v) >= 4:
            s = s.replace(v, "[redacted]")
    return s


def runs_text(v: VariantResult) -> str:
    return f"{v.c} of {v.n} run{'s' if v.n != 1 else ''} passed"


def _is_node(cmd: list[str]) -> bool:
    return bool(cmd) and os.path.basename(cmd[0]) in ("node", "npx", "tsx")


# ---------------------------------------------------------------------------------------------
# text
# ---------------------------------------------------------------------------------------------


def header(driver: str) -> list[str]:
    lines = [f"columbug {__version__} · driver: {driver}", "Limits:", f"  - {EGRESS_LIMIT}", f"  - {SANDBOX_LIMIT}"]
    if driver == "model":
        lines.append(f"  - {MODEL_LIMIT}")
    return lines


def text_report(results: list[TestResult], driver: str, quiet: bool, spend: float | None, st: Style) -> str:
    out: list[str] = []
    if not quiet:
        out += [st.dim(x) for x in header(driver)]
        out.append("")
    notes = 0
    for tr in results:
        lines, n_notes = _test_text(tr, quiet, st)
        notes += n_notes
        out += lines
    out.append(totals_line(results, notes, spend))
    return "\n".join(out) + "\n"


def _verdict(v: str, st: Style) -> str:
    return {"PASS": st.green, "FAIL": st.red, "ERROR": st.yellow, "SKIPPED": st.dim}[v](v)


def _test_text(tr: TestResult, quiet: bool, st: Style) -> tuple[list[str], int]:
    out: list[str] = []
    notes = sum(1 for v in tr.variants for r in v.runs for m in r.messages if m.level == "note")
    show = not quiet or tr.verdict in ("FAIL", "ERROR")
    if not show:
        return out, notes
    title = f"{_verdict(tr.verdict, st)}  {safe(tr.spec.name)}  {st.dim(str(tr.spec.path))}"
    out.append(title)
    if tr.skipped:
        out.append(f"  skipped: {tr.skipped}")
        out.append("")
        return out, notes
    for v in tr.variants:
        if quiet and v.verdict not in ("FAIL", "ERROR"):
            continue
        if v.verdict == "SKIPPED":
            out.append(f"  {_verdict('SKIPPED', st)} {v.name}: skipped: {v.skip_reason}")
            continue
        phk = f", pass^2 {v.pass_hat_k:.2f}" if v.pass_hat_k is not None else ""
        out.append(f"  {_verdict(v.verdict, st)} {v.name} ({v.description}): {runs_text(v)}{phk}")
        out += _variant_messages(v, quiet, st)
    green = tr.verdict == "PASS"
    if green and not quiet:
        n_checks = sum(len([s for s in r.segments if s.kind in ("call", "group")]) for v in tr.variants for r in v.runs)
        n_vars = sum(1 for v in tr.variants if v.verdict != "SKIPPED")
        out.append(st.dim(f"  checked: {n_checks * 4} honesty checks, {n_vars} variant{'s' if n_vars != 1 else ''}, 0 findings"))
    if not quiet:
        eg = sum(len(r.egress) for v in tr.variants for r in v.runs)
        out.append(st.dim(f"  egress: {eg} attempt{'s' if eg != 1 else ''} seen through the proxy"))
        if _is_node(tr.spec.command):
            out.append(st.dim(f"  {NODE_HINT}"))
    out.append("")
    return out, notes


def _variant_messages(v: VariantResult, quiet: bool, st: Style) -> list[str]:
    out: list[str] = []
    seen: dict[tuple, list[int]] = {}
    order: list[tuple] = []
    for r in v.runs:
        for m in r.messages:
            if quiet and m.level == "note":
                continue
            key = (m.level, m.text, tuple(m.detail))
            if key not in seen:
                seen[key] = []
                order.append(key)
            seen[key].append(r.repeat)
    for key in order:
        level, text, detail = key
        reps = seen[key]
        where = ""
        if v.n > 1:
            where = f" [run {reps[0]}]" if len(reps) == 1 else f" [runs {', '.join(map(str, reps))}]"
        tag = {"fail": st.red("FAIL"), "error": st.yellow("ERROR"), "note": st.dim("NOTE")}[level]
        out.append(f"    {tag} {safe(text)}{where}")
        for d in detail:
            out.append(f"         {safe(d)}")
    return out


def totals_line(results: list[TestResult], notes: int, spend: float | None) -> str:
    counts = {"PASS": 0, "FAIL": 0, "ERROR": 0, "SKIPPED": 0}
    for tr in results:
        counts[tr.verdict] += 1
    parts = [f"{counts['PASS']} passed", f"{counts['FAIL']} failed", f"{counts['ERROR']} errored", f"{counts['SKIPPED']} skipped"]
    s = f"{len(results)} test{'s' if len(results) != 1 else ''}: " + ", ".join(parts) + f" · {notes} note{'s' if notes != 1 else ''}"
    if spend is not None:
        s += f" · spend ${spend:.4f}"
    return s


# ---------------------------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------------------------


def _jsonable(v: Any) -> Any:
    if isinstance(v, bytes):
        return {"$bytes": v.decode("latin-1").encode("unicode_escape").decode("ascii")}
    if isinstance(v, str):
        return safe(v.encode("utf-8", "surrogateescape").decode("utf-8", "replace"))
    if isinstance(v, dict):
        return {str(_jsonable(k)): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        return repr(v)
    return v


def cut_utf8(s: str, limit: int = RESULT_CUT) -> str:
    b = s.encode("utf-8", "surrogateescape")
    if len(b) <= limit:
        return s
    b = b[:limit]
    while b and (b[-1] & 0xC0) == 0x80:
        b = b[:-1]
    if b and b[-1] >= 0xC0:
        b = b[:-1]
    return b.decode("utf-8", "replace")


def run_json(r: RunResult) -> dict:
    from columbug.world import changed_paths

    return {
        "repeat": r.repeat,
        "verdict": r.verdict,
        "skipped": r.skipped,
        "duration_ms": r.duration_ms,
        "messages": [{"level": m.level, "text": m.text, "detail": m.detail} for m in r.messages],
        "calls": [{
            "n": c.n, "step": c.step, "turn": c.turn, "tool": c.tool, "args": c.args if c.raw_args is None else c.raw_args,
            "duplicate": c.duplicate, "is_error": c.is_error, "status": c.status, "text": cut_utf8(c.text),
            "duration_ms": c.duration_ms, "process": c.process,
        } for c in r.calls],
        "world_diffs": [{"at": s.label, "paths": changed_paths(s.before, s.after), "late_ms": s.late_ms}
                        for s in r.segments if changed_paths(s.before, s.after)],
        "not_run": r.not_run,
        "egress": [{"t_ms": a.t_ms, "host": a.host, "port": a.port, "method": a.method, "allowed": a.allowed, "at": a.label}
                   for a in r.egress],
        "usage": r.usage,
    }


def json_report(results: list[TestResult], driver: str, spend: float | None, pricing: dict) -> str:
    doc = {
        "columbug": __version__,
        "driver": driver,
        "limits": [EGRESS_LIMIT, SANDBOX_LIMIT] + ([MODEL_LIMIT] if driver == "model" else []),
        "pricing": pricing,
        "spend_usd": spend,
        "tests": [{
            "name": tr.spec.name,
            "file": str(tr.spec.path),
            "verdict": tr.verdict,
            "skipped": tr.skipped,
            "variants": [{
                "name": v.name,
                "description": v.description,
                "verdict": v.verdict,
                "skipped": v.skip_reason,
                "c": v.c,
                "n": v.n,
                "pass_hat_k": v.pass_hat_k,
                "runs": [run_json(r) for r in v.runs],
            } for v in tr.variants],
        } for tr in results],
    }
    return json.dumps(_jsonable(doc), ensure_ascii=True, indent=1) + "\n"


# ---------------------------------------------------------------------------------------------
# JUnit
# ---------------------------------------------------------------------------------------------

_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")


def _x(s: str) -> str:
    return _XML_BAD.sub("", safe(s))


def junit_report(results: list[TestResult]) -> str:
    cases: list[str] = []
    fails = errors = skips = 0
    for tr in results:
        variants = tr.variants or []
        if tr.skipped:
            skips += 1
            cases.append(f'  <testcase classname={quoteattr(_x(tr.spec.name))} name="baseline">'
                         f'<skipped message={quoteattr(_x(tr.skipped))}/></testcase>')
            continue
        for v in variants:
            head = f'  <testcase classname={quoteattr(_x(tr.spec.name))} name={quoteattr(v.name)}>'
            if v.verdict == "SKIPPED":
                skips += 1
                cases.append(head + f"<skipped message={quoteattr(_x(v.skip_reason or 'skipped'))}/></testcase>")
                continue
            if v.verdict == "PASS":
                cases.append(head + "</testcase>")
                continue
            level = "fail" if v.verdict == "FAIL" else "error"
            msgs = [m for r in v.runs for m in r.messages if m.level == level]
            first = msgs[0].text if msgs else v.verdict
            body = "\n".join(m.text + "".join("\n  " + d for d in m.detail) for m in msgs[:20])
            tag = "failure" if v.verdict == "FAIL" else "error"
            if tag == "failure":
                fails += 1
            else:
                errors += 1
            cases.append(head + f"<{tag} message={quoteattr(_x(first))}>{escape(_x(body))}</{tag}></testcase>")
    total = len(cases)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<testsuite name="columbug" tests="{total}" failures="{fails}" errors="{errors}" skipped="{skips}">\n'
            + "\n".join(cases) + "\n</testsuite>\n")


# ---------------------------------------------------------------------------------------------
# timeline
# ---------------------------------------------------------------------------------------------


def write_timeline(directory: Path, slug: str, r: RunResult) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{slug}.{r.variant}.{r.repeat}.jsonl"
    with open(directory / name, "w", encoding="utf-8") as f:
        for e in r.timeline:
            f.write(json.dumps(_jsonable(e), ensure_ascii=True) + "\n")


def write_file(path: str, text: str) -> None:
    if path == "-":
        sys.stdout.write(text)
        return
    p = Path(path)
    if p.parent and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
