from concurrent.futures import ThreadPoolExecutor
from threading import Thread

import httpx
import pytest
from test_pending import save_case
from test_workflow import DOMAIN, Fake, source

from core.batch import batch
from core.files import append, lines, read, write
from core.human_review import Conflict, Judgment, Reviews, Selection, catalog
from core.model import uid
from core.pending import aggregate_pending
from core.rules import issue
from human_review import server
from providers.store import Memory

TARGET = Selection(domain="hiyari", run="demo")
HTML = "<img src=x onerror=alert(1)>"


def sample(runs, selection=TARGET):
    root = runs / selection.run
    docs = {}
    for sid in ("one", "two"):
        save_case(root, sid, [("p", "親案", "Entity", "other", "a")], selection.domain)
        path = root / "cases" / (sid + ".json")
        case = read(path)
        docs[sid] = case["source"]
        case["source"]["fields"]["text"] = HTML
        case["extraction"]["evidence"][0]["quote"] = HTML
        case["approved"] = [dict(id="op", op="FACT", body=dict(id="f", local_id="p", label="親案"))]
        case["held"].append(
            dict(
                id="alias",
                op="ALIAS",
                category="review",
                body=dict(id="a", name="別称"),
                reason="提案の理由",
                hold="意味を確認",
                deps=["op"],
                evidence=[],
            )
        )
        write(path, case)
    write(root / "manifest.json", list(docs))
    write(root / "inputs.json", docs)
    write(
        root / "settings.json",
        dict(
            run=selection.run,
            domain=dict(name=selection.domain),
            pipeline_version=4,
            input_versions={k: uid(v) for k, v in docs.items()},
        ),
    )
    return root


def request(data, decision="hold", revision=None, index=0):
    rid, row = list(data["items"].items())[index]
    history = row["history"]
    return Judgment(
        domain=data["domain"],
        run=data["run"],
        review_id=rid,
        version=row["version"],
        previous_id=history[-1]["decision_id"] if history else None,
        decision=decision,
        reason="  根拠を確認  ",
        revision=revision,
    )


def test_resume_and_isolation(tmp_path):
    root = sample(tmp_path)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    service = Reviews(tmp_path)
    data = service.load(TARGET)
    rid, sibling = data["groups"][0]["review_ids"]
    assert data["items"][rid]["hold"] == ""
    original = data["items"][rid]["proposal"]
    ids = []
    with pytest.raises(ValueError):
        service.save(request(data, "approve"))  # 親の新設は通常承認できない
    for action in ("hold", "reject", "revise"):
        edit = dict(name="修正案", candidate_id="b") if action == "revise" else None
        record = service.save(request(data, action, edit))
        assert record["previous_id"] == (ids[-1] if ids else None)
        assert record["reason"] == "根拠を確認" and record["proposal"] == original
        assert record["input_version"] == read(root / "settings.json")["input_versions"]["one"]
        assert record["proposal_version"] == uid(original)
        assert record["after"] == edit
        ids.append(record["decision_id"])
        data = Reviews(tmp_path).load(TARGET)
        assert data["items"][rid]["history"][-1] == record
        assert data["items"][sibling]["history"] == []
        assert data["counts"] == aggregate_pending(root)["counts"]
    assert len(set(ids)) == len(lines(service.path(TARGET))) == 3
    assert record["before"] == dict(name="親案", candidate_id="a")
    alias = service.save(request(data, "revise", dict(name="新表記"), 1))
    assert (
        service.save(request(service.load(TARGET), "approve", index=1))["previous_id"]
        == alias["decision_id"]
    )
    assert alias["before"] == dict(name="別称") and alias["after"] == dict(name="新表記")
    assert data["items"][alias["review_id"]]["right"] == "子甲"
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    for other in [Selection(domain="bird", run="birds"), Selection(domain="hiyari", run="second")]:
        sample(tmp_path, other)
        assert not service.load(other)["items"][rid]["history"]
        assert service.save(request(service.load(other)))["previous_id"] is None
    assert catalog(tmp_path)["bird"]["runs"] == ["birds"]
    with pytest.raises(ValueError):
        service.load(Selection(domain="bird", run="demo"))


