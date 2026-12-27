"""同種の個体の分類と、個体ごとの承認条件を分けて検査する。"""

import pytest
from test_workflow import DOMAIN, Fake, execute, node, rel, source

from core.model import contract_ids, matches_contract
from core.rules import partition, propose, validate_changes, validate_extraction
from providers.store import Memory


def pair(order="AB", held="", uncertain_rel=""):
    nodes, relationships, evidence = [], [], []
    for k in order:
        person = node("p" + k, "作業者", role="person", uncertain=k in held)
        event = node("v" + k, "移動", "Event", "action", "actual")
        actor = rel(event["id"], "ACTOR", person["id"])
        actor["uncertain"] = k in uncertain_rel
        for item in (person, event, actor):
            item["evidence"] = [k]
        nodes.extend([person, event])
        relationships.append(actor)
        evidence.append(dict(id=k, field="text", quote=f"作業者{k}が移動した。"))
    return dict(nodes=nodes, relationships=relationships, evidence=evidence)


DOC = source(text="作業者Aが移動した。作業者Bが移動した。")


class TwoPeople(Fake):
    def generate(self, *args):
        result = super().generate(*args)
        if args[0] == "Align":
            for choice in result.data["decisions"]:
                choice["reason"] = "判断:" + choice["local_id"]
        return result


@pytest.mark.parametrize("order", ["AB", "BA"])
@pytest.mark.parametrize(
    "held,uncertain_rel,expected", [("A", "A", "B"), ("A", "", "B"), ("", "", "AB"), ("AB", "", "")]
)
def test_independent_evidence(tmp_path, order, held, uncertain_rel, expected):
    db = Memory()
    state = execute(tmp_path, db, TwoPeople(pair(order, held, uncertain_rel)), DOC)
    assert state["attempts"] == {"Extract": 1, "Align": 1}
    facts = {o["body"]["local_id"]: o for o in state["approved"] if o["op"] == "FACT"}
    assert facts.keys() == {prefix + k for k in expected for prefix in "pv"}
    concepts = [o for o in state["approved"] if o["op"] == "CONCEPT"]
    assert len(concepts) == (2 if expected else 0)
    edges = db.data["edges"]
    assert len(edges) == 3 * len(expected)
    if not expected:
        assert not db.revision()
        return
    for prefix, kind in (("v", "Event"), ("p", "Entity")):
        (concept,) = [o for o in concepts if o["body"]["kind"] == kind]
        (anchor,) = [f for f in facts.values() if concept["deps"] == [f["id"]]]
        assert concept["reason"] == "判断:" + anchor["body"]["local_id"]
        assert concept["evidence"] == anchor["evidence"]
        links = [e for e in edges if e["op"] == "LINK" and e["b"] == concept["body"]["id"]]
        assert {e["a"] for e in links} == {facts[prefix + k]["body"]["id"] for k in expected}
    assert {(e["a"], e["b"]) for e in edges if e["op"] == "REL"} == {
        (facts["v" + k]["body"]["id"], facts["p" + k]["body"]["id"]) for k in expected
    }
    if held and not uncertain_rel:
        assert any(o["hold"] == "主体または状態の対象が保留" for o in state["held"])
    assert not db.commit(state["change_id"], state["approved"], 0)


@pytest.mark.parametrize("order", ["AB", "BA"])
def test_conflicting_definitions(tmp_path, order):
    class Conflict(TwoPeople):
        def generate(self, *args):
            result = super().generate(*args)
            if args[0] == "Align":
                for d in result.data["decisions"]:
                    if d["local_id"] == "vA":
                        d["definition"] = "所属先を変更すること。"
            return result

    db = Memory()
    state = execute(tmp_path, db, Conflict(pair(order)), DOC)
    assert state["attempts"]["Align"] == 3
    assert len(db.data["facts"]) == 4
    assert [c["kind"] for c in db.data["concepts"]] == ["Entity"]
    assert {i["item"]["local_id"] for i in state["held"]} == {"vA", "vB"}


def test_missing_state_target():
    data = pair()
    data["nodes"].append(node("s", "移動", "State", "condition", "actual") | {"evidence": ["A"]})
    data["relationships"].append(rel("s", "STATE_OF", "missing") | {"evidence": ["A"]})
    clean, issues = validate_extraction(data, DOC["fields"], DOMAIN)
    assert {n["id"] for n in clean["nodes"]} == {"pA", "pB", "vA", "vB"}
    assert len(issues) == 2 and any(i["reason"] == "状態の対象が不明" for i in issues)


