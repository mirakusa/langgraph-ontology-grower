"""主体を補わずに残せる記述と、帰属や発生状態を確定できない記述。"""

import pytest
from test_bird import BIRD, documents, extraction
from test_workflow import DOMAIN, Fake, node, rel, source

from core.audit import audit
from core.batch import batch
from core.files import read
from core.model import OCCURRED, contract_ids, domain
from core.quality import Questions, evaluate_run
from core.rules import partition, propose, validate_extraction
from core.search import search
from domains.hiyari.evaluate import evaluate
from providers.store import Memory


def graph(text, nodes, edges):
    return dict(nodes=nodes, relationships=edges, evidence=[dict(id="Q", field="text", quote=text)])


def run(tmp_path, data, doc, config=DOMAIN):
    db = Memory()
    sid = doc["source_id"]
    batch(tmp_path, {sid: doc}, config, Fake(data), db)
    case = read(tmp_path / "cases" / f"{sid}.json")
    result = audit(tmp_path, db)
    assert not result["errors"] and not result["warnings"]
    return db, case


def event(key, name, status="actual", role="work"):
    return node(key, name, "Event", role, status)


def test_use_and_purpose_without_operator(tmp_path):
    text = "箱を運搬するために台車を使用した。"
    data = graph(
        text,
        [
            node("c", "台車"),
            node("b", "箱", role="material"),
            event("u", "使用", role="action"),
            event("w", "運搬", "intended"),
        ],
        [rel("u", "USES", "c"), rel("u", "PURPOSE", "w"), rel("w", "OBJECT", "b")],
    )
    db, case = run(tmp_path, data, source(text=text))
    assert not case["held"]
    assert {f["label"]: f["status"] for f in db.data["facts"]} == {
        "台車": None,
        "箱": None,
        "使用": "actual",
        "運搬": "intended",
    }
    assert {e["type"] for e in db.data["edges"] if e["op"] == "REL"} == {"USES", "PURPOSE", "OBJECT"}
    assert search(db, DOMAIN["axes"], {"作業": "運搬", "機器": "台車"})
    assert not search(db, DOMAIN["axes"], {"作業": "運搬"}, statuses={"作業": OCCURRED})


def test_place_facility_and_explicit_roles(tmp_path):
    text = "工場で台車が箱を運搬し、防火扉を通過した。"
    edges = [
        rel("w", "LOCATION", "p"),
        rel("w", "ACTOR", "c"),
        rel("w", "OBJECT", "b"),
        rel("m", "ACTOR", "c"),
        rel("m", "THROUGH", "d"),
    ]
    data = graph(
        text,
        [
            node("p", "工場", role="place"),
            node("d", "防火扉", role="facility"),
            node("c", "台車"),
            node("b", "箱", role="material"),
            event("w", "運搬"),
            event("m", "通過", role="movement"),
        ],
        edges,
    )
    db, case = run(tmp_path, data, source(text=text))
    assert not case["held"]
    ids = {f["id"]: f["local_id"] for f in db.data["facts"]}
    assert {(ids[e["a"]], e["type"], ids[e["b"]]) for e in db.data["edges"] if e["op"] == "REL"} == {
        (r["source"], r["type"], r["target"]) for r in edges
    }
    axes = read(tmp_path / "settings.json")["domain"]["axes"]
    assert search(db, axes, {"場所": "工場", "設備": "防火扉"})
    assert not search(db, axes, {"場所": "防火扉"})


def test_incident_without_actor(tmp_path):
    text = "Webサーバーからの接続がタイムアウトした。"
    data = graph(
        text,
        [node("s", "Webサーバー", role="server"), event("e", "タイムアウト", role="error")],
        [rel("e", "CONNECTS_FROM", "s")],
    )
    db, case = run(tmp_path, data, source(text=text), domain("domains/incident/domain.yaml"))
    assert not case["held"]
    assert [e["type"] for e in db.data["edges"] if e["op"] == "REL"] == ["CONNECTS_FROM"]


