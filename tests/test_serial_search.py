# MIT License. Copyright (c) 2026 Woq. See LICENSE.
"""The serial search for groups sent at once (SPEC §7.1 as amended by §17, woqsi/ops#120).

Deterministic: serial runs come from an in-memory model of a server, not from a process, so no timing is involved.
"""

import sys

import pytest

from columbug import engine
from columbug.config import load
from columbug.engine import MAX_SERIAL_ORDERS, SerialBaselines, _Group, _multiset_perms
from columbug.runner import CallRecord, RunResult, Segment

LOG = "files/app.log"


def spec_of(tmp_path, groups: list[list[tuple[str, dict]]], name: str = "t"):
    lines = [f"name: {name}", f'server: {{command: ["{sys.executable}", "x.py"]}}', "world: {files: .}", "script:"]
    for g in groups:
        lines.append("  - group:")
        for tool, args in g:
            a = ", ".join(f"{k}: {v}" for k, v in args.items())
            lines.append(f"      - {{call: {tool}, args: {{{a}}}}}")
    lines.append("faults: [concurrent]")
    p = tmp_path / f"{name}.columbug.yaml"
    p.write_text("\n".join(lines) + "\n")
    return load(p)


def appends(*names: str) -> list[tuple[str, dict]]:
    return [("append", {"line": n}) for n in names]


def append_server(world: dict, tool: str, args: dict, run_no: int) -> tuple[str, str]:
    if tool == "append":
        world[LOG] = world.get(LOG, b"") + f"{args['line']}\n".encode()
        return "ok", "logged"
    if tool == "create":  # create-if-absent: alone, a second call is isError
        if "files/x.txt" in world:
            return "error", "x.txt already exists"
        world["files/x.txt"] = f"{args['text']}\n".encode()
        return "ok", "created"
    if tool == "stamp":  # a value that changes on every run
        world["files/stamp"] = str(run_no).encode()
        return "ok", "stamped"
    raise AssertionError(tool)


class Fake:
    """Stands in for engine._do: runs the script serially against a model server, in the order asked for."""

    def __init__(self, server=append_server, fail_when=None):
        self.server = server
        self.fail_when = fail_when
        self.orders: list[dict | None] = []

    def __call__(self, spec, variant, repeat, order=None, model_driver=None):
        self.orders.append(order)
        r = RunResult(spec.name, variant, repeat, order=tuple(sorted(order.items())) if order else None)
        world: dict = {}
        n = 0
        for st in spec.script:
            idx = (order or {}).get(st.index, tuple(range(len(st.calls))))
            for i in idx:
                c = st.calls[i]
                n += 1
                before = dict(world)
                status, text = self.server(world, c.tool, c.args, len(self.orders))
                rec = CallRecord(n, st.index, None, c.tool, c.args, False, "A", status=status, text=text)
                r.calls.append(rec)
                r.segments.append(Segment("call", [rec], st.index, before, dict(world)))
        r.after = world
        if self.fail_when and self.fail_when(order):
            r.fail("call #1 timed out after 1s")
        return r

    @property
    def serial_runs(self) -> int:
        return len(self.orders)


@pytest.fixture
def fake(monkeypatch):
    def _install(**kw) -> Fake:
        f = Fake(**kw)
        monkeypatch.setattr(engine, "_do", f)
        monkeypatch.setattr(engine, "check_run", lambda spec, r: None)
        return f

    return _install


def faulted(spec, after: dict, ok: list[list[bool]] | None = None, replies: list[tuple] | None = None) -> RunResult:
    """A run whose groups were sent at once, with the final world `after`."""
    res = RunResult(spec.name, "concurrent", 1)
    n = 0
    for gi, st in enumerate(spec.script):
        recs = []
        for i, c in enumerate(st.calls):
            n += 1
            good = ok[gi][i] if ok else True
            recs.append(CallRecord(n, st.index, None, c.tool, c.args, False, "A", status="ok" if good else "error",
                                   text="logged" if good else "conflict, retry"))
        rep = replies[gi] if replies else tuple(range(len(st.calls)))
        res.segments.append(Segment("group", recs, st.index, {}, after, at_once=True, replies=rep))
    res.calls = [c for s in res.segments for c in s.calls]
    res.after = after
    return res


def log(*names: str) -> dict:
    return {LOG: "".join(f"{n}\n" for n in names).encode()} if names else {}


