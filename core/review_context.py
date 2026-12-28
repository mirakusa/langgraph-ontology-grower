"""一問の表示に必要な情報と、判定履歴から導く承認可否。DB は参照しない。"""

from core.model import uid

OPERATIONS = {"FACT", "REL", "CONCEPT", "LINK", "ALIAS", "IS_A"}


def context(case, row, operations, concepts, facts):
    """名前で個体をまとめず、関係・分類の両端と別名の方向を元の ID で特定する。"""
    body, op = row["body"], row["op"]
    local = row["local_id"]
    if op == "LINK":
        local = facts.get(body.get("a"), {}).get("local_id")
    if not local and op in {"CONCEPT", "ALIAS", "IS_A"}:
        for dep in row["deps"]:
            parent = operations.get(dep, {})
            if parent.get("op") == "FACT":
                local = parent["body"].get("local_id")
                break
    extraction = case.get("extraction", {})
    nodes = {n["id"]: n for n in extraction.get("nodes", [])}
    node = nodes.get(local, {})
    candidates = case.get("candidates", {}).get(local, [])
    target = body.get("candidate_id")
    if op == "ALIAS":
        target = body.get("id")
    elif op in {"LINK", "IS_A"}:
        target = body.get("b")

    def concept(key):
        # 提示順ではなく、操作が指す概念だけを採用する。
        match = next((c for c in candidates if c["id"] == key), None)
        return match or concepts.get(key, {})

    left = concept(body.get("a")) if op == "IS_A" else facts.get(body.get("a"), {})
    right = facts.get(body.get("b"), {}) if op == "REL" else concept(target)
    if op == "LINK":
        node = left
    elif op == "FACT":
        node = body
    links = []
    if op == "FACT":
        for edge in extraction.get("relationships", []):
            if local in (edge["source"], edge["target"]):
                outgoing = edge["source"] == local
                other = edge["target" if outgoing else "source"]
                links.append(dict(outgoing=outgoing, type=edge["type"], node=nodes.get(other, {})))

    row.update(
        local_id=local,
        candidates=candidates,
        candidate_id=target,
        label=node.get("label") or body.get("label") or body.get("name"),
        node=node,
        links=links,
        left=left.get("label") or left.get("name"),
        right=right.get("label") or right.get("name"),
        left_node=left,
        right_node=right,
        before=None,
    )
    if row["category"] == "new_parent":
        row["before"] = dict(name=row["name"], candidate_id=target)
    elif op == "ALIAS":
        row["before"] = dict(name=body.get("name"))
        row["label"] = body.get("name")
    if not op and row["category"] == "invalid":
        row["hold"], row["reason"] = row["reason"], body.get("reason", "")


def restriction(row):
    category, op = row["category"], row["op"]
    if category == "invalid":
        return "検証エラー：" + (row["hold"] or "操作を検証できません。")
    if category == "hold":
        return "照合が未確定で、承認できる操作がありません。"
    if category == "new_parent":
        return "上位概念の新設には、個別の分類とは別の検討が必要です。"
    if category != "review" or op not in OPERATIONS:
        return "この変更は通常の承認の対象外です。"
    if (
        (op in {"REL", "IS_A", "LINK"} and not row["left"])
        or (op in {"ALIAS", "REL", "IS_A", "LINK"} and not row["right"])
        or (op in {"ALIAS", "CONCEPT", "FACT"} and not row["label"])
    ):
        return "提案の対象を特定できません。"
    return None


def resolve(items, confirmed):
    """未反映の承認もレビューの前提にできるが、訂正前の承認を後続へ引き継がない。"""
    accepted = dict(confirmed)
    for rid, row in items.items():
        row["restriction"] = restriction(row)
        last = row["history"][-1] if row["history"] else None
        row["decision"] = last["decision"] if last and last["version"] == row["version"] else None
        row["prerequisites"] = [uid(row["source"], key) for key in row["deps"]]

    # 依存順でない履歴や循環にも対応。到達できない承認は再確認に戻す。
    pending = {rid for rid, row in items.items() if row["decision"] == "approve" and not row["restriction"]}
    while pending:
        ready = set()
        for rid in pending:
            row = items[rid]
            deps = row["prerequisites"]
            last = row["history"][-1]
            if all(key in accepted for key in deps) and (
                "approved_by" not in last or last["approved_by"] == [accepted[key] for key in deps]
            ):
                accepted[rid] = last["decision_id"]
                ready.add(rid)
        if not ready:
            break
        pending -= ready

    for rid, row in items.items():
        row["waiting"] = [key for key in row["prerequisites"] if key not in accepted]
        row["approved_by"] = [accepted.get(key) for key in row["prerequisites"]]
        row["prerequisites_version"] = uid(row["approved_by"], row["left_node"], row["right_node"])
        row["can_approve"] = not row["restriction"] and not row["waiting"]
        if row["decision"] == "approve" and rid not in accepted:
            row["decision"] = None
        row["recheck"] = bool(row["history"]) and not row["decision"]
