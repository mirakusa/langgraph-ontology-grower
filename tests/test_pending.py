import json
import sys

import pytest
from test_workflow import DOMAIN, Fake, source

import builder
from core.batch import batch
from core.files import read, write
from core.pending import aggregate_pending, pending_markdown
from core.report import tbox
from core.review import decide, pending
from core.rules import issue
from providers.store import Memory


def save_case(root, sid, entries, domain="sample"):
    nodes, quotes, held, candidates = [], [], [], {}
    for local, name, kind, role, target in entries:
        nodes.append(dict(id=local, label=name, kind=kind, role=role, evidence=[local]))
        quotes.append(dict(id=local, field="text", quote=f"{sid}|{local}の引用"))
        candidates[local] = [
            dict(id="a", name="子甲", kind=kind),
            dict(id="b", name="子乙", kind=kind),
            dict(id="part", name="部品", kind=kind),
        ]
        item = dict(
            local_id=local, action="new_parent", candidate_id=target, affected_ids=["a", "b", "part"]
        )
        held.append(issue("理由:" + local, item, "new_parent"))
    write(
        root / "cases" / (sid + ".json"),
        dict(
            source=source(sid),
            domain=dict(name=domain),
            extraction=dict(nodes=nodes, evidence=quotes),
            candidates=candidates,
            held=held,
        ),
    )


def sample(root):
    write(root / "manifest.json", ["z", "a", "b"])
    save_case(
        root,
        "z",
        [
            ("1", "Ａ B", "Entity", "device", "a"),
            ("2", "ab", "Entity", "device", "b"),
            ("3", "ab", "Event", "action", "a"),
            ("4", "ab", "Entity", "place", "a"),
        ],
    )
    save_case(root, "a", [("5", "AB", "Entity", "device", None)])
    save_case(root, "b", [("6", "AB", "Entity", "device", "a")], domain="other")


def test_review_groups(tmp_path):
    sample(tmp_path)
    original = list(pending(tmp_path))
    result = aggregate_pending(tmp_path)
    assert result == aggregate_pending(tmp_path)
    assert list(pending(tmp_path)) == original
    assert result["counts"] == dict(pending=6, direct=6, dependent=0, new_parent=6, groups=4)
    group = result["groups"][0]
    assert group["normalized_name"] == "ab"
    assert group["source_count"] == 2 and group["sources"] == ["z", "a"]
    assert group["proposal_count"] == 3
    assert group["review_ids"] == [original[i]["id"] for i in (0, 1, 4)]
    rows = [result["items"][rid] for rid in group["review_ids"]]
    assert [r["reason"] for r in rows] == ["理由:1", "理由:2", "理由:5"]
    assert [r["evidence"][0]["quote"] for r in rows] == ["z|1の引用", "z|2の引用", "a|5の引用"]
    assert [r["target"]["name"] if r["target"] else None for r in rows] == ["子甲", "子乙", None]
    assert {c["id"] for c in rows[0]["other_candidates"]} == {"b", "part"}
    assert len(rows[2]["other_candidates"]) == 3
    md = pending_markdown(result)
    assert "z&#124;1の引用" in md and "理由:2" in md and original[4]["id"] in md


def test_targets_are_not_inferred_from_suggestions(tmp_path):
    sample(tmp_path)
    path = tmp_path / "cases/z.json"
    case = read(path)
    # 同じ抽出項目に関する別の変更案は上位概念の提案に含めない。
    case["held"].append(issue("関係の見直し", dict(local_id="1", action="new_relation"), "new_relation"))
    case["candidates"]["1"] = case["candidates"]["1"][1:]
    write(path, case)
    result = aggregate_pending(tmp_path)
    assert result["counts"]["pending"] == 7 and result["counts"]["new_parent"] == 6
    first = result["items"][result["groups"][0]["review_ids"][0]]
    assert first["target"] is None and first["candidate_id"] == "a"
    assert "候補一覧に見つかりません: a" in pending_markdown(result)
    write(tmp_path / "settings.json", dict(pipeline_version=4))
    tbox(tmp_path, Memory().snapshot(), dict(pending=7, reasons={}))
    notes = (tmp_path / "TBox.md").read_text().split("## 保留中の上位概念・再編")[1]
    assert "(part)" not in notes and "(a)" in notes and "指定なし" in notes


