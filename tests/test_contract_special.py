"""QA special contract tests that a single answer key can't express (SPEC v2 §10, §11, §12, §13.28, §13.29).

Needs the columbug build under test (qa_lib.columbug_cmd). A missing CLI is an error, never a skip.
"""
from __future__ import annotations

import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qa_lib import SERVERS_DIR, Upstream, fixture_python, run_cli  # noqa: E402

SLUG_FILE = re.compile(r"[a-z0-9-]{0,40}-[0-9a-f]{6}\.columbug\.yaml")
INIT_CMD = [fixture_python(), str(SERVERS_DIR / "ll.py"), "{sandbox}", "init"]
# ll.py init lists: read_thing (read-only), write_thing (readOnlyHint false), mystery and plain_untagged
# (no annotations), and 9 hostile names, one with an emoji outside the BMP, (no annotations). Every tool without readOnlyHint:true gets a starter.
N_STARTERS = 3 + 9
N_TOOLS = 4 + 9
N_UNANNOTATED = 2 + 9


def _tree(root: Path, skip: Path | None = None) -> dict[str, bytes | str]:
    out = {}
    for p in sorted(root.rglob("*")):
        if skip and (p == skip or skip in p.parents):
            continue
        rel = str(p.relative_to(root))
        if p.is_symlink():
            out[rel] = "link:" + os.readlink(p)
        elif p.is_file():
            out[rel] = p.read_bytes()
        else:
            out[rel] = "dir"
    return out


def _init(cwd: Path, out: str, extra_cmd=()):
    return run_cli(["init", "--out", out, "--", *INIT_CMD, *extra_cmd], cwd)


@pytest.fixture
def work(tmp_path):
    w = tmp_path / "work"
    w.mkdir()
    (tmp_path / "outside").mkdir()
    return w


# --------------------------------------------------------------------------- §11 / §13.28 init

def test_init_writes_starters_only_inside_dir(work, tmp_path):
    before = _tree(tmp_path, skip=work / "ct")
    r = _init(work, "ct")
    assert r.exit == 0, r.output
    files = sorted(p.name for p in (work / "ct").iterdir())
    starters = [f for f in files if f.endswith(".columbug.yaml")]
    assert "README.md" in files, files
    assert len(starters) == N_STARTERS, starters
    assert all(SLUG_FILE.fullmatch(f) for f in starters), starters
    assert len(set(starters)) == len(starters)
    assert _tree(tmp_path, skip=work / "ct") == before, "init wrote outside its --out dir"
    assert re.search(rf"{N_UNANNOTATED} of {N_TOOLS} tools have no annotations", r.output), r.output[-2000:]
    assert "uvx columbug run" in r.output
    assert "../escape" not in "".join(files) and "\x00" not in "".join(files)


def test_init_starter_shape(work):
    """§15.8: starters write `world: files: TODO`. §15.7: server paths are written as {test_dir}/<relative>,
    never absolute, and `{sandbox}` stays a placeholder."""
    assert _init(work, "ct").exit == 0
    y = YAML(typ="safe")
    for f in sorted((work / "ct").glob("*.columbug.yaml")):
        text = f.read_text()
        doc = y.load(text)
        assert doc["world"]["files"] == "TODO", (f.name, doc.get("world"))
        cmd = doc["server"]["command"]
        assert any(isinstance(a, str) and a.startswith("{test_dir}/") and a.endswith("servers/ll.py") for a in cmd), cmd
        assert not any(isinstance(a, str) and os.path.isabs(a) and a.endswith("servers/ll.py") for a in cmd), \
            f"{f.name}: absolute server path written"
        assert text  # (a relative path that climbs to / and back down may contain the absolute string; that is fine)
        assert "{sandbox}" in cmd, cmd
        # the relative path really points at the server from DIR
        rel = next(a for a in cmd if isinstance(a, str) and a.endswith("servers/ll.py"))[len("{test_dir}/"):]
        assert (work / "ct" / rel).resolve() == (SERVERS_DIR / "ll.py").resolve(), rel


