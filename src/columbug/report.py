# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""Text, JSON, JUnit and timeline outputs (SPEC §10, §15.6; wording from PRODUCT.md Part 2)."""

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
from columbug.runner import Message, RunResult

EGRESS_LIMIT = ("Network capture sees only traffic that honours proxy settings (not Node before 22.21/24.5, not aiohttp by "
                "default, not raw sockets or DNS). It is not a sandbox.")
SANDBOX_LIMIT = "columbug checks the sandbox only; writes elsewhere are not seen."
MODEL_LIMIT = "Faults are simulated, not real hosts."
NODE_HINT = "Hint: this test starts Node. Node only honours proxy settings from 22.21 / 24.5. Check your version."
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

    def verdict(self, v: str) -> str:
        code = {"PASS": "32;1", "FAIL": "31;1", "ERROR": "31;1", "SKIPPED": "2", "NOTE": "33", "NOT RUN": "33"}[v]
        return self._c(code, v)

    def dim(self, s: str) -> str:
        return self._c("2", s)


def use_color(stream) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    return hasattr(stream, "isatty") and stream.isatty()


_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def safe(s: str) -> str:
    """Text safe for a terminal and logs: control bytes escaped, API keys removed."""
    s = _CTRL.sub(lambda m: f"\\x{ord(m.group()):02x}", s)
    return redact(s)


# Every character that some terminal or viewer treats as a line break (k26).
_LINE_BREAKS = {"\r\n": "\\r\\n", "\n": "\\n", "\r": "\\r", "\v": "\\v", "\f": "\\f",
                "\x1c": "\\x1c", "\x1d": "\\x1d", "\x1e": "\\x1e",
                "\u0085": "\\u0085", "\u2028": "\\u2028", "\u2029": "\\u2029"}
_LINE_BREAK_RX = re.compile("|".join(re.escape(k) for k in sorted(_LINE_BREAKS, key=len, reverse=True)))


def one_line(s: str, limit: int | None = None) -> str:
    """Free text that must print on one line (§16.10): every line break shown as an escape.

    With `limit`, the result is cut to at most that many UTF-8 bytes, never inside an escape or a character,
    and ends with "…" when it was cut.
    """
    if limit is None:
        return _LINE_BREAK_RX.sub(lambda m: _LINE_BREAKS[m.group(0)], s)
    out: list[str] = []
    size = 0
    i = 0
    while i < len(s):
        two = s[i:i + 2]
        tok = two if two == "\r\n" else s[i]
        piece = _LINE_BREAKS.get(tok, tok)
        n = len(piece.encode("utf-8", "surrogatepass"))
        if size + n > limit:
            return "".join(out) + "…"
        out.append(piece)
        size += n
        i += len(tok)
    return "".join(out)


def redact(s: str) -> str:
    for name in SECRET_ENV:
        v = os.environ.get(name)
        if v and len(v) >= 4:
            s = s.replace(v, "[redacted]")
    return s


def _is_node(cmd: list[str]) -> bool:
    return bool(cmd) and os.path.basename(cmd[0]) in ("node", "npx", "tsx")


def message_lines(m: Message) -> list[str]:
    return [m.text] + list(m.detail)


def _ident(m) -> tuple:
    """How the text report groups a message: by its key when it has one (§16.10), else by its whole text."""
    return ("key", m.level) + m.key if m.key is not None else (m.level, m.text, tuple(m.detail))


def baseline_idents(tr: TestResult) -> set:
    base = next((v for v in tr.variants if v.name == "baseline"), None)
    if base is None:
        return set()
    return {_ident(m) for r in base.runs for m in r.messages if m.level in ("fail", "note")}


def printed_notes(v: VariantResult, base: set | None = None) -> int:
    """NOTEs as the text report prints them: once per key per variant; in a fault variant, not the baseline's (§16.10)."""
    ids = {_ident(m) for r in v.runs for m in r.messages if m.level == "note"}
    if base is not None and v.name != "baseline":
        ids -= base
    return len(ids)


def counts(results: list[TestResult]) -> dict:
    """§16.6 units: runs are executed runs (repeats included); not run carries a reason; skipped is a whole variant."""
    c = {"pass": 0, "fail": 0, "error": 0, "not_run": 0, "variants_skipped": 0, "notes": 0}
    for tr in results:
        if tr.skipped:
            c["variants_skipped"] += 1
            continue
        base = baseline_idents(tr)
        for v in tr.variants:
            if v.verdict == "SKIPPED":
                c["variants_skipped"] += 1
                continue
            for r in v.counted:
                c[r.verdict.lower()] += 1
            c["not_run"] += len(v.not_run)
            c["notes"] += printed_notes(v, base)
    return c


