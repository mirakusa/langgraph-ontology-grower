"""保留の読取専用集計。上位概念の見出しは比較用であり、同義性や親子関係を確定しない。"""

from collections import defaultdict

from core.model import norm
from core.report import md, table
from core.review import pending_cases


def case_items(sid, case, queue):
    extraction = case.get("extraction", {})
    nodes = {n["id"]: n for n in extraction.get("nodes", [])}
    quotes = {q["id"]: q for q in extraction.get("evidence", [])}
    ids = {o["id"]: rid for rid, o in queue}
    items = {}
    for rid, o in queue:
        # 操作には引用が直接入る。照合判断は local_id から元の抽出項目へ戻る。
        item = o.get("item", {})
        body = o.get("body", {})
        local = item.get("local_id", body.get("local_id"))
        node = nodes.get(local, {})
        refs = node.get("evidence", item.get("evidence", []))
        row = dict(
            source=sid,
            proposal_id=o["id"],
            category=o["category"],
            op=o.get("op"),
            body=body if "op" in o else {k: v for k, v in item.items() if k != "affected_ids"},
            local_id=local,
            reason=o["reason"],
            hold=o.get("hold", ""),
            evidence=o["evidence"] if "op" in o else [quotes[k] for k in refs if k in quotes],
            deps=o["deps"],
            pending_deps=[ids[k] for k in o["deps"] if k in ids],
            dependent=o.get("hold") == "依存操作が保留",
            impacts=[],
        )
        if o["category"] == "new_parent":
            options = case.get("candidates", {}).get(local, [])
            target = item.get("candidate_id")
            # affected_ids は取得した候補の集合。理由の自由文からも子候補を推測しない。
            row.update(
                name=node.get("label", ""),
                kind=node.get("kind", ""),
                role=node.get("role", ""),
                candidate_id=target,
                target=next((c for c in options if c["id"] == target), None),
                other_candidates=[c for c in options if c["id"] != target],
            )
        items[rid] = row

    # 未解決の依存辺だけをたどる。複数経路で届く同じ操作は起点ごとに一度だけ記録。
    for rid, row in items.items():
        if not row["dependent"]:
            continue
        stack = list(row["pending_deps"])
        seen = set()
        while stack:
            dep = stack.pop()
            if dep in seen:
                continue
            seen.add(dep)
            if items[dep]["dependent"]:
                stack.extend(items[dep]["pending_deps"])
            else:
                items[dep]["impacts"].append(rid)
    return items


def aggregate_pending(root, *, cases=None):
    items = {}
    buckets = defaultdict(list)
    if cases is None:
        cases = pending_cases(root)
    for sid, case, queue in cases:
        domain = case.get("domain", {}).get("name", "")
        rows = case_items(sid, case, queue)
        items.update(rows)
        for rid, row in rows.items():
            if row["category"] != "new_parent":
                continue
            key = (domain, row["kind"], row["role"], norm(row["name"]))
            # 出典の分類情報が欠けた提案同士を「不明」という一つの親にまとめない。
            buckets[key, None if all(key) else rid].append(rid)

    groups = []
    for ((domain, kind, role, name), _), reviews in buckets.items():
        sources = list(dict.fromkeys(items[r]["source"] for r in reviews))
        groups.append(
            dict(
                domain=domain,
                kind=kind,
                role=role,
                normalized_name=name,
                name=items[reviews[0]]["name"],
                source_count=len(sources),
                proposal_count=len(reviews),
                sources=sources,
                review_ids=reviews,
            )
        )
    groups.sort(key=lambda g: (-g["source_count"], g["domain"], g["kind"], g["normalized_name"], g["role"]))
    dependent = sum(row["dependent"] for row in items.values())
    counts = dict(
        pending=len(items),
        direct=len(items) - dependent,
        dependent=dependent,
        new_parent=sum(g["proposal_count"] for g in groups),
        groups=len(groups),
    )
    return dict(run=root.name, counts=counts, groups=groups, items=items)


def pending_markdown(result):
    c = result["counts"]
    items = result["items"]
    lines = [
        f"# 未解決の保留　{md(result['run'])}",
        "",
        f"保留 {c['pending']} 件（起点 {c['direct']} 件、依存による波及 {c['dependent']} 件）。"
        f"上位概念案 {c['new_parent']} 件を {c['groups']} 組に整理しました。",
        "",
        "出典事例数が多い順です。同名の提案を比較するための一覧で、親子関係は未確定です。",
        "",
        "|親候補|分野・種別・役割|事例数|提案数|出典|",
        "|---|---|---:|---:|---|",
    ]
    for g in result["groups"]:
        scope = " / ".join(g[k] or "不明" for k in ("domain", "kind", "role"))
        lines.append(
            table(
                [
                    g["name"] or "不明",
                    scope,
                    g["source_count"],
                    g["proposal_count"],
                    "、".join(g["sources"]),
                ]
            )
        )
    for g in result["groups"]:
        scope = " / ".join(g[k] or "不明" for k in ("domain", "kind", "role"))
        lines.extend(["", f"## {md(g['name'] or '不明')}（{g['source_count']}事例）　{md(scope)}"])
        for rid in g["review_ids"]:
            row = items[rid]
            target = row["target"]
            child = "指定なし"
            if target:
                child = f"{target['name']} ({target['id']})"
            elif row["candidate_id"]:
                child = "候補一覧に見つかりません: " + row["candidate_id"]
            others = "、".join(v["name"] for v in row["other_candidates"]) or "なし"
            lines.extend(
                [
                    "",
                    f"### {md(row['source'])} / {md(row['local_id'])}　{md(row['name'])}",
                    "",
                    f"- 指定された子候補：{md(child)}",
                    f"- その他の提示候補（対象とは限りません）：{md(others)}",
                    f"- 判断理由：{md(row['reason'])}",
                    f"- レビューID：{rid}　依存先：{md('、'.join(row['deps']) or 'なし')}　波及：{len(row['impacts'])}件",
                ]
            )
            for q in row["evidence"]:
                lines.append(f"- 引用 {md(q['id'])}（{md(q['field'])}）：{md(q['quote'])}")
            if not row["evidence"]:
                lines.append("- 引用：参照できません")
    lines.extend(
        [
            "",
            "## 保留の起点と波及",
            "",
            "波及数は未解決の依存操作を起点ごとに数えます。複数の起点から同じ操作に至る場合があります。",
            "",
            "|事例|操作・判断|保留理由|波及数|レビューID|",
            "|---|---|---|---:|---|",
        ]
    )
    for rid, row in items.items():
        if not row["dependent"]:
            lines.append(
                table(
                    [
                        row["source"],
                        row["op"] or row["category"],
                        row["hold"] or row["reason"],
                        len(row["impacts"]),
                        rid,
                    ]
                )
            )
    # 起点だけを個別に判断した後も、元の依存保留は自動で解除されない。
    traced = {rid for row in items.values() for rid in row["impacts"]}
    untraced = [rid for rid, row in items.items() if row["dependent"] and rid not in traced]
    if untraced:
        lines.extend(["", "## 未解決の起点が見つからない依存保留", ""])
        for rid in untraced:
            row = items[rid]
            lines.append(
                f"- {md(row['source'])}　{md(row['op'])}　{rid}　依存先：{md('、'.join(row['deps']))}"
            )
    return "\n".join(lines)
