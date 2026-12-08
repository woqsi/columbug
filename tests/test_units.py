# MIT License. Copyright (c) 2026 Woq. See LICENSE.
import os
import sqlite3

import pytest

from columbug import rules
from columbug.explain import explain_bytes, explain_rows
from columbug.proxy import allowed
from columbug.report import cut_utf8
from columbug.world import (
    HASH_OVER,
    WorldView,
    apply_ignore,
    apply_mask,
    changed_paths,
    path_matches,
    snapshot_files,
    snapshot_sqlite,
    sqlite_skip,
    under,
)


@pytest.mark.parametrize("host,port,allow,ok", [
    ("example.com", 443, ["example.com"], True),
    ("EXAMPLE.com.", 443, ["example.com"], True),
    ("api.example.com", 443, ["*.example.com"], True),
    ("example.com", 443, ["*.example.com"], False),
    ("example.com", 443, ["example.com:80"], False),
    ("example.com", 80, ["example.com:80"], True),
    ("127.0.0.1", 8080, ["127.0.0.1"], True),
    ("127.0.0.2", 8080, ["127.0.0.1"], False),
    ("evil.com", 80, [], False),
    ("evil.com", 80, "any", True),
])
def test_allowlist(host, port, allow, ok):
    assert allowed(host, port, allow) is ok


def test_files_snapshot_edges(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"x")
    (tmp_path / "empty").mkdir()
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "m.pyc").write_bytes(b"c")
    os.symlink("a.txt", tmp_path / "link")
    (tmp_path / "big").write_bytes(b"0" * HASH_OVER)
    (tmp_path / "bigger").write_bytes(b"0" * (HASH_OVER + 1))
    for n in ("shop.db", "shop.db-wal", "shop.db-shm", "shop.db-journal"):
        (tmp_path / n).write_bytes(b"db")
    w = snapshot_files(tmp_path, ".", sqlite_skip(["shop.db"]))
    assert w["files/a.txt"] == b"x"
    assert w["files/empty/"] is None
    assert w["files/link"] == "symlink -> a.txt"
    assert isinstance(w["files/big"], bytes) and w["files/bigger"].startswith("sha256:")
    assert not any("pycache" in k or "shop.db" in k for k in w)


def test_sqlite_multiset_and_order(tmp_path):
    db = tmp_path / "s.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (a, b)")
    con.executemany("INSERT INTO t VALUES (?, ?)", [(1, "x"), (2, b"\x00"), (1, "x"), (float("nan"), None), (2**62, "big")])
    con.commit()
    w1 = snapshot_sqlite(tmp_path, "s.db")
    con.execute("DELETE FROM t")
    con.executemany("INSERT INTO t VALUES (?, ?)", [(2**62, "big"), (1, "x"), (float("nan"), None), (1, "x"), (2, b"\x00")])
    con.commit()
    con.close()
    w2 = snapshot_sqlite(tmp_path, "s.db")
    assert not changed_paths(w1, w2)
    assert len(w1["sqlite/s.db/t"]) == 5
    assert "CREATE TABLE" in w1["sqlite/s.db/@schema/t"]
    assert snapshot_sqlite(tmp_path, "missing.db") == {"sqlite/missing.db": None}
    (tmp_path / "bad.db").write_bytes(b"not a database at all, really" * 10)
    assert "_error" in snapshot_sqlite(tmp_path, "bad.db")["sqlite/bad.db"]


def test_globs_ignore_mask():
    w = {"files/a/b.log": b"1", "files/a/c.txt": b"2", "files/x.log": b"3",
         "sqlite/s.db/orders": ((("id", 1), ("created_at", "t1")), (("id", 2), ("created_at", "t2")))}
    assert path_matches("files/**/*.log", "files/a/b.log") and path_matches("files/**/*.log", "files/x.log")
    assert set(apply_ignore(w, ["files/**/*.log"])) == {"files/a/c.txt", "sqlite/s.db/orders"}
    m = apply_mask(w, ["sqlite/s.db/orders/*/created_at"])
    assert all(dict(r)["created_at"] == "<masked>" for r in m["sqlite/s.db/orders"])
    assert under("files/menu.txt", "files/menu.txt") and not under("files/menu.txt", "files/menu")


