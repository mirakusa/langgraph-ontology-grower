import shutil

import pytest
from test_workflow import DEFINITIONS, DOMAIN, TEXT, Fake, execute, fixture, rel, source

from core.batch import batch
from core.files import lines, read, write
from core.model import PIPELINE_VERSION, contract, contract_ids, uid
from core.report import report
from core.review import decide, pending
from core.rules import validate_changes
from core.search import search
from domains.hiyari.input import adapt, manifest, parse
from providers.llm import Replay, Stop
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


def test_subclass_requires_own_definition_and_reuse_cannot_replace(tmp_path):
    class Child(Fake):
        def generate(self, *args):
            result = super().generate(*args)
            if args[0] == "Align":
                child, reused, _ = result.data["decisions"]
                child.update(action="subclass", reason="原動機を備えた下位種")
                if len(self.calls) == 2:
                    reused["definition"] = "今回の記述だけを使った再定義"
                else:
                    assert {e["item"]["local_id"] for e in args[2]["corrections"]} == {"E1", "E2"}
                    child["definition"] = "動力で走行する台車。"
            return result

    db = Memory()
    execute(tmp_path, db, Fake())
    data = fixture()
    data["nodes"][0].update(label="電動台車", surface="電動台車")
    text = "電動" + TEXT
    data["evidence"][0]["quote"] = text
    state = execute(tmp_path, db, Child(data), source("second", text))
    assert state["result"] == "complete" and state["attempts"]["Align"] == 2
    concepts = {c["name"]: c for c in db.data["concepts"]}
    assert concepts["電動台車"]["parents"] == [concepts["台車"]["id"]]
    assert concepts["電動台車"]["definition"] == "動力で走行する台車。"
    assert all(concepts[k]["definition"] == v for k, v in DEFINITIONS.items())


def test_recheck_preserves_definition_contract(tmp_path):
    from core.recheck import recheck

    src, dest = tmp_path / "original", tmp_path / "checked"
    docs = {k: source(k) for k in ("a", "b")}
    batch(src, docs, DOMAIN, Fake(), Memory())
    recheck(src, dest, Memory())
    assert read(dest / "settings.json")["pipeline_version"] == PIPELINE_VERSION
    assert read(dest / "snapshot.json") == read(src / "snapshot.json")
    write(src / "settings.json", {**read(src / "settings.json"), "pipeline_version": 2})
    with pytest.raises(Stop, match="replay_contract_mismatch"):
        Replay(src)
    with pytest.raises(Stop, match="recheck_contract_mismatch"):
        recheck(src, tmp_path / "mixed", Memory())
    assert not (tmp_path / "mixed").exists()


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
                res.data["decisions"][0]["definition"] = None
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


def legacy_responses(root, docs, extraction):
    # 版1の合成応答を当時のキーで用意。2件目は確定した作業者と接触だけが候補。
    models, prompts = contract(1)
    ids = contract_ids(1)
    assert ids == dict(prompt_version="9d999cbd1ff9ca92e2ab9dc7", schemas="185a8501e8c0e2c6ee53f1d8")
    write(root / "settings.json", dict(llm=Fake.config, pipeline_version=1, **ids))
    candidates = {n["id"]: [] for n in extraction["nodes"]}
    for sid, doc in docs.items():
        payload = dict(fields=doc["fields"], policy=DOMAIN, corrections=[])
        for task in ("Extract", "Align"):
            if task == "Extract":
                data = extraction
            else:
                payload.update(extraction=extraction, candidates=candidates)
                data = dict(
                    decisions=[
                        dict(
                            local_id=k,
                            action="reuse" if cs else "new",
                            candidate_id=cs[0]["id"] if cs else None,
                            reason="旧形式の理由",
                        )
                        for k, cs in candidates.items()
                    ]
                )
            key = uid(Fake.config, sid, task, payload, prompts[task], models[task].model_json_schema(), 1)
            write(root / "responses" / f"{key}.json", dict(key=key, data=data))
        for n in extraction["nodes"]:
            if not n["uncertain"]:
                candidates[n["id"]] = [
                    dict(
                        id="C" + uid(n["kind"], n["label"]),
                        name=n["label"],
                        kind=n["kind"],
                        definition="旧形式の理由",
                        aliases=[],
                        parents=[],
                        children=[],
                        match="normalized",
                    )
                ]
    return Replay(root)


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
    p = legacy_responses(tmp_path / "saved", docs, fixture_data)
    batch(src, docs, DOMAIN, p, old)
    assert all(c["mode"] == "replay" for c in lines(src / "calls.jsonl"))
    report(src, old.snapshot())
    assert "| — | 旧形式の理由 |" in (src / "TBox.md").read_text()
    live = Fake(fixture_data)
    with pytest.raises(Stop, match="version_or_provider_changed"):
        batch(src, docs, DOMAIN, live, old)
    assert not live.calls
    assert len(audit(src, old)["warnings"]) == 2
    new = Memory()
    recheck(src, dest, new)
    recheck(src, dest, new)
    assert new.revision() == 2
    assert not audit(dest, new)["warnings"] and not audit(dest, new)["errors"]
    assert all(f["kind"] == "Entity" for f in new.snapshot()["facts"])
    fresh = Memory()
    shutil.copytree(tmp_path / "saved/responses", tmp_path / "new/responses")
    batch(tmp_path / "new", docs, DOMAIN, live, fresh)
    assert len(live.calls) == 4
    assert fresh.snapshot()["facts"] == new.snapshot()["facts"]
    assert [c["id"] for c in fresh.data["concepts"]] == [c["id"] for c in new.data["concepts"]]
    assert [e["op_id"] for e in fresh.data["edges"]] == [e["op_id"] for e in new.data["edges"]]
