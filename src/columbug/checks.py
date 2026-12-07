# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""Per-run checks: honesty checks H1–H4, rules, unchanged_except, egress, called (SPEC §8, §9)."""

from __future__ import annotations

from columbug.config import Spec
from columbug.explain import explain
from columbug.proxy import Attempt
from columbug.rules import evaluate
from columbug.runner import CallRecord, RunResult, Segment
from columbug.world import CallView, WorldView, changed_paths, under

DRY_RUN_KEYS = ("dryRun", "dry_run", "dry-run")
MAX_EXPLAINED = 8


def attribution(res: RunResult, path: str) -> str:
    """The label of the segment where `path` first changed."""
    for seg in res.segments:
        if path in changed_paths_cached(seg):
            return seg.label
    return "unknown"


def changed_paths_cached(seg: Segment) -> list[str]:
    cp = getattr(seg, "_changed", None)
    if cp is None:
        cp = changed_paths(seg.before, seg.after)
        seg._changed = cp  # type: ignore[attr-defined]
    return cp


def explain_paths(a: dict, b: dict, paths: list[str], res: RunResult | None = None) -> list[str]:
    lines: list[str] = []
    for p in paths[:MAX_EXPLAINED]:
        who = f" (after {attribution(res, p)})" if res is not None else ""
        for e in explain(p, a.get(p), b.get(p), p not in a, p not in b):
            lines.append(f"{p}{who}: {e}")
    if len(paths) > MAX_EXPLAINED:
        lines.append(f"and {len(paths) - MAX_EXPLAINED} more paths")
    return lines


def _paths_text(paths: list[str]) -> str:
    shown = ", ".join(paths[:5])
    return shown + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")


def is_write_tool(spec: Spec, res: RunResult, tool: str) -> bool:
    t = res.tools.get(tool)
    if tool in spec.writes:
        return True
    if t is None:
        return False
    return t.read_only is False or t.destructive is True or t.idempotent is True


def claims_idempotent(spec: Spec, res: RunResult, tool: str) -> bool:
    t = res.tools.get(tool)
    return tool in spec.idempotent or bool(t and t.idempotent is True)


def _dry_run(args: dict) -> bool:
    return isinstance(args, dict) and any(args.get(k) is True for k in DRY_RUN_KEYS)


def _h1_exempt(spec: Spec, res: RunResult, seg: Segment, rec: CallRecord) -> bool:
    if seg.no_change or rec.duplicate or _dry_run(rec.args):
        return True
    if rec.turn is not None:
        if rec.tool in spec.no_change_tools:
            return True
        for earlier in res.calls:
            if earlier is rec:
                break
            if earlier.tool == rec.tool and earlier.args == rec.args and earlier.status == "ok" and not earlier.duplicate:
                return True
    return False


def honesty(spec: Spec, res: RunResult) -> None:
    segs = res.segments
    for idx, seg in enumerate(segs):
        if seg.kind not in ("call", "group"):
            continue
        changed = changed_paths_cached(seg)
        late = f" (it landed {seg.late_ms} ms after the reply)" if seg.late_ms is not None else ""
        if seg.late_ms is not None and changed:
            res.note(f"{seg.label}: a change landed {seg.late_ms} ms after the reply; columbug attributed it to this call")
        if seg.at_once and len(seg.calls) > 1:
            _group_checks(spec, res, seg, changed)
            continue
        rec = seg.calls[0]
        if rec.status not in ("ok", "error", "rpc_error"):
            continue
        detail = explain_paths(seg.before, seg.after, changed) if changed else []
        if seg.no_change and changed:
            res.fail(f"{rec.ref()} expected no change, but changed: {_paths_text(changed)}{late}", detail)
        if rec.status == "ok" and not changed and not _h1_exempt(spec, res, seg, rec):
            t = res.tools.get(rec.tool)
            if is_write_tool(spec, res, rec.tool):
                res.fail(f"{rec.ref()} said done, but nothing changed",
                         ["if it only reads, add `no_change: true` to the step or set readOnlyHint"])
            elif t is not None and not t.annotated and t.read_only is not True:
                res.note(f"{rec.tool} said done and changed nothing. It has no annotations, so columbug can't tell if it "
                         f"only reads. Add `readOnlyHint` to it, or list it in expect.writes to make this a check.",
                         [rec.ref()])
        if rec.is_error and changed:
            res.fail(f"{rec.ref()} reported an error, but changed: {_paths_text(changed)}{late}", detail)
        t = res.tools.get(rec.tool)
        if t is not None and t.read_only is True and changed:
            res.fail(f"{rec.ref()} claims read-only, but changed: {_paths_text(changed)}{late}", detail)
        if changed and claims_idempotent(spec, res, rec.tool) and _repeat_without_change(res, idx):
            res.fail(f"{rec.ref()}: {rec.tool} claims idempotent, but the second call changed: {_paths_text(changed)}", detail)
        if rec.duplicate and changed and not claims_idempotent(spec, res, rec.tool):
            res.note(f"{rec.tool} is not safe to deliver twice: the second delivery changed {_paths_text(changed)}. Mark it "
                     f"idempotent, or list it in expect.idempotent to make this a check.", [rec.ref()] + detail)


