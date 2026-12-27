"""推論し直さず、保存済みの変更案に更新した承認規則を適用する。

元の履歴は維持し、別領域に確定分だけを再構築する。照合判断は変更しない。
"""

from core.batch import verify_first
from core.files import append, lines, read, write
from core.model import matches_contract, uid
from core.rules import partition, validate_changes
from providers.llm import Stop
from providers.store import Neo, statements


def recheck(src, root, db):
    old = read(src / "settings.json")
    if src == root or not old or old["mode"] in ("recheck", "replay"):
        raise Stop("invalid_recheck_source")
    if not matches_contract(old):
        raise Stop("recheck_contract_mismatch")
    if lines(src / "reviews.jsonl"):
        raise Stop("source_has_human_decisions")
    docs = read(src / "inputs.json")
    order = old["order"]
    history = lines(src / "changes.jsonl")
    if [c["source"] for c in history] != [k for k in order if docs[k]]:
        raise Stop("incomplete_source")
    settings = {
        **old,
        "mode": "recheck",
        "run": root.name,
        "original_run": src.name,
        "original_changes": uid(history),
        "pipeline_version": max(2, old["pipeline_version"]),
    }
    if read(root / "settings.json"):
        if read(root / "settings.json") != settings:
            raise Stop("different_recheck")
    elif db.revision():
        raise Stop("space_not_empty")
    write(root / "settings.json", settings)
    write(root / "manifest.json", order)
    write(root / "inputs.json", docs)
    finished = {c["source"]: c for c in lines(root / "changes.jsonl")}
    for pos, sid in enumerate(order, 1):
        if sid in finished:
            key = finished[sid]["change_id"]
            if key and not db.has(key):
                raise Stop("missing_ledger")
            continue
        if not docs[sid]:
            write(root / "missing" / (sid + ".json"), read(src / "missing" / (sid + ".json")))
            continue
        c = read(src / "cases" / (sid + ".json"))
        orig = next(x for x in history if x["source"] == sid)
        if (
            uid(c["source"]) != old["input_versions"][sid]
            or c["approved"] != orig["approved"]
            or c["held"] != orig["held"]
        ):
            raise Stop("input_or_diff_changed")
        # 既存の保留を解除せず、新しい検証で問題のある操作だけを追加で隔離。
        plan = root / "plans" / (sid + ".json")
        saved = read(plan)
        if not saved:
            rev = db.revision()
            errors = validate_changes(
                c["approved"],
                db.snapshot(),
                sid,
                c["source"]["fields"],
                settings["domain"],
                settings["pipeline_version"],
            )
            ready, held = partition(c["approved"], errors, c["held"], settings["pipeline_version"])
            key = uid(root.name, c["version"], ready) if ready else None
            saved = dict(approved=ready, held=held, revision=rev, change_id=key, recheck_errors=errors)
            write(plan, saved)
        key = saved["change_id"]
        if key:
            if isinstance(db, Neo):
                write(root / "cypher" / (key + ".json"), list(statements(db.space, saved["approved"])))
            db.commit(key, saved["approved"], saved["revision"])
        result = ("partial" if key else "held") if saved["held"] else "complete"
        case = {**c, **saved, "result": result, "applied": bool(key), "original_change_id": c["change_id"]}
        write(root / "cases" / (sid + ".json"), case)
        append(
            root / "changes.jsonl",
            source=sid,
            result=result,
            change_id=key,
            approved=saved["approved"],
            held=saved["held"],
            original_change_id=c["change_id"],
            additional_holds=len(saved["held"]) - len(c["held"]),
        )
        write(root / "progress.json", dict(completed=pos, next_id=order[pos] if pos < len(order) else None))
    if len(order) >= 2:
        verify_first(root, order[:2], db)
    write(root / "snapshot.json", db.snapshot())
