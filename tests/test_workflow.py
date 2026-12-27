from copy import deepcopy

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from core.batch import batch
from core.files import lines, read
from core.model import domain
from core.report import report
from core.workflow import run_case, workflow
from providers.llm import ProviderResult, Stop, create
from providers.store import Memory, statements

DOMAIN = domain("domains/hiyari/domain.yaml")
TEXT = "台車が作業者に接触しそうになった。"
DEFINITIONS = {
    "台車": "荷物を載せて移動するための車輪付きの台。",
    "作業者": "作業に従事する人。",
    "接触": "二つ以上の物体の表面が触れ合うこと。",
}


def source(sid="fixture-01", text=TEXT):
    return dict(source_id=sid, fields={"text": text}, metadata={})


def node(k, label, kind="Entity", role="equipment", status=None, uncertain=False):
    return dict(
        id=k,
        kind=kind,
        role=role,
        label=label,
        surface=label,
        status=status,
        evidence=["Q"],
        uncertain=uncertain,
    )


def rel(a, t, b):
    return dict(source=a, type=t, target=b, evidence=["Q"], uncertain=False)


def fixture():
    return dict(
        nodes=[
            node("E1", "台車"),
            node("E2", "作業者", role="person"),
            node("V", "接触", "Event", "incident", "near_miss"),
        ],
        relationships=[rel("V", "PARTICIPANT", "E1"), rel("V", "PARTICIPANT", "E2")],
        evidence=[dict(id="Q", field="text", quote=TEXT)],
    )


class Fake:
    config = {"provider": "fake", "model": "fixture"}

    def __init__(self, data=None, fail=None, hold=False):
        self.data = data or fixture()
        self.fail = fail
        self.hold = hold
        self.calls = []

    def generate(self, task, instructions, payload, response_schema):
        self.calls.append(task)
        if self.fail == task:
            raise Stop("quota")
        if task == "Extract":
            return ProviderResult(deepcopy(self.data))
        choices = []
        labels = {n["id"]: n["label"] for n in payload["extraction"]["nodes"]}
        for k, cs in payload["candidates"].items():
            label = labels[k]
            choices.append(
                dict(
                    local_id=k,
                    action="hold" if self.hold and k == "E1" else "reuse" if cs else "new",
                    candidate_id=cs[0]["id"] if cs else None,
                    definition=None if cs else DEFINITIONS.get(label, f"{label}の合成定義"),
                    reason="合成テスト",
                )
            )
        return ProviderResult(dict(decisions=choices))


def execute(root, db, provider, doc=None, config=DOMAIN):
    root.mkdir(parents=True, exist_ok=True)
    with SqliteSaver.from_conn_string(str(root / "state.sqlite")) as saver:
        return run_case(workflow(root, config, provider, db, saver), root, doc or source(), db)


def test_two(tmp_path):
    db = Memory()
    p = Fake()
    a = execute(tmp_path, db, p)
    b = execute(tmp_path, db, p, source("fixture-02"))
    assert a["result"] == b["result"] == "complete"
    assert len(db.data["concepts"]) == 3 and len(db.data["facts"]) == 6
    assert b["candidates"]["E1"][0]["name"] == "台車"
    assert len(p.calls) == 4
    assert not db.commit(a["change_id"], a["approved"], 0)


@pytest.mark.parametrize("order", [("near_miss", "actual"), ("actual", "near_miss")])
def test_event_definition_across_resume(tmp_path, order):
    texts = {"near_miss": TEXT, "actual": "台車が作業者に接触した。"}
    docs = {status: source(status, texts[status]) for status in order}
    definition = DEFINITIONS["接触"]

    class Events(Fake):
        def generate(self, task, instructions, payload, schema):
            text = payload["fields"]["text"]
            status = next(k for k, v in texts.items() if v == text)
            if task == "Extract":
                self.data["evidence"][0]["quote"] = text
                self.data["nodes"][2]["status"] = status
            elif status == order[1]:
                (candidate,) = payload["candidates"]["V"]
                assert candidate["definition"] == definition and "reason" not in candidate
            result = super().generate(task, instructions, payload, schema)
            if task == "Align":
                result.data["decisions"][2]["reason"] = f"今回の判断: {status}"
            return result

    db = Memory()
    p = Events()
    batch(tmp_path, docs, DOMAIN, p, db, limit=1)
    batch(tmp_path, docs, DOMAIN, p, db)
    assert p.calls == ["Extract", "Align"] * 2
    (event,) = [c for c in db.data["concepts"] if c["kind"] == "Event"]
    assert event["definition"] == definition and event["reason"] == f"今回の判断: {order[0]}"
    facts = [f for f in db.data["facts"] if f["kind"] == "Event"]
    assert [f["status"] for f in facts] == list(order)
    links = [e for e in db.data["edges"] if e["op"] == "LINK" and e["b"] == event["id"]]
    assert [e["a"] for e in links] == [f["id"] for f in facts]
    assert [e["decision"] for e in links] == ["new", "reuse"]
    assert [e["reason"] for e in links] == [f"今回の判断: {s}" for s in order]
    first, second = lines(tmp_path / "changes.jsonl")
    op = next(o for o in first["approved"] if o["id"] == event["op_id"])
    assert op["body"]["definition"] == definition and op["reason"] == event["reason"]
    assert not any(o["op"] == "CONCEPT" for o in second["approved"])
    ((_, params),) = statements("fixture", [op])
    assert params["props"]["definition"] == definition and params["props"]["reason"] == event["reason"]
    report(tmp_path, db.snapshot())
    assert f"| {definition} | {event['reason']} |" in (tmp_path / "TBox.md").read_text()


