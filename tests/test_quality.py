"""外部入力、実モデル、DB、既存 run を使わない保存結果の評価。"""

import json
import sys

import pytest

import builder
from core.files import read, write
from core.quality import Questions, evaluate_run
from core.quality_report import compare_runs, markdown
from providers.store import Memory


def save_run(root, order=("a", "b"), hold=False):
    # 事例間でローカルIDを再利用。巣は a で2度、飛行は複数事例で参照。
    db = Memory()
    write(root / "manifest.json", list(order))
    for sid in order:
        approved, held = [], []
        nodes = []

        def op(kind, body, reason=""):
            dest = held if reason else approved
            dest.append(
                dict(
                    id=f"{sid}-{kind}-{len(dest)}",
                    op=kind,
                    body=body,
                    source=sid,
                    hold=reason,
                    origin="explicit",
                    evidence=[],
                    reason="",
                )
            )

        if sid == "a":
            for label in ["巣", "飛行", "行動"]:
                op("CONCEPT", dict(id=label, name=label))
            op("IS_A", dict(a="飛行", b="行動"))

        def item(local, label, status=None, fact_hold=False, link_hold=False):
            nodes.append(dict(id=local))
            fid = sid + local
            op(
                "FACT",
                dict(id=fid, local_id=local, role="behavior" if status else "habitat", status=status),
                "不確実" if fact_hold else "",
            )
            op(
                "LINK",
                dict(a=fid, b=label),
                "依存操作が保留" if fact_hold else "要確認" if link_hold else "",
            )

        item("1", "飛行", "intended" if sid == "a" else "actual", fact_hold=hold and sid == "b")
        if sid == "a":
            item("2", "巣")
            item("3", "巣")
            item("4", "巣", link_hold=True)
            item("5", "巣", fact_hold=True)
        case = dict(
            source=dict(source_id=sid, fields={"text": sid}),
            extraction=dict(nodes=nodes),
            approved=approved,
            held=held,
        )
        write(root / "cases" / f"{sid}.json", case)
        db.commit(sid, approved, db.revision())
    write(root / "snapshot.json", db.snapshot())


def questions(**queries):
    return Questions.model_validate(dict(targets=["a", "b"], queries=queries))


def test_initial_only(tmp_path):
    save_run(tmp_path)
    # 後日の人の承認による LINK と別名が snapshot にあっても使わない。
    path = tmp_path / "snapshot.json"
    graph = read(path)
    graph["edges"].append(dict(op="LINK", op_id="later", a="a4", b="巣", approval="human", source="a"))
    graph["concepts"][0]["terms"].append("ねぐら")
    write(path, graph)
    old = {p: p.read_bytes() for p in tmp_path.rglob("*.json")}
    run = evaluate_run(tmp_path, questions(alias=dict(terms={"habitat": "ねぐら"})))
    assert run["queries"]["alias"]["hits"] == []
    assert run["counts"] == dict(
        total=2,
        processed=2,
        unprocessed=0,
        extracted=6,
        classified=4,
        fact_only=1,
        fact_held=1,
        unknown=0,
        facts=5,
        concepts=3,
        links=4,
        relations=0,
        parents=1,
        held_operations=3,
        dependent_holds=1,
    )
    assert run["rates"]["shared"] == dict(numerator=1, denominator=2, value=0.5)
    assert run["rates"]["fact_held"]["value"] == 1 / 6
    assert run["rates"]["unclassified"]["value"] == 1 / 5
    items = run["cases"]["a"]["items"]
    assert items["4"]["state"] == "fact_only" and items["4"]["link_held"]
    assert items["5"]["state"] == "fact_held" and items["5"]["link_held"]
    assert old == {p: p.read_bytes() for p in tmp_path.rglob("*.json")}


def test_missing_and_unknown(tmp_path):
    save_run(tmp_path, ["a"])
    write(tmp_path / "manifest.json", ["a", "b"])
    path = tmp_path / "cases/a.json"
    case = read(path)
    case["extraction"]["nodes"].append(dict(id="missing"))
    write(path, case)
    run = evaluate_run(tmp_path, questions(q=dict(terms={"behavior": "飛行"}, positives=["b"])))
    assert run["unprocessed"] == ["b"]
    assert run["counts"]["unknown"] == 1
    assert run["rates"]["fact_held"] == dict(numerator=1, denominator=5, value=0.2)
    assert run["queries"]["q"]["missed"] == []
    assert run["queries"]["q"]["unavailable"] == ["b"]
    assert not compare_runs(run, run)["comparable"]