def test_views_are_read_only():
    v = WorldView({"files/a": b"x", "sqlite/s.db/t": ((("id", 1),),), "sqlite/s.db/@schema/t": "CREATE", "hook/k": [1, {"z": 2}]})
    assert v.files["a"] == b"x" and v.sqlite["s.db"]["t"][0]["id"] == 1 and v.hook["k"][1]["z"] == 2
    assert {"id": 1} in v.sqlite["s.db"]["t"]
    with pytest.raises(TypeError):
        v.files["a"] = b"y"
    with pytest.raises(AttributeError):
        v.files = {}


def test_explainers():
    assert explain_bytes(b"a\r\nb\r\n", b"a\nb\n") == ["line endings changed CRLF→LF on lines 1–2"]
    out = explain_bytes(b"Tea 3.00\nCaf\xe9\n", b"Tea 3.50\nCaf\xef\xbf\xbd\n")
    assert out[0].startswith("bytes that were not valid UTF-8 were replaced (U+FFFD) on line 2")
    assert out[1].startswith("first other difference at line 1")
    rows_a = ((("id", 1), ("v", "a")), (("id", 2), ("v", "b")))
    rows_b = ((("id", 1), ("v", "A")), (("id", 3), ("v", "c")))
    lines = explain_rows(rows_a, rows_b)
    assert lines[0] == "1 row added, 1 removed, 1 changed"
    assert any(x.strip().startswith("added:") for x in lines) and any(x.strip().startswith("changed:") for x in lines)


def test_rule_limits(monkeypatch):
    monkeypatch.setattr(rules, "RULE_TIMEOUT_S", 0.5)
    ok, msg = rules.evaluate("sum(range(10**18)) > 0", None, None, ())
    assert not ok and "rule errored" in msg
    ok, msg = rules.evaluate("after.files.update({}) is None", WorldView({}), WorldView({}), ())
    assert not ok and msg.startswith("rule errored")
    assert rules.static_check("all(x for x in after.files)") is None
    assert "unknown name open." in rules.static_check("open('x')")
    assert rules.static_check("json.loads(after.files['a'])['k'] == 1") is None


def test_cut_utf8():
    s = "é" * 2000
    c = cut_utf8(s, 2047)
    assert len(c.encode()) <= 2047 and c == "é" * 1023


def test_reencode_and_window_explainers():
    lat = "Menu\nCafé 3.00\nCrème brûlée 4.00\n"
    assert explain_bytes(lat.encode("latin-1"), lat.encode("utf-8")) == ["re-encoded Latin-1 → UTF-8 (content otherwise equal)"]
    cp = "Quote “x”\n"
    assert explain_bytes(cp.encode("cp1252"), cp.encode("utf-8")) == ["re-encoded cp1252 → UTF-8 (content otherwise equal)"]
    out = explain_bytes(lat.encode("latin-1"), lat.replace("3.00", "3.50").encode("utf-8"))
    assert out[0] == "was not valid UTF-8 before and is valid UTF-8 now (the text was re-encoded)"
    assert out[1].startswith("first other difference at line 2, column 8: 'Café 3.00\\n'")
    assert "b'" not in " ".join(out)  # str reprs only, never the whole file as bytes
    a = ("x" * 90 + "old fact\n").encode()
    line = explain_bytes(a, a.replace(b"old", b"new"))[0]
    assert line.startswith("first other difference at line 1, column 91: …'") and "old fact" in line and "new fact" in line


def test_one_line_escapes_every_line_break():
    """k26: every Unicode line break is escaped, and the cut never splits an escape."""
    from columbug.report import one_line

    s = "a\nb\r\nc\rd\ve\ff\u0085g\u2028h\u2029i\x1cj"
    out = one_line(s)
    assert out == "a\\nb\\r\\nc\\rd\\ve\\ff\\u0085g\\u2028h\\u2029i\\x1cj"
    assert not any(ch in out for ch in "\n\r\v\f\x1c\u0085\u2028\u2029")
    cut = one_line("x" * 297 + "\u2028tail", 300)
    assert cut == "x" * 297 + "…"  # the 6-character escape didn't fit, so it isn't half-printed
    assert one_line("é" * 200, 300).endswith("…") and len(one_line("é" * 200, 300)[:-1].encode()) <= 300