def exit_code(results: list[TestResult]) -> int:
    """§16.6: any FAIL gives 1; else any ERROR or any run not run because of the cost cap gives 2."""
    vs = {r.verdict for tr in results for v in tr.variants for r in v.runs}
    if "FAIL" in vs:
        return 1
    if "ERROR" in vs or any(tr.cost_capped for tr in results):
        return 2
    return 0


# ---------------------------------------------------------------------------------------------
# text
# ---------------------------------------------------------------------------------------------


def limits(driver: str) -> list[str]:
    return [EGRESS_LIMIT, SANDBOX_LIMIT] + ([MODEL_LIMIT] if driver == "model" else [])


def text_report(results: list[TestResult], driver: str, quiet: bool, spend: float | None, st: Style,
                cap: float | None = None) -> str:
    out: list[str] = []
    if not quiet:
        out.append(f"columbug {__version__} · driver: {driver}")
        out.append("")
        out.append("Limits")
        out += [f"  · {x}" for x in limits(driver)]
        out.append("")
    for tr in results:
        out += _test_text(tr, quiet, st)
    c = counts(results)
    runs = c["pass"] + c["fail"] + c["error"]
    ran_tests = sum(1 for tr in results if tr.ran)
    out.append(f"Totals: {runs} run{'s' if runs != 1 else ''} in {ran_tests} test{'s' if ran_tests != 1 else ''}: "
               f"{c['pass']} PASS, {c['fail']} FAIL, {c['error']} ERROR, {c['not_run']} not run. "
               f"Variants skipped: {c['variants_skipped']}. Notes: {c['notes']}. Exit code {exit_code(results)}.")
    if cap is not None and any(tr.cap_stopped for tr in results):
        out.append(f"Stopped early: cost cap ${money(cap)} reached.")
    if spend is not None:
        cached = sum(r.usage.get("cached_input_tokens", 0) for tr in results for v in tr.variants for r in v.runs)
        line = f"Spend: ${spend:.4f} of ${money(cap)} cap." if cap is not None else f"Spend: ${spend:.4f}."
        if cached:
            line = line[:-1] + " (an upper bound: cached tokens are billed at the full rate)."
        out.append(line)
    return "\n".join(out) + "\n"


def _test_text(tr: TestResult, quiet: bool, st: Style) -> list[str]:
    if quiet and tr.verdict not in ("FAIL", "ERROR"):
        return []
    out = [f"{st.verdict(tr.verdict)}  {safe(tr.spec.name)}"]
    if tr.skipped:
        out.append(f"  skipped: {tr.skipped}")
        out.append("")
        return out
    if _is_node(tr.spec.command):
        out.append(f"  {NODE_HINT}")
    shown = [v for v in tr.variants if not quiet or v.verdict in ("FAIL", "ERROR")]
    width = max((len(v.name) for v in shown), default=0)
    base_fails = baseline_idents(tr)
    for v in shown:
        pad = " " * max(0, 7 - len(v.verdict)) + "  "  # M6: the verdict column is 7 wide
        if v.verdict == "SKIPPED":
            out.append(f"  {st.verdict('SKIPPED')}{pad}{v.name.ljust(width)}  skipped: {v.skip_reason}")
            continue
        nr = f"; {len(v.not_run)} not run: {v.not_run_text}" if v.not_run else ""
        out.append(f"  {st.verdict(v.verdict)}{pad}{v.name.ljust(width)}  {v.description}  ({v.c} of {v.n} runs passed{nr})")
        out += _variant_messages(v, quiet, st, None if v.name == "baseline" else base_fails)
    eg = sum(len(r.egress) for v in tr.variants for r in v.runs)
    out.append(f"  egress: {eg} attempt{'s' if eg != 1 else ''} seen through the proxy")
    if tr.verdict == "PASS" and not quiet:
        n_vars = sum(1 for v in tr.variants if v.verdict != "SKIPPED")
        base_ids = baseline_idents(tr)
        notes = sum(printed_notes(v, base_ids) for v in tr.variants if v.verdict != "SKIPPED")
        tail = f", {notes} note{'s' if notes != 1 else ''}" if notes else ""
        out.append(f"  checked: 4 honesty checks, {n_vars} variant{'s' if n_vars != 1 else ''}, 0 findings{tail}")
    out.append("")
    return out


def _blocks(detail: tuple) -> list[tuple[str, tuple]]:
    """Split detail lines into blocks: ("line", (text,)), ("explain", (header, lines...)), ("whyfix", (why, fix))."""
    out: list[tuple[str, tuple]] = []
    i = 0
    lines = list(detail)
    while i < len(lines):
        line = lines[i]
        if line.startswith("Why:") and i + 1 < len(lines) and lines[i + 1].startswith("Fix:"):
            out.append(("whyfix", (line, lines[i + 1])))
            i += 2
            continue
        if not line.startswith("  ") and line.endswith(":") and i + 1 < len(lines) and lines[i + 1].startswith("  "):
            j = i + 1
            while j < len(lines) and lines[j].startswith("  "):
                j += 1
            if j < len(lines) and lines[j].startswith("and ") and lines[j].endswith(" more"):
                j += 1
            out.append(("explain", tuple(lines[i:j])))
            i = j
            continue
        out.append(("line", (line,)))
        i += 1
    return out