@pytest.mark.parametrize(
    "edit",
    [
        None,
        dict(name="親案", candidate_id="a"),
        dict(name="　", candidate_id="b"),
        dict(name="案", candidate_id="absent"),
        dict(name="案"),
        dict(name="案", fields={}),
    ],
)
def test_invalid_revision(tmp_path, edit):
    sample(tmp_path)
    service = Reviews(tmp_path)
    data = service.load(TARGET)
    with pytest.raises(ValueError):
        service.save(request(data, "revise", edit))
    with pytest.raises(ValueError):
        service.save(request(data, "approve", dict(name="改")))
    with pytest.raises(ValueError):
        service.save(request(data, "revise", dict(name="改", candidate_id="b"), 1))
    assert not service.path(TARGET).exists()


def test_missing_evidence_candidate_and_restricted_approval(tmp_path):
    root = sample(tmp_path)
    path = root / "cases/one.json"
    case = read(path)
    del case["candidates"]
    case["extraction"]["evidence"] = []
    case["held"].append(issue("再編", {"local_id": "p"}, "merge"))
    write(path, case)
    service = Reviews(tmp_path)
    data = service.load(TARGET)
    parent, _, major, *_ = data["items"].values()
    assert not parent["evidence"] and not parent["candidates"] and parent["target"] is None
    assert not major["can_approve"]
    with pytest.raises(ValueError):
        service.save(request(data, "approve", index=2))
    service.save(request(data, "hold", index=2))
    for rid in data["items"]:
        append(root / "reviews.jsonl", id=rid, decision="reject")
    assert service.load(TARGET)["counts"]["pending"] == 0


def test_cli_does_not_invalidate_another_judgment(tmp_path):
    root = sample(tmp_path)
    service = Reviews(tmp_path)
    data = service.load(TARGET)
    first = request(data)
    alias = request(data, index=1)
    saved = service.save(first)
    append(root / "reviews.jsonl", id=alias.review_id, decision="reject")
    items = service.load(TARGET)["items"]
    assert alias.review_id not in items
    assert items[first.review_id]["version"] == saved["version"]
    assert items[first.review_id]["history"] == [saved]


def test_symlinks_cannot_redirect_reads_or_saves(tmp_path):
    root = sample(tmp_path)
    service = Reviews(tmp_path)
    first = request(service.load(TARGET))
    service.storage.symlink_to(root / "cases", target_is_directory=True)
    with pytest.raises(ValueError):
        service.save(first)
    assert not (root / "cases/hiyari").exists()
    with pytest.raises(ValueError):
        service.load(TARGET)
    (root / "reviews.jsonl").symlink_to(root / "inputs.json")
    with pytest.raises(ValueError):
        Reviews(tmp_path, tmp_path / "other").load(TARGET)


def test_shared_dependencies_are_not_resolved(tmp_path):
    fake = Fake()
    for node in fake.data["nodes"][:2]:
        node["uncertain"] = True
    root = tmp_path / TARGET.run
    batch(root, {"s": source("s")}, DOMAIN, fake, Memory())
    service = Reviews(tmp_path)
    data = service.load(TARGET)
    rows = data["items"]
    by_local = {r["local_id"]: r for r in rows.values() if r["op"] == "FACT"}
    shared = set(by_local["E1"]["impacts"]) & set(by_local["V"]["impacts"])
    assert len(shared) == 1
    dependent = shared.pop()
    service.save(request(data, "approve"))
    assert not service.load(TARGET)["items"][dependent]["history"]
    for rid in rows[dependent]["pending_deps"]:
        append(root / "reviews.jsonl", id=rid, decision="approve")
    remaining = service.load(TARGET)["items"]
    assert remaining[dependent]["dependent"] and not remaining[dependent]["pending_deps"]
    assert remaining[dependent]["can_approve"]


@pytest.mark.parametrize("change", ["proposal", "source", "inputs", "resolved", "candidates"])
def test_stale_view(tmp_path, change):
    root = sample(tmp_path)
    service = Reviews(tmp_path)
    first = request(service.load(TARGET))
    path = root / "cases/one.json"
    case = read(path)
    if change == "proposal":
        case["held"][0]["reason"] = "変更"
    elif change == "source":
        case["source"]["fields"]["text"] = "変更"
    elif change == "inputs":
        write(root / "inputs.json", {})
    elif change == "resolved":
        append(root / "reviews.jsonl", id=first.review_id, decision="approve")
    else:
        case["candidates"]["p"].pop()
    write(path, case)
    with pytest.raises(Conflict):
        service.save(first)
    assert not service.path(TARGET).exists()


