# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""Runs a test across its variants and repeats, and compares faulted runs with baselines (SPEC §6.4, §7.1)."""

from __future__ import annotations

import itertools
import json
import math
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

import anyio

from columbug.checks import changed_paths_cached, check_run, explain_plain, paths_text
from columbug.config import FAULTS, Spec
from columbug.runner import FAULT_DESCRIPTIONS, CallRecord, RunResult, Segment, execute
from columbug.world import apply_mask, changed_paths

MAX_SERIAL_ORDERS = 120  # §17: serial orders tried per test, the given order included; counted, not timed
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
    """Model driver: whether the fault had anything to act on in this run (§16.6, §18).

    Only a run that finished can be "not applicable". A run that ended in an error, or that the server stopped,
    is judged as a run. session_per_call and second_process always replay under the model driver (§16.3).
    """
    if res.error or res.stopped_early:
        return None
    if fault == "duplicate_call" and not any(c.duplicate for c in res.calls):
        return "the model made no call that writes"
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
        from columbug.report import one_line, safe

        res.model_final_text = safe(one_line(n.text(final), 300))  # §16.10: one line, cut at 300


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


# ---- serial baselines for groups sent at once (SPEC §7.1 as amended by §17, woqsi/ops#120) ---------------
#
# A run whose groups were sent at once passes when a *witness* exists: a serial run of the same script, with each
# group's calls one after another, that passed its own checks, ends in the same final world (ignore/mask applied)
# and in which no call that reported success here returned isError. Candidates are every distinct order of each
# group's calls; a call that returned isError here may lose, so candidates may also leave out any of those.
# "lost write" (FAIL) only after every candidate was tried; past the cap it is ERROR "lost write not ruled out".


def _call_identity(c) -> str:
    """Calls with the same tool and the same arguments are interchangeable: swapping them sends the same requests."""
    return json.dumps([c.tool, c.args], sort_keys=True, default=repr)


def _multiset_perms(items: list[int]) -> Iterator[tuple[int, ...]]:
    """Every distinct order of `items`, once each, in lexicographic order."""
    a = sorted(items)
    while True:
        yield tuple(a)
        i = len(a) - 2
        while i >= 0 and a[i] >= a[i + 1]:
            i -= 1
        if i < 0:
            return
        j = len(a) - 1
        while a[j] <= a[i]:
            j -= 1
        a[i], a[j] = a[j], a[i]
        a[i + 1:] = reversed(a[i + 1:])


def _product(factories: list[Callable[[], Iterator[tuple]]]) -> Iterator[tuple]:
    """itertools.product without building its inputs: a group of 10 has 3.6 million orders."""
    if not factories:
        yield ()
        return
    for a in factories[0]():
        for rest in _product(factories[1:]):
            yield (a,) + rest


@dataclass
class _Group:
    """One group of a faulted run, sent at once, as the serial search sees it."""

    step: int
    calls: list[CallRecord]  # this run's records, in the given order
    cls: list[int]  # each call's identity class: the first index with the same tool and arguments
    ok: list[bool]  # the call reported success in this run
    replies: tuple[int, ...]  # call indices in the order their replies arrived

    @property
    def classes(self) -> list[int]:
        return sorted(set(self.cls))

    def total(self, c: int) -> int:
        return self.cls.count(c)

    def need(self, c: int) -> int:
        return sum(1 for i, k in enumerate(self.cls) if k == c and self.ok[i])

    def valid(self, seq: tuple) -> bool:
        """seq (class ids) is a candidate here: every call that succeeded is in it; errored ones may be left out."""
        cnt = Counter(seq)
        return set(cnt) <= set(self.cls) and all(self.need(c) <= cnt[c] <= self.total(c) for c in self.classes)

    def concrete(self, seq: tuple) -> tuple[int, ...]:
        """Call indices for a class sequence. Within a class, calls that succeeded here come first."""
        pools = {c: sorted((i for i, k in enumerate(self.cls) if k == c), key=lambda i: (not self.ok[i], i))
                 for c in self.classes}
        used: Counter = Counter()
        out = []
        for c in seq:
            out.append(pools[c][used[c]])
            used[c] += 1
        return tuple(out)

    def size(self) -> int:
        """How many candidates: the sum, over the allowed count of each class, of the distinct orders."""
        poly: dict[int, Fraction] = {0: Fraction(1)}
        for c in self.classes:
            nxt: dict[int, Fraction] = {}
            for d, a in poly.items():
                for v in range(self.need(c), self.total(c) + 1):
                    nxt[d + v] = nxt.get(d + v, Fraction(0)) + a / math.factorial(v)
            poly = nxt
        return int(sum(a * math.factorial(d) for d, a in poly.items()))

    def orders(self, only_succeeded: bool) -> Iterator[tuple[int, ...]]:
        """Candidates, lexicographic: the most calls first (the whole group), then fewer."""
        cs = self.classes
        if only_succeeded:
            yield from _multiset_perms([c for c in cs for _ in range(self.need(c))])
            return
        ranges = [range(self.total(c), self.need(c) - 1, -1) for c in cs]
        hi, lo = sum(self.total(c) for c in cs), sum(self.need(c) for c in cs)
        for s in range(hi, lo - 1, -1):
            for vec in itertools.product(*ranges):
                if sum(vec) == s:
                    yield from _multiset_perms([c for c, v in zip(cs, vec) for _ in range(v)])


