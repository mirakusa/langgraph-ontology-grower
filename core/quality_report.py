"""同じ入力・評価条件に限って差を取り、JSON と同じ値から表を作る。"""

from core.quality import COUNT_LABELS
from core.report import md, table

RATE_LABELS = dict(fact_held="事実保留率", unclassified="確定事実の未分類率", shared="概念共有率")
SEARCH_LABELS = dict(hits="取得", missed="見逃し", false_hits="誤一致")


def query_diff(left, right, comparable):
    if left is None or right is None:
        return dict(changed=["追加" if left is None else "削除"], delta=None)
    changed = [k for k in ("targets", "terms", "statuses", "positives", "unknown") if left[k] != right[k]]
    if changed or not comparable or left["unavailable"] or right["unavailable"]:
        return dict(changed=changed, delta=None)
    delta = {}
    for k in SEARCH_LABELS:
        if left[k] is None:
            delta[k] = None
        else:
            before, after = set(left[k]), set(right[k])
            delta[k] = dict(
                count=len(after) - len(before), added=sorted(after - before), removed=sorted(before - after)
            )
    return dict(changed=[], delta=delta)


def compare_runs(before, after):
    a, b = before["order"], after["order"]
    common = set(a) & set(b)
    left, right = before["cases"], after["cases"]
    processed = left.keys() & right.keys()
    inputs = dict(
        added=sorted(set(b) - set(a)),
        removed=sorted(set(a) - set(b)),
        reordered=[i for i in a if i in common] != [i for i in b if i in common],
        modified=sorted(i for i in processed if left[i]["input_hash"] != right[i]["input_hash"]),
        unavailable=sorted(common - processed),
    )
    comparable = not any(inputs.values()) and not (
        before["counts"]["unknown"] or after["counts"]["unknown"]
    )
    changes = {}
    for sid in sorted(processed):
        old, new = left[sid], right[sid]
        counts = {k: v - old["counts"][k] for k, v in new["counts"].items() if v != old["counts"][k]}
        items = sorted(
            k
            for k in old["items"].keys() | new["items"].keys()
            if old["items"].get(k) != new["items"].get(k)
        )
        if counts or items:
            changes[sid] = dict(counts=counts, items=items)
    rates = {}
    for k in RATE_LABELS:
        x, y = before["rates"][k]["value"], after["rates"][k]["value"]
        rates[k] = y - x if comparable and x is not None and y is not None else None
    return dict(
        inputs=inputs,
        comparable=comparable,
        counts={k: after["counts"][k] - before["counts"][k] if comparable else None for k in COUNT_LABELS},
        rates=rates,
        cases=changes,
        queries={
            name: query_diff(before["queries"].get(name), after["queries"].get(name), comparable)
            for name in sorted(before["queries"].keys() | after["queries"].keys())
        },
    )


def ids(values):
    return "未採点" if values is None else "、".join(values) or "なし"


def rate(value):
    n, d, r = value["numerator"], value["denominator"], value["value"]
    return f"{n}/{d} ({r:.2%})" if r is not None else f"{n}/{d} (算出不能)"


def condition(q):
    parts = []
    for role, word in q["terms"].items():
        states = q["statuses"].get(role)
        suffix = " (" + "/".join(s or "null" for s in states) + ")" if states else ""
        parts.append(f"{role}={word}{suffix}")
    return " AND ".join(parts)


def markdown(result):
    runs = [result["after"]]
    diff = result.get("diff")
    if diff:
        runs.insert(0, result["before"])
    lines = ["# 品質評価（初回承認）", ""]
    for run in runs:
        lines.append(f"- {md(run['run'])} 未処理・欠落: {md(ids(run['unprocessed']))}")
    if diff:
        inputs = diff["inputs"]
        lines += [
            "- 入力ID追加: " + md(ids(inputs["added"])) + " / 削除: " + md(ids(inputs["removed"])),
            "- 共通IDの順序変更: " + ("あり" if inputs["reordered"] else "なし"),
            "- 入力内容変更: "
            + md(ids(inputs["modified"]))
            + " / 確認不能: "
            + md(ids(inputs["unavailable"])),
            "- 集計差: " + ("比較可" if diff["comparable"] else "比較不能（入力差・欠落・判定不能あり）"),
        ]
    headers = ["指標", *(r["run"] for r in runs)]
    if diff:
        headers.append("差（後 − 前）")
    lines += ["", table(headers), table(["---"] * len(headers))]
    for section, labels in [("counts", COUNT_LABELS), ("rates", RATE_LABELS)]:
        for k, label in labels.items():
            values = [r[section][k] for r in runs]
            row = [label, *map(rate, values)] if section == "rates" else [label, *values]
            if diff:
                d = diff[section][k]
                row.append(
                    "比較不能" if d is None else f"{d * 100:+.2f} pt" if section == "rates" else f"{d:+d}"
                )
            lines.append(table(row))
    if diff:
        lines += ["", "## 事例別の変化（参考値・ローカルID）", ""]
        for sid, change in diff["cases"].items():
            counts = "、".join(f"{COUNT_LABELS[k]} {v:+d}" for k, v in change["counts"].items())
            lines.append(f"- {md(sid)}: {counts} / 項目: {md(ids(change['items']))}")
        if not diff["cases"]:
            lines.append("なし")
    for run in runs:
        if not run["queries"]:
            continue
        lines += [
            "",
            "## 検索: " + md(run["run"]),
            "",
            "対象: " + md(ids(next(iter(run["queries"].values()))["targets"])),
            "",
            table(["問い", "条件", "正例", "取得", "見逃し", "誤一致", "判断不能", "対象未処理"]),
            table(["---"] * 8),
        ]
        for name, q in run["queries"].items():
            fields = ("positives", *SEARCH_LABELS, "unknown", "unavailable")
            lines.append(table([name, condition(q), *(ids(q[k]) for k in fields)]))
    if diff and diff["queries"]:
        lines += ["", "## 検索差", ""]
        for name, q in diff["queries"].items():
            changes = []
            if q["delta"] is None:
                changes.append("比較不能: " + ("、".join(q["changed"]) or "入力差・未処理・判定不能"))
            elif all(v is not None and not v["added"] and not v["removed"] for v in q["delta"].values()):
                changes.append("差なし")
            else:
                for k, v in q["delta"].items():
                    change = (
                        "未採点"
                        if v is None
                        else f"{v['count']:+d} (追加 {ids(v['added'])} / 除外 {ids(v['removed'])})"
                    )
                    changes.append(SEARCH_LABELS[k] + " " + change)
            lines.append(f"- {md(name)}: {md('、'.join(changes))}")
    return "\n".join(lines)
