"""実原文やネットワークを使わず、共通経路で種別解説を処理する。"""

import json
import os
import sys
import uuid
from pathlib import Path

import httpx
import pytest
from test_workflow import DOMAIN as HIYARI
from test_workflow import Fake, node, rel, source

import builder
from core.audit import audit
from core.batch import batch
from core.files import lines, read, write
from core.model import domain, encode
from core.quality import evaluate_run
from core.recheck import recheck
from core.rules import validate_extraction
from core.search import search
from domains.bird import input as bird
from domains.bird.evaluate import evaluate
from providers.llm import Stop
from providers.store import Memory, Neo

BIRD = domain("domains/bird/domain.yaml")
NAMES = {"100001": "アオモドキ", "100002": "アカモドキ"}


def row(sid, name, food="魚"):
    return dict(
        id=sid,
        species=name,
        description=f"水辺にすみ、{food}を食べる。冬は潜らない。",
        url=f"{bird.INDEX}/{sid}",
        retrieved_at="2026-01-01T00:00:00Z",
    )


def documents():
    return {k: bird.adapt(row(k, v, food)) for (k, v), food in zip(NAMES.items(), ["魚", "小魚"])}


def extraction(fields):
    food = "小魚" if "小魚" in fields["description"] else "魚"
    return dict(
        evidence=[
            dict(id="S", field="species", quote=fields["species"]),
            dict(id="Q", field="description", quote=fields["description"]),
        ],
        nodes=[
            dict(node("s", fields["species"], role="species"), evidence=["S"]),
            node("h", "水辺", role="habitat"),
            node("f", food, role="food"),
            dict(node("v", "潜る", "Event", "behavior", "negated"), surface="潜らない"),
        ],
        relationships=[rel("s", "INHABITS", "h"), rel("s", "EATS", "f"), rel("v", "ACTOR", "s")],
    )


class Profiles(Fake):
    def generate(self, task, instructions, payload, schema):
        assert set(payload["fields"]) == {"species", "description"}
        assert payload["policy"]["name"] == "bird"
        if task == "Extract":
            self.data = extraction(payload["fields"])
        result = super().generate(task, instructions, payload, schema)
        if task == "Align" and payload["candidates"]["f"]:
            result.data["decisions"][2].update(action="subclass", definition="小型の魚の総称")
        return result


def test_input(tmp_path):
    catalog = bird.manifest()
    assert len(catalog) == 12
    assert read(bird.MANIFEST)["pilot_count"] == 4
    assert set(catalog) == set(read(bird.MANIFEST.with_name("taxonomy.json")))
    html = """<div class="journal-content-article"><h1>アオモドキ</h1>
    <div class="orlfr-article"><div>100001</div><div>架空目架空科</div>
    <div><div><strong>＜解説＞</strong></div></div>
    <div><div valign="top">水辺にすむ。<br>魚を食べる。</div></div>
    <div>参考文献</div></div></div>""".encode()
    assert bird.parse(html, "100001", "アオモドキ") == "水辺にすむ。\n魚を食べる。"
    for broken in (html.replace(b"100001", b"100002"), html.replace(b"strong", b"span")):
        with pytest.raises(ValueError):
            bird.parse(broken, "100001", "アオモドキ")
    path = tmp_path / "input.jsonl"
    data = row("100001", "アオモドキ")
    for invalid in (
        dict(data, species="別種"),
        dict(data, url="別サイト"),
        dict(data, description=" "),
        dict(data, family="架空科"),
        dict(data, retrieved_at="bad"),
    ):
        path.write_text(encode(invalid))
        with pytest.raises(ValueError):
            bird.rows(path, NAMES)
    path.write_text(encode(data))
    assert bird.rows(path, NAMES) == {"100001": data}
    assert bird.adapt(data)["metadata"]["scope"] == "species_profile"