def _groups(spec: Spec, res: RunResult) -> list[_Group] | None:
    steps = {s.index: s for s in spec.script or []}
    out = []
    for seg in res.segments:
        if not (seg.kind == "group" and seg.at_once):
            continue
        st = steps.get(seg.step)
        if st is None or len(st.calls) != len(seg.calls):
            return None
        ids = [_call_identity(c) for c in st.calls]
        k = len(seg.calls)
        replies = tuple(seg.replies) if sorted(seg.replies) == list(range(k)) else tuple(range(k))
        out.append(_Group(seg.step, list(seg.calls), [ids.index(x) for x in ids], [not c.is_error for c in seg.calls],
                          replies))
    return out


def _failed(r: RunResult | None) -> bool:
    return r is None or r.error is not None or r.stopped_early or r.verdict in ("FAIL", "ERROR")


def _first_problem(r: RunResult | None) -> str:
    return next((m.text for m in (r.messages if r else []) if m.level in ("fail", "error")), "it did not finish")


def _serial_recs(r: RunResult, step: int) -> list[CallRecord]:
    return [c for c in r.calls if c.step == step and not c.duplicate and c.sent]


def _outcome_miss(r: RunResult, key: tuple, groups: list[_Group]) -> tuple[_Group, int, CallRecord | None] | None:
    """O3: (group, call index, serial record) for a call that succeeded here but returned isError in serial run r."""
    for g, seq in zip(groups, key):
        idx = g.concrete(seq)
        recs = _serial_recs(r, g.step)
        if len(recs) != len(idx):
            first = next((i for i in idx if g.ok[i]), next((i for i, ok in enumerate(g.ok) if ok), 0))
            return g, first, None
        for c in g.classes:
            ok_here = sum(1 for pos, i in enumerate(idx) if g.cls[i] == c and not recs[pos].is_error)
            if ok_here < g.need(c):
                pos = next((p for p, i in enumerate(idx) if g.cls[i] == c and recs[p].is_error), None)
                if pos is not None:
                    return g, next(i for i, k in enumerate(g.cls) if k == c and g.ok[i]), recs[pos]
                return g, next(i for i, k in enumerate(g.cls) if k == c and g.ok[i]), None
    return None


def _is_witness(spec: Spec, fb: dict, r: RunResult | None, key: tuple, groups: list[_Group]) -> bool:
    return (not _failed(r) and not changed_paths(_final(spec, r), fb)  # type: ignore[arg-type]
            and _outcome_miss(r, key, groups) is None)  # type: ignore[arg-type]


def _units(v: Any) -> list:
    """What a value is made of, for counting: the lines of a file, the rows of a table, else the value itself."""
    if v is None:
        return []
    if isinstance(v, (bytes, str)):
        return v.splitlines(keepends=True)
    parts = list(v) if isinstance(v, tuple) else [v]
    return [u if isinstance(u, (bytes, str)) else repr(u) for u in parts]


def _distance(fa: dict, fb: dict) -> tuple[int, int, int]:
    """O5: differing paths, then differing lines (or rows), then the bytes in those lines."""
    paths = changed_paths(fa, fb)
    lines = nbytes = 0
    for p in paths:
        a, b = Counter(_units(fa.get(p))), Counter(_units(fb.get(p)))
        d = (a - b) + (b - a)
        lines += sum(d.values())
        nbytes += sum(len(u) * n for u, n in d.items())
    return len(paths), lines, nbytes


def _view(spec: Spec, run: RunResult, world: dict) -> dict:
    return apply_mask(run.norm.value(world) if run.norm is not None else world, spec.mask)


def _change_absent(spec: Spec, run: RunResult, seg: Segment, fb: dict) -> bool:
    """Whether some change this serial call made is missing from the final world fb."""
    before, after = _view(spec, run, seg.before), _view(spec, run, seg.after)
    for p in changed_paths(before, after):
        if p not in after:
            if p in fb:
                return True
            continue
        if p not in fb:
            return True
        added = Counter(_units(after[p])) - Counter(_units(before.get(p)))
        have = Counter(_units(fb[p]))
        if any(have[u] < n for u, n in added.items()):
            return True
    return False


