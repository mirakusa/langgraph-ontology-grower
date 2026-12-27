"""保存グラフと事例の初回承認を照合する。再推論・再承認・DB 接続はしない。"""

from collections import Counter
from pathlib import Path

from core.files import read
from core.model import Strict, uid
from core.report import concept_uses
from core.search import search
from providers.store import Memory


class Question(Strict):
    # 検索軸の表示名ではなく、分野設定の role をキーにする。
    terms: dict[str, str]
    statuses: dict[str, list[str | None]] = {}
    positives: list[str] | None = None
    unknown: list[str] = []


class Questions(Strict):
    targets: list[str]
    queries: dict[str, Question]


def score(reader, cases, questions):
    if questions is None:
        return {}
    targets = set(questions.targets)
    available = targets.intersection(cases)
    facts = {f["id"]: f for f in reader.data["facts"]}
    results = {}
    for name, q in questions.queries.items():
        unknown = set(q.unknown)
        positives = set(q.positives or [])
        if not (unknown | positives) <= targets or unknown & positives:
            raise ValueError(f"{name}: 正例・判断不能の対象外IDまたは重複")
        if not q.statuses.keys() <= q.terms.keys() or not all(q.statuses.values()):
            raise ValueError(f"{name}: 状態条件の軸または値が不正")
        paths = search(reader, {role: role for role in q.terms}, q.terms)
        # 条件ごとに、実際に検索語に一致した事実の状態だけを見る。
        hits = {
            sid
            for sid in available.intersection(paths)
            if all(
                any(facts[p["fact"]].get("status") in allowed for p in paths[sid][role])
                for role, allowed in q.statuses.items()
            )
        }
        judged = available - unknown
        results[name] = dict(
            terms=q.terms,
            statuses={k: sorted(set(v), key=str) for k, v in q.statuses.items()},
            targets=sorted(targets),
            unavailable=sorted(targets - available),
            positives=sorted(positives) if q.positives is not None else None,
            unknown=sorted(unknown),
            hits=sorted(hits),
            missed=sorted((positives & judged) - hits) if q.positives is not None else None,
            false_hits=sorted((hits & judged) - positives) if q.positives is not None else None,
        )
    return results


def initial_graph(snapshot, cases):
    # 人の承認で増えた事実・親・別名を初回の検索に持ち込まない。
    records = {}
    for group, kind in (("facts", "FACT"), ("concepts", "CONCEPT"), ("edges", None)):
        for row in snapshot[group]:
            if row["op_id"] in records:
                raise ValueError(f"snapshot: 操作ID重複: {row['op_id']}")
            records[row["op_id"]] = (kind or row["op"], row)
    concepts = {c["id"]: c for c in snapshot["concepts"]}
    approved = []
    for sid, case in cases.items():
        for op in case["approved"]:
            body = op["body"]
            if op["op"] == "ALIAS":
                concept = concepts[body["id"]]
                matches = body["name"] in [concept["name"], *concept["aliases"]]
            else:
                kind, row = records.get(op["id"], (None, {}))
                matches = (
                    kind == op["op"]
                    and row["source"] == sid
                    and row.get("approval") != "human"
                    and all(row.get(k) == v for k, v in body.items())
                )
            if op["source"] != sid or not matches:
                raise ValueError(f"{sid}: snapshot と初回承認が不一致: {op['id']}")
            approved.append(op)

    # Memory の既存の表現を使い、初回分だけから検索用の親・別名を復元する。
    graph = Memory()
    nodes = [o for o in approved if o["op"] in ("CONCEPT", "FACT")]
    other = [o for o in approved if o["op"] not in ("CONCEPT", "FACT")]
    graph.commit("initial", nodes + other, 0)
    return graph