def judge(spec, fake_do, res, bases=None):
    base = fake_do(spec, "baseline", 1)
    before = fake_do.serial_runs
    serial = SerialBaselines(spec, bases if bases is not None else [base])
    out = serial.judge(res, base)
    return out, fake_do.serial_runs - before, serial


# ---------------------------------------------------------------- orders


def test_multiset_perms_are_distinct_and_lexicographic():
    assert list(_multiset_perms([0, 1, 2])) == [(0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0)]
    assert list(_multiset_perms([0, 0, 2])) == [(0, 0, 2), (0, 2, 0), (2, 0, 0)]
    assert list(_multiset_perms([])) == [()]
    assert sum(1 for _ in _multiset_perms(list(range(6)))) == 720


@pytest.mark.parametrize("cls, ok, size", [
    ([0, 1, 2, 3], [True] * 4, 24),
    ([0, 1, 2, 3, 4], [True] * 5, 120),
    ([0, 1, 2, 3, 4, 5], [True] * 6, 720),
    ([0, 1, 2, 3, 4, 5, 6, 7], [True] * 8, 40320),
    ([0, 0, 0, 0], [True] * 4, 1),  # identical calls count once
    ([0, 0, 2, 2], [True] * 4, 6),
    ([0, 1, 2, 3], [False, False, True, False], 1 + 6 + 18 + 24),  # O4: subsets of the errored calls
    ([0, 1, 2, 3, 4], [True, True, True, False, False], 6 + 2 * 24 + 120),
])
def test_group_size(cls, ok, size):
    g = _Group(1, [], cls, ok, tuple(range(len(cls))))
    assert g.size() == size
    assert sum(1 for _ in g.orders(False)) == size
    assert len(set(g.orders(False))) == size


# ---------------------------------------------------------------- PASS


def test_group4_interleaving_acbd_passes(tmp_path, fake):
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b", "c", "d")])
    (kind, witness, head, lines), runs, _ = judge(spec, f, faulted(spec, log("a", "c", "b", "d")))
    assert kind == "pass", (head, lines)
    assert witness.order == ((1, (0, 2, 1, 3)),)


def test_reply_order_is_tried_first(tmp_path, fake):
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b", "c", "d", "e")])
    res = faulted(spec, log("d", "b", "e", "a", "c"), replies=[(3, 1, 4, 0, 2)])
    (kind, *_), runs, _ = judge(spec, f, res)
    assert kind == "pass"
    assert runs == 1  # the reply order, no stability run, no search


@pytest.mark.parametrize("final", [("b", "d", "a", "c", "e"), ("e", "d", "c", "b", "a"), ("c", "a", "e", "b", "d")])
def test_group5_interleavings_pass(tmp_path, fake, final):
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b", "c", "d", "e")])
    (kind, *_), runs, _ = judge(spec, f, faulted(spec, log(*final)))
    assert kind == "pass"


def test_two_groups_of_3_are_searched_past_24(tmp_path, fake):
    """0.1.0 cut the combined orders at 24 and could call a lost write without trying the rest."""
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b", "c"), appends("x", "y", "z")])
    (kind, *_), runs, _ = judge(spec, f, faulted(spec, log("c", "b", "a", "z", "y", "x")))
    assert kind == "pass"
    assert runs == 36  # the last order of 36: 35 searched, plus the stability run


def test_identical_calls_count_once(tmp_path, fake):
    f = fake()
    spec = spec_of(tmp_path, [appends("x", "x", "x", "x")])
    (kind, *_), runs, _ = judge(spec, f, faulted(spec, log("x", "x", "x", "x")))
    assert kind == "pass" and runs == 0  # the baseline run is the only order
    (kind, _, head, lines), runs, _ = judge(spec, f, faulted(spec, log("x", "x", "x")))
    assert kind == "fail" and head.startswith("lost write: call #")
    assert "in the only order there is" in lines[0]


def test_every_call_errored_has_nothing_to_lose(tmp_path, fake):
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b", "c", "d")])
    (kind, *_), runs, _ = judge(spec, f, faulted(spec, log("zzz"), ok=[[False] * 4]))
    assert kind == "pass" and runs == 0


# ---------------------------------------------------------------- FAIL after a complete search


