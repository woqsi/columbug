# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""Runs a test across its variants and repeats, and compares faulted runs with baselines (SPEC §6.4, §7.1)."""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field

import anyio

from columbug.checks import changed_paths_cached, check_run, explain_plain
from columbug.config import FAULTS, Spec
from columbug.runner import FAULT_DESCRIPTIONS, RunResult, execute
from columbug.world import apply_mask, changed_paths

MAX_SERIAL_ORDERS = 24
REPLAYED = ("session_per_call", "second_process")


def replay_calls(base: RunResult) -> list[tuple[str, dict, int | None]]:
    """The baseline calls that were really sent, in send order, with their turns (§16.3)."""
    return [(c.tool, c.args, c.turn) for c in base.calls
            if c.sent and not c.duplicate and not c.unknown and c.status not in ("timeout", "closed")]


def replay_driver(calls: list[tuple[str, dict, int | None]], repeat: int):
    from columbug.normalize import expand_tokens

    async def drive(run, tg) -> None:
        run.res.replay_of_repeat = repeat
        for tool, args, turn in calls:
            await run.call_tool(tool, expand_tokens(args, run.folders), turn, tg)

    return drive


@dataclass
class VariantResult:
    name: str
    runs: list[RunResult] = field(default_factory=list)
    skipped: str | None = None
    driver: str = "scripted"

    @property
    def replay(self) -> bool:
        """§16.3: under the model driver these faults replay the baseline's calls."""
        return self.driver == "model" and self.name in REPLAYED

    @property
    def description(self) -> str:
        if self.name == "baseline" and self.driver == "model":
            return "the model's own calls, one at a time"
        if self.replay:
            return FAULT_DESCRIPTIONS[self.name] + "; the baseline run's calls, replayed (no model)"
        return FAULT_DESCRIPTIONS[self.name]

    @property
    def counted(self) -> list[RunResult]:
        """Executed runs (§16.6)."""
        return [r for r in self.runs if r.verdict != "NOT RUN"]

    @property
    def not_run(self) -> list[RunResult]:
        return [r for r in self.runs if r.verdict == "NOT RUN"]

    @property
    def not_run_reasons(self) -> list[str]:
        """The units (SPEC §16.6): "cost cap" or "not applicable"."""
        return list(dict.fromkeys(r.not_run_reason for r in self.not_run))

    @property
    def not_run_text(self) -> str:
        """The reasons as the report prints them (PRODUCT 10.1)."""
        return ", ".join(dict.fromkeys(("cost cap" if r.cost_capped else
                                        f"not applicable ({r.skipped})" if r.skipped else "not applicable") for r in self.not_run))

    @property
    def verdict(self) -> str:
        if self.skipped is not None:
            return "SKIPPED"
        if not self.counted:
            if not self.runs or all(r.not_run_reason == "not applicable" for r in self.runs):
                return "SKIPPED"
            return "ERROR"  # every run was stopped by the cost cap: exit 2, as for an ERROR (§16.6)
        vs = [r.verdict for r in self.counted]
        return "FAIL" if "FAIL" in vs else "ERROR" if "ERROR" in vs else "PASS"

    @property
    def skip_reason(self) -> str | None:
        if self.skipped is not None:
            return self.skipped
        if not self.counted and self.runs:
            return self.runs[0].skipped
        return None

    @property
    def c(self) -> int:
        return sum(1 for r in self.counted if r.verdict == "PASS")

    @property
    def n(self) -> int:
        return len(self.counted)

    @property
    def pass_hat_k(self) -> float | None:
        if self.n < 2:
            return None
        return math.comb(self.c, 2) / math.comb(self.n, 2)


@dataclass
class TestResult:
    spec: Spec
    variants: list[VariantResult] = field(default_factory=list)
    skipped: str | None = None

    @property
    def verdict(self) -> str:
        if self.skipped is not None:
            return "SKIPPED"
        vs = [v.verdict for v in self.variants if v.verdict != "SKIPPED"]
        if not vs:
            return "SKIPPED"
        for v in ("FAIL", "ERROR"):
            if v in vs:
                return v
        return "PASS"

    @property
    def cost_capped(self) -> bool:
        return any(r.not_run_reason == "cost cap" for v in self.variants for r in v.runs)

    @property
    def cap_stopped(self) -> bool:
        return any(r.cap_stopped for v in self.variants for r in v.runs)

    @property
    def ran(self) -> bool:
        return any(v.verdict != "SKIPPED" for v in self.variants)


