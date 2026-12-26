import pytest
from test_workflow import DOMAIN, TEXT, Fake, execute, fixture, rel, source

from core.batch import batch
from core.files import lines, read, write
from core.report import report
from core.review import decide, pending
from core.rules import validate_changes
from core.search import search
from domains.hiyari.input import adapt, manifest, parse
from providers.llm import Stop
from providers.store import Memory


def test_manifest(tmp_path):
    ids = manifest()
    assert len(ids) == 31 and ids[:2] == ["0263", "0220"] and ids[-1] == "0326"
    for bad in [["0001", "0001"], ["123"], [1234], ["０００１"]]:
        write(tmp_path / "manifest.json", dict(expected_count=len(bad), ids=bad))
        with pytest.raises(ValueError):
            manifest(tmp_path / "manifest.json")


def test_input():
    def page(body):
        return (
            '<meta charset="utf-8"><div id="hiyari_wrapper"><div id="title_hirari">題</div>'
            '<div id="clear_box_left"><img alt="業種"><p>不可</p>'
            + body
            + '<img alt="原因"><p>不可</p></div></div>'
        ).encode()

    assert parse(page('<img alt="ヒヤリ・ハットの状況"><p>文章</p>')) == ("題", "文章")
    assert parse(page("")) == ("題", None)
    with pytest.raises(ValueError):
        parse(page('<img alt="状況">'))
    with pytest.raises(ValueError):
        parse(b"<html></html>")
    row = dict(id="0000", title="題", situation="状況", url="url", retrieved_at="time")
    assert adapt(row)["fields"] == {"title": "題", "situation": "状況"}
    assert adapt(row, True)["fields"] == {"title": "題"}


def test_cycle():
    snap = Memory().snapshot()
    snap["concepts"] = [
        dict(id=k, name=k, kind="Entity", parents=p, aliases=[])
        for k, p in (("a", []), ("b", ["a"]), ("c", ["b"]))
    ]

    def check(a, b):
        return validate_changes(
            [dict(id="x", source="x", op="IS_A", body=dict(a=a, b=b), evidence=fixture()["evidence"])],
            snap,
            "x",
            {"text": TEXT},
            DOMAIN,
        )

    assert check("a", "c") and check("a", "a") and check("z", "b") and not check("c", "a")


def test_bad_relations(tmp_path):
    data = fixture()
    data["relationships"] += [rel("E1", "UNKNOWN", "E2"), rel("E2", "ACTOR", "V"), rel("V", "ACTOR", "ZZ")]
    db = Memory()
    state = execute(tmp_path, db, Fake(data))
    assert state["attempts"]["Extract"] == 3 and len(state["held"]) == 3
    assert [r["type"] for r in db.data["edges"] if r["op"] == "REL"] == ["PARTICIPANT", "PARTICIPANT"]


def test_invalid_candidate_retry(tmp_path):
    class Bad(Fake):
        def generate(self, *args):
            answer = super().generate(*args)
            if len(self.calls) == 2:
                answer.data["decisions"][0]["candidate_id"] = "ghost"
            if len(self.calls) == 3:
                assert args[2]["corrections"]
            return answer

    result = execute(tmp_path, Memory(), Bad())
    assert result["result"] == "complete" and result["attempts"] == {"Extract": 1, "Align": 2}


def test_review(tmp_path):
    db = Memory()
    batch(tmp_path, {"s": source("s")}, DOMAIN, Fake(hold=True), db)
    parent, child = list(pending(tmp_path))
    with pytest.raises(Stop, match="dependencies"):
        decide(tmp_path, db, child["id"], "approve")
    decide(tmp_path, db, parent["id"], "hold")
    decide(tmp_path, db, parent["id"], "approve")
    decide(tmp_path, db, child["id"], "approve")
    assert not list(pending(tmp_path))
    assert len(db.data["concepts"]) == 3
    assert db.data["edges"][-1]["approval"] == "human"


def test_stale_review(tmp_path):
    db = Memory()
    batch(tmp_path, {"s": source("s"), "s2": source("s2")}, DOMAIN, Fake(hold=True), db, limit=1)
    parent, child = list(pending(tmp_path))
    batch(tmp_path, {"s": source("s"), "s2": source("s2")}, DOMAIN, Fake(), db)
    with pytest.raises(Stop, match="stale_review"):
        decide(tmp_path, db, parent["id"], "approve")
    decide(tmp_path, db, parent["id"], "reject")
    assert len(list(pending(tmp_path))) == 1