@pytest.mark.parametrize("names, dropped, n_orders", [
    (("a", "b", "c", "d"), "b", 24),
    (("a", "b", "c", "d", "e"), "d", 120),
])
def test_dropped_write_with_every_call_successful_fails(tmp_path, fake, names, dropped, n_orders):
    f = fake()
    spec = spec_of(tmp_path, [appends(*names)])
    kept = [n for n in names if n != dropped]
    (kind, _, head, lines), runs, _ = judge(spec, f, faulted(spec, log(*kept)))
    assert kind == "fail"
    assert head == f"lost write: call #{names.index(dropped) + 1} reported success, its change is gone"  # O5
    assert lines[0] == f"columbug ran the group's calls one after another in all {n_orders} orders. None gives this run's result."
    assert any(x.startswith("The closest correct result is the same calls run one after another: call #1, then") for x in lines)
    assert runs == n_orders - 1 + 1  # every order but the given one, plus the stability run


def test_named_call_does_not_depend_on_reply_order(tmp_path, fake):
    spec = spec_of(tmp_path, [appends("a", "b", "c", "d")])
    heads = set()
    for rep in [(0, 1, 2, 3), (3, 2, 1, 0), (2, 0, 3, 1)]:
        f = fake()
        (kind, _, head, lines), *_ = judge(spec, f, faulted(spec, log("a", "c", "d"), replies=[rep]))
        heads.add((kind, head, tuple(lines)))
    assert len(heads) == 1
    assert next(iter(heads))[1].startswith("lost write: call #2 ")


def test_drop_in_second_of_two_groups_fails_after_36(tmp_path, fake):
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b", "c"), appends("x", "y", "z")])
    (kind, _, head, lines), runs, _ = judge(spec, f, faulted(spec, log("a", "b", "c", "x", "z")))
    assert kind == "fail" and head.startswith("lost write: call #5 ")
    assert "groups' calls one after another in all 36 orders" in lines[0]


# ---------------------------------------------------------------- the cap


def test_group6_with_no_match_is_inconclusive_at_the_cap(tmp_path, fake):
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b", "c", "d", "e", "f")])
    (kind, _, head, lines), runs, serial = judge(spec, f, faulted(spec, log("b", "d", "f", "c", "e")))
    assert kind == "error"
    assert head == "lost write not ruled out: 120 of 720 serial orders tried, none matches this run"
    assert serial.counted == MAX_SERIAL_ORDERS
    assert runs == MAX_SERIAL_ORDERS - 1 + 1  # the cap, less the given order, plus the stability run
    assert lines[-1].startswith("Fix: send fewer calls at once.")
    assert any(x.startswith("The closest order it ran: call #") for x in lines)


def test_reply_order_is_tried_even_past_the_cap(tmp_path, fake):
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b", "c", "d", "e", "f")])
    base = f(spec, "baseline", 1)
    serial = SerialBaselines(spec, [base])
    kind, *_ = serial.judge(faulted(spec, log("b", "d", "f", "c", "e")), base)  # uses up the cap
    assert kind == "error" and serial.counted == MAX_SERIAL_ORDERS
    landing = (5, 4, 3, 2, 1, 0)  # past position 120 in lexicographic order
    res = faulted(spec, log(*["abcdef"[i] for i in landing]), replies=[landing])
    kind, witness, *_ = serial.judge(res, base)
    assert kind == "pass" and witness.order == ((1, landing),)


def test_reply_order_does_not_use_up_the_cap(tmp_path, fake):
    """The landing order is the 120th in lexicographic order and the replies came back reversed: the reply order is
    tried outside the cap, so the whole first 120 still fit."""
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b", "c", "d", "e", "f")])
    landing = (0, 5, 4, 3, 2, 1)
    res = faulted(spec, log(*["abcdef"[i] for i in landing]), replies=[tuple(reversed(landing))])
    (kind, witness, *_), runs, serial = judge(spec, f, res)
    assert kind == "pass" and witness.order == ((1, landing),)
    assert serial.counted == MAX_SERIAL_ORDERS


def test_huge_group_is_generated_lazily(tmp_path, fake):
    f = fake()
    names = tuple("abcdefghij")
    spec = spec_of(tmp_path, [appends(*names)])
    (kind, _, head, _), runs, _ = judge(spec, f, faulted(spec, log(*names[1:])))
    assert kind == "error" and head.endswith("of 3,628,800 serial orders tried, none matches this run")