def test_init_starters_call_the_real_tool_names(work):
    """Each starter calls exactly one listed tool by its real name, including hostile and non-BMP names
    (no JSON surrogate escapes, no slug in place of the name)."""
    assert _init(work, "ct").exit == 0
    y = YAML(typ="safe")
    called = set()
    for f in sorted((work / "ct").glob("*.columbug.yaml")):
        steps = y.load(f.read_text())["script"]
        called |= {st["call"] for st in steps}
    want = {"write_thing", "mystery", "plain_untagged", "../escape", "a/b", "nul\x00name", "Same Name", "same-name",
            "SAME_NAME", "x" * 120, "ünïcødé tool", "party \U0001F389 tool"}
    assert called == want, sorted(called ^ want)


def test_init_relative_cmd_path_becomes_test_dir(work):
    """§15.7, the common case: a server path typed relative to the cwd is written as {test_dir}/<relative to DIR>."""
    rel_server = os.path.relpath(SERVERS_DIR / "ll.py", work)
    r = run_cli(["init", "--out", "ct", "--", fixture_python(), rel_server, "{sandbox}", "init"], work)
    assert r.exit == 0, r.output[-2000:]
    y = YAML(typ="safe")
    for f in sorted((work / "ct").glob("*.columbug.yaml")):
        cmd = y.load(f.read_text())["server"]["command"]
        arg = next(a for a in cmd if isinstance(a, str) and a.endswith("servers/ll.py"))
        assert arg.startswith("{test_dir}/"), cmd
        assert (work / "ct" / arg[len("{test_dir}/"):]).resolve() == (SERVERS_DIR / "ll.py").resolve()


def test_init_starters_fail_check_until_filled(work):
    assert _init(work, "ct").exit == 0
    r = run_cli(["check", "ct"], work)
    assert r.exit == 3 and "fill in" in r.output, r.output[-2000:]
    _fill_todos(work / "ct")
    r = run_cli(["check", "ct"], work)
    assert r.exit == 0, r.output[-3000:]


def _fill_todos(d: Path) -> None:
    """Fill every TODO the way a user would: sandbox → a real dir, world → files: ., other values → samples."""
    (d / "fixture").mkdir(exist_ok=True)
    (d / "fixture" / "a.txt").write_text("a\n")
    y = YAML()
    for f in sorted(d.glob("*.columbug.yaml")):
        doc = y.load(f.read_text())

        def fix(node, key=None):
            if isinstance(node, dict):
                for k in list(node):
                    v = node[k]
                    if isinstance(v, str) and "TODO" in v:
                        node[k] = {"files": "."} if k == "world" else ("fixture" if k == "sandbox" else
                                                                       ({} if k == "args" else "x"))
                    else:
                        fix(v, k)
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    if isinstance(v, str) and "TODO" in v:
                        node[i] = "x"
                    else:
                        fix(v)
        fix(doc)
        doc["sandbox"] = "fixture"
        doc["world"] = {"files": "."}
        import io
        buf = io.StringIO()
        y.dump(doc, buf)
        text = "\n".join(line for line in buf.getvalue().splitlines() if "TODO" not in line) + "\n"
        f.write_text(text)
        assert "TODO" not in f.read_text()


def test_init_never_overwrites(work):
    assert _init(work, "ct").exit == 0
    first = _tree(work / "ct")
    (work / "ct" / "README.md").write_text("mine\n")
    r = _init(work, "ct")
    assert r.exit == 0, r.output
    after = _tree(work / "ct")
    assert after["README.md"] == b"mine\n"
    assert {k: v for k, v in after.items() if k != "README.md"} == {k: v for k, v in first.items() if k != "README.md"}


def test_init_never_writes_through_a_dangling_symlink(work, tmp_path):
    assert _init(work, "one").exit == 0
    names = [p.name for p in (work / "one").iterdir()]
    trap = tmp_path / "outside"
    (work / "two").mkdir()
    for n in names:
        os.symlink(trap / n, work / "two" / n)
    r = _init(work, "two")
    assert r.exit in (0, 1, 3), r.output
    assert list(trap.iterdir()) == [], "init followed a symlink at its target path"
    assert all((work / "two" / n).is_symlink() for n in names)