def _missing_call(spec: Spec, fb: dict, best: RunResult, key: tuple, groups: list[_Group]) -> CallRecord | None:
    """O5: the first call, in the serial order, that succeeded here and whose own change is absent from this run."""
    diff = set(changed_paths(_final(spec, best), fb))
    fallback = None
    for g, seq in zip(groups, key):
        idx = g.concrete(seq)
        segs = [s for s in best.segments if s.kind == "call" and s.step == g.step and s.calls and not s.calls[0].duplicate]
        if len(segs) != len(idx):
            continue
        for pos, i in enumerate(idx):
            if not g.ok[i] or segs[pos].calls[0].is_error:
                continue
            if _change_absent(spec, best, segs[pos], fb):
                return g.calls[i]
            if fallback is None and set(changed_paths_cached(segs[pos])) & diff:
                fallback = g.calls[i]
    if fallback is None:
        fallback = next((c for g in groups for i, c in enumerate(g.calls) if g.ok[i]), None)
    return fallback


def _order_text(groups: list[_Group], key: tuple) -> str:
    parts = [f"call #{g.calls[i].n}" for g, seq in zip(groups, key) for i in g.concrete(seq)]
    return ", then ".join(parts) if parts else "no calls"


def _closest_lines(spec: Spec, fb: dict, groups: list[_Group], key: tuple, best: RunResult,
                   lead: str) -> tuple[CallRecord | None, list[str]]:
    """The named call, and the lines that show the closest serial result."""
    fa = _final(spec, best)
    diff = changed_paths(fa, fb)
    order = _order_text(groups, key)
    miss = None if diff else _outcome_miss(best, key, groups)
    if miss is not None:
        from columbug.report import one_line, redact

        g, i, rec = miss
        named = g.calls[i]
        why = f' ("{redact(one_line(rec.text, 80))}")' if rec is not None and rec.text else ""
        return named, [f"The data matches the calls run one after another as {order}, but in that order call #{named.n} "
                       f"fails{why}. In this run it reported success."]
    named = _missing_call(spec, fb, best, key, groups)
    return named, [f"{lead}: {order}."] + explain_plain(fa, fb, diff, "This run, compared with that result:")