def test_stale_snapshot_is_not_a_hold(tmp_path):
    save_run(tmp_path)
    path = tmp_path / "snapshot.json"
    graph = read(path)
    graph["facts"].pop()
    write(path, graph)
    with pytest.raises(ValueError, match="b: snapshot"):
        evaluate_run(tmp_path)


def test_zero(tmp_path):
    save_run(tmp_path, [])
    run = evaluate_run(tmp_path)
    assert all(v == dict(numerator=0, denominator=0, value=None) for v in run["rates"].values())
    assert markdown(dict(after=run)).count("算出不能") == 3


def test_search_scope_and_status(tmp_path):
    save_run(tmp_path, ["a", "b", "c"])
    terms = {"behavior": "行動"}
    qs = questions(
        both=dict(
            terms=terms, statuses={"behavior": ["intended", "actual"]}, positives=["a"], unknown=["b"]
        ),
        actual=dict(terms=terms, statuses={"behavior": ["actual"]}, positives=["a"]),
        empty=dict(terms=terms, positives=[]),
        unlabeled=dict(terms=terms),
    )
    results = evaluate_run(tmp_path, qs)["queries"]
    assert results["both"]["hits"] == ["a", "b"]
    assert results["both"]["false_hits"] == []
    assert results["actual"]["hits"] == ["b"]
    assert results["actual"]["missed"] == ["a"]
    assert results["actual"]["false_hits"] == ["b"]
    assert results["empty"]["false_hits"] == ["a", "b"]
    assert results["unlabeled"]["missed"] is results["unlabeled"]["false_hits"] is None
    with pytest.raises(ValueError, match="対象外"):
        evaluate_run(tmp_path, questions(q=dict(terms=terms, positives=["c"])))


def test_comparison(tmp_path):
    save_run(tmp_path / "old")
    save_run(tmp_path / "new", hold=True)
    qs = questions(q=dict(terms={"behavior": "飛行"}, positives=["b"]))
    old = evaluate_run(tmp_path / "old", qs)
    new = evaluate_run(tmp_path / "new", qs)
    same = compare_runs(old, old)
    assert set(same["counts"].values()) == set(same["rates"].values()) == {0}
    assert same["cases"] == {}
    diff = compare_runs(old, new)
    assert diff["counts"]["links"] == -1 and diff["counts"]["held_operations"] == 2
    assert diff["cases"]["b"]["items"] == ["1"]
    assert diff["queries"]["q"]["delta"]["missed"] == dict(count=1, added=["b"], removed=[])
    qs.queries["q"].positives = []
    changed = compare_runs(old, evaluate_run(tmp_path / "new", qs))
    assert changed["queries"]["q"] == dict(changed=["positives"], delta=None)
    assert changed["comparable"]


@pytest.mark.parametrize(
    "order, changed, expected",
    [
        (["b", "a"], False, {"reordered": True}),
        (["a"], False, {"removed": ["b"]}),
        (["a", "b", "d"], False, {"added": ["d"]}),
        (["a", "b"], True, {"modified": ["b"]}),
    ],
)
def test_input_changes(tmp_path, order, changed, expected):
    save_run(tmp_path)
    before = evaluate_run(tmp_path)
    path = tmp_path / "cases/b.json"
    case = read(path)
    if changed:
        case["source"]["fields"] = {"new": "b"}
    write(path, case)
    write(tmp_path / "manifest.json", order)
    diff = compare_runs(before, evaluate_run(tmp_path))
    assert {k: v for k, v in diff["inputs"].items() if v} == expected
    assert not diff["comparable"] and diff["counts"]["links"] is None


def test_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    save_run(tmp_path / "runs/test")
    write(tmp_path / "questions.json", questions(q=dict(terms={"habitat": "巣"})).model_dump())
    argv = ["builder", "quality", "--run", "test", "--questions", "questions.json"]
    monkeypatch.setattr(sys, "argv", argv)
    builder.main()
    assert json.loads(capsys.readouterr().out)["after"]["queries"]["q"]["hits"] == ["a"]
    monkeypatch.setattr(sys, "argv", argv + ["--from-run", "test", "--format", "markdown"])
    builder.main()
    assert "比較可" in capsys.readouterr().out
    write(tmp_path / "other.json", questions(q=dict(terms={"behavior": "行動"})).model_dump())
    monkeypatch.setattr(sys, "argv", argv + ["--from-run", "test", "--from-questions", "other.json"])
    builder.main()
    diff = json.loads(capsys.readouterr().out)["diff"]
    assert diff["queries"]["q"] == dict(changed=["terms"], delta=None)