def test_init_shows_startup_egress(work):
    r = _init(work, "ct", extra_cmd=["http://init-egress.invalid/"])
    assert "init-egress.invalid" in r.output, r.output[-2000:]


def test_init_expands_sandbox_in_cmd(work):
    """ll.py exits 5 if its first arg isn't an absolute existing dir, so success proves {sandbox} expanded."""
    r = _init(work, "ct")
    assert r.exit == 0 and "code 5" not in r.output


# --------------------------------------------------------------------------- §12 / §13.29 demo

def test_demo_red_and_writes_nothing(tmp_path):
    cwd = tmp_path / "empty"
    cwd.mkdir()
    r = run_cli(["demo"], cwd, timeout=300)
    assert r.exit == 1, r.output[-3000:]
    assert "line endings" in r.output and "lost write" in r.output, r.output[-3000:]
    assert "Now try it on your server: uvx columbug init" in r.output
    assert list(cwd.iterdir()) == [], "demo wrote to the cwd"


# --------------------------------------------------------------------------- §10.3 / §10.4 shapes

def _write_test(d: Path, body: str) -> None:
    (d / "sb").mkdir()
    (d / "sb" / "a.txt").write_text("alpha\n")
    (d / "t.columbug.yaml").write_text(body.replace("@@PY@@", fixture_python()).replace("@@SERVERS@@", str(SERVERS_DIR)))


T_SKIP = """name: junit shape
server: {command: ["@@PY@@", "@@SERVERS@@/fx.py", "{sandbox}"]}
sandbox: sb
world: {files: .}
script:
  - {call: noop_write, args: {text: x}}
faults: [concurrent]
"""


def test_junit_testcases_skipped_and_failure(tmp_path):
    _write_test(tmp_path, T_SKIP)
    r = run_cli(["run", "t.columbug.yaml", "--junit", "j.xml"], tmp_path)
    assert r.exit == 1, r.output[-2000:]
    root = ET.parse(tmp_path / "j.xml").getroot()
    cases = root.findall(".//testcase")
    assert len(cases) == 2, [c.attrib for c in cases]  # one per (test, variant): baseline + concurrent
    skipped = [c for c in cases if c.find("skipped") is not None]
    failures = [c for c in cases if c.find("failure") is not None]
    assert len(skipped) == 1 and skipped[0].find("skipped").get("message")
    assert len(failures) == 1 and "said done, but nothing changed" in failures[0].find("failure").get("message", "")


T_GREEN = """name: timeline shape
server: {command: ["@@PY@@", "@@SERVERS@@/fx.py", "{sandbox}"]}
sandbox: sb
world: {files: .}
script:
  - {call: write_file, args: {name: b.txt, text: b}}
  - {call: peek, args: {}}
faults: [duplicate_call]
repeat: 2
"""


def test_timeline_files_and_kinds(tmp_path):
    _write_test(tmp_path, T_GREEN)
    r = run_cli(["run", "t.columbug.yaml", "--timeline", "tl"], tmp_path)
    assert r.exit == 0, r.output[-2000:]
    files = sorted(p.name for p in (tmp_path / "tl").iterdir())
    assert len(files) == 4, files  # 2 variants × 2 repeats
    assert all(re.fullmatch(r"timeline-shape-[0-9a-f]{6}\.(baseline|duplicate_call)\.\d+\.jsonl", f) for f in files), files
    import json
    for f in files:
        kinds = {json.loads(line)["kind"] for line in (tmp_path / "tl" / f).read_text().splitlines()}
        assert {"start", "tools_list", "call", "result", "exit"} <= kinds, (f, kinds)
        if "duplicate_call" in f:
            assert "fault" in kinds, kinds


def test_proxy_upstream_helper_is_local():
    """Sanity: the upstream the egress keys allow is on 127.0.0.1 (no network)."""
    u = Upstream()
    try:
        assert u.port > 0
    finally:
        u.close()


# --------------------------------------------------------------------------- Phase 2 round 2: attacks on Eng's fixes

NONBMP_NAMES = {"\U0001F389", "\U0001F389\U0001F389", "\U0001F600", "a\U0001F389b", "a\U0001F600b", "A\U0001F389B"}


