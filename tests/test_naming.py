"""固定応答で命名後の経路を検証する。モデルがその名称を選ぶかは別の評価。"""

import json

import pytest
from test_granularity import event, graph
from test_workflow import Fake, node, rel, source

from core.audit import audit
from core.batch import batch
from core.files import read
from core.model import BASE, PIPELINE_VERSION, contract, contract_ids, matches_contract
from core.quality import Questions, evaluate_run
from core.search import search
from providers.llm import Replay, Stop
from providers.store import Memory


def test_only_extraction_naming_changes():
    assert PIPELINE_VERSION == 6
    assert contract_ids(5) == dict(
        prompt_version="f23a27bda23c172dc26ed33c", schemas="b7d2fd3143d803b7059d0eea"
    )
    old_models, old = contract(5)
    models, current = contract(6)
    assert old_models == models and old["Align"] == current["Align"]
    assert contract_ids(6) == dict(
        prompt_version="51f965f0e9e9023dd7a08404", schemas=contract_ids(5)["schemas"]
    )
    before, after = old["Extract"].split("surfaceは引用内の表記、labelは時制や個体番号を除く短い日本語名。")
    assert current["Extract"].startswith(before + "surfaceは引用内の表記。")
    assert current["Extract"].endswith("別の出来事は統合しない。" + after)
    assert matches_contract(dict(pipeline_version=5, **contract_ids(5)))
    assert not matches_contract(dict(pipeline_version=6, **contract_ids(5)))


@pytest.mark.parametrize("reverse", [False, True])
def test_shared_name_preserves_each_occurrence(tmp_path, reverse):
    examples = [
        ("detail", "夜間に二段階で冷やした。", "冷やした", "actual"),
        ("general", "冷却した。", "冷却", "actual"),
        ("negative", "冷却しなかった。", "冷却", "negated"),
    ]
    if reverse:
        examples[:2] = examples[1::-1]
    docs = {sid: source(sid, text) for sid, text, _, _ in examples}

    class Cooling(Fake):
        def generate(self, task, instructions, payload, schema):
            if task == "Extract":
                text = payload["fields"]["text"]
                _, _, surface, status = next(e for e in examples if e[1] == text)
                item = event("v", "冷却", status, "action") | {"surface": surface}
                self.data = graph(text, [item], [])
            return super().generate(task, instructions, payload, schema)

    db = Memory()
    batch(tmp_path, docs, BASE, Cooling(), db, limit=1)
    batch(tmp_path, docs, BASE, Cooling(), db)
    (concept,) = db.data["concepts"]
    assert "夜間" not in concept["definition"]
    assert [e["decision"] for e in db.data["edges"]] == ["new", "reuse", "reuse"]
    assert len({f["id"] for f in db.data["facts"]}) == 3
    detail = next(f for f in db.data["facts"] if f["source"] == "detail")
    assert detail["surface"] == "冷やした"
    assert json.loads(detail["evidence"])[0]["quote"] == docs["detail"]["fields"]["text"]
    axes = {"動作": "action"}
    assert set(search(db, axes, {"動作": "冷却"}, statuses={"動作": ["actual"]})) == {"general", "detail"}
    assert not search(db, axes, {"動作": "二段階"})
    assert not audit(tmp_path, db)["errors"]

    replay = Memory()
    dest = tmp_path / "replay"
    batch(dest, docs, BASE, Replay(tmp_path), replay, mode="replay")
    assert not audit(dest, replay, tmp_path)["errors"]


def test_classification_without_a_matching_search_term(tmp_path):
    # 同義の別表現で新設されても、定義や引用は検索語に加わらない。
    data = graph("冷却した。", [event("v", "冷やす", role="action") | {"surface": "冷却"}], [])
    db = Memory()
    batch(tmp_path, {"s": source("s", "冷却した。")}, BASE, Fake(data), db)
    questions = Questions(targets=["s"], queries={"q": dict(terms={"action": "冷却"}, positives=["s"])})
    result = evaluate_run(tmp_path, questions)
    assert result["counts"]["classified"] == 1
    assert result["queries"]["q"]["missed"] == ["s"]
    assert search(db, {"動作": "action"}, {"動作": "冷やす"})