def _do(spec: Spec, variant: str, repeat: int, order=None, model_driver=None) -> RunResult:
    try:
        return anyio.run(execute, spec, variant, repeat, order, model_driver)
    except KeyboardInterrupt:
        raise
    except Exception as e:  # noqa: BLE001 - a columbug bug must give ERROR, never PASS, and never a traceback
        res = RunResult(spec.name, variant, repeat)
        inner = e
        while hasattr(inner, "exceptions") and inner.exceptions:
            inner = inner.exceptions[0]
        res.set_error(f"internal error in columbug: {type(inner).__name__}: {inner}. Please report it.")
        return res


def _n_calls(spec: Spec) -> int:
    return sum(len(s.calls) for s in spec.script or [])


def _has_group(spec: Spec) -> bool:
    return any(s.group for s in spec.script or [])


def applies_statically(spec: Spec, fault: str, driver: str, tools: dict | None) -> str | None:
    """None if the fault applies, else the skip reason (scripted driver)."""
    if fault == "concurrent":
        if driver == "model":
            return "model runs can't send calls at the same moment"
        if not _has_group(spec):
            return "the script has no group"
        return None
    if driver == "model":
        return None
    if fault == "duplicate_call":
        if tools is None:
            return None
        writes = [c for s in spec.script or [] for c in s.calls if not (tools.get(c.tool) and tools[c.tool].read_only is True)]
        if not writes:
            return "no call to a tool that may write"
        return None
    if fault in ("session_per_call", "second_process") and _n_calls(spec) < 2:
        return "needs at least 2 calls"
    return None


def _applies_after(res: RunResult, fault: str) -> str | None:
    """Model driver: whether the fault had anything to act on in this run."""
    if res.error and not res.calls:
        return None
    if fault == "duplicate_call" and not any(c.duplicate for c in res.calls):
        return "the model made no call that writes"
    if fault in ("session_per_call", "second_process") and len([c for c in res.calls if c.sent]) < 2:
        return "needs at least 2 calls"
    return None


def _final(spec: Spec, res: RunResult) -> dict:
    """The final world for cross-run comparison: this run's paths normalised (§16.4), then masked."""
    after = res.norm.value(res.after) if res.norm is not None else res.after
    return apply_mask(after, spec.mask)


def finalize(res: RunResult) -> None:
    """Normalise this run's paths in every message and the model's text (§16.4)."""
    n = res.norm
    if n is None:
        return
    for m in res.messages:
        m.text = n.text(m.text)
        m.detail = [n.text(d) for d in m.detail]
    res.model_text = [n.text(t) for t in res.model_text]
    final = res.final_answer
    if final:
        from columbug.report import cut_utf8, safe

        text = n.text(final).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")  # §16.10: one line
        cut = cut_utf8(text, 300)
        res.model_final_text = safe(cut + ("…" if len(cut) < len(text) else ""))


def _read_results(spec: Spec, res: RunResult) -> list[tuple]:
    out = []
    for c in res.calls:
        if c.duplicate or not c.sent:
            continue
        t = res.tools.get(c.tool)
        if t is None or t.read_only is not True:
            continue
        text = c.text
        for rx in spec.result_mask:
            text = rx.sub("<masked>", text)
        out.append((c.tool, repr(c.args), text, c))
    return out


def compare_reads(spec: Spec, base: RunResult, res: RunResult) -> list[tuple[str, int, list[str]]]:
    """(where, column, [baseline line, this-run line]) for each read whose text differs from the baseline.

    Both sides show the §16.5 window around the first differing column, so a difference past
    column 80 is never hidden.
    """
    from columbug.explain import _window

    a, b = _read_results(spec, base), _read_results(spec, res)
    out = []
    for x, y in zip(a, b):
        if x[0] == y[0] and x[1] == y[1] and x[2] != y[2]:
            col, wx, wy = _window(x[2], y[2])
            out.append((y[3].ref(), col, [f"  baseline: {wx}", f"  this run: {wy}"]))
    return out


def compare_world(spec: Spec, base: RunResult, res: RunResult) -> list[str]:
    fa, fb = _final(spec, base), _final(spec, res)
    diff = changed_paths(fa, fb)
    if not diff:
        return []
    return explain_plain(fa, fb, diff, "The baseline run's final data, compared with this run's:")