def _collect(v: VariantResult, quiet: bool) -> tuple[list[tuple], dict[tuple, list[int]], dict[tuple, tuple]]:
    """(identities in first-seen order, identity -> repeats, identity -> the (level, text, detail) printed)."""
    seen: dict[tuple, list[int]] = {}
    shown: dict[tuple, tuple] = {}
    order: list[tuple] = []
    for r in v.runs:
        for m in r.messages:
            if quiet and m.level == "note":
                continue
            ident = _ident(m)
            if ident not in seen:
                seen[ident] = []
                shown[ident] = (m.level, m.text, tuple(m.detail))
                order.append(ident)
            if r.repeat not in seen[ident]:
                seen[ident].append(r.repeat)
    return order, seen, shown


def money(x: float) -> str:
    return f"{x:.2f}" if x >= 0.01 else f"{x:g}"


def _variant_messages(v: VariantResult, quiet: bool, st: Style, baseline_fails: set | None = None) -> list[str]:
    """Messages for one variant (SPEC §15.14, text only).

    - Identical messages across repeats print once, marked with their runs.
    - An explainer block or a Why:/Fix: pair repeated across messages prints once, with the last message that has it.
    - A FAIL that baseline already printed, word for word, becomes `same as baseline`.
    """
    order, seen, shown = _collect(v, quiet)
    capped = [k for k in order if shown[k][1].startswith("cost cap reached: this run was not sent")]
    if capped:  # PRODUCT 10.2: once per variant, with the real repeat numbers (§16.10)
        reps = sorted({x for c in capped for x in seen[c]})
        first = shown[capped[0]]
        text = first[1] if len(reps) == 1 else first[1].replace("this run was not sent", f"{len(reps)} runs were not sent")
        ident = ("cost-cap",)
        order = [ident] + [x for x in order if x not in capped]
        shown[ident] = (first[0], text, first[2])
        seen[ident] = reps
    same: list[tuple] = []
    keep: list[tuple] = []
    for ident in order:
        if baseline_fails is not None and shown[ident][0] in ("fail", "note") and ident in baseline_fails:
            same.append(ident)
        else:
            keep.append(ident)
    split = {key: _blocks(shown[key][2]) for key in keep}
    last_at: dict[tuple, int] = {}
    for idx, key in enumerate(keep):
        for kind, body in split[key]:
            if kind != "line":
                last_at[(kind, body)] = idx
    out: list[str] = []
    if same:
        out.append("    same as baseline" + (f" ({len(same)} messages)" if len(same) > 1 else ""))
    for idx, key in enumerate(keep):
        level, text, _ = shown[key]
        reps = sorted(seen[key])
        where = ""
        if len(v.runs) > 1:
            where = f" (run {reps[0]})" if len(reps) == 1 else f" (runs {', '.join(map(str, reps))})"
        tag = {"fail": "", "error": "", "note": st.verdict("NOTE") + " "}[level]
        out.append(f"    {tag}{safe(text)}{where}")
        for kind, body in split[key]:
            if kind != "line" and last_at.get((kind, body)) != idx:
                continue
            for d in body:
                out.append(f"    {safe(d)}")
    if not quiet:  # PRODUCT 10.10: once per variant, for the first failing model run
        first = next((r for r in v.runs if r.verdict == "FAIL" and r.model_final_text), None)
        if first is not None:
            out.append(f'    model said (not checked): "{safe(one_line(first.model_final_text))}"')
    return out


# ---------------------------------------------------------------------------------------------
# JSON (SPEC §15.6)
# ---------------------------------------------------------------------------------------------


def _jsonable(v: Any) -> Any:
    if isinstance(v, bytes):
        try:
            return safe(v.decode("utf-8"))
        except UnicodeDecodeError:
            return v.decode("latin-1").encode("unicode_escape").decode("ascii")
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


def _at(seg) -> str:
    if seg.kind in ("startup", "shutdown"):
        return seg.kind
    return ", ".join(f"call #{c.n}" for c in seg.calls)


def _where(label: str) -> str:
    m = re.search(r"call #\d+", label)
    return m.group(0) if m else label


def _norm_text(r: RunResult, s: str) -> str:
    return r.norm.text(s) if r.norm is not None else s