def test_concurrent_duplicate_and_failed_storage(tmp_path, monkeypatch):
    sample(tmp_path)
    service = Reviews(tmp_path)
    data = service.load(TARGET)
    first = request(data)

    def submit(_):
        try:
            return Reviews(tmp_path).save(first)
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(bool(result) for result in pool.map(submit, range(2))) == 1
    with pytest.raises(Conflict):
        service.save(request(data, "hold"))
    path = service.path(TARGET)
    saved = path.read_bytes()

    def fail(*args):
        raise OSError("full")

    monkeypatch.setattr("core.human_review.os.replace", fail)
    with pytest.raises(OSError):
        service.save(request(service.load(TARGET), "reject"))
    assert path.read_bytes() == saved


def test_http_boundary(tmp_path, monkeypatch):
    root = sample(tmp_path)
    service = Reviews(tmp_path)
    with server(service) as httpd:
        # 起動後に作業ツリーが切り替わっても起動時の画面一式を配信する。
        monkeypatch.setattr("human_review.ASSETS", tmp_path / "missing")
        thread = Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{httpd.server_port}"
            with httpx.Client(base_url=origin, trust_env=False) as client:
                page = client.get("/")
                assert page.status_code == 200
                assert "/review.js" in page.text
                for path, mime in [
                    ("/review.js", "text/javascript"),
                    ("/proposal.js", "text/javascript"),
                    ("/review.css", "text/css"),
                ]:
                    asset = client.get(path)
                    assert asset.status_code == 200 and asset.content
                    assert asset.headers["content-type"].startswith(mime)
                assert (
                    HTML not in page.text
                    and "default-src 'self'" in page.headers["content-security-policy"]
                )
                assert client.get("/settings.json").status_code == 404
                assert client.get("/api/runs", headers={"Host": "example.org"}).status_code == 403
                url = "/api/review?domain=hiyari&run="
                assert client.get(url + "..%2Fdemo").status_code == 400
                response = client.get(url + "demo")
                assert response.headers["content-type"].startswith("application/json")
                assert response.json()["sources"]["one"]["fields"]["text"] == HTML
                body = request(response.json()).model_dump()

                def post(origin=origin, **extra):
                    return client.post("/api/decisions", headers={"Origin": origin}, json=body | extra)

                assert post("https://example.org").status_code == 403
                for bad in [
                    dict(reason=" "),
                    dict(decision="approve"),  # 親の新設を直接送っても承認不可
                    dict(decision="reject", reviewer_reason_code="alias_broader"),
                    dict(decision="other"),
                    dict(run="../demo"),
                    dict(domain="bird"),
                    dict(source="two"),
                    dict(path="/tmp"),
                ]:
                    assert post(**bad).status_code == 400
                assert post(review_id="unknown").status_code == 409
                assert post(reason=HTML).status_code == 201
                assert post().status_code == 409
                assert len(lines(service.path(TARGET))) == 1
                assert not (root / "reviews.jsonl").exists()
        finally:
            httpd.shutdown()
            thread.join()


@pytest.mark.parametrize("code", ["alias_broader", "alias_narrower", "distinct", "other", None])
@pytest.mark.parametrize("comment", [None, "他の事例では意味が違う"])
def test_alias_feedback(tmp_path, code, comment):
    root = sample(tmp_path)
    path = root / "cases/one.json"
    case = read(path)
    case["candidates"]["p"].reverse()
    write(path, case)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    service = Reviews(tmp_path)
    data = service.load(TARGET)
    payload = request(data, "reject", index=1).model_dump()
    payload.pop("reason")
    payload.update(reviewer_reason_code=code, reviewer_reason=comment)
    record = service.save(Judgment(**payload))
    assert ("reviewer_reason_code" in record) == bool(code)
    assert ("reviewer_reason" in record) == bool(comment)
    assert record.get("reviewer_reason_code") == code
    assert record.get("reviewer_reason") == comment
    assert record["proposal"] == case["held"][1] and "reason" not in record
    rows = Reviews(tmp_path).load(TARGET)["items"]
    row = rows.pop(record["review_id"])
    assert (row["label"], row["right"]) == ("別称", "子甲")
    assert row["decision"] == "reject" and row["history"] == [record]
    assert all(not other["history"] for other in rows.values())
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_reject_inapplicable_feedback_and_read_old_history(tmp_path):
    root = sample(tmp_path)
    service = Reviews(tmp_path)
    data = service.load(TARGET)
    alias = request(data, "reject", index=1).model_dump()
    parent = request(data, "reject").model_dump()
    for payload in [
        alias | dict(reviewer_reason_code="unknown"),
        parent | dict(reviewer_reason_code="other"),
        alias | dict(decision="approve", reviewer_reason_code="distinct"),
        alias | dict(decision="hold", reviewer_reason="別名却下の理由"),
        alias | dict(decision="approve", reason=None),
    ]:
        with pytest.raises(ValueError):
            service.save(Judgment(**payload))
    assert not service.path(TARGET).exists()
    append(
        service.path(TARGET),
        **{k: v for k, v in alias.items() if v is not None},
        previous_id=None,
        decision_id="old",
    )
    assert service.load(TARGET)["items"][alias["review_id"]]["decision"] == "reject"
    path = root / "cases/one.json"
    case = read(path)
    case["candidates"] = {}
    write(path, case)
    orphan = request(service.load(TARGET), "reject", index=1).model_dump()
    with pytest.raises(ValueError):
        service.save(Judgment(**(orphan | dict(reviewer_reason_code="other"))))
    assert len(lines(service.path(TARGET))) == 1