@pytest.mark.parametrize("value", [None, "　", "…", "接 触。", "合成テスト。"])
def test_invalid_definition_only_holds_classification(tmp_path, value):
    class Invalid(Fake):
        def generate(self, *args):
            result = super().generate(*args)
            if args[0] == "Align":
                result.data["decisions"][2]["definition"] = value
                if len(self.calls) > 2:
                    assert "一般定義" in args[2]["corrections"][0]["reason"]
            return result

    db = Memory()
    state = execute(tmp_path, db, Invalid())
    assert state["attempts"] == {"Extract": 1, "Align": 3}
    assert state["result"] == "partial" and state["held"][0]["category"] == "invalid"
    assert len(db.data["facts"]) == 3 and len(db.data["concepts"]) == 2
    assert not any(c["kind"] == "Event" for c in db.data["concepts"])


def test_missing_field_retries_schema(tmp_path):
    class Missing(Fake):
        def generate(self, *args):
            result = super().generate(*args)
            if len(self.calls) == 2:
                del result.data["decisions"][0]["definition"]
            return result

    state = execute(tmp_path, Memory(), Missing())
    assert state["result"] == "complete" and state["attempts"]["Align"] == 2
    assert lines(tmp_path / "calls.jsonl")[1]["status"] == "invalid_response"
    assert read(tmp_path / "cases/fixture-01.json")["alignment"] == state["alignment"]


def test_repair_hold(tmp_path):
    class Repair(Fake):
        def generate(self, *args):
            result = super().generate(*args)
            if len(self.calls) == 1:
                result.data["evidence"][0]["quote"] = "誤記"
            return result

    p = Repair(hold=True)
    out = execute(tmp_path, Memory(), p)
    assert out["result"] == "partial" and out["attempts"] == dict(Extract=2, Align=1)
    assert [x["node"] for x in lines(tmp_path / "nodes.jsonl")][:4] == [
        "Load",
        "Extract",
        "ValidateExtraction",
        "Extract",
    ]
    assert {o["op"] for o in out["held"]} == {"CONCEPT", "LINK"}


def test_skip(tmp_path):
    bad = fixture()
    bad["evidence"][0]["quote"] = "別の文章"
    db = Memory()
    out = execute(tmp_path, db, Fake(bad))
    assert out["result"] == "held" and out["attempts"] == dict(Extract=3, Align=0)
    assert not db.revision()


def test_resume(tmp_path):
    db = Memory()
    p = Fake(fail="Align")
    with pytest.raises(Stop, match="quota"):
        execute(tmp_path, db, p)
    p.fail = None
    execute(tmp_path, db, p)
    assert p.calls == ["Extract", "Align", "Align"]
    execute(tmp_path, db, p)
    assert len(p.calls) == 3


def test_after_commit(tmp_path):
    class Crash(Memory):
        def commit(self, *args):
            if super().commit(*args):
                raise Stop("crash")

    db = Crash()
    p = Fake()
    with pytest.raises(Stop):
        execute(tmp_path, db, p)
    assert execute(tmp_path, db, p)["applied"]
    assert db.revision() == 1 and len(db.data["facts"]) == 3 and len(p.calls) == 2


def test_replay(tmp_path, monkeypatch):
    p = Fake()
    doc = source()
    batch(tmp_path, {doc["source_id"]: doc}, DOMAIN, p, Memory())
    monkeypatch.setenv("LLM_PROVIDER", "replay")
    replay = create(replay=tmp_path)
    assert execute(tmp_path / "play", Memory(), replay)["result"] == "complete"
    with pytest.raises(Stop, match="replay_miss"):
        execute(tmp_path / "other", Memory(), replay, source(text=TEXT + "追加"))


def test_incident(tmp_path):
    text = "バックアップ中、DBサーバーの負荷が上がり、Webサーバーからの接続がタイムアウトした。"
    data = dict(
        nodes=[
            node("D", "DBサーバー", role="server"),
            node("W", "Webサーバー", role="server"),
            node("S", "負荷が上がり", "State", "condition", "actual"),
            node("V", "タイムアウト", "Event", "error", "actual"),
            node("B", "バックアップ", "Event", "operation", "actual", True),
        ],
        relationships=[rel("S", "STATE_OF", "D"), rel("V", "ACTOR", "W")],
        evidence=[dict(id="Q", field="text", quote=text)],
    )
    db = Memory()
    execute(tmp_path, db, Fake(data), source("incident", text), domain("domains/incident/domain.yaml"))
    labels = {n["id"]: n["label"] for n in db.data["facts"]}
    assert [(labels[e["a"]], e["type"], labels[e["b"]]) for e in db.data["edges"] if e["op"] == "REL"] == [
        ("負荷が上がり", "STATE_OF", "DBサーバー"),
        ("タイムアウト", "ACTOR", "Webサーバー"),
    ]