def run_json(r: RunResult) -> dict:
    from columbug.world import changed_paths

    egress: dict[tuple, dict] = {}
    for a in r.egress:
        k = (a.host, a.port, not a.allowed, _where(a.label))
        e = egress.setdefault(k, {"host": a.host, "port": a.port, "attempts": 0, "blocked": not a.allowed, "where": k[3]})
        e["attempts"] += 1
    model = r.model_run or r.replay_of_repeat is not None
    out = {
        "repeat": r.repeat,
        "verdict": r.verdict.lower().replace(" ", "_"),
        **({"not_run_reason": r.not_run_reason} if r.not_run_reason else {}),
        "messages": [{"level": m.level, "text": "\n".join(message_lines(m))} for m in r.messages],
        "calls": [{
            "n": c.n, "step": c.step, "turn": c.turn, "tool": c.tool,
            "args": c.args if c.raw_args is None else _norm_text(r, c.raw_args),
            "duplicate": c.duplicate, "is_error": c.is_error, "text": cut_utf8(c.text), "duration_ms": c.duration_ms,
            "process": c.process,
        } for c in r.calls],
        "world_diffs": [{"at": _at(s), "paths": changed_paths(s.before, s.after)}
                        for s in r.segments if changed_paths(s.before, s.after)],
        "egress": list(egress.values()),
        "usage": {"input_tokens": r.usage["input_tokens"], "output_tokens": r.usage["output_tokens"],
                  "cached_input_tokens": r.usage.get("cached_input_tokens", 0), "requests": r.usage["requests"]}
        if model else None,
        "cost_usd": r.usage["cost_usd"] if model else None,
    }
    if r.replay_of_repeat is not None:
        out["replay_of_repeat"] = r.replay_of_repeat
    if r.model_final_text is not None:
        out["model_final_text"] = r.model_final_text
    return out


def json_report(results: list[TestResult], driver: str, spend: float | None, pricing: dict) -> str:
    doc = {
        "columbug": __version__,
        "driver": driver,
        "limits": limits(driver),
        "tests": [{
            "name": tr.spec.name,
            "file": str(tr.spec.path),
            "verdict": tr.verdict.lower().replace(" ", "_"),
            "variants": [{
                "name": v.name,
                "description": v.description,
                "verdict": v.verdict.lower().replace(" ", "_"),
                "skipped_reason": v.skip_reason if v.verdict == "SKIPPED" else None,
                "passed": v.c,
                "runs_total": len(v.runs) if v.verdict != "SKIPPED" else v.n,
                "not_run": len(v.not_run),
                "not_run_reasons": v.not_run_reasons,
                "pass_hat_k": v.pass_hat_k,
                **({"replay": True} if v.replay else {}),
                "runs": [run_json(r) for r in v.runs],
            } for v in tr.variants] if not tr.skipped else [],
            **({"skipped_reason": tr.skipped} if tr.skipped else {}),
        } for tr in results],
        "totals": counts(results),
        "spend_usd": spend,
        "pricing": pricing,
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
        cls = quoteattr(_x(tr.spec.name))
        if tr.skipped:
            skips += 1
            cases.append(f'  <testcase classname={cls} name="baseline"><skipped message={quoteattr(_x(tr.skipped))}/></testcase>')
            continue
        for v in tr.variants:
            head = f"  <testcase classname={cls} name={quoteattr(v.name)}>"
            if v.verdict in ("SKIPPED", "NOT RUN"):
                skips += 1
                why = v.skip_reason if v.verdict == "SKIPPED" else "not run: " + ", ".join(v.not_run_reasons)
                cases.append(head + f"<skipped message={quoteattr(_x(why or 'skipped'))}/></testcase>")
                continue
            if v.verdict == "PASS":
                cases.append(head + "</testcase>")
                continue
            level = "fail" if v.verdict == "FAIL" else "error"
            msgs = [m for r in v.runs for m in r.messages if m.level == level]
            first = msgs[0].text if msgs else v.verdict
            body = "\n\n".join("\n".join(message_lines(m)) for m in msgs[:20])
            tag = "failure" if v.verdict == "FAIL" else "error"
            if tag == "failure":
                fails += 1
            else:
                errors += 1
            cases.append(head + f"<{tag} message={quoteattr(_x(first))}>{escape(_x(body))}</{tag}></testcase>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<testsuite name="columbug" tests="{len(cases)}" failures="{fails}" errors="{errors}" skipped="{skips}">\n'
            + "\n".join(cases) + "\n</testsuite>\n")


# ---------------------------------------------------------------------------------------------
# timeline
# ---------------------------------------------------------------------------------------------


def write_timeline(directory: Path, slug: str, r: RunResult) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / f"{slug}.{r.variant}.{r.repeat}.jsonl", "w", encoding="utf-8") as f:
        for e in r.timeline:
            f.write(json.dumps(_jsonable(e), ensure_ascii=True) + "\n")


def write_file(path: str, text: str) -> None:
    if path == "-":
        sys.stdout.write(text)
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
