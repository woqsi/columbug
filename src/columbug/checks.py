# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""Per-run checks: honesty checks, rules, unchanged_except, egress, called (SPEC §8, §9).

Message wording is Product's (PRODUCT.md Part 3). The keyed substrings come from the SPEC.
Detail lines: plain lines print at the message's indent; lines starting with two spaces are
explainer lines under an `after <where>:` header.
"""

from __future__ import annotations

from columbug.config import Spec
from columbug.explain import explain
from columbug.proxy import Attempt
from columbug.rules import evaluate
from columbug.runner import CallRecord, RunResult, Segment
from columbug.world import CallView, WorldView, changed_paths, under

DRY_RUN_KEYS = ("dryRun", "dry_run", "dry-run")
MAX_EXPLAIN_LINES = 10
RULE_CUT = 160


def changed_paths_cached(seg: Segment) -> list[str]:
    cp = getattr(seg, "_changed", None)
    if cp is None:
        cp = changed_paths(seg.before, seg.after)
        seg._changed = cp  # type: ignore[attr-defined]
    return cp


def attribution(res: RunResult, path: str) -> Segment | None:
    """The segment where `path` first changed in this run."""
    for seg in res.segments:
        if path in changed_paths_cached(seg):
            return seg
    return None


def _header(seg: Segment | None) -> str:
    if seg is None:
        return "compared with the start:"
    if seg.kind in ("startup", "shutdown"):
        return f"during {seg.kind}:"
    return f"after {seg.label}:"


def _cap(lines: list[str], total: int) -> list[str]:
    """Keep at most MAX_EXPLAIN_LINES explanation lines (headers don't count)."""
    out, shown = [], 0
    for line in lines:
        if line.startswith("  "):
            if shown >= MAX_EXPLAIN_LINES:
                continue
            shown += 1
        out.append(line)
    if total > shown:
        out.append(f"and {total - shown} more")
    # drop headers left with no lines under them
    return [x for i, x in enumerate(out) if x.startswith("  ") or not x.endswith(":") or
            (i + 1 < len(out) and out[i + 1].startswith("  "))]


def path_lines(a: dict, b: dict, p: str) -> list[str]:
    lines = explain(p, a.get(p), b.get(p), p not in a, p not in b)
    out = [f"  {p}: {lines[0]}"]
    out += [f"  {x}" if x.startswith("  ") else f"  {p}: {x}" for x in lines[1:]]
    return out


def explain_attributed(res: RunResult, a: dict, b: dict, paths: list[str]) -> list[str]:
    """Explainer blocks for paths, split by the call that made each change, in run order.

    A path that changed in several calls (a table, a file edited twice) shows each call's own change.
    """
    blocks: list[tuple[int, Segment | None, list[str]]] = []
    by_seg: dict[int, list[str]] = {}
    for p in paths:
        hits = [(k, s) for k, s in enumerate(res.segments) if p in changed_paths_cached(s)]
        if not hits:
            by_seg.setdefault(-1, []).extend(path_lines(a, b, p))
            continue
        for k, s in hits:
            by_seg.setdefault(k, []).extend(path_lines(s.before, s.after, p))
    for k in sorted(by_seg):
        blocks.append((k, res.segments[k] if k >= 0 else None, by_seg[k]))
    lines: list[str] = []
    total = 0
    for _, seg, pl in blocks:
        lines.append(_header(seg))
        lines += pl
        total += len(pl)
    return _cap(lines, total)


def explain_plain(a: dict, b: dict, paths: list[str], header: str) -> list[str]:
    lines = [header]
    total = 0
    for p in paths:
        pl = path_lines(a, b, p)
        lines += pl
        total += len(pl)
    return _cap(lines, total)


def paths_text(paths: list[str]) -> str:
    shown = ", ".join(paths[:5])
    return shown + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")


def is_write_tool(spec: Spec, res: RunResult, tool: str) -> bool:
    t = res.tools.get(tool)
    if tool in spec.writes:
        return True
    if t is None or t.read_only is True:  # §16.1: a read-only tool is never a write tool
        return False
    return t.read_only is False or t.destructive is True or t.idempotent is True


def h2_applies(spec: Spec, res: RunResult, tool: str) -> bool:
    """§16.1 (coordinator, 16 Dec): a read-only tool is judged by H3 only, so H2 skips it unless expect.writes lists it."""
    t = res.tools.get(tool)
    return tool in spec.writes or not (t is not None and t.read_only is True)


def claims_idempotent(spec: Spec, res: RunResult, tool: str) -> bool:
    if tool in spec.idempotent:
        return True
    t = res.tools.get(tool)
    return bool(t and t.idempotent is True and t.read_only is not True)  # §16.1: read-only tools get H3 only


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


def _seg_detail(seg: Segment, changed: list[str]) -> list[str]:
    return explain_plain(seg.before, seg.after, changed, _header(seg)) if changed else []


def honesty(spec: Spec, res: RunResult) -> None:
    if res.variant == "baseline" and res.repeat == 1:  # §16.1: one NOTE per test
        used = dict.fromkeys(c.tool for c in res.calls)
        for tool in used:
            t = res.tools.get(tool)
            if t is not None and t.read_only is True and t.destructive is True:
                res.note(f"{tool} claims to be read-only and destructive at once; columbug trusts read-only. Remove one of the "
                         "two hints in your server.")
    bare: dict[str, list[CallRecord]] = {}
    _honesty_segments(spec, res, bare)
    for tool, recs in bare.items():  # §16.8: one no-annotation NOTE per tool
        where = recs[0].ref()
        if len(recs) > 1:
            nums = list(dict.fromkeys((r.turn if r.turn is not None else r.step) for r in recs[1:]))
            kind = ("turn" if recs[0].turn is not None else "step") + ("s" if len(nums) != 1 else "")
            shown = ", ".join(str(x) for x in nums[:3]) + (f" and {len(nums) - 3} more" if len(nums) > 3 else "")
            where += f" and {len(recs) - 1} more call{'s' if len(recs) > 2 else ''} ({kind} {shown})"
        res.note(f"{where}: {tool} said done and changed nothing. It has no annotations, so columbug can't tell if it "
                 "only reads. Add `readOnlyHint` to it, or list it in expect.writes to make this a check.",
                 key=("no-annotations", tool))


def _honesty_segments(spec: Spec, res: RunResult, bare: dict) -> None:
    for idx, seg in enumerate(res.segments):
        if seg.kind not in ("call", "group"):
            continue
        changed = changed_paths_cached(seg)
        if seg.late_ms is not None and changed:
            res.note(f"a change landed {seg.late_ms} ms after the reply to {seg.label}. It is attributed to that call.",
                     _seg_detail(seg, changed))
        if seg.at_once and len(seg.calls) > 1:
            _group_checks(spec, res, seg, changed)
            continue
        rec = seg.calls[0]
        if rec.status not in ("ok", "error", "rpc_error"):
            continue
        where = rec.ref()
        detail = _seg_detail(seg, changed)
        t = res.tools.get(rec.tool)
        if seg.no_change and changed:
            res.fail(f"{where} expected no change, but changed: {paths_text(changed)}", ["This step has no_change: true."] + detail)
        if rec.status == "ok" and not changed and not _h1_exempt(spec, res, seg, rec):
            if is_write_tool(spec, res, rec.tool):
                hint = ("If it only reads, list it under expect.no_change, or set readOnlyHint in your server." if rec.turn is not None
                        else "If it only reads, add `no_change: true` to this step, or set readOnlyHint in your server.")
                res.fail(f"{where} said done, but nothing changed.", [hint])
            elif t is not None and not t.annotated and t.read_only is not True:
                bare.setdefault(rec.tool, []).append(rec)
        if rec.is_error and changed and h2_applies(spec, res, rec.tool):
            res.fail(f"{where} reported an error, but changed: {paths_text(changed)}",
                     ["A call that fails should leave your data as it found it. A host that sees the error may retry, and the "
                      "retry then repeats the change."] + detail)
        if t is not None and t.read_only is True and changed:
            res.fail(f"{where} claims read-only, but changed: {paths_text(changed)}",
                     ["This tool says readOnlyHint: true. Hosts may skip confirmation for read-only tools, so it must not write."]
                     + detail)
        if changed and claims_idempotent(spec, res, rec.tool) and _repeat_without_change(res, idx):
            why = ("Its annotations say idempotentHint: true." if t is not None and t.idempotent is True
                   else "You listed it under expect.idempotent.")
            res.fail(f"{where} claims idempotent, but the second call changed: {paths_text(changed)}", [why] + detail)
        if rec.duplicate and changed and not claims_idempotent(spec, res, rec.tool):
            res.note(f"{where}: {rec.tool} is not safe to deliver twice: the second delivery changed {paths_text(changed)}. "
                     "Mark it idempotent, or list it in expect.idempotent to make this a check.", detail)


def _repeat_without_change(res: RunResult, idx: int) -> bool:
    """Is the call in segment idx an identical repeat of an earlier call, with no change between them?"""
    segs = res.segments
    rec = segs[idx].calls[0]
    for j in range(idx - 1, -1, -1):
        s = segs[j]
        if s.kind in ("call", "group") and any(c.tool == rec.tool and c.args == rec.args for c in s.calls):
            if s.kind == "group" and s.at_once and len(s.calls) > 1:
                return False
            return all(not changed_paths_cached(segs[k]) for k in range(j + 1, idx)) and not changed_paths(s.after, segs[idx].before)
    return False


def _group_checks(spec: Spec, res: RunResult, seg: Segment, changed: list[str]) -> None:
    recs = seg.calls
    if any(r.status not in ("ok", "error", "rpc_error") for r in recs):
        return
    detail = _seg_detail(seg, changed)
    n = len(recs)
    head = f"step {seg.step} (a group of {n} calls, sent together)"
    if seg.no_change and changed:
        res.fail(f"{head} expected no change, but changed: {paths_text(changed)}", ["This step has no_change: true."] + detail)
    all_ok = all(r.status == "ok" for r in recs)
    all_err = all(r.is_error for r in recs)
    writes = [r for r in recs if is_write_tool(spec, res, r.tool) and not _dry_run(r.args)]
    reads = [r for r in recs if res.tools.get(r.tool) is not None and res.tools[r.tool].read_only is True]
    if all_ok and not changed and not seg.no_change and len(writes) == n:
        res.fail(f"{head}: every call said done, but nothing changed.",
                 ["If these only read, add no_change: true to this step, or set readOnlyHint in your server."])
    elif all_err and changed and any(h2_applies(spec, res, r.tool) for r in recs):
        res.fail(f"{head}: every call reported an error, but changed: {paths_text(changed)}", detail)
    elif changed and len(reads) == n:
        res.fail(f"{head}: every call claims read-only, but changed: {paths_text(changed)}", detail)
    elif not all_ok and not all_err:
        res.note(f"step {seg.step} (a group of {n} calls): some calls reported errors and some didn't, so columbug can't judge "
                 "each call on its own. No honesty check ran for this group.")
    elif all_ok and 0 < len(writes) < n:
        res.note(f"step {seg.step} (a group of {n} calls): some calls write and some only read, so columbug can't judge each "
                 "call on its own. No honesty check ran for this group.")


def _rule_text(rule: str) -> str:
    return rule if len(rule) <= RULE_CUT else rule[: RULE_CUT - 1] + "…"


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
        detail = explain_attributed(res, res.before, res.after, overall) if overall else ["(no files or data changed in this run)"]
        if msg is None:
            res.fail(f"rule is false: {_rule_text(rule.text)}", detail)
        elif msg.startswith("rule returned"):
            res.fail(msg, [_rule_text(rule.text), "A rule must be exactly True or False."] + detail)
        else:
            extra = []
            if msg.endswith(". files are bytes; use b'…'"):
                msg = msg[: -len(". files are bytes; use b'…'")]
                extra = ["files are bytes; use b'…'"]
            res.fail(msg, [_rule_text(rule.text)] + extra + detail)


def run_unchanged_except(spec: Spec, res: RunResult) -> None:
    if spec.unchanged_except is None:
        return
    allowed = spec.unchanged_except
    for p in allowed:
        if not any(under(k, p) for k in res.seen_paths):
            res.fail(f"no such world path: {p}", ["expect.unchanged_except lists it, but it never exists in this run."])
    changed = changed_paths(res.before, res.after)
    outside = [p for p in changed if not any(under(p, a) for a in allowed)]
    if outside:
        head = (f"{outside[0]} changed, but expect.unchanged_except doesn't list it" if len(outside) == 1 else
                f"{paths_text(outside)} changed, but expect.unchanged_except doesn't list them")
        res.fail(head, explain_attributed(res, res.before, res.after, outside))


def run_egress(spec: Spec, res: RunResult) -> None:
    blocked: dict[tuple[str, int], list[Attempt]] = {}
    for a in res.egress:
        if not a.allowed:
            blocked.setdefault((a.host, a.port), []).append(a)
    for (host, port), atts in blocked.items():
        labels = list(dict.fromkeys(a.label for a in atts))
        where = labels[0] + (f" (and {len(labels) - 1} other places)" if len(labels) > 1 else "")
        n = len(atts)
        res.fail(f"tried to reach {host}:{port} (blocked, {n} attempt{'s' if n != 1 else ''}) during {where}",
                 ["columbug blocks outbound network by default: allow it with `egress: [" + host + "]`, or point the server "
                  "at a local fake."])


def run_called(spec: Spec, res: RunResult) -> None:
    for t in spec.called:
        # Only a call that was really sent counts; malformed arguments never satisfy `called` (§6.2).
        if not any(c.tool == t and c.sent for c in res.calls):
            res.fail(f"expect.called wanted {t}, but the model never called it.")


def run_not_called(spec: Spec, res: RunResult) -> None:
    # res.attempted holds only calls from a reply that finished (§16.2, §18): a cut-off reply's calls never count.
    for t in spec.not_called:
        if t in res.attempted:
            rec = next((c for c in res.calls if c.tool == t), None)
            where = rec.ref() if rec is not None else "the model"
            res.fail(f"{where} called {t}, which expect.not_called forbids.",
                     ["A call that errored or was malformed still counts."])


def end_state_checks(spec: Spec, res: RunResult) -> list[str]:
    """The checks that describe the finished run (§18), in the order the NOTE names them."""
    out = []
    if any(r.only is None or res.variant in r.only for r in spec.rules or []):
        out.append("expect.world")
    if spec.unchanged_except is not None:
        out.append("expect.unchanged_except")
    if res.model_run and spec.called:
        out.append("expect.called")
    return out


def _and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def check_run(spec: Spec, res: RunResult) -> None:
    if res.skipped:
        return
    if res.error:
        # §18: a run that ended in an error is judged only on what can't change later: each completed call's
        # honesty checks, egress and expect.not_called. The end-state checks are not judged.
        if res.segments:
            honesty(spec, res)
        run_egress(spec, res)
        if res.model_run:
            run_not_called(spec, res)
        if not res.cost_capped:  # a run the cost cap kept from sending anything is "not run" (§16.6), not judged
            res.not_judged = end_state_checks(spec, res)
            if res.not_judged:
                res.note(f"not judged: this run ended in an error, so columbug didn't check {_and(res.not_judged)}.",
                         ["They describe the finished run. The checks on each call that completed still count."])
    else:
        honesty(spec, res)
        run_rules(spec, res)
        run_unchanged_except(spec, res)
        run_egress(spec, res)
        if res.model_run:
            run_called(spec, res)
            run_not_called(spec, res)
    if res.not_run:
        res.note("not run: step" + ("s " if len(res.not_run) > 1 else " ") + ", ".join(str(s) for s in res.not_run))
