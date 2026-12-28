"""登録後のグラフを読み直し、原文・操作履歴・適用記録と照合する。"""

import json
from collections import Counter, defaultdict

from core.files import lines, read, write
from core.model import uid
from core.rules import AGENTS, compatible, cyclic, requires_actor, supported, valid_relation


def audit(root, reader, playback=None):
    config = read(root / "settings.json")
    snap = reader.snapshot()
    inputs = read(root / "inputs.json")
    issues = []
    warnings = []
    ops = {}
    commits = []
    approved = lines(root / "changes.jsonl")
    reviews = lines(root / "reviews.jsonl")

    def check(condition, kind, item):
        if not condition:
            issues.append(dict(kind=kind, item=item))

    # 適用履歴と JSONL の差分を突き合わせる。
    for c in approved:
        sid = c["source"]
        check(uid(inputs[sid]) == config["input_versions"][sid], "version", sid)
        if c["change_id"]:
            check(c["change_id"] == uid(root.name, uid(inputs[sid]), c["approved"]), "change_id", sid)
            commits.append((c["change_id"], c["approved"]))
        for o in c["approved"]:
            check(set(o["deps"]) <= ops.keys(), "unresolved_dependency", o["id"])
            check(o["id"] not in ops, "duplicate_operation", o["id"])
            ops[o["id"]] = o
    for row in reviews:
        if row["decision"] == "approve":
            o = {**row["operation"], "approval": "human", "hold": ""}
            check(set(o["deps"]) <= ops.keys(), "review_dependency", o["id"])
            ops[o["id"]] = o
            commits.append((row["change_id"], [o]))
    ledger = reader.ledger()
    check(len(ledger) == len(commits), "commit_count", len(ledger))
    for key, diff in commits:
        check(ledger.get(key) == diff, "ledger_diff", key)
    by_op = {x["op_id"]: x for rows in snap.values() for x in rows}
    check(len(by_op) == sum(map(len, snap.values())), "duplicate_op_id", None)
    check(
        set(by_op) == {k for k, o in ops.items() if o["op"] != "ALIAS"},
        "unexpected_or_missing_operations",
        None,
    )
    facts = {n["id"]: n for n in snap["facts"]}
    concepts = {n["id"]: n for n in snap["concepts"]}
    parents = {k: v["parents"] for k, v in concepts.items()}
    for k, o in ops.items():
        if o["op"] == "ALIAS":
            c = concepts[o["body"]["id"]]
            check(o["body"]["name"] in [c["name"], *c["aliases"]], "alias", k)
        elif k in by_op:
            x = by_op[k]
            check(
                x["source"] == o["source"] and all(x.get(a) == b for a, b in o["body"].items()),
                "payload",
                k,
            )
            check(
                json.loads(x["evidence"]) == o["evidence"]
                and supported(o["evidence"], inputs[o["source"]]["fields"]),
                "quote",
                k,
            )
            check(
                x["origin"] == o["origin"] and x["approval"] == o.get("approval", "auto"), "provenance", k
            )
    linked = Counter()
    relations = defaultdict(set)
    for e in snap["edges"]:
        a, b = e["a"], e["b"]
        if e["op"] == "LINK":
            linked[a] += 1
            check(
                a in facts
                and b in concepts
                and facts[a]["kind"] == concepts[b]["kind"]
                and compatible(config["domain"], facts[a], concepts[b]),
                "classification",
                e["op_id"],
            )
        elif e["op"] == "REL":
            relations[a].add(e["type"])
            check(
                a in facts
                and b in facts
                and facts[a]["source"] == facts[b]["source"] == e["source"]
                and valid_relation(config["domain"], e["type"], facts[a], facts[b]),
                "relation",
                e["op_id"],
            )
        elif e["op"] == "IS_A":
            check(
                a in concepts
                and b in concepts
                and not cyclic(parents, a, b)
                and compatible(config["domain"], concepts[a], concepts[b], parent=True),
                "cycle_or_endpoint",
                e["op_id"],
            )
        else:
            check(False, "edge_type", e["op_id"])
    for k, n in facts.items():
        check(linked[k] <= 1, "duplicate_link", k)
        if n["kind"] == "State" and "STATE_OF" not in relations[k]:
            warnings.append(dict(source=n["source"], name=n["label"], reason="状態対象未確定"))
        if (
            n["kind"] == "Event"
            and requires_actor(config["domain"], n["role"], config["pipeline_version"])
            and not relations[k] & AGENTS
        ):
            warnings.append(dict(source=n["source"], name=n["label"], reason="主体未確定"))
    if playback:
        other = lines(playback / "changes.jsonl")
        for key in ("source", "result", "approved", "held"):
            check([c[key] for c in approved] == [c[key] for c in other], "replay_mismatch", key)
    result = dict(
        cases=len(approved),
        commits=len(commits),
        operations=len(ops),
        verified_records=len(by_op),
        replay=playback.name if playback else None,
        errors=issues,
        warnings=warnings,
    )
    write(root / "audit.json", result)
    return result