def test_reorg(tmp_path):
    class Reorg(Fake):
        def generate(self, *args):
            res = super().generate(*args)
            if args[0] == "Align":
                res.data["decisions"][0]["action"] = "merge"
            return res

    db = Memory()
    batch(tmp_path, {"s": source("s")}, DOMAIN, Reorg(), db)
    p = next(pending(tmp_path))
    assert p["proposal"]["category"] == "merge"
    with pytest.raises(Stop, match="manual_revision"):
        decide(tmp_path, db, p["id"], "approve")


def test_batch(tmp_path):
    docs = {"a": source("a"), "b": source("b"), "c": None}
    db = Memory()
    p = Fake()
    batch(tmp_path, docs, DOMAIN, p, db, limit=1)
    batch(tmp_path, docs, DOMAIN, p, db)
    assert read(tmp_path / "first-two.json")["retrieved_from_first"]
    stats = report(tmp_path, db.snapshot())
    assert stats["cases"]["failed"] == 1 and stats["cases"]["complete"] == 2 and len(p.calls) == 4
    assert "台車" in (tmp_path / "TBox.md").read_text()
    with pytest.raises(Stop, match="version"):
        batch(tmp_path, docs | {"a": source("a", "changed")}, DOMAIN, p, db)


def test_candidate_refresh(tmp_path):
    db = Memory()
    with pytest.raises(Stop):
        execute(tmp_path, db, Fake(fail="Align"))
    execute(tmp_path / "b", db, Fake(), source("other"))
    p = Fake()
    out = execute(tmp_path, db, p)
    assert out["candidates"]["E1"] and p.calls == ["Align"]


def test_search(tmp_path):
    db = Memory()
    execute(tmp_path, db, Fake())
    axes = {"機器": "equipment", "人": "person"}
    assert search(db, axes, {"機器": "台車", "人": "作業者"})
    assert not search(db, axes, {"人": "台車"})
    c = next(c for c in db.data["concepts"] if c["name"] == "台車")
    c["parents"] = ["P"]
    db.data["concepts"].extend(
        [
            dict(id="P", name="親", terms=["親"], parents=[]),
            dict(id="S", name="兄弟", terms=["兄弟"], parents=["P"]),
        ]
    )
    assert search(db, axes, {"機器": "親"}) and not search(db, axes, {"機器": "兄弟"})


def test_cache(tmp_path):
    p = Fake()
    execute(tmp_path, Memory(), p)
    db = Memory()
    root = tmp_path / "fresh"
    import shutil

    shutil.copytree(tmp_path / "responses", root / "responses")
    execute(root, db, p)
    assert len(p.calls) == 2 and all(r["mode"] == "cache" for r in lines(root / "calls.jsonl"))


def test_audit(tmp_path):
    from core.audit import audit

    db = Memory()
    batch(tmp_path, {"s": source("s")}, DOMAIN, Fake(hold=True), db)
    for item in list(pending(tmp_path)):
        decide(tmp_path, db, item["id"], "approve")
    assert not audit(tmp_path, db)["errors"]
    db.data["concepts"][0]["name"] = "untracked edit"
    assert audit(tmp_path, db)["errors"][0]["kind"] == "payload"


def test_held_actor_and_recheck(tmp_path):
    from core.audit import audit
    from core.recheck import recheck

    fixture_data = fixture()
    fixture_data["nodes"][0]["uncertain"] = True
    fixture_data["relationships"] = [rel("V", "ACTOR", "E1")]
    src = tmp_path / "old"
    dest = tmp_path / "checked"
    docs = {"a": source("a"), "b": source("b")}
    old = Memory()
    p = Fake(fixture_data)
    batch(src, docs, DOMAIN, p, old, version=1)
    assert len(audit(src, old)["warnings"]) == 2
    new = Memory()
    recheck(src, dest, new)
    recheck(src, dest, new)
    assert new.revision() == 2
    assert not audit(dest, new)["warnings"] and not audit(dest, new)["errors"]
    assert all(f["kind"] == "Entity" for f in new.snapshot()["facts"])
    assert len(p.calls) == 4
    fresh = Memory()
    batch(tmp_path / "new", docs, DOMAIN, Fake(fixture_data), fresh)
    assert fresh.snapshot() == new.snapshot()