def test_evidence_subject_and_roles():
    fields = documents()["100001"]["fields"]
    raw = extraction(fields)
    raw["relationships"][0]["target"] = "f"
    raw["relationships"][1]["target"] = "h"
    clean, errors = validate_extraction(raw, fields, BIRD)
    assert len(errors) == 2 and clean["relationships"] == [rel("v", "ACTOR", "s")]
    raw = extraction(fields)
    raw["evidence"][1]["quote"] = "魚を食べた。"
    clean, errors = validate_extraction(raw, fields, BIRD)
    assert errors and [n["id"] for n in clean["nodes"]] == ["s"]
    raw = extraction(fields)
    raw["nodes"][0]["label"] = "別種"
    clean, errors = validate_extraction(raw, fields, BIRD)
    assert errors and not clean["nodes"]


def test_fetch_stops_and_reuses_cache(tmp_path, monkeypatch):
    requested = []
    names = {**NAMES, "100003": "シロモドキ"}

    def respond(request):
        requested.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if request.url.path.endswith("/100001"):
            return httpx.Response(200, text="合成ページ")
        return httpx.Response(429)

    httpx_client = httpx.Client
    monkeypatch.setattr(
        bird.httpx, "Client", lambda **kwargs: httpx_client(transport=httpx.MockTransport(respond))
    )
    monkeypatch.setattr(bird.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(bird, "parse", lambda *args: "水辺にすむ。")
    assert bird.fetch(names, tmp_path) == {"100002": "fetch_429", "100003": "access_restricted"}
    assert len(requested) == 3
    cache = tmp_path / "bird.jsonl"
    assert list(bird.rows(cache, names)) == ["100001"]
    assert bird.fetch({"100001": names["100001"]}, tmp_path) == {}
    assert len(requested) == 3


def test_profiles(tmp_path):
    db = Memory()
    provider = Profiles()
    docs = documents()
    batch(tmp_path, docs, BIRD, provider, db, limit=1)
    with pytest.raises(Stop, match="version_or_provider_changed"):
        batch(tmp_path, docs, HIYARI, provider, db)
    batch(tmp_path, docs, BIRD, provider, db)
    assert provider.calls == ["Extract", "Align"] * 2
    assert len(read(tmp_path / "first-two.json")["retrieved_from_first"]) == 3
    assert not audit(tmp_path, db)["errors"]
    assert evaluate_run(tmp_path)["counts"]["classified"] == 8
    checks = evaluate(tmp_path, db)
    assert all(
        x["subject_ok"]
        and x["relations_ok"]
        and x["classified_as"] == [x["species"]]
        and x["initial_holds"] == 0
        for x in checks.values()
    )
    assert checks["100002"]["targets"] == {"INHABITS": ["水辺"], "EATS": ["小魚"]}
    hits = search(db, BIRD["axes"], {"生息環境": "水辺", "食物": "魚"})
    assert set(hits) == set(NAMES)
    assert hits["100002"]["食物"][0]["names"] == ["小魚", "魚"]
    assert not search(db, BIRD["axes"], {"種名": "魚"})
    assert [f["status"] for f in db.data["facts"] if f["role"] == "behavior"] == ["negated"] * 2
    checked = Memory()
    recheck(tmp_path, tmp_path / "checked", checked)
    assert checked.snapshot() == db.snapshot()


def test_food_cannot_be_parent(tmp_path):
    class BadParent(Profiles):
        def generate(self, task, instructions, payload, schema):
            result = super().generate(task, instructions, payload, schema)
            if task == "Align" and payload["candidates"]["s"]:
                candidate = payload["candidates"]["s"][0]
                assert candidate["role"] == "food"
                result.data["decisions"][0].update(
                    action="subclass", candidate_id=candidate["id"], definition="架空の鳥の一種"
                )
            return result

    docs = documents()
    docs["100002"]["fields"]["species"] = "魚モドキ"
    db = Memory()
    batch(tmp_path, docs, BIRD, BadParent(), db)
    case = read(tmp_path / "cases/100002.json")
    assert case["attempts"]["Align"] == 3
    assert any(h["reason"] == "候補の役割が不一致" for h in case["held"])
    assert not any(c["name"] == "魚モドキ" for c in db.data["concepts"])
    assert evaluate(tmp_path, db)["100002"]["classified_as"] == []


def test_species_to_taxon_and_unmentioned_behavior(tmp_path):
    class Taxa(Profiles):
        def generate(self, task, instructions, payload, schema):
            fields = payload["fields"]
            if task == "Extract":
                self.data = extraction(fields)
                self.data["nodes"] = [self.data["nodes"][0], node("t", "モドキ科", role="taxon")]
                self.data["relationships"] = []
                return Fake.generate(self, task, instructions, payload, schema)
            result = Fake.generate(self, task, instructions, payload, schema)
            if payload["candidates"]["s"]:
                result.data["decisions"][0].update(action="subclass", definition="架空の鳥の一種")
            return result

    docs = documents()
    for doc in docs.values():
        doc["fields"]["description"] = "モドキ科に属する。"
    docs["100002"]["fields"]["species"] = "モドキ科ノトリ"
    db = Memory()
    batch(tmp_path, docs, BIRD, Taxa(), db)
    hits = search(db, BIRD["axes"], {"種名": "モドキ科"})
    assert hits["100002"]["種名"][0]["names"] == ["モドキ科ノトリ", "モドキ科"]
    assert not any(f["role"] == "behavior" for f in db.data["facts"])


def test_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    write(
        Path("manifest.json"),
        dict(
            source=bird.INDEX,
            fields=["species", "description"],
            pilot_count=1,
            expected_count=2,
            species=list(NAMES.items()),
        ),
    )
    Path("input.jsonl").write_text(
        "".join(encode(row(k, v, food)) + "\n" for (k, v), food in zip(NAMES.items(), ["魚", "小魚"]))
    )

    class Local(Memory):
        def close(self):
            pass

    db = Local()
    spaces = []

    def connect(space):
        spaces.append(space)
        return db

    monkeypatch.setattr(builder, "Neo", connect)
    create = builder.create
    monkeypatch.setattr(
        builder, "create", lambda *args, **kwargs: create(**kwargs) if kwargs else Profiles()
    )

    def cli(*args):
        monkeypatch.setattr(sys, "argv", ["builder", *args])
        builder.main()
        return capsys.readouterr().out

    inputs = ["--domain", "bird", "--manifest", "manifest.json", "--input", "input.jsonl"]
    assert "manifest 2 available 2 description 2" in cli("validate", *inputs)
    cli("run", *inputs)
    assert spaces == ["bird:bird-sample"]
    assert BIRD["scope_note"] in Path("runs/bird-sample/trace-100001.md").read_text()
    assert json.loads(cli("verify", "--domain", "bird"))["100001"]["subject_ok"]
    assert json.loads(cli("report", "--domain", "bird"))["fields_used"] == {"species": 2, "description": 2}
    for args in (
        ["run", "--run", "bird-sample"],
        ["replay", "--from-run", "bird-sample"],
        ["review", "--grouped", "--run", "bird-sample"],
        ["recheck", "--from-run", "bird-sample"],
    ):
        with pytest.raises(Stop, match="domain_mismatch"):
            cli(*args)
    monkeypatch.setenv("LLM_PROVIDER", "replay")
    cli("replay", "--domain", "bird", "--from-run", "bird-sample", "--run", "copy")
    assert not audit(Path("runs/bird-sample"), db, Path("runs/copy"))["errors"]
    assert all(r["mode"] == "replay" for r in lines(Path("runs/copy/calls.jsonl")))


@pytest.mark.skipif(os.getenv("TEST_NEO4J") != "1", reason="専用 DB の明示指定時だけ実行")
def test_domain_isolation(tmp_path):
    key = "synthetic-" + uuid.uuid4().hex
    old, new = Neo(key), Neo("bird:" + key)
    try:
        old.init()
        new.init()
        data = dict(
            nodes=[node("x", "水辺", role="place")],
            relationships=[],
            evidence=[dict(id="Q", field="text", quote="水辺")],
        )
        batch(tmp_path / "old", {"s": source("s", "水辺")}, HIYARI, Fake(data), old)
        batch(tmp_path / "new", documents(), BIRD, Profiles(), new)
        assert not read(tmp_path / "new/cases/100001.json")["candidates"]["h"]
        assert read(tmp_path / "new/cases/100002.json")["candidates"]["h"][0]["role"] == "habitat"
        assert old.revision() == 1 and new.revision() == 2
        assert not audit(tmp_path / "new", new)["errors"]
        assert not audit(tmp_path / "old", old)["errors"]
    finally:
        old.close()
        new.close()