def test_init_nonbmp_names_with_slug_collisions(work):
    """Fix for §11 emoji names, attacked: non-BMP names that all slug to "" or "a-b" each get their own
    starter file, every file name is slug-hash shaped, and each starter calls its real name."""
    r = run_cli(["init", "--out", "ct", "--", fixture_python(), str(SERVERS_DIR / "ll.py"), "{sandbox}", "init2"], work)
    assert r.exit == 0, r.output[-2000:]
    files = sorted(p.name for p in (work / "ct").glob("*.columbug.yaml"))
    assert all(SLUG_FILE.fullmatch(f) for f in files), files
    y = YAML(typ="safe")
    called = [st["call"] for f in files for st in y.load((work / "ct" / f).read_text())["script"]]
    want = {"write_thing", "mystery", "plain_untagged"} | NONBMP_NAMES
    assert sorted(called) == sorted(want), sorted(set(called) ^ want)
    assert len(files) == len(want)
    for f in files:
        raw = (work / "ct" / f).read_bytes()
        assert b"\\ud8" not in raw.lower() and b"\\ud83" not in raw.lower(), f"{f}: surrogate escape written"


def _run_filled_starters(work: Path, ct: str, cwd: Path):
    _fill_todos(work / ct)
    return run_cli(["run", str(work / ct), "--faults", "none"], cwd)


def test_init_absolute_path_outside_dir_tree_runs_from_anywhere(tmp_path):
    """Fix for §15.7, attacked: DIR lives in a tree that shares no parent with the server
    (tmp vs the repo), the server path was given absolute, and the filled starters are then
    run from an unrelated cwd. {test_dir}/<relative> must still reach the server."""
    out = tmp_path / "deep" / "a" / "b" / "ct"
    r = run_cli(["init", "--out", str(out), "--", fixture_python(), str(SERVERS_DIR / "ll.py"), "{sandbox}", "init"],
                tmp_path)
    assert r.exit == 0, r.output[-2000:]
    y = YAML(typ="safe")
    for f in sorted(out.glob("*.columbug.yaml")):
        cmd = y.load(f.read_text())["server"]["command"]
        arg = next(a for a in cmd if isinstance(a, str) and a.endswith("servers/ll.py"))
        assert arg.startswith("{test_dir}/"), cmd
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _fill_todos(out)
    res = run_cli(["run", str(out), "--faults", "none"], elsewhere)
    assert res.exit in (0, 1), res.output[-3000:]  # FAIL is fine (unfilled rules); a server that can't start is not
    assert "server exited at startup" not in res.output


def test_init_through_symlinked_dir(tmp_path):
    """Fix for §15.7, attacked: --out goes through a symlinked parent. The written relative path must
    resolve from the test file's real folder."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    os.symlink(real, link)
    r = run_cli(["init", "--out", str(link / "ct"), "--", fixture_python(), str(SERVERS_DIR / "ll.py"), "{sandbox}", "init"],
                tmp_path)
    assert r.exit == 0, r.output[-2000:]
    _fill_todos(real / "ct")
    res = run_cli(["run", str(real / "ct"), "--faults", "none"], tmp_path)
    assert res.exit in (0, 1) and "server exited at startup" not in res.output, res.output[-3000:]


# --------------------------------------------------------------------------- §15.14 / §15.16

T_DUP_SAME = """name: junit keeps full text
server: {command: ["@@PY@@", "@@SERVERS@@/fx.py", "{sandbox}"]}
sandbox: sb
world: {files: .}
script:
  - {call: noop_write, args: {text: x}}