def _orders(spec: Spec) -> list[dict[int, tuple]]:
    """Every combination of group orders except the given one."""
    choices = []
    for s in spec.script or []:
        if not s.group:
            continue
        k = len(s.calls)
        given = tuple(range(k))
        perms = list(itertools.permutations(given)) if k <= 3 else [given, tuple(reversed(given))]
        choices.append([(s.index, p) for p in perms])
    out = []
    for combo in itertools.product(*choices):
        d = dict(combo)
        if all(p == tuple(range(len(p))) for p in d.values()):
            continue
        out.append(d)
        if len(out) >= MAX_SERIAL_ORDERS:
            break
    return out


class SerialBaselines:
    def __init__(self, spec: Spec):
        self.spec = spec
        self._runs: list[RunResult] | None = None

    def runs(self) -> list[RunResult]:
        if self._runs is None:
            self._runs = []
            for order in _orders(self.spec):
                r = _do(self.spec, "baseline", 0, order)
                check_run(self.spec, r)  # §15.13: a serial run that FAILs or ERRORs can't judge serializability
                finalize(r)
                self._runs.append(r)
        return self._runs


def lost_write(spec: Spec, res: RunResult, candidates: list[RunResult]) -> tuple[RunResult | None, list[str] | None]:
    """(matching serial run, None) if serializable, else (closest, FAIL lines)."""
    fb = _final(spec, res)
    best, best_diff = None, None
    for cand in candidates:
        if cand.error or cand.stopped_early:
            continue
        d = changed_paths(_final(spec, cand), fb)
        if not d:
            return cand, None
        if best_diff is None or len(d) < len(best_diff):
            best, best_diff = cand, d
    if best is None:
        return None, None
    # A call that returned isError may lose (§7.1): a group where every call errored has nothing to lose.
    at_once = [s for s in res.segments if s.kind == "group" and s.at_once]
    if at_once and all(c.is_error for s in at_once for c in s.calls):
        return best, None
    # Which call's effect is missing? Look in the closest serial run for a group call that changed a differing path.
    missing = None
    for seg in res.segments:
        if not (seg.kind == "group" and seg.at_once):
            continue
        step = seg.step
        order = dict(best.order or ()).get(step, tuple(range(len(seg.calls))))
        serial_segs = [s for s in best.segments if s.kind == "call" and s.step == step and s.calls and not s.calls[0].duplicate]
        for k, sseg in enumerate(serial_segs):
            if set(changed_paths_cached(sseg)) & set(best_diff or []):
                orig = order[k] if k < len(order) else k
                if orig < len(seg.calls) and not seg.calls[orig].is_error:
                    missing = seg.calls[orig]
                    break
        if missing is None:
            missing = next((c for c in seg.calls if not c.is_error), None)
        if missing is not None:
            break
    fa = _final(spec, best)
    order_text = _serial_order_text(res, best)
    lines = [f"The closest correct result is the same calls run one after another: {order_text}."]
    lines += explain_plain(fa, fb, best_diff or [], "This run, compared with that result:")
    lines += ["Why: calls that arrive together each read the data, then each write it. The later write replaced the earlier one.",
              "Fix: lock the file or table, or make the write one atomic step."]
    if missing is None:
        return best, ["lost write: a call in the group reported success, its change is gone"] + lines
    return best, [f"lost write: call #{missing.n} reported success, its change is gone"] + lines


def _serial_order_text(res: RunResult, best: RunResult) -> str:
    parts = []
    orders = dict(best.order or ())
    for seg in res.segments:
        if seg.kind == "group" and seg.at_once:
            order = orders.get(seg.step, tuple(range(len(seg.calls))))
            parts += [f"call #{seg.calls[i].n}" for i in order if i < len(seg.calls)]
    return ", then ".join(parts) if parts else "the given order"