class SerialBaselines:
    """The serial runs of one test, shared by every repeat and by `concurrent` and `second_process` (§17)."""

    def __init__(self, spec: Spec, bases: list[RunResult] | None = None):
        self.spec = spec
        self.bases = bases if bases is not None else []
        self.runs: dict[tuple, RunResult] = {}  # class key -> serial run. The given order is each repeat's baseline.
        self.counted = 1  # serial orders searched for this test, the given order included (the cap counts these)
        self.again: RunResult | None = None  # O2: the given order run a second time, when no other repeat has one

    def _run(self, groups: list[_Group], key: tuple, counted: bool = True) -> RunResult:
        r = _do(self.spec, "baseline", 0, {g.step: g.concrete(seq) for g, seq in zip(groups, key)})
        check_run(self.spec, r)  # §15.13: only a serial run that passed its own checks can be a witness
        finalize(r)
        self.runs[key] = r
        self.counted += counted  # a run's own reply order is tried outside the cap (§17)
        return r

    def unstable(self, base: RunResult) -> list[str]:
        """O2: paths where the given order, run twice, gave different final worlds."""
        others = [b for b in self.bases if b is not base and b.error is None and not b.stopped_early and not b.skipped]
        if not others:
            if self.again is None:
                self.again = _do(self.spec, "baseline", 0, None)
                check_run(self.spec, self.again)
                finalize(self.again)
            if self.again.error is None and not self.again.stopped_early:
                others = [self.again]
        fa = _final(self.spec, base)
        return sorted({p for o in others for p in changed_paths(_final(self.spec, o), fa)})

    def judge(self, res: RunResult, base: RunResult) -> tuple[str, RunResult | None, str, list[str]]:
        """("pass", witness or None, "", []), or ("fail" | "error", None, headline, detail lines)."""
        spec = self.spec
        groups = _groups(spec, res)
        if groups is None:
            return "error", None, "internal error in columbug: a group's calls don't match the test file. Please report it.", []
        if not any(ok for g in groups for ok in g.ok):
            return "pass", None, "", []  # §7.1: a call that returned isError may lose; with every call errored, none is lost
        fb = _final(spec, res)
        given = tuple(tuple(g.cls) for g in groups)
        size = math.prod(g.size() for g in groups)
        whole = size <= MAX_SERIAL_ORDERS  # searched fully, whatever other runs used of the cap

        def valid(k: tuple) -> bool:
            return all(g.valid(seq) for g, seq in zip(groups, k))

        def get(k: tuple) -> RunResult | None:
            return base if k == given else self.runs.get(k)

        def known() -> list[tuple]:
            return [given] + [k for k in self.runs if k != given and valid(k)]

        for k in known():  # a witness among the runs already made costs nothing
            if _is_witness(spec, fb, get(k), k, groups):
                return "pass", get(k), "", []

        errored = any(not ok for g in groups for ok in g.ok)

        def candidates() -> Iterator[tuple[tuple, bool]]:
            yield tuple(tuple(g.cls[i] for i in g.replies) for g in groups), True  # always tried, even past the cap
            if errored:
                yield tuple(tuple(g.cls[i] for i in g.replies if g.ok[i]) for g in groups), False
                yield from ((k, False) for k in _product([lambda g=g: g.orders(True) for g in groups]))
            yield from ((k, False) for k in _product([lambda g=g: g.orders(False) for g in groups]))

        seen = set(known())
        stable_checked = False
        for k, always in candidates():
            if k in seen:
                continue
            seen.add(k)
            if not always:
                if not stable_checked:
                    stable_checked = True
                    paths = self.unstable(base)
                    if paths:
                        return "error", None, f"serial result changes between identical runs: {paths_text(paths)}", [
                            "columbug ran the script's calls in the given order twice, one after another, and the results "
                            "differ. So it can't tell a lost write from a value that changes on every run.",
                            "Fix: list them under ignore or mask in the test file."]
                if not whole and self.counted >= MAX_SERIAL_ORDERS:
                    break
            r = self._run(groups, k, counted=not always)
            if _is_witness(spec, fb, r, k, groups):
                return "pass", r, "", []

        considered = [(k, get(k)) for k in known()]
        failed = sorted(((k, r) for k, r in considered if _failed(r)), key=lambda kr: kr[0])
        if failed:
            return "error", None, f"serial baseline failed: {_first_problem(failed[0][1])}", [
                "columbug runs the group's calls one after another to know what a correct result looks like. "
                "That run did not pass, so this run can't be judged."]
        key, best = min(considered, key=lambda kr: (_distance(_final(spec, kr[1]), fb), kr[0]))  # type: ignore[arg-type]
        the = "the group's calls" if len(groups) == 1 else "the groups' calls"
        if len(considered) >= size:
            named, lines = _closest_lines(spec, fb, groups, key, best,  # type: ignore[arg-type]
                                          "The closest correct result is the same calls run one after another")
            searched = (f"columbug ran {the} one after another in the only order there is. It doesn't give this run's result."
                        if size == 1 else
                        f"columbug ran {the} one after another in both orders. Neither gives this run's result."
                        if size == 2 else
                        f"columbug ran {the} one after another in all {size:,} orders. None gives this run's result.")
            head = (f"lost write: call #{named.n} reported success, its change is gone" if named is not None else
                    "lost write: a call in the group reported success, its change is gone")
            return "fail", None, head, [searched] + lines + [
                "Why: calls that arrive together each read the data, then each write it. The later write replaced the "
                "earlier one.",
                "Fix: lock the file or table, or make the write one atomic step."]
        _, lines = _closest_lines(spec, fb, groups, key, best, "The closest order it ran")  # type: ignore[arg-type]
        return "error", None, (f"lost write not ruled out: {len(considered):,} of {size:,} serial orders tried, "
                               "none matches this run"), [
            f"columbug runs {the} one after another, in each possible order, to know what a correct result looks like. "
            f"It stops at {MAX_SERIAL_ORDERS} orders, so it can't tell whether a write was lost here."] + lines + [
            "Fix: send fewer calls at once. columbug tries every order when the groups have 120 or fewer orders in all "
            "(one group of 5, or two groups of 3)."]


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
    serial = SerialBaselines(spec, base.runs)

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
        # §15.13: a given-order baseline that timed out, exited, errored or failed can't judge serializability.
        if base is None or base.error or base.stopped_early or base.verdict in ("FAIL", "ERROR"):
            res.set_error(f"serial baseline failed: {_first_problem(base)}",
                          ["columbug runs the group's calls one after another to know what a correct result looks like. "
                           "That run did not pass, so this run can't be judged."])
            return
    if base is None or base.error or base.stopped_early:
        res.note("baseline did not finish, so this run wasn't compared with it")
        return
    ref = base
    if grouped:
        kind, match, head, lines = serial.judge(res, base)
        if kind == "fail":
            res.fail(head, lines)
            return
        if kind == "error":
            res.set_error(head, lines)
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
