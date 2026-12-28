from core.files import append, lines, read, write
from core.model import uid
from core.rules import validate_changes
from providers.llm import Stop
from providers.store import Neo, statements


def pending_cases(root, *, decisions=None):
    """個別レビューと集約で同じ未解決判定を使い、集約時は抽出結果も参照できるようにする。"""
    if decisions is None:
        decisions = {r["id"]: r["decision"] for r in lines(root / "reviews.jsonl")}
    for sid in read(root / "manifest.json", []):
        case = read(root / "cases" / (sid + ".json"))
        if not case:
            continue
        queue = []
        for o in case["held"]:
            review_id = uid(sid, o["id"])
            if decisions.get(review_id) not in ("approve", "reject"):
                queue.append((review_id, o))
        if queue:
            yield sid, case, queue


def pending(root):
    for sid, case, queue in pending_cases(root):
        for review_id, o in queue:
            yield dict(
                id=review_id,
                source=sid,
                fields=case["source"]["fields"],
                candidates=case["candidates"],
                proposal=o,
                dependents=[x["id"] for x in case["held"] if o["id"] in x["deps"]],
            )


def decide(root, db, review_id, decision):
    item = next((x for x in pending(root) if x["id"] == review_id), None)
    if not item or decision not in ("approve", "reject", "hold"):
        raise Stop("review_not_found")
    sid = item["source"]
    o = item["proposal"]
    change = None
    if decision == "approve":
        if o["category"] != "review":
            raise Stop("manual_revision_required")
        # 個別に承認する。依存先を暗黙に承認しない。
        case = read(root / "cases" / (sid + ".json"))
        done = {x["id"] for x in case["approved"]}
        done.update(
            d["operation"]["id"] for d in lines(root / "reviews.jsonl") if d["decision"] == "approve"
        )
        if not set(o["deps"]) <= done:
            raise Stop("approve_dependencies_first")
        settings = read(root / "settings.json")
        if uid(case["source"]) != settings["input_versions"][sid]:
            raise Stop("input_changed")
        ops = [{**o, "approval": "human", "hold": ""}]
        change = uid(root.name, review_id, ops)
        if not db.has(change):
            rev = db.revision()
            errors = validate_changes(
                ops, db.snapshot(), sid, item["fields"], settings["domain"], settings["pipeline_version"]
            )
            if errors:
                raise Stop("stale_review: " + " ".join(errors.values()))
            if isinstance(db, Neo):
                write(root / "cypher" / (change + ".json"), list(statements(db.space, ops)))
            db.commit(change, ops, rev)
    append(
        root / "reviews.jsonl", id=review_id, source=sid, operation=o, decision=decision, change_id=change
    )
    return change