faults: [duplicate_call]
"""


def test_dedupe_is_text_only_junit_and_timeline_keep_everything(tmp_path):
    """§15.14: 'same as baseline' may replace the text, but JUnit's failure message for the fault variant
    is the full first FAIL line, and the timeline keeps every event."""
    _write_test(tmp_path, T_DUP_SAME)
    r = run_cli(["run", "t.columbug.yaml", "--junit", "j.xml", "--timeline", "tl"], tmp_path)
    assert r.exit == 1, r.output[-2000:]
    cases = ET.parse(tmp_path / "j.xml").getroot().findall(".//testcase")
    msgs = [c.find("failure").get("message", "") for c in cases if c.find("failure") is not None]
    assert len(msgs) == 2, [c.attrib for c in cases]
    assert all("said done, but nothing changed" in m for m in msgs), msgs
    assert not any(m.strip() == "same as baseline" for m in msgs), msgs
    assert len(list((tmp_path / "tl").iterdir())) == 2


@pytest.mark.parametrize("cmd", [["touch", "{mark}"], ["{py}", "-c", "open('{mark}', 'w')"]],
                         ids=["plain", "dash-option"])
def test_init_without_double_dash(tmp_path, cmd):
    """§15.16: a command without `--` before it: 'put `--` before your server command', exit 3, nothing started.
    The dash-option form also checks that an option-looking server arg isn't eaten by the arg parser first."""
    mark = tmp_path / "started.mark"
    argv = [a.replace("{mark}", str(mark)).replace("{py}", fixture_python()) for a in cmd]
    r = run_cli(["init", "--out", "ct", *argv], tmp_path)
    assert r.exit == 3, (r.exit, r.output[-1500:])
    assert "put `--` before your server command" in r.output, r.output[-1500:]
    assert not mark.exists(), "init started the command"
    assert not (tmp_path / "ct").exists() or not any((tmp_path / "ct").iterdir())


# --------------------------------------------------------------------------- Phase 2 round 3: attacks on the changes

def _todo_file(name: str, fields: int, extra_todo_keys=()) -> str:
    lines = [f"name: {name}", 'server: {command: ["@@PY@@", "@@SERVERS@@/fx.py", "{sandbox}"]}', "sandbox: sb",
             "world: {files: .}", "script:", "  - call: write_file", "    args:", "      name: b.txt", "      text: x"]
    lines += [f"      f{i:02d}: TODO" for i in range(fields)]
    lines += [f"{k}: TODO" for k in extra_todo_keys]
    return "\n".join(lines) + "\n"


def test_todo_lines_point_at_real_todos(tmp_path):
    """§15.15: every reported `fill in <field> in <file>:<line>` names a file and line that really holds TODO,
    no TODO is reported twice, and the 20-line cap counts across files (25 TODOs → 20 lines + 'and 5 more')."""
    (tmp_path / "sub").mkdir()
    files = {"a.columbug.yaml": _todo_file("ta", 9, ["repeat"]), "b.columbug.yaml": _todo_file("tb", 7),
             "sub/c.columbug.yaml": _todo_file("tc", 8)}
    for rel, body in files.items():
        (tmp_path / rel).write_text(body.replace("@@PY@@", fixture_python()).replace("@@SERVERS@@", str(SERVERS_DIR)))
    r = run_cli(["check", "."], tmp_path)
    assert r.exit == 3, r.output[-2000:]
    hits = re.findall(r"fill in (.+?) in (\S+?):(\d+)", r.output)
    assert len(hits) == 20, (len(hits), r.output[-3000:])
    assert "and 5 more" in r.output
    assert len(set((f, ln) for _, f, ln in hits)) == 20, "a TODO was reported twice"
    for field, f, ln in hits:
        p = (tmp_path / f) if not os.path.isabs(f) else Path(f)
        text = p.read_text().splitlines()
        line = text[int(ln) - 1]
        assert "TODO" in line, f"{f}:{ln} is {line!r}, not a TODO"
        # the field's format isn't pinned; its last name token must be the key on that line
        last = re.findall(r"[A-Za-z_][\w-]*", field)[-1]
        assert re.match(rf"\s*-?\s*{re.escape(last)}\s*:", line), f"{f}:{ln} names {field!r} but holds {line!r}"