def dependency_sample(tmp_path):
    root = sample(tmp_path)
    path = root / "cases/one.json"
    case = read(path)
    fact = case["approved"].pop()
    fact.update(reason="", category="review", deps=[], hold="不確実", evidence=[])
    case["held"].insert(0, fact)
    case["held"].append(
        dict(
            id="link",
            op="LINK",
            body=dict(a="f", b="a"),
            reason="照合",
            category="review",
            deps=["op", "alias"],
            hold="依存操作が保留",
            evidence=[],
        )
    )
    write(path, case)
    return root


def test_prerequisites_and_corrections(tmp_path):
    dependency_sample(tmp_path)
    service = Reviews(tmp_path)

    def submit(index, decision):
        return service.save(request(service.load(TARGET), decision, index=index))

    for decision in ["hold", "reject"]:
        submit(0, decision)
        with pytest.raises(ValueError):
            submit(2, "approve")
    submit(0, "approve")
    with pytest.raises(ValueError):
        submit(3, "approve")
    submit(2, "approve")
    submit(3, "approve")
    submit(0, "reject")
    first, _, alias, link, *_ = service.load(TARGET)["items"].values()
    assert first["decision"] == "reject"
    assert alias["recheck"] and link["recheck"]
    assert not alias["can_approve"] and not link["can_approve"]
    submit(0, "approve")
    first, _, alias, link, *_ = service.load(TARGET)["items"].values()
    assert alias["can_approve"] and not alias["decision"] and not link["can_approve"]
    assert len(alias["history"]) == len(link["history"]) == 1


@pytest.mark.parametrize("decision", ["approve", "reject", "hold"])
def test_cli_prerequisites(tmp_path, decision):
    root = dependency_sample(tmp_path)
    service = Reviews(tmp_path)
    data = service.load(TARGET)
    parent = request(data)
    alias = request(data, "approve", index=2)
    append(root / "reviews.jsonl", id=parent.review_id, decision=decision)
    row = service.load(TARGET)["items"][alias.review_id]
    assert row["can_approve"] == (decision == "approve")
    if decision == "approve":
        assert service.save(alias)["approved_by"] == ["cli"]
    else:
        with pytest.raises(ValueError):
            service.save(alias)


@pytest.mark.parametrize("category", ["hold", "merge", "invalid"])
def test_non_review_categories(tmp_path, category):
    root = sample(tmp_path)
    path = root / "cases/one.json"
    case = read(path)
    case["held"][1]["category"] = category
    write(path, case)
    service = Reviews(tmp_path)
    data = service.load(TARGET)
    with pytest.raises(ValueError):
        service.save(request(data, "approve", index=1))
    service.save(request(data, "reject", index=1))


def test_stale_prerequisite_and_server_gate(tmp_path):
    dependency_sample(tmp_path)
    service = Reviews(tmp_path)
    data = service.load(TARGET)
    parent = request(data, "approve")
    service.save(parent)
    data = service.load(TARGET)
    child = request(data, "approve", index=2)
    child.prerequisites_version = data["items"][child.review_id]["prerequisites_version"]
    service.save(request(data, "reject"))
    with pytest.raises(Conflict):
        service.save(child)
    service.save(request(service.load(TARGET), "approve"))
    # 同じ「承認」に戻っても、古いタブで確認した承認とは別。
    with pytest.raises(Conflict):
        service.save(child)
    assert not service.load(TARGET)["items"][child.review_id]["history"]
