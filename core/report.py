"""確定データとローカルの処理履歴から集計・人向け資料を再生成する。"""

from collections import Counter, defaultdict
from html import escape
from itertools import combinations

from core.files import lines, read, write
from core.model import encode
from core.review import decide, pending
from core.search import search
from providers.llm import Stop


def stats(root, snap):
    config = read(root / "settings.json")
    progress = read(root / "progress.json", {})
    counts = dict.fromkeys(["complete", "partial", "held", "failed", "unprocessed"], 0)
    fields_used = Counter()
    for k in config["order"]:
        case = read(root / "cases" / (k + ".json"))
        if case:
            counts[case["result"]] += 1
            fields_used.update(case["source"]["fields"].keys())
        elif (root / "missing" / (k + ".json")).exists() or (
            progress.get("error") and progress["next_id"] == k
        ):
            counts["failed"] += 1
        else:
            counts["unprocessed"] += 1
    calls = lines(root / "calls.jsonl")
    usage = {}
    for task in ("Extract", "Align"):
        rows = [c for c in calls if c["task"] == task]
        live = [c for c in rows if c["mode"] == "call"]
        usage[task] = dict(
            calls=len(live),
            retries=len(live) - len({r["source"] for r in live}),
            validation_retries=sum(r["attempt"] > 1 for r in live),
            cache=sum(c["mode"] == "cache" for c in rows),
            replay=sum(c["mode"] == "replay" for c in rows),
            status=dict(Counter(c["status"] for c in rows)),
            seconds=round(sum(c["seconds"] for c in live), 2),
        )
    queue = list(pending(root))
    return dict(
        mode=config["mode"],
        provider=config["llm"]["provider"],
        total=len(config["order"]),
        cases=counts,
        fields_used=dict(fields_used),
        usage=usage,
        concepts=len(snap["concepts"]),
        facts=dict(Counter(f["kind"] for f in snap["facts"])),
        edges=dict(Counter(e["op"] for e in snap["edges"])),
        pending=len(queue),
        reasons=dict(Counter(p["proposal"].get("hold") or p["proposal"]["category"] for p in queue)),
    )


def md(value):
    return escape(str(value)).replace("|", "&#124;").replace("\n", " ")


def table(row):
    return "| " + " | ".join(md(x) for x in row) + " |"


def concept_uses(snap):
    """直接分類した事例の集合。親への間接参照、同一事例の重複は数えない。"""
    uses = defaultdict(set)
    for edge in snap["edges"]:
        if edge["op"] == "LINK":
            uses[edge["b"]].add(edge["source"])
    return uses