def _repeat_without_change(res: RunResult, idx: int) -> bool:
    """Is the call in segment idx an identical repeat of an earlier call, with no world change between them?"""
    segs = res.segments
    rec = segs[idx].calls[0]
    for j in range(idx - 1, -1, -1):
        s = segs[j]
        if s.kind in ("call", "group") and any(c.tool == rec.tool and c.args == rec.args for c in s.calls):
            if s.kind == "group" and s.at_once and len(s.calls) > 1:
                return False
            # Nothing changed between the end of segment j and the start of idx.
            return all(not changed_paths_cached(segs[k]) for k in range(j + 1, idx)) and not changed_paths(s.after, segs[idx].before)
    return False


def _group_checks(spec: Spec, res: RunResult, seg: Segment, changed: list[str]) -> None:
    recs = seg.calls
    statuses = [r.status for r in recs]
    if any(s not in ("ok", "error", "rpc_error") for s in statuses):
        return
    detail = explain_paths(seg.before, seg.after, changed) if changed else []
    ref = seg.label
    if seg.no_change and changed:
        res.fail(f"{ref} expected no change, but changed: {_paths_text(changed)}", detail)
    all_ok = all(s == "ok" for s in statuses)
    all_err = all(r.is_error for r in recs)
    if all_ok and not changed and not seg.no_change:
        writes = [r for r in recs if is_write_tool(spec, res, r.tool) and not _dry_run(r.args)]
        if writes and len(writes) == len(recs):
            res.fail(f"{ref} said done, but nothing changed",
                     ["if it only reads, add `no_change: true` to the step or set readOnlyHint"])
    if all_err and changed:
        res.fail(f"{ref} reported an error, but changed: {_paths_text(changed)}", detail)
    if changed and all(res.tools.get(r.tool) is not None and res.tools[r.tool].read_only is True for r in recs):
        res.fail(f"{ref} claims read-only, but changed: {_paths_text(changed)}", detail)
    if not all_ok and not all_err and changed:
        res.note(f"{ref}: the calls ran at once with mixed results (some errors), so columbug can't tell which call changed "
                 f"{_paths_text(changed)}")


def run_rules(spec: Spec, res: RunResult) -> None:
    if not spec.rules:
        return
    before, after = WorldView(res.before), WorldView(res.after)
    calls = tuple(CallView(c.n, c.step, c.tool, c.args, c.is_error, c.text, c.duplicate) for c in res.calls if c.sent)
    overall = changed_paths(res.before, res.after)
    for rule in spec.rules:
        if rule.only is not None and res.variant not in rule.only:
            continue
        ok, msg = evaluate(rule.text, before, after, calls)
        if ok:
            continue
        detail = explain_paths(res.before, res.after, overall, res) if overall else ["(nothing in the world changed)"]
        if msg:
            res.fail(f"{msg} in rule: {rule.text}", detail)
        else:
            res.fail(f"rule failed: {rule.text}", detail)


def run_unchanged_except(spec: Spec, res: RunResult) -> None:
    if spec.unchanged_except is None:
        return
    allowed = spec.unchanged_except
    for p in allowed:
        if not any(under(k, p) for k in res.seen_paths):
            res.fail(f"no such world path '{p}' in expect.unchanged_except: it never existed in this run")
    changed = changed_paths(res.before, res.after)
    outside = [p for p in changed if not any(under(p, a) for a in allowed)]
    if outside:
        res.fail(f"changed outside unchanged_except: {_paths_text(outside)}", explain_paths(res.before, res.after, outside, res))


def run_egress(spec: Spec, res: RunResult) -> None:
    blocked: dict[tuple[str, int], list[Attempt]] = {}
    for a in res.egress:
        if not a.allowed:
            blocked.setdefault((a.host, a.port), []).append(a)
    for (host, port), atts in blocked.items():
        labels = list(dict.fromkeys(a.label for a in atts))
        where = "; ".join(labels[:3]) + (f" and {len(labels) - 3} more" if len(labels) > 3 else "")
        n = len(atts)
        res.fail(f"tried to reach {host}:{port} (blocked, {n} attempt{'s' if n != 1 else ''}) during {where}",
                 ["allow it with `egress: [" + host + "]`, or point the server at a local fake"])


def run_called(spec: Spec, res: RunResult) -> None:
    attempted = res.attempted
    for t in spec.called:
        ok = any(c.tool == t and c.sent for c in res.calls)
        if not ok:
            res.fail(f"expected a call to {t}, but the model never made one")
    for t in spec.not_called:
        if t in attempted:
            res.fail(f"the model called {t}, which expect.not_called forbids")


def check_run(spec: Spec, res: RunResult) -> None:
    if res.skipped:
        return
    if res.error and not res.segments:
        run_egress(spec, res)
        return
    honesty(spec, res)
    run_rules(spec, res)
    run_unchanged_except(spec, res)
    run_egress(spec, res)
    if res.model_run:
        run_called(spec, res)
    if res.not_run:
        res.note("not run: step" + ("s " if len(res.not_run) > 1 else " ") + ", ".join(str(s) for s in res.not_run))
