"""検索条件と評価用IDは推論から隔離する。ここで得た結果は登録しない。"""

import json

from core.files import read, write
from core.model import OCCURRED
from core.search import search


def purpose_paths(reader, axes, terms):
    """機器・設備と同じ通過イベントの確定引用で作業目的の字面を確認する。"""
    if set(terms) != {"機器", "設備", "作業"} or not terms["作業"].strip():
        return {}
    paths = search(reader, axes, {k: v for k, v in terms.items() if k != "作業"})
    graph = reader.snapshot()
    facts = {n["id"]: n for n in graph["facts"]}
    result = {}
    for sid, targets in paths.items():
        roles = {k: {x["fact"] for x in paths} for k, paths in targets.items()}
        rels = [r for r in graph["edges"] if r["op"] == "REL" and r["source"] == sid]
        for through in rels:
            if through["type"] != "THROUGH" or through["b"] not in roles["設備"]:
                continue
            event = facts[through["a"]]
            actors = [
                r
                for r in rels
                if r["type"] == "ACTOR" and r["a"] == event["id"] and r["b"] in roles["機器"]
            ]
            quotes = [q for q in json.loads(event["evidence"]) if terms["作業"] + "するため" in q["quote"]]
            if actors and quotes:
                result.setdefault(sid, []).append(
                    dict(
                        event=event["id"],
                        equipment=actors,
                        facility=through,
                        purpose_quote=quotes,
                        match="確定した通過の引用中の目的表現。作業イベントの確定や完了を意味しない",
                    )
                )
    return result


def evaluate(root, reader, comparison=None):
    graph = reader.snapshot()
    settings = read(root / "settings.json")
    axes = settings["domain"]["axes"]
    terms = {"機器": "フォークリフト", "設備": "シャッター", "作業": "運搬"}
    checks = {
        "three_roles": search(reader, axes, terms),
        "purpose_evidence": purpose_paths(reader, axes, terms),
    }
    for sid in ("0263", "0220", "0393", "0321"):
        case = read(root / "cases" / (sid + ".json"))
        if not case:
            continue
        facts = {f["id"]: f for f in graph["facts"] if f["source"] == sid}
        rels = [r for r in graph["edges"] if r["op"] == "REL" and r["source"] == sid]

        def targets(i, typ):
            return [facts[r["b"]] for r in rels if r["a"] == i and r["type"] == typ]

        def occurs(label, status):
            return any(label in n["label"] and n.get("status") == status for n in facts.values())

        def belongs(label, typ, target):
            return any(
                label in n["label"]
                and n.get("status") in OCCURRED
                and any(target in x["label"] for x in targets(i, typ))
                for i, n in facts.items()
            )

        if sid == "0263":
            checks[sid] = dict(
                attempt=occurs("横断", "attempted"),
                near_miss=occurs("衝突", "near_miss"),
                negated=occurs("停止", "negated"),
                through=belongs("通過", "THROUGH", "シャッター"),
                no_warehouse=not any("倉庫" in n["label"] for n in case["extraction"]["nodes"]),
            )
            if comparison:
                other = read(comparison / "cases" / (sid + ".json"))
                if other and set(other["source"]["fields"]) == {"title"} and other["extraction"]["nodes"]:
                    checks["title_only"] = not any(
                        "シャッター" in n["label"] for n in other["extraction"]["nodes"]
                    )
        elif sid == "0220":
            trucks = {
                i for i, n in facts.items() if "フォークリフト" in n["label"] and n["kind"] == "Entity"
            }
            high = {
                x["id"] for i, n in facts.items() if "高荷" in n["label"] for x in targets(i, "STATE_OF")
            }
            checks[sid] = dict(
                two=len(trucks) == 2,
                collision=len(trucks) == 2
                and any(
                    n.get("status") in OCCURRED
                    and "衝突" in n["label"]
                    and trucks <= {x["id"] for x in targets(i, "PARTICIPANT")}
                    for i, n in facts.items()
                ),
                one_high_load=len(high) == 1
                and high == {i for i in trucks if "カウンター" in facts[i]["label"]},
            )
        elif sid == "0393":
            # 出来事名だけの一致では判定せず、当事者と発生状態を同時に照合する。
            carts = {k for k, n in facts.items() if n["kind"] == "Entity" and "台車" in n["label"]}
            falls = []
            for k, n in facts.items():
                if n["kind"] != "Event" or not any(
                    word in n["label"] for word in ("転倒", "将棋倒し", "横転")
                ):
                    continue
                participants = targets(k, "ACTOR") + targets(k, "PARTICIPANT")
                falls.append(
                    dict(label=n["label"], status=n["status"], actors=[x["id"] for x in participants])
                )
            checks[sid] = dict(
                carts=len(carts),
                cart_fall=len(carts) == 2
                and any(f["status"] in OCCURRED and set(f["actors"]) == carts for f in falls),
                worker_near_miss=any(
                    f["status"] == "near_miss"
                    and f["actors"]
                    and all(facts[k]["role"] == "person" for k in f["actors"])
                    for f in falls
                ),
                paths=falls,
            )
        else:
            checks[sid] = dict(frozen=belongs("凍結", "STATE_OF", "路面"))
    write(root / "verification.json", checks)
    return checks