def tbox(root, snap, stats):
    settings = read(root / "settings.json")
    legacy = settings["pipeline_version"] < 3
    concepts = {c["id"]: c for c in snap["concepts"]}
    uses = concept_uses(snap)
    ordered = sorted(concepts.values(), key=lambda c: (-len(uses[c["id"]]), c["name"]))
    content = [
        f"# 概念レビュー　{root.name}",
        "",
        f"確定概念 {len(concepts)} 件、保留操作 {stats['pending']} 件。利用数は個体数ではなく異なる事例の数。親は全件掲載。判断理由は初出時の照合に関するもので、原文の引用ではありません。",
        "旧形式では独立した定義がないため、定義欄を「—」とします。"
        if legacy
        else "定義は他の事例にも適用する概念の意味・範囲です。",
        "",
        "|概念ID|名称|種別|別名|親|由来・承認|初出|利用数|利用事例|定義|判断理由|",
        "|---|---|---|---|---|---|---|---:|---|---|---|",
    ]
    if note := settings.get("domain", {}).get("scope_note"):
        content[2:2] = [md(note), ""]
    for c in ordered:
        key = c["id"]
        content.append(
            table(
                [
                    key,
                    c["name"],
                    c["kind"],
                    "、".join(c["aliases"]) or "—",
                    "、".join(concepts[x]["name"] + " (" + x + ")" for x in c["parents"]) or "—",
                    c["origin"] + " / " + c["approval"],
                    c["source"],
                    len(uses[key]),
                    "、".join(sorted(uses[key])),
                    "—" if legacy else c["definition"],
                    c["reason"],
                ]
            )
        )
    roots = [c["name"] for c in ordered if not c["parents"]]
    content.extend(
        [
            "",
            "## 親が未設定の概念",
            "",
            md("、".join(roots) or "なし"),
            "",
            "## 階層の抜粋",
            "",
            "子から親に向かう矢印。",
            "",
        ]
    )
    tree = [(c["id"], p) for c in ordered for p in c["parents"]]
    if tree:
        content.append("```mermaid\ngraph LR")

        def display(k):
            return k + '["' + md(concepts[k]["name"]).replace("`", "") + '"]'

        for a, b in tree[:15]:
            content.append("  " + display(a) + " --> " + display(b))
        content.append("```")
    else:
        content.append("確定した IS_A なし")
    duplicates = []
    for a, b in combinations(ordered, 2):
        if a["kind"] != b["kind"] or a["id"] in b["parents"] or b["id"] in a["parents"]:
            continue
        if any(x in y or y in x for x in a["terms"] for y in b["terms"]):
            duplicates.append(f"- {md(a['name'])} ({a['id']}) ／ {md(b['name'])} ({b['id']})")
    content.extend(
        [
            "",
            "## 表記の重複候補",
            "",
            "同種の名称・別名の包含一致。親子を除外。自動統合しません。",
            "",
            *(duplicates or ["なし"]),
        ]
    )
    queue = list(pending(root))
    for title, types in [
        ("上位概念・再編", {"new_parent", "reparent", "redefine", "merge", "split", "delete"}),
        ("関係種別", {"new_relation"}),
    ]:
        notes = []
        for p in queue:
            proposal = p["proposal"]
            if proposal["category"] not in types:
                continue
            item = proposal["item"]
            # 上位概念案の affected_ids は照合時の全候補。子として指定したのは candidate_id のみ。
            ids = item.get("affected_ids", [])
            if proposal["category"] == "new_parent":
                ids = [item["candidate_id"]] if item.get("candidate_id") else []
            targets = "、".join(concepts.get(k, {}).get("name", "未確定") + " (" + k + ")" for k in ids)
            if proposal["category"] == "new_parent":
                targets = "子候補（未確定）: " + (targets or "指定なし")
            notes.append(f"- {p['source']}　{p['id']}　{md(proposal['reason'])}　{md(targets)}")
        content.extend(["", "## 保留中の" + title, "", *(notes or ["なし"])])
    content.extend(
        [
            "",
            "## 保留の内訳",
            "",
            "依存操作も1操作として数えます。個々の差分と根拠は [保留一覧](pending.json) にあります。",
            "",
            "|保留理由|件数|",
            "|---|---:|",
        ]
    )
    for reason, n in sorted(stats["reasons"].items(), key=lambda pair: -pair[1]):
        content.append(table([reason, n]))
    content.extend(
        ["", "## 事例順の変更", "", "|事例|追加|再利用・別名|当初の保留数|", "|---|---|---|---:|"]
    )
    for event in lines(root / "changes.jsonl"):
        new = [o["body"]["name"] for o in event["approved"] if o["op"] == "CONCEPT"]
        reuse = [
            concepts[o["body"]["b"]]["name"]
            for o in event["approved"]
            if o["op"] == "LINK" and o["body"]["decision"] in ("reuse", "alias")
        ]
        content.append(table([event["source"], "、".join(new), "、".join(reuse), len(event["held"])]))
    (root / "TBox.md").write_text("\n".join(content) + "\n")


def trace(root, snap, sid):
    case = read(root / "cases" / (sid + ".json"))
    if not case:
        return
    change = case.get("change_id")
    body = [
        f"# {sid} の処理記録",
        "",
        "ローカル閲覧用。引用は入力から抽出。概念の同定と分類理由はモデルによる判断。",
        "",
        case["source"]["metadata"].get("url", ""),
        "",
    ]
    if note := case.get("domain", {}).get("scope_note"):
        body.extend([md(note), ""])
    steps = [
        ("入力", case["source"]),
        ("中間表現", case["extraction"]),
        ("候補", case["candidates"]),
        ("照合", case.get("alignment")),
        ("確定差分", case["approved"]),
        ("保留", case["held"]),
        ("更新用 Cypher と引数", read(root / "cypher" / (str(change) + ".json"))),
        ("登録された事実と関係", {k: [x for x in v if x["source"] == sid] for k, v in snap.items()}),
    ]
    import json

    for label, data in steps:
        body.extend(
            ["## " + label, "", "```json", json.dumps(data, ensure_ascii=False, indent=2), "```", ""]
        )
    (root / ("trace-" + sid + ".md")).write_text("\n".join(body))


def report(root, snap):
    summary = stats(root, snap)
    write(root / "summary.json", summary)
    write(root / "snapshot.json", snap)
    write(root / "pending.json", list(pending(root)))
    tbox(root, snap, summary)
    for sid in read(root / "manifest.json")[:2]:
        trace(root, snap, sid)
    return summary


def command(a, root, db):
    settings = read(root / "settings.json")
    if not settings:
        raise Stop("unknown_run")
    if a.cmd == "report":
        print(encode(report(root, db.snapshot())))
    elif a.cmd == "search":
        if not a.terms:
            raise Stop("--terms 軸=語 ...")
        paths = search(db, settings["domain"]["axes"], dict(v.split("=", 1) for v in a.terms))
        write(root / "search.json", paths)
        print(encode(paths))
    elif a.decision:
        print(decide(root, db, a.id, a.decision))
    else:
        for p in pending(root):
            if not a.id or p["id"] == a.id:
                print(encode(p))
