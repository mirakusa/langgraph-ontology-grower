from copy import deepcopy

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from core.files import lines, write
from core.model import domain
from core.workflow import run_case, workflow
from providers.llm import ProviderResult, Stop, create
from providers.store import Memory

DOMAIN = domain("domains/hiyari/domain.yaml")
TEXT = "台車が作業者に接触しそうになった。"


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
        for k, cs in payload["candidates"].items():
            choices.append(
                dict(
                    local_id=k,
                    action="hold" if self.hold and k == "E1" else "reuse" if cs else "new",
                    candidate_id=cs[0]["id"] if cs else None,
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
    write(tmp_path / "settings.json", dict(llm=p.config))
    execute(tmp_path, Memory(), p)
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