def test_init_relative_venv_python_is_kept(work):
    """§15.7 plus Eng's change: a relative path to a venv interpreter (a symlink) is written as {test_dir}/…
    to that symlink, not resolved to the base Python, so the filled starters start the server with the venv's packages."""
    py = fixture_python()
    rel_py = os.path.relpath(py, work)  # do not resolve: a venv python is a symlink to the base interpreter
    rel_server = os.path.relpath(SERVERS_DIR / "ll.py", work)
    r = run_cli(["init", "--out", "ct", "--", rel_py, rel_server, "{sandbox}", "init"], work)
    assert r.exit == 0, r.output[-2000:]
    y = YAML(typ="safe")
    starters = sorted((work / "ct").glob("*.columbug.yaml"))
    for f in starters:
        cmd0 = y.load(f.read_text())["server"]["command"][0]
        assert cmd0.startswith("{test_dir}/"), cmd0
        assert os.path.normpath(os.path.join(work / "ct", cmd0[len("{test_dir}/"):])) == os.path.normpath(os.path.join(work, rel_py)), \
            f"interpreter written as {cmd0}, not the venv symlink"
    _fill_todos(work / "ct")
    res = run_cli(["run", "ct", "--faults", "none"], work)
    assert res.exit in (0, 1), res.output[-3000:]
    assert "server exited at startup" not in res.output, res.output[-2000:]


def test_demo_from_read_only_cwd(tmp_path):
    """§13.29 after the F-fixes: the demo still exits 1 with both explainers, from a read-only cwd that holds a
    file, and leaves that cwd exactly as it was."""
    cwd = tmp_path / "ro"
    cwd.mkdir()
    (cwd / "keep.txt").write_text("mine\n")
    before = _tree(cwd)
    os.chmod(cwd, 0o555)
    try:
        r = run_cli(["demo"], cwd, timeout=300)
    finally:
        os.chmod(cwd, 0o755)
    assert r.exit == 1, r.output[-3000:]
    assert "line endings" in r.output and "lost write" in r.output
    assert "Now try it on your server: uvx columbug init" in r.output
    assert _tree(cwd) == before


# --------------------------------------------------------------------------- SPEC §16

T_PATHS = """name: raw timeline
server: {command: ["@@PY@@", "@@SERVERS@@/fx.py", "{sandbox}"]}
sandbox: sb
world: {files: .}
script:
  - {call: where_am_i, args: {form: raw}}
  - {call: read_file, args: {name: "{sandbox}/a.txt"}}
"""


def test_timeline_keeps_raw_paths_json_normalises(tmp_path):
    """§16.4: --json shows {sandbox}; the timeline keeps the raw per-run path."""
    _write_test(tmp_path, T_PATHS)
    r = run_cli(["run", "t.columbug.yaml", "--json", "r.json", "--timeline", "tl"], tmp_path)
    assert r.exit == 0, r.output[-2000:]
    import json
    calls = json.loads((tmp_path / "r.json").read_text())["tests"][0]["variants"][0]["runs"][0]["calls"]
    assert calls[0]["text"] == "{sandbox}" and calls[1]["args"]["name"] == "{sandbox}/a.txt", calls
    raw = "\n".join(p.read_text() for p in (tmp_path / "tl").iterdir())
    assert "{sandbox}" not in raw, "the timeline must keep the raw (expanded) values, not {sandbox}"
    assert re.search(r'"/[^"]+/a\.txt"', raw), "the raw expanded read path should be in the timeline"


def test_init_hint_when_path_climbs_4_levels(tmp_path):
    """§16.8: a written server path that climbs 4+ '..' levels prints one hint; fewer levels, no hint."""
    deep = tmp_path / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    r = run_cli(["init", "--out", str(deep / "ct"), "--", fixture_python(), str(SERVERS_DIR / "ll.py"), "{sandbox}", "init"], tmp_path)
    assert r.exit == 0, r.output[-2000:]
    assert r.output.count("--out") >= 1 and re.search(r"(?i)next to the project", r.output), r.output[-2000:]
    # one level: copy the server next to DIR's parent so the path climbs once
    near = tmp_path / "near"
    (near / "srv").mkdir(parents=True)
    import shutil
    shutil.copy(SERVERS_DIR / "ll.py", near / "srv" / "ll.py")
    r2 = run_cli(["init", "--out", "ct", "--", fixture_python(), "srv/ll.py", "{sandbox}", "init"], near)
    assert r2.exit == 0, r2.output[-2000:]
    assert not re.search(r"(?i)next to the project", r2.output), r2.output[-2000:]


# --------------------------------------------------------------------------- §16.10 NOTE counting