def test_distinct_instruments_and_same_named_individuals(tmp_path):
    text = "温度計Aと温度計Bで測定し、湿度計で再測定した。"
    items = [
        node(k, name, role="other") | {"surface": surface}
        for k, name, surface in [
            ("a", "温度計", "温度計A"),
            ("b", "温度計", "温度計B"),
            ("c", "湿度計", "湿度計"),
        ]
    ]
    items += [event("x", "測定", role="action"), event("y", "測定", role="action") | {"surface": "再測定"}]
    edges = [rel("x", "USES", "a"), rel("x", "USES", "b"), rel("y", "USES", "c")]
    config = {**BASE, "relations": {**BASE["relations"], "USES": ["Event", "Entity"]}}
    db = Memory()
    batch(tmp_path, {"s": source("s", text)}, config, Fake(graph(text, items, edges)), db)
    ids = {f["id"]: f["local_id"] for f in db.data["facts"]}
    links = {ids[e["a"]]: e["b"] for e in db.data["edges"] if e["op"] == "LINK"}
    assert links["a"] == links["b"] != links["c"]
    assert links["x"] == links["y"]
    assert {(ids[e["a"]], ids[e["b"]]) for e in db.data["edges"] if e["op"] == "REL"} == {
        ("x", "a"),
        ("x", "b"),
        ("y", "c"),
    }


@pytest.mark.parametrize("action", ["new", "alias", "new_parent"])
def test_partial_candidate_does_not_imply_search_hit(tmp_path, action):
    # 同じ部分一致候補でも、別種の新設と、別名・上位提案の保留では未取得の理由が異なる。
    labels = {"new": "運転免許停止", "alias": "停止する", "new_parent": "停止"}
    first = {"new": "運転", "alias": "停止", "new_parent": "緊急停止"}[action]
    docs = {"first": source("first", first), "next": source("next", labels[action])}

    class Decisions(Fake):
        def generate(self, task, instructions, payload, schema):
            text = payload["fields"]["text"]
            if task == "Extract":
                self.data = graph(text, [event("v", text, role="action")], [])
            result = super().generate(task, instructions, payload, schema)
            if task == "Align" and text != first:
                decision = result.data["decisions"][0]
                decision["action"] = action
                if action == "new":
                    decision.update(candidate_id=None, definition="一定期間、免許の効力を止めること。")
            return result

    db = Memory()
    batch(tmp_path, docs, BASE, Decisions(), db)
    assert not read(tmp_path / "cases/first.json")["candidates"]["v"]
    case = read(tmp_path / "cases/next.json")
    assert case["candidates"]["v"][0]["match"] == "partial"
    term = first if action == "new" else labels[action]
    questions = Questions(targets=["next"], queries={"q": dict(terms={"action": term})})
    result = evaluate_run(tmp_path, questions)
    item = result["cases"]["next"]["items"]["v"]
    assert not result["queries"]["q"]["hits"]
    if action == "new":
        assert item["state"] == "classified" and not case["held"]
        assert len(db.data["concepts"]) == 2
    elif action == "alias":
        assert item["link_held"] and any(o.get("op") == "ALIAS" for o in case["held"])
    else:
        assert item["state"] == "fact_only" and not item["link_held"]
        assert case["held"][0]["category"] == "new_parent"


def test_v5_replay_resume_and_version_boundary(tmp_path, monkeypatch):
    docs = {key: source(key, "凍結した。") for key in ("one", "two")}
    data = graph("凍結した。", [event("v", "凍結", "completed", "action")], [])
    src, dest = tmp_path / "original", tmp_path / "copy"
    original = Memory()
    with monkeypatch.context() as patch:
        patch.setattr("providers.llm.PIPELINE_VERSION", 5)
        batch(src, docs, BASE, Fake(data), original)
    with pytest.raises(Stop, match="version_or_provider_changed"):
        batch(src, docs, BASE, Fake(data), original)
    db = Memory()
    batch(dest, docs, BASE, Replay(src), db, limit=1, mode="replay")
    batch(dest, docs, BASE, Replay(src), db, mode="replay")
    assert read(dest / "settings.json")["pipeline_version"] == 5
    assert not audit(dest, db, src)["errors"]
    assert evaluate_run(dest)["counts"]["classified"] == 2
