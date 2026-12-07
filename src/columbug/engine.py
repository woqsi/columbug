# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""Runs a test across its variants and repeats, and compares faulted runs with baselines (SPEC §6.4, §7.1)."""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field

import anyio

from columbug.checks import changed_paths_cached, check_run, explain_paths
from columbug.config import FAULTS, Spec
from columbug.runner import FAULT_DESCRIPTIONS, RunResult, execute
from columbug.world import apply_mask, changed_paths

MAX_SERIAL_ORDERS = 24


@dataclass
class VariantResult:
    name: str
    runs: list[RunResult] = field(default_factory=list)
    skipped: str | None = None

    @property
    def description(self) -> str:
        return FAULT_DESCRIPTIONS[self.name]

    @property
    def counted(self) -> list[RunResult]:
        return [r for r in self.runs if r.verdict != "SKIPPED"]

    @property
    def verdict(self) -> str:
        if self.skipped is not None or not self.counted:
            return "SKIPPED"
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
        return "FAIL" if "FAIL" in vs else "ERROR" if "ERROR" in vs else "PASS"

    @property
    def ran(self) -> bool:
        return any(v.verdict != "SKIPPED" for v in self.variants)


def _do(spec: Spec, variant: str, repeat: int, order=None, model_driver=None) -> RunResult:
    return anyio.run(execute, spec, variant, repeat, order, model_driver)


def _n_calls(spec: Spec) -> int:
    return sum(len(s.calls) for s in spec.script or [])


def _has_group(spec: Spec) -> bool:
    return any(s.group for s in spec.script or [])


def applies_statically(spec: Spec, fault: str, driver: str, tools: dict | None) -> str | None:
    """None if the fault applies, else the skip reason (scripted driver)."""
    if fault == "concurrent":
        if driver == "model":
            return "concurrent needs a script group; the model driver sends calls one at a time"
        if not _has_group(spec):
            return "the script has no group, so there is nothing to send at once"
        return None
    if driver == "model":
        return None
    if fault == "duplicate_call":
        if tools is None:
            return None
        writes = [c for s in spec.script or [] for c in s.calls if not (tools.get(c.tool) and tools[c.tool].read_only is True)]
        if not writes:
            return "every call in the script goes to a read-only tool, so there is nothing to deliver twice"
        return None
    if fault in ("session_per_call", "second_process") and _n_calls(spec) < 2:
        return "the script makes only one call; this fault needs at least 2"
    return None


def _applies_after(res: RunResult, fault: str) -> str | None:
    """Model driver: whether the fault had anything to act on in this run."""
    if res.error and not res.calls:
        return None
    if fault == "duplicate_call" and not any(c.duplicate for c in res.calls):
        return "the model made no call to a tool without readOnlyHint, so nothing was delivered twice"
    if fault in ("session_per_call", "second_process") and len([c for c in res.calls if c.sent]) < 2:
        return "the model made fewer than 2 calls; this fault needs at least 2"
    return None


def _final(spec: Spec, res: RunResult) -> dict:
    return apply_mask(res.after, spec.mask)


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


def _cut(s: str, n: int = 80) -> str:
    r = repr(s)
    return r if len(r) <= n else r[: n - 1] + "…"


def compare_reads(spec: Spec, base: RunResult, res: RunResult) -> list[str]:
    a, b = _read_results(spec, base), _read_results(spec, res)
    lines = []
    for x, y in zip(a, b):
        if x[0] == y[0] and x[1] == y[1] and x[2] != y[2]:
            lines.append(f"{y[3].ref()} returned {_cut(y[2])}; baseline's call #{x[3].n} returned {_cut(x[2])}")
    return lines


def compare_world(spec: Spec, base: RunResult, res: RunResult) -> list[str]:
    fa, fb = _final(spec, base), _final(spec, res)
    diff = changed_paths(fa, fb)
    if not diff:
        return []
    lines = explain_paths(fa, fb, diff, res)
    return [f"baseline → this run: {line}" for line in lines]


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
    lines = [f"closest serial order → this run: {line}" for line in explain_paths(fa, fb, best_diff or [], res)]
    if missing is None:
        return best, ["lost write: a call in the group reported success, its change is gone"] + lines
    return best, [f"lost write: call #{missing.n} reported success, its change is gone ({missing.ref()})"] + lines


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

    base = VariantResult("baseline")
    tr.variants.append(base)
    for r in range(1, n + 1):
        res = go("baseline", r)
        check_run(spec, res)
        base.runs.append(res)
    tools = next((r.tools for r in base.runs if r.tools), None)
    serial = SerialBaselines(spec)

    for fault in [f for f in FAULTS if f in faults]:
        v = VariantResult(fault)
        tr.variants.append(v)
        if tools is None and all(r.error for r in base.runs):
            v.skipped = "baseline could not start the server"
            continue
        reason = applies_statically(spec, fault, driver, tools)
        if reason:
            v.skipped = reason
            continue
        for r in range(1, n + 1):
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
            v.runs.append(res)
    return tr


def _compare(spec: Spec, fault: str, res: RunResult, base: RunResult | None, serial: SerialBaselines) -> None:
    if fault not in ("session_per_call", "second_process", "concurrent"):
        return
    if res.error or res.stopped_early:
        return
    if base is None or base.error or base.stopped_early:
        res.note("baseline did not finish, so this run wasn't compared with it")
        return
    grouped = fault in ("concurrent", "second_process") and any(s.kind == "group" and s.at_once for s in res.segments)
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
    msg = "state lost between sessions" if fault == "session_per_call" else "processes disagree"
    lines = ([] if grouped else compare_world(spec, ref, res)) + compare_reads(spec, ref, res)
    if lines:
        res.fail(msg, lines)