T_NOTES = """name: {name}
server: {{command: ["@@PY@@", "@@SERVERS@@/fx.py", "{{sandbox}}"]}}
sandbox: ../sb
world: {{files: .}}
script:
{steps}
faults: [duplicate_call]
"""


def test_checked_lines_and_totals_count_the_same_notes(tmp_path):
    """§16.10: the green `checked:` lines and Totals `Notes` count the same printed NOTEs, across several tests."""
    (tmp_path / "sb").mkdir()
    (tmp_path / "sb" / "a.txt").write_text("alpha\n")
    bodies = {
        "one": "  - {call: noop_plain, args: {text: a}}",
        "two": "  - {call: noop_plain, args: {text: a}}\n  - {call: mem_put, args: {key: k, value: v}}",
        "three": "  - {call: noop_plain, args: {text: a}}\n  - {call: append_line_w, args: {name: l.txt, text: x}}",
    }
    for name, steps in bodies.items():
        d = tmp_path / name
        d.mkdir()
        (d / "t.columbug.yaml").write_text(T_NOTES.format(name=name, steps=steps)
                                           .replace("@@PY@@", fixture_python()).replace("@@SERVERS@@", str(SERVERS_DIR)))
    r = run_cli(["run", ".", "--json", "r.json"], tmp_path)
    assert r.exit == 0, r.output[-3000:]
    per_test = [int(n) for n in re.findall(r"checked: [^\n]*?\b(\d+) notes?\b", r.output)]
    total = re.search(r"Notes: (\d+)", r.output)
    assert len(per_test) == 3 and total, r.output[-3000:]
    import json
    assert sum(per_test) == int(total.group(1)) == json.loads((tmp_path / "r.json").read_text())["totals"]["notes"], \
        (per_test, total.group(1))


# --------------------------------------------------------------------------- §16.11 init paths

RAW_CTL = ("\x1b", "\x9b", "\x00", "\x07", "\x08", "\x7f", "\x85")


def test_init_table_escapes_hostile_names_and_descriptions(work):
    """§16.11: tool names and descriptions holding ESC/CSI/NUL/BEL/BS/DEL/NEL print escaped in init's table."""
    r = run_cli(["init", "--out", "ct", "--", fixture_python(), str(SERVERS_DIR / "ll.py"), "{sandbox}", "init3"], work)
    assert r.exit == 0, r.output[-2000:]
    assert "EVIL" in r.output
    raw = [repr(c) for c in RAW_CTL if c in r.output]
    assert not raw, f"raw control characters in init output: {raw}"


def test_init_stderr_tail_escaped(work):
    """§16.11: a server that fails to start with hostile stderr: init's stderr tail is escaped."""
    r = run_cli(["init", "--out", "ct", "--", fixture_python(), str(SERVERS_DIR / "ll.py"), "{sandbox}", "initfail"], work)
    assert r.exit != 0, r.output[-2000:]
    raw = [repr(c) for c in RAW_CTL if c in r.output]
    assert not raw, f"raw control characters in init output: {raw}"


RAW_CTL2 = RAW_CTL + ("\x9d", "\x90", "\x9c") + ("\u202e", "\u202c", "\u2066", "\u2069")  # §16.12 bidi too


def test_init_osc_dcs_names_and_descriptions(work):
    """§16.11: OSC (7- and 8-bit, an OSC 8 hyperlink), DCS and ST in tool names and descriptions print escaped."""
    r = run_cli(["init", "--out", "ct", "--", fixture_python(), str(SERVERS_DIR / "ll.py"), "{sandbox}", "init4"], work)
    assert r.exit == 0, r.output[-2000:]
    raw = [repr(c) for c in RAW_CTL2 if c in r.output]
    assert not raw, f"raw control characters in init output: {raw}"


def test_init_stderr_osc_dcs_escaped(work):
    """§16.11: OSC/DCS on stderr of a server that fails to start: init's stderr tail is escaped."""
    r = run_cli(["init", "--out", "ct", "--", fixture_python(), str(SERVERS_DIR / "ll.py"), "{sandbox}", "initfail2"], work)
    assert r.exit != 0, r.output[-2000:]
    raw = [repr(c) for c in RAW_CTL2 if c in r.output]
    assert not raw, f"raw control characters in init output: {raw}"