def test_decisions_and_dependency_chain(tmp_path):
    db = Memory()
    batch(tmp_path, {"s": source("s")}, DOMAIN, Fake(hold=True), db)
    parent, child = list(pending(tmp_path))
    decide(tmp_path, db, parent["id"], "hold")
    before = db.snapshot(), db.ledger()
    result = aggregate_pending(tmp_path)
    # LINK 自体にも明示的な保留理由があるため、依存先があっても波及だけとは数えない。
    assert result["counts"]["direct"] == 2 and result["counts"]["dependent"] == 0
    link = result["items"][child["id"]]
    assert link["op"] == "LINK" and link["pending_deps"] == [parent["id"]]
    assert link["evidence"] == child["proposal"]["evidence"]
    assert (db.snapshot(), db.ledger()) == before
    decide(tmp_path, db, parent["id"], "approve")
    remaining = aggregate_pending(tmp_path)
    assert list(remaining["items"]) == [child["id"]]
    assert not remaining["items"][child["id"]]["pending_deps"]
    decide(tmp_path, db, child["id"], "reject")
    assert not aggregate_pending(tmp_path)["items"]


def test_multiple_origins_and_resolved_dependencies(tmp_path):
    provider = Fake()
    for n in provider.data["nodes"][:2]:
        n["uncertain"] = True
    db = Memory()
    batch(tmp_path, {"s": source("s")}, DOMAIN, provider, db)
    result = aggregate_pending(tmp_path)
    items = result["items"]
    people = [rid for rid, r in items.items() if r["local_id"] in ("E1", "E2")]
    event = next(rid for rid, r in items.items() if r["local_id"] == "V")
    assert len(people) == 2
    for rid in people:
        shared = set(items[rid]["impacts"]) & set(items[event]["impacts"])
        assert len(shared) == 1 and items[shared.pop()]["op"] == "REL"
    decide(tmp_path, db, people[0], "approve")
    remaining = aggregate_pending(tmp_path)
    assert remaining["counts"]["dependent"] == result["counts"]["dependent"]
    assert people[0] not in remaining["items"]
    assert all(people[0] not in row["pending_deps"] for row in remaining["items"].values())


def test_transitive_dependents(tmp_path):
    sample(tmp_path)
    path = tmp_path / "cases/z.json"
    case = read(path)
    root = case["held"][0]["id"]
    for key, deps in [("x", [root]), ("y", [root, "x"]), ("z", ["y"])]:
        case["held"].append(
            dict(
                id=key,
                op="LINK",
                body={},
                category="review",
                hold="依存操作が保留",
                reason="",
                deps=deps,
                evidence=[],
            )
        )
    write(path, case)
    queue = list(pending(tmp_path))
    result = aggregate_pending(tmp_path)
    assert result["counts"]["dependent"] == 3
    assert result["items"][queue[0]["id"]]["impacts"] == [p["id"] for p in queue[4:7]]
    decide(tmp_path, Memory(), queue[0]["id"], "reject")
    remaining = aggregate_pending(tmp_path)
    assert remaining["counts"]["new_parent"] == 5
    assert queue[6]["id"] in pending_markdown(remaining)


def test_grouped_cli_is_read_only(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "runs" / "sample"
    sample(root)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    monkeypatch.setattr(builder, "Neo", lambda *args: pytest.fail("DB 接続"))
    args = ["builder", "review", "--grouped", "--run", "sample"]
    monkeypatch.setattr(sys, "argv", args)
    builder.main()
    assert json.loads(capsys.readouterr().out) == aggregate_pending(root)
    monkeypatch.setattr(sys, "argv", args + ["--format", "markdown"])
    builder.main()
    assert "上位概念" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", args + ["--decision", "reject"])
    with pytest.raises(SystemExit):
        builder.main()
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
