from collections import defaultdict

from core.model import norm
from providers.store import Reader


def search(reader: Reader, axes: dict, terms: dict, *, statuses=None):
    """実在する INSTANCE_OF から上位方向にだけ進み、同一事例内で積をとる。"""
    if not terms or any(k not in axes or not norm(v) for k, v in terms.items()):
        raise ValueError("検索軸")
    statuses = statuses or {}
    if not statuses.keys() <= terms.keys() or not all(statuses.values()):
        raise ValueError("状態条件の軸または値が不正")
    graph = reader.snapshot()
    facts = {f["id"]: f for f in graph["facts"]}
    concepts = {c["id"]: c for c in graph["concepts"]}
    matches = defaultdict(lambda: defaultdict(list))
    for r in graph["edges"]:
        if r["op"] != "LINK":
            continue
        f = facts[r["a"]]
        for axis, word in terms.items():
            if f["role"] != axes[axis]:
                continue
            # 同じ事例にある別の作業の状態で検索条件を満たさないよう、事実ごとに絞る。
            if axis in statuses and f.get("status") not in statuses[axis]:
                continue
            stack = [[r["b"]]]
            while stack:
                path = stack.pop()
                c = concepts[path[-1]]
                if norm(word) in c["terms"]:
                    matches[f["source"]][axis].append(
                        dict(
                            fact=f["id"],
                            local_id=f["local_id"],
                            role=f["role"],
                            concept_path=path,
                            names=[concepts[k]["name"] for k in path],
                            link=r["op_id"],
                        )
                    )
                if len(path) < 5:
                    stack.extend(path + [p] for p in c["parents"] if p not in path)
    return {sid: dict(paths) for sid, paths in matches.items() if paths.keys() == terms.keys()}