def test_ambiguous_actor_not_an_ambiguous_event(tmp_path):
    text = "甲と乙のどちらが行ったか不明だが、荷物の搬入は完了した。"
    data = graph(
        text,
        [
            node("a", "甲", role="person"),
            node("b", "乙", role="person"),
            node("c", "荷物", role="material"),
            event("w", "搬入", "completed"),
        ],
        [rel("w", "OBJECT", "c"), *(rel("w", "ACTOR", k) | {"uncertain": True} for k in "ab")],
    )
    db, case = run(tmp_path, data, source(text=text))
    assert [o["body"]["type"] for o in case["held"]] == ["ACTOR", "ACTOR"]
    assert all("帰属" in o["hold"] for o in case["held"])
    assert [e["type"] for e in db.data["edges"] if e["op"] == "REL"] == ["OBJECT"]


def test_invalid_actor_is_not_an_omission(tmp_path):
    text = "甲が清掃した。"
    data = graph(text, [event("v", "清掃")], [rel("v", "ACTOR", "missing")])
    db, case = run(tmp_path, data, source(text=text))
    assert case["attempts"]["Extract"] == 3
    assert not db.data["facts"] and not db.data["concepts"]
    assert any(o.get("op") == "FACT" for o in case["held"])
    assert not case["raw"]["nodes"][0]["uncertain"]


@pytest.mark.parametrize("status,uncertain", [("actual", True), ("unknown", False)])
def test_unsupported_event_stays_held(tmp_path, status, uncertain):
    text = "箱の運搬の有無は不明。"
    data = graph(
        text,
        [node("b", "箱", role="material"), event("v", "運搬", status) | {"uncertain": uncertain}],
        [rel("v", "OBJECT", "b")],
    )
    db, case = run(tmp_path, data, source(text=text))
    assert [f["label"] for f in db.data["facts"]] == ["箱"]
    assert any(o.get("op") == "FACT" and "出来事" in o["hold"] for o in case["held"])


@pytest.mark.parametrize("different", [False, True])
def test_conflicting_accounts_not_distinct_objects(tmp_path, different):
    second = "乙" if different else "甲"
    doc = source()
    doc["fields"] = {"title": "甲が落下した", "situation": second + "が落下しそうになった。"}
    nodes = [node("a", "甲") | {"evidence": ["title"]}]
    if different:
        nodes.append(node("b", "乙") | {"evidence": ["situation"]})
    data = dict(
        nodes=nodes
        + [
            event("x", "落下", role="incident") | {"evidence": ["title"]},
            event("y", "落下", "near_miss", "incident") | {"evidence": ["situation"]},
        ],
        relationships=[
            rel("x", "ACTOR", "a") | {"evidence": ["title"]},
            rel("y", "ACTOR", "b" if different else "a") | {"evidence": ["situation"]},
        ],
        evidence=[dict(id=k, field=k, quote=v) for k, v in doc["fields"].items()],
    )
    db, case = run(tmp_path, data, doc)
    events = [f for f in db.data["facts"] if f["kind"] == "Event"]
    if different:
        assert {f["status"] for f in events} == {"actual", "near_miss"}
    else:
        assert not events
        assert sum("矛盾" in o["hold"] for o in case["held"]) == 2


def test_same_actor_different_objects(tmp_path):
    doc = source()
    doc["fields"] = {"title": "甲が台車を点検した", "text": "甲は脚立を点検しなかった。"}
    data = dict(
        nodes=[
            node("a", "甲", role="person") | {"evidence": ["title", "text"]},
            node("b", "台車") | {"evidence": ["title"]},
            node("c", "脚立") | {"evidence": ["text"]},
            event("x", "点検") | {"evidence": ["title"]},
            event("y", "点検", "negated") | {"evidence": ["text"]},
        ],
        relationships=[
            rel(k, typ, target) | {"evidence": [field]}
            for k, obj, field in [("x", "b", "title"), ("y", "c", "text")]
            for typ, target in [("ACTOR", "a"), ("OBJECT", obj)]
        ],
        evidence=[dict(id=k, field=k, quote=v) for k, v in doc["fields"].items()],
    )
    db, case = run(tmp_path, data, doc)
    assert not case["held"]
    paths = search(db, DOMAIN["axes"], {"作業": "点検"}, statuses={"作業": ["negated"]})
    assert [p["local_id"] for p in paths[doc["source_id"]]["作業"]] == ["y"]