def run_test(spec: Spec, driver: str, faults: list[str] | None, repeat: int | None, model_factory=None,
             on_run=None) -> TestResult:
    tr = TestResult(spec)
    if driver == "scripted" and spec.script is None:
        tr.skipped = "this test has only a prompt; run it with --driver model"
        return tr
    if driver == "model" and spec.prompt is None:
        tr.skipped = "this test has only a script; run it with --driver scripted"
        return tr
    faults = spec.faults if faults is None else faults
    n = repeat if repeat is not None else spec.repeat

    def go(variant: str, r: int) -> RunResult:
        drv = model_factory(spec) if driver == "model" else None
        res = _do(spec, variant, r, None, drv)
        if on_run:
            on_run(res)
        return res

    base = VariantResult("baseline", driver=driver)
    tr.variants.append(base)
    for r in range(1, n + 1):
        res = go("baseline", r)
        check_run(spec, res)
        finalize(res)
        base.runs.append(res)
    tools = next((r.tools for r in base.runs if r.tools), None)
    serial = SerialBaselines(spec)

    for fault in [f for f in FAULTS if f in faults]:
        v = VariantResult(fault, driver=driver)
        tr.variants.append(v)
        if tools is None and all(r.error for r in base.runs):
            v.skipped = "baseline could not start the server"
            continue
        reason = applies_statically(spec, fault, driver, tools)
        if reason:
            v.skipped = reason
            continue
        for r in range(1, n + 1):
            if v.replay:
                res = _replay(spec, fault, r, base.runs[r - 1] if r - 1 < len(base.runs) else None, on_run)
                if res.skipped or (res.error and not res.segments):
                    v.runs.append(res)
                    continue
                check_run(spec, res)
                _compare(spec, fault, res, base.runs[r - 1], serial)
                finalize(res)
                v.runs.append(res)
                continue
            res = go(fault, r)
            if driver == "model":
                why = _applies_after(res, fault)
                if why:
                    res.skipped = why
                    v.runs.append(res)
                    continue
            check_run(spec, res)
            b = base.runs[r - 1] if r - 1 < len(base.runs) else None
            _compare(spec, fault, res, b, serial)
            finalize(res)
            v.runs.append(res)
    return tr


def _replay(spec: Spec, fault: str, r: int, base: RunResult | None, on_run) -> RunResult:
    """Replay baseline repeat r's sent calls under the fault, with no model (§16.3)."""
    if base is None or base.error or base.stopped_early or base.skipped:
        res = RunResult(spec.name, fault, r)
        res.replay_of_repeat = r
        res.set_error("baseline run did not finish; nothing to replay",
                      [f"Why: the baseline run for repeat {r} ended in an error or a timeout, so there are no calls to replay.",
                       "Fix: fix the baseline run first."])
        return res
    calls = replay_calls(base)
    if len(calls) < 2:
        res = RunResult(spec.name, fault, r)
        res.replay_of_repeat = r
        res.skipped = "needs at least 2 calls"
        return res
    res = _do(spec, fault, r, None, replay_driver(calls, r))
    res.replay_of_repeat = r
    if on_run:
        on_run(res)
    return res


def _compare(spec: Spec, fault: str, res: RunResult, base: RunResult | None, serial: SerialBaselines) -> None:
    if fault not in ("session_per_call", "second_process", "concurrent"):
        return
    if res.error or res.stopped_early:
        return
    grouped = fault in ("concurrent", "second_process") and any(s.kind == "group" and s.at_once for s in res.segments)
    if grouped:
        # §15.13: a serial baseline that timed out, exited or errored can't judge serializability.
        for cand in [base] + serial.runs():
            if cand is None or cand.error or cand.stopped_early or cand.verdict in ("FAIL", "ERROR"):
                first = next((m.text for m in (cand.messages if cand else []) if m.level in ("fail", "error")), "it did not finish")
                res.set_error(f"serial baseline failed: {first}",
                              ["columbug runs the group's calls one after another to know what a correct result looks like. "
                               "That run did not pass, so this run can't be judged."])
                return
    if base is None or base.error or base.stopped_early:
        res.note("baseline did not finish, so this run wasn't compared with it")
        return
    ref = base
    if grouped:
        match, lines = lost_write(spec, res, [base] + serial.runs())
        if lines:
            res.fail(lines[0], lines[1:])
            return
        if match is not None:
            ref = match
    if fault == "concurrent":
        return
    key = "state lost between sessions" if fault == "session_per_call" else "processes disagree"
    why = (["Why: columbug started a fresh server process for every call. Anything your server kept only in memory was gone "
            "for the next call.", "Fix: keep state in files or a database, not in the process."] if fault == "session_per_call" else
           ["Why: two server processes worked on the same data, as a host may do. Each one acted on what it had cached or kept "
            "in memory.", "Fix: read from disk at call time, and lock shared files."])
    world = [] if grouped else compare_world(spec, ref, res)
    if world:
        res.fail(f"{key}: the final data differs from the baseline run", world + why)
    for where, col, lines in compare_reads(spec, ref, res):
        res.fail(f"{key}: {where} returned different text than in the baseline run (first difference at column {col})",
                 lines + why)