# ---------------------------------------------------------------- O1: the witness rule


def test_a_failing_serial_order_never_decides_when_a_witness_exists(tmp_path, fake):
    """(1, 0, 2) fails its own checks and is tried before the witness (2, 0, 1): the search goes on past it."""
    f = fake(fail_when=lambda order: bool(order) and order.get(1) == (1, 0, 2))
    spec = spec_of(tmp_path, [appends("a", "b", "c")])
    (kind, witness, *_), runs, _ = judge(spec, f, faulted(spec, log("c", "a", "b")))
    assert kind == "pass" and witness.order == ((1, (2, 0, 1)),)
    assert ((1, (1, 0, 2)),) in [o and tuple(sorted(o.items())) for o in f.orders]


def test_no_witness_and_a_failing_order_is_serial_baseline_failed(tmp_path, fake):
    f = fake(fail_when=lambda order: bool(order) and order.get(1) == (1, 0))
    spec = spec_of(tmp_path, [appends("a", "b")])
    (kind, _, head, _), *_ = judge(spec, f, faulted(spec, log("b", "a")))
    assert kind == "error" and head == "serial baseline failed: call #1 timed out after 1s"


# ---------------------------------------------------------------- O2: a result that changes between identical runs


def test_unmasked_value_that_changes_stops_the_search_early(tmp_path, fake):
    f = fake()
    spec = spec_of(tmp_path, [[("stamp", {"k": 1}), ("append", {"line": "a"}), ("append", {"line": "b"}),
                               ("append", {"line": "c"})]])
    res = faulted(spec, {"files/stamp": b"999", **log("a", "b", "c")})
    (kind, _, head, lines), runs, _ = judge(spec, f, res)
    assert kind == "error" and head == "serial result changes between identical runs: files/stamp"
    assert runs == 1
    assert lines[-1] == "Fix: list them under ignore or mask in the test file."


def test_stability_uses_other_repeats_before_an_extra_run(tmp_path, fake):
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b", "c", "d")])
    b1, b2 = f(spec, "baseline", 1), f(spec, "baseline", 2)
    before = f.serial_runs
    serial = SerialBaselines(spec, [b1, b2])
    kind, *_ = serial.judge(faulted(spec, log("a", "c", "b", "d")), b1)
    assert kind == "pass" and serial.again is None
    assert f.serial_runs - before == 2  # abdc, acbd


# ---------------------------------------------------------------- O3 and O4: which calls succeeded


def test_create_if_absent_race_is_a_lost_write(tmp_path, fake):
    """O3: the final file equals serial (b, a), but there a is isError; here a reported success."""
    f = fake()
    spec = spec_of(tmp_path, [[("create", {"text": "a"}), ("create", {"text": "b"})]])
    (kind, _, head, lines), *_ = judge(spec, f, faulted(spec, {"files/x.txt": b"b\n"}))
    assert kind == "fail"
    assert head == "lost write: call #1 reported success, its change is gone"
    assert any(x.startswith("The data matches the calls run one after another as call #2, then call #1, but in that "
                            'order call #1 fails ("x.txt already exists"). In this run it reported success.') for x in lines)


def test_optimistic_lock_that_rejects_calls_passes(tmp_path, fake):
    """O4: three calls returned isError and changed nothing; only call #3's line is kept."""
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b", "c", "d")])
    res = faulted(spec, log("c"), ok=[[False, False, True, False]], replies=[(1, 0, 3, 2)])
    (kind, witness, *_), runs, _ = judge(spec, f, res)
    assert kind == "pass" and witness.order == ((1, (2,)),)


def test_an_errored_call_may_land(tmp_path, fake):
    """O4, the wider search: an errored call whose change is there anyway still matches the whole group."""
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b")])
    (kind, *_), *_ = judge(spec, f, faulted(spec, log("b", "a"), ok=[[True, False]]))
    assert kind == "pass"


def test_a_successful_call_still_cannot_lose_beside_errored_ones(tmp_path, fake):
    f = fake()
    spec = spec_of(tmp_path, [appends("a", "b")])
    (kind, _, head, lines), *_ = judge(spec, f, faulted(spec, log("b"), ok=[[True, False]]))
    assert kind == "fail" and head.startswith("lost write: call #1 ")
    assert "in all 3 orders" in lines[0]  # (a, b), (b, a), (a)