def test_bird_relations_without_event(tmp_path):
    doc = next(iter(documents().values()))
    doc["fields"]["description"] = "水辺にすみ、魚を食べる。"
    data = extraction(doc["fields"])
    data["nodes"].pop()
    data["relationships"].pop()
    db, case = run(tmp_path, data, doc, BIRD)
    assert not case["held"]
    assert search(db, BIRD["axes"], {"生息環境": "水辺", "食物": "魚"})


@pytest.mark.parametrize("role", ["behavior", "action"])
def test_species_behavior_still_needs_species(tmp_path, role):
    doc = next(iter(documents().values()))
    data = extraction(doc["fields"])
    data["nodes"][-1]["role"] = role
    data["relationships"].pop()
    db, case = run(tmp_path, data, doc, BIRD)
    assert not any(f["kind"] == "Event" for f in db.data["facts"])
    assert any(o.get("op") == "FACT" for o in case["held"])


def test_time_is_not_a_state_status():
    text = "路面が凍結している。"
    data = graph(text, [node("s", "凍結", "State", "condition", "ongoing")], [])
    clean, errors = validate_extraction(data, {"text": text}, DOMAIN)
    assert not clean["nodes"] and "出来事" in errors[0]["reason"]


@pytest.mark.parametrize("status", ["near_miss", "actual", "completed"])
def test_collision_requires_both_vehicles_and_occurrence(tmp_path, status):
    text = "フォークリフト2台が衝突" + ("しそうになった。" if status == "near_miss" else "した。")
    data = graph(
        text,
        [node("a", "フォークリフト"), node("b", "フォークリフト"), event("v", "衝突", status, "incident")],
        [rel("v", "PARTICIPANT", k) for k in "ab"],
    )
    db, _ = run(tmp_path, data, source("0220", text))
    result = evaluate(tmp_path, db)["0220"]
    assert result["two"] and result["collision"] == (status != "near_miss")
    axes = {"事故": "incident"}
    assert bool(search(db, axes, {"事故": "衝突"}, statuses={"事故": OCCURRED})) == result["collision"]


def test_status_queries_distinguish_time(tmp_path):
    examples = {
        "ongoing": "運搬中に滑った。",
        "completed": "運搬を終え、片付けていた。",
        "actual": "運搬した。",
        "intended": "運搬するために来た。",
        "attempted": "運搬しようとした。",
        "negated": "運搬しなかった。",
    }

    class Transport(Fake):
        def generate(self, task, instructions, payload, schema):
            if task == "Extract":
                text = payload["fields"]["text"]
                status = next(k for k, v in examples.items() if v == text)
                self.data = graph(text, [event("v", "運搬", status)], [])
            return super().generate(task, instructions, payload, schema)

    docs = {k: source(k, t) for k, t in examples.items()}
    db = Memory()
    batch(tmp_path, docs, DOMAIN, Transport(), db)
    questions = Questions(
        targets=list(docs),
        queries={status: dict(terms={"work": "運搬"}, statuses={"work": [status]}) for status in examples},
    )
    answers = evaluate_run(tmp_path, questions)["queries"]
    assert all(answers[k]["hits"] == [k] for k in examples)
    assert set(search(db, DOMAIN["axes"], {"作業": "運搬"}, statuses={"作業": OCCURRED})) == {
        "ongoing",
        "completed",
        "actual",
    }
    assert len(db.data["concepts"]) == 1


@pytest.mark.parametrize("version", [3, 4])
def test_preserve_pre_granularity_contract(version):
    assert contract_ids(version) == dict(
        prompt_version="0cc4e619cf884914c60e7adf", schemas="bdcec60a1fbd262f6a0f45ff"
    )
    g = graph("清掃した。", [event("v", "清掃")], [])
    ops, issues = propose("s", g, [], {}, DOMAIN, version)
    ready, held = partition(ops, {}, issues, version)
    assert not ready and any(o.get("hold") == "主体・対象または事実が不明" for o in held)