def case_metrics(sid, case, facts, links):
    held = case["held"]
    if any(o.get("source", sid) != sid for o in held):
        raise ValueError(f"{sid}: 保留操作の事例IDが不一致")
    held_facts = {o["body"]["local_id"]: o["body"]["id"] for o in held if o.get("op") == "FACT"}
    held_links = {o["body"]["a"] for o in held if o.get("op") == "LINK"}
    items = {}
    for node in case["extraction"]["nodes"]:
        local = node["id"]
        fact = facts.get((sid, local))
        target = links.get((sid, fact))
        if local in items:
            raise ValueError(f"{sid}: 抽出ID重複: {local}")
        if fact and local not in held_facts:
            state = "classified" if target else "fact_only"
        elif not fact and local in held_facts:
            state = "fact_held"
        else:
            # 未記録・矛盾は保留の根拠にならない。
            state = "unknown"
        items[local] = dict(
            state=state, concept=target, link_held=(fact or held_facts.get(local)) in held_links
        )
    states = Counter(item["state"] for item in items.values())
    ops = Counter(o["op"] for o in case["approved"])
    counts = dict(
        extracted=len(items),
        classified=states["classified"],
        fact_only=states["fact_only"],
        fact_held=states["fact_held"],
        unknown=states["unknown"],
        facts=ops["FACT"],
        concepts=ops["CONCEPT"],
        links=ops["LINK"],
        relations=ops["REL"],
        parents=ops["IS_A"],
        held_operations=len(held),
        dependent_holds=sum(o.get("hold") == "依存操作が保留" for o in held),
    )
    return dict(counts=counts, items=items, input_hash=uid(case["source"]["fields"]))


def ratio(n, d):
    return dict(numerator=n, denominator=d, value=n / d if d else None)


def evaluate_run(root: Path, questions: Questions | None = None):
    order = read(root / "manifest.json")
    snapshot = read(root / "snapshot.json")
    if not isinstance(order, list) or snapshot is None:
        raise ValueError(f"{root}: manifest.json または snapshot.json がありません")
    invalid = any(not isinstance(i, str) or not i or Path(i).name != i for i in order)
    if invalid or len(order) != len(set(order)):
        raise ValueError("manifest: 不正または重複した事例ID")
    cases = {}
    for sid in order:
        case = read(root / "cases" / (sid + ".json"))
        if case is not None:
            if case["source"]["source_id"] != sid:
                raise ValueError(f"{sid}: 事例IDが不一致")
            cases[sid] = case

    reader = initial_graph(snapshot, cases)
    graph = reader.data
    facts = {(f["source"], f["local_id"]): f["id"] for f in graph["facts"]}
    links = {(e["source"], e["a"]): e["b"] for e in graph["edges"] if e["op"] == "LINK"}
    if len(facts) != len(graph["facts"]) or len(links) != sum(e["op"] == "LINK" for e in graph["edges"]):
        raise ValueError("事実または分類の重複")
    if not links.keys() <= {(sid, fid) for (sid, _), fid in facts.items()}:
        raise ValueError("LINK の事例IDと事実が不一致")
    details = {sid: case_metrics(sid, case, facts, links) for sid, case in cases.items()}
    counts = Counter(total=len(order), processed=len(cases), unprocessed=len(order) - len(cases))
    for detail in details.values():
        counts.update(detail["counts"])
    uses = concept_uses(graph)
    return dict(
        run=root.name,
        stage="initial",
        order=order,
        unprocessed=[sid for sid in order if sid not in cases],
        cases=details,
        counts={k: counts[k] for k in COUNT_LABELS},
        rates=dict(
            fact_held=ratio(counts["fact_held"], counts["extracted"] - counts["unknown"]),
            unclassified=ratio(counts["fact_only"], counts["classified"] + counts["fact_only"]),
            shared=ratio(sum(len(ids) > 1 for ids in uses.values()), len(uses)),
        ),
        queries=score(reader, cases, questions),
    )


COUNT_LABELS = dict(
    total="入力事例",
    processed="処理済み事例",
    unprocessed="未処理・欠落事例",
    extracted="抽出項目",
    classified="分類済み",
    fact_only="事実のみ",
    fact_held="事実保留",
    unknown="判定不能",
    facts="確定事実",
    concepts="概念",
    links="LINK",
    relations="事例内関係",
    parents="上下関係",
    held_operations="保留操作",
    dependent_holds="うち依存保留",
)