def event_choices():
    return [
        dict(local_id="v" + k, action="new", candidate_id=None, reason="判断:" + k, definition="位置の変化")
        for k in "AB"
    ]


@pytest.mark.parametrize("second", ["same", "other", "new"])
def test_subclass_support_and_parent_conflict(second):
    choices = event_choices()
    parents = [dict(id=k, name=k, kind="Event", parents=[], aliases=[]) for k in ("P", "Q")]
    for d in choices:
        d.update(action="subclass", candidate_id="P")
    if second == "other":
        choices[1]["candidate_id"] = "Q"
    elif second == "new":
        choices[1].update(action="new", candidate_id=None)
    ops, issues = propose("s", pair(held="A"), choices, {"vA": parents, "vB": parents}, DOMAIN)
    errors = validate_changes(ops, Memory().snapshot() | {"concepts": parents}, "s", DOC["fields"], DOMAIN)
    assert not errors
    ready, held = partition(ops, errors, issues)
    if second != "same":
        assert all(o["op"] in ("FACT", "REL") for o in ready)
        assert {i["item"]["local_id"] for i in held if "不一致" in i["reason"]} == {"vA", "vB"}
        return
    event = next(o for o in ready if o["body"].get("local_id") == "vB")
    concept, parent, link = [o for o in ready if o["op"] not in ("FACT", "REL")]
    assert [o["op"] for o in (concept, parent, link)] == ["CONCEPT", "IS_A", "LINK"]
    assert parent["deps"] == [event["id"], concept["id"]]
    assert link["deps"] == [*parent["deps"], parent["id"]]
    assert all(
        o["reason"] == "判断:B" and o["evidence"] == event["evidence"] for o in (concept, parent, link)
    )


@pytest.mark.parametrize("version", [2, 3])
def test_fixed_approval_preserves_old_replay(version):
    assert matches_contract(dict(pipeline_version=version, **contract_ids(version)))
    choices = event_choices()
    if version == 2:
        for d in choices:
            del d["definition"]
            d["reason"] = "同じ旧形式の判断"
    data = pair(uncertain_rel="A")
    args = ("s", data, choices, {}, DOMAIN, version)
    old, issues = propose(*args)
    ready, _ = partition(old, {}, issues, version)
    assert not any(o["op"] == "LINK" for o in ready)
    new, issues = propose(*args, approval_version=4)
    ready, _ = partition(new, {}, issues)
    (link,) = [o for o in ready if o["op"] == "LINK"]
    assert link["evidence"] == [data["evidence"][1]]


def test_hold_cannot_supply_automatic_evidence():
    choices = event_choices()
    choices[0]["action"] = "hold"
    for held in ("", "B"):
        ops, issues = propose("s", pair(held=held), choices, {}, DOMAIN)
        ready, pending = partition(ops, {}, issues)
        assert any(o.get("hold") == "要確認: 判断:A" for o in pending)
        classified = [o for o in ready if o["op"] in ("CONCEPT", "LINK")]
        assert [o["reason"] for o in classified] == ([] if held else ["判断:B", "判断:B"])


def test_invalid_actor_relation_blocks_selected_evidence():
    ops, issues = propose("s", pair(held="A"), event_choices(), {}, DOMAIN)
    actor = next(o for o in ops if o["op"] == "REL" and o["evidence"][0]["id"] == "B")
    actor["body"]["b"] = "missing"
    errors = validate_changes(ops, Memory().snapshot(), "s", DOC["fields"], DOMAIN)
    assert errors.keys() == {actor["id"]}
    ready, held = partition(ops, errors, issues)
    assert [o["body"]["local_id"] for o in ready] == ["pB"]
    assert any(o.get("op") == "CONCEPT" and o["hold"] == "依存操作が保留" for o in held)


def test_wrong_kind_cannot_supply_subclass():
    choices = event_choices()
    for d in choices:
        d.update(action="subclass", candidate_id="P")
    candidates = {d["local_id"]: [dict(id="P", kind="Entity")] for d in choices}
    ops, issues = propose("s", pair(), choices, candidates, DOMAIN)
    assert all(o["op"] in ("FACT", "REL") for o in ops)
    assert {i["item"]["local_id"] for i in issues if i["reason"] == "候補の型が不一致"} == {"vA", "vB"}
