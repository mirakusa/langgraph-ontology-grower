"""原文照合と差分の組み立て。無効な部分は識別可能な単位で隔離する。"""

from collections import Counter, defaultdict
from itertools import combinations

from .model import OCCURRED, PIPELINE_VERSION, norm, uid

MAJOR = {"new_parent", "reparent", "redefine", "merge", "split", "delete", "new_relation"}
AGENTS = {"ACTOR", "PARTICIPANT"}


def issue(reason, item, category="invalid"):
    return {"id": "H" + uid(reason, item), "reason": reason, "item": item, "category": category, "deps": []}


def supported(evidence, fields):
    return bool(evidence) and all(
        q["quote"].strip() and q["quote"] in fields.get(q["field"], "") for q in evidence
    )


def valid_relation(domain, kind, left, right):
    roles = domain.get("relation_roles")
    return domain["relations"].get(kind) == [left["kind"], right["kind"]] and (
        roles is None or roles.get(kind) == [left["role"], right["role"]]
    )


def compatible(domain, item, concept, parent=False):
    if not domain.get("separate_roles"):
        return True
    role = item["role"]
    if not parent and role in domain.get("required_fields", {}):
        if norm(item["label"]) != norm(concept["name"]):
            return False
    allowed = domain.get("parent_roles", {}).get(role, [role]) if parent else [role]
    return concept.get("role") in allowed


def concept_key(domain, item, name):
    # 分野が明示した場合だけ、同名でも役割の異なる概念を分ける。
    if domain.get("separate_roles"):
        return domain["name"], item["kind"], item["role"], norm(name)
    return item["kind"], norm(name)


def validate_extraction(raw, fields, domain, version=PIPELINE_VERSION):
    problems = []
    counts = Counter(i["id"] for i in raw["nodes"] + raw["evidence"])
    evidence = {}
    for q in raw["evidence"]:
        if not q["id"].strip() or counts[q["id"]] != 1 or not supported([q], fields):
            problems.append(issue("引用ID重複または原文不一致", q))
        else:
            evidence[q["id"]] = q

    def ok(x):
        return x["evidence"] and all(e in evidence for e in x["evidence"])

    nodes = {}
    for n in raw["nodes"]:
        if not n["id"].strip() or counts[n["id"]] != 1 or not norm(n["label"]):
            problems.append(issue("IDまたは名称不正", n))
        elif n["role"] not in domain["roles"][n["kind"]] or (
            (n["kind"] == "Entity") != (n["status"] is None)
        ):
            problems.append(issue("役割またはstatus不正", n))
        elif (
            not ok(n)
            or not n["surface"].strip()
            or not any(n["surface"] in evidence[e]["quote"] for e in n["evidence"])
        ):
            problems.append(issue("表記または引用参照不正", n))
        elif n["status"] in ("ongoing", "completed") and n["kind"] != "Event":
            problems.append(issue("進行中・終了済みは出来事に限定", n))
        else:
            nodes[n["id"]] = n
    # 指定欄そのものを表す主題は、別欄での言及や部分一致で代用しない。
    for role, field in domain.get("required_fields", {}).items():
        subjects = [n for n in nodes.values() if n["role"] == role]
        if len(subjects) != 1 or not (
            subjects[0]["label"] == subjects[0]["surface"] == fields.get(field)
            and any(
                evidence[e]["field"] == field and evidence[e]["quote"] == fields[field]
                for e in subjects[0]["evidence"]
            )
        ):
            problems.append(issue("主題と入力欄が不一致", {"role": role, "field": field}))
            return dict(nodes=[], relationships=[], evidence=list(evidence.values())), problems
    rels = []
    seen = set()
    for r in raw["relationships"]:
        a, b = r["source"], r["target"]
        key = (a, r["type"], b)
        if r["type"] not in domain["relations"]:
            problems.append(issue("未定義の関係", r, "new_relation"))
        elif (
            a not in nodes
            or b not in nodes
            or a == b
            or not ok(r)
            or key in seen
            or not valid_relation(domain, r["type"], nodes[a], nodes[b])
        ):
            problems.append(issue("端点・型・引用・重複を確認", r))
        else:
            seen.add(key)
            rels.append(r)
    if version >= 5:
        # 検証で明示的な帰属がすべて落ちた場合は、元から主体のない文と区別する。
        def attributed(edges):
            return {r["source"] for r in edges if r["type"] in AGENTS and not r["uncertain"]}

        for k in attributed(raw["relationships"]) - attributed(rels):
            if k in nodes and nodes[k]["kind"] == "Event":
                nodes[k] = {**nodes[k], "uncertain": True}
    for k, n in list(nodes.items()):
        if n["kind"] == "State" and not any(r["source"] == k and r["type"] == "STATE_OF" for r in rels):
            problems.append(issue("状態の対象が不明", n))
            del nodes[k]
    return {
        "nodes": list(nodes.values()),
        "relationships": [r for r in rels if r["source"] in nodes and r["target"] in nodes],
        "evidence": list(evidence.values()),
    }, problems


def valid_definition(value, label, reason):
    # 適用範囲の妥当性は意味判断。ここでは空欄・記号だけ・単純な転記を拒否する。
    def content(text):
        return "".join(c for c in norm(text) if c.isalnum())

    return isinstance(value, str) and content(value) not in ("", content(label), content(reason))


def creates_concept(action, target):
    return action in ("new", "subclass") or (action == "hold" and target is None)


def classification_order(groups, fact_ops, issues, version):
    """同じ型・正規化名の中で、独立に承認できる根拠を先に使う。"""
    # 抽出検証済みの FACT と REL だけで判定。最終承認では DB 検証のエラーも考慮する。
    blocked = missing_targets(fact_ops, {}, version)
    eligible = {
        o["body"]["local_id"]
        for o in fact_ops
        if o["op"] == "FACT" and not o["hold"] and o["id"] not in blocked
    }

    def priority(item):
        n, _, _, hold = item
        return bool(hold), n["id"] not in eligible

    for group in groups:
        # 判断理由や発生状態は個体ごとに異なってよい。分類先・親・定義の矛盾は照合に戻す。
        signatures = {
            (d["action"], d["candidate_id"], definition)
            for _, d, definition, _ in group
            if d["action"] != "hold"
        }
        if len(signatures) > 1:
            for _, d, _, hold in group:
                issues.append(issue(hold, d, "hold") if hold else issue("同種の分類先・定義が不一致", d))
            continue
        yield from sorted(group, key=priority)


def requires_actor(domain, role, version):
    return version < 5 or role in domain.get("required_actor_roles", [])


def event_holds(graph, domain, version):
    """出来事の記述と、誰の動作かの判断を切り分ける。"""
    holds = {}
    agents = defaultdict(set)
    objects = defaultdict(set)
    ambiguous = set()
    for r in graph["relationships"]:
        if r["type"] in AGENTS:
            if r["uncertain"]:
                ambiguous.add(r["source"])
            else:
                agents[r["source"]].add(r["target"])
        if not r["uncertain"] and r["type"] == "OBJECT":
            objects[r["source"]].add(r["target"])

    fields = {q["id"]: q["field"] for q in graph["evidence"]}
    groups = defaultdict(list)
    for n in graph["nodes"]:
        if n["kind"] != "Event":
            continue
        k = n["id"]
        groups[n["role"], norm(n["label"])].append(n)
        if n["uncertain"] or n["status"] == "unknown":
            holds[k] = "出来事の内容または発生状態が不確実"
        elif requires_actor(domain, n["role"], version) and not agents[k]:
            holds[k] = "この行動に必要な主体が未確定"

    if version < 5:
        return dict.fromkeys(holds, "主体・対象または事実が不明")

    for group in groups.values():
        for a, b in combinations(group, 2):
            x, y = a["id"], b["id"]
            # 主体や対象で区別できる別の動作は、同名でも突き合わせない。
            if any(ids[x] and ids[y] and ids[x].isdisjoint(ids[y]) for ids in (agents, objects)):
                continue
            for k in (x, y):
                if k in ambiguous and not agents[k]:
                    holds.setdefault(k, "同名の出来事を区別する主体が不確実")
            # 別欄で発生と未遂・否定が食い違う場合は両方を確認する。
            states = {a["status"], b["status"]}
            if not (states & OCCURRED and states & {"near_miss", "negated"}):
                continue
            if {fields[q] for q in a["evidence"]} == {fields[q] for q in b["evidence"]}:
                continue
            holds[x] = holds[y] = "引用欄の間で出来事の発生状態が矛盾する可能性"
    return holds


def propose(source, graph, choices, candidates, domain, version=PIPELINE_VERSION, *, approval_version=None):
    # 固定応答での規則比較に限り、応答の形式を保ったまま承認規則を切り替える。
    if approval_version is None:
        approval_version = version
    quotes = {q["id"]: q for q in graph["evidence"]}
    ids = {n["id"]: "F" + uid(source, n["id"]) for n in graph["nodes"]}
    ops = {}
    issues = []
    counts = Counter(d["local_id"] for d in choices)
    by_id = {d["local_id"]: d for d in choices}

    def add(op, body, item, deps=(), reason="", hold="", origin="explicit"):
        key = "O" + uid(source, op, body)
        ops.setdefault(
            key,
            dict(
                id=key,
                op=op,
                body=body,
                source=source,
                deps=list(deps),
                evidence=[quotes[e] for e in item["evidence"]],
                origin=origin,
                reason=reason,
                hold=hold,
            ),
        )
        return key

    for d in choices:
        if d["local_id"] not in ids:
            issues.append(issue("照合対象が存在しない", d))
    fact_ops = {}
    concept_ops = {}
    groups = defaultdict(list)

    def classify(n, d, definition, hold):
        k = n["id"]
        action, target, reason = d["action"], d["candidate_id"], d["reason"]
        deps = [fact_ops[k]]
        if creates_concept(action, target):
            cid = "C" + uid(*concept_key(domain, n, n["label"]))
            data = dict(id=cid, kind=n["kind"], name=n["label"], definition=definition)
            if domain.get("separate_roles"):
                data["role"] = n["role"]
            # 同じ事例の同種個体は、新規概念一つを共有する。
            existing = concept_ops.get(cid)
            if existing:
                if version >= 3 and existing["body"]["definition"] != definition:
                    issues.append(issue("同一概念の定義が不一致", d))
                    return
                deps.append(existing["id"])
            else:
                key = add("CONCEPT", data, n, deps, reason, hold, "inference")
                concept_ops[cid] = ops[key]
                deps.append(key)
            if action == "subclass":
                deps.append(add("IS_A", dict(a=cid, b=target), n, deps, reason, hold, "inference"))
            target = cid
        elif action == "alias":
            deps.append(add("ALIAS", dict(id=target, name=n["label"]), n, deps, reason, hold, "inference"))
        add("LINK", dict(a=ids[k], b=target, decision=action), n, deps, reason, hold, "inference")

    # 事例内の事実を分類とは独立に保持する。
    events = event_holds(graph, domain, approval_version)
    for n in graph["nodes"]:
        k = n["id"]
        fact = {**n, "local_id": k, "id": ids[k]}
        del fact["evidence"]
        uncertain = n["uncertain"] or n["status"] == "unknown"
        if n["kind"] == "State" and not any(
            r["source"] == k
            and r["type"] == "STATE_OF"
            and not r["uncertain"]
            and not next(x["uncertain"] for x in graph["nodes"] if x["id"] == r["target"])
            for r in graph["relationships"]
        ):
            uncertain = True
        reason = "主体・対象または事実が不明" if uncertain else ""
        if n["kind"] == "Event":
            reason = events.get(k, "")
        fact_ops[k] = add("FACT", fact, n, hold=reason)
        d = by_id.get(k)
        if counts[k] != 1 or not d["reason"].strip():
            issues.append(issue("照合が欠落・重複または理由なし", {"local_id": k}))
            continue
        action, target, reason = d["action"], d["candidate_id"], d["reason"]
        found = {c["id"]: c for c in candidates.get(k, [])}
        if (
            (target is not None and target not in found)
            or (action in ("reuse", "alias", "subclass") and not target)
            or (action == "new" and target is not None)
        ):
            issues.append(issue("候補ID不正", d))
            continue
        if approval_version >= 4 and target is not None and found[target].get("kind") != n["kind"]:
            issues.append(issue("候補の型が不一致", d))
            continue
        if action in ("reuse", "alias", "subclass") and not compatible(
            domain, n, found[target], parent=action == "subclass"
        ):
            issues.append(issue("候補の役割が不一致", d))
            continue
        definition = d.get("definition")
        if version < 3:
            # 旧応答の新規概念に限り、当時の操作IDと後続の候補を再現する。
            definition = reason if creates_concept(action, target) else None
        elif creates_concept(action, target):
            if action == "hold" and definition is None:
                issues.append(issue(reason, d, "hold"))
                continue
            if not valid_definition(definition, n["label"], reason):
                issues.append(issue("名称・判断理由とは異なる一般定義が必要", d))
                continue
            definition = definition.strip()
        elif definition is not None:
            issues.append(issue("新規概念を作らない判断のdefinitionはnull", d))
            continue
        if action in MAJOR:
            issues.append(issue(reason, dict(d, affected_ids=list(found)), action))
            continue
        hold = (
            "要確認: " + reason
            if action == "hold" or norm(n["label"]) in map(norm, domain.get("ambiguous", []))
            else ""
        )
        if action == "alias" and norm(n["label"]) != norm(found[target]["name"]):
            hold = "別名の意味を確認: " + reason
        if approval_version < 4:
            # 保存応答の再生では、当時の操作順・先頭の根拠を維持する。
            classify(n, d, definition, hold)
        else:
            groups[concept_key(domain, n, n["label"])].append((n, d, definition, hold))
    for r in graph["relationships"]:
        a, b = r["source"], r["target"]
        attribution = approval_version >= 5 and r["type"] in AGENTS
        reason = "主体の帰属が不確実" if attribution else "関係不確実"
        add(
            "REL",
            dict(a=ids[a], b=ids[b], type=r["type"]),
            r,
            [fact_ops[a], fact_ops[b]],
            hold=reason if r["uncertain"] else "",
        )

    if groups:
        # CONCEPT と IS_A は同じ根拠で一度だけ作り、各 LINK は自身の FACT にも依存させる。
        for item in classification_order(groups.values(), list(ops.values()), issues, approval_version):
            classify(*item)
    return list(ops.values()), issues


def cyclic(parents, a, b):
    stack = [b]
    seen = set()
    while stack:
        x = stack.pop()
        if x == a:
            return True
        if x not in seen:
            seen.add(x)
            stack.extend(parents.get(x, ()))
    return False


def validate_changes(ops, snapshot, source, fields, domain, version=PIPELINE_VERSION):
    """確定グラフのコピーに順番に差分を重ねる。失敗した操作は入れない。"""
    concepts = {c["id"]: c for c in snapshot["concepts"]}
    names = {
        concept_key(domain, c, v): c["id"] for c in concepts.values() for v in [c["name"], *c["aliases"]]
    }
    facts = {f["id"]: f for f in snapshot["facts"] if f["source"] == source}
    parents = {k: list(v["parents"]) for k, v in concepts.items()}
    links = {r["a"] for r in snapshot["edges"] if r["op"] == "LINK"}
    pairs = {(r["a"], r["b"], r.get("type")) for r in snapshot["edges"]}
    errors = {}
    for o in ops:
        k, op, b = o["id"], o["op"], o["body"]
        key = b.get("id")
        a, t = b.get("a"), b.get("b")
        name = norm(b.get("name", ""))
        reason = ""
        if source != o["source"] or not supported(o["evidence"], fields):
            reason = "範囲または引用不正"
        elif op == "CONCEPT":
            if (
                not name
                or b["kind"] not in domain["roles"]
                or (domain.get("separate_roles") and b.get("role") not in domain["roles"][b["kind"]])
                or key != "C" + uid(*concept_key(domain, b, name))
                or key in concepts
                or concept_key(domain, b, name) in names
            ):
                reason = "概念重複または型・ID不正。再利用を検討"
            elif version >= 3 and not valid_definition(b.get("definition"), b["name"], o["reason"]):
                reason = "名称・判断理由とは異なる一般定義が必要"
            else:
                names[concept_key(domain, b, name)] = key
                concepts[key] = b
        elif op == "FACT":
            if (
                key in facts
                or key != "F" + uid(source, b["local_id"])
                or b["role"] not in domain["roles"].get(b["kind"], [])
                or not any(b["surface"] in q["quote"] for q in o["evidence"])
            ):
                reason = "事例ID・役割・表記不正"
            else:
                facts[key] = b
        elif op == "ALIAS":
            if (
                key not in concepts
                or not name
                or names.get(concept_key(domain, concepts[key], name), key) != key
            ):
                reason = "別名競合または参照切れ"
            else:
                names[concept_key(domain, concepts[key], name)] = key
        elif op == "IS_A":
            if (
                a not in concepts
                or t not in concepts
                or concepts[a]["kind"] != concepts[t]["kind"]
                or not compatible(domain, concepts[a], concepts[t], parent=True)
                or cyclic(parents, a, t)
                or t in parents.get(a, [])
            ):
                reason = "IS_A循環・重複・型または参照不正"
            else:
                parents.setdefault(a, []).append(t)
        elif op == "LINK":
            if (
                a not in facts
                or t not in concepts
                or facts[a]["kind"] != concepts[t]["kind"]
                or not compatible(domain, facts[a], concepts[t])
                or a in links
            ):
                reason = "分類の型・参照・重複不正"
            else:
                links.add(a)
        elif op == "REL":
            pair = (a, t, b["type"])
            if (
                a not in facts
                or t not in facts
                or a == t
                or pair in pairs
                or not valid_relation(domain, b["type"], facts[a], facts[t])
            ):
                reason = "関係の端点・型・重複不正"
            else:
                pairs.add(pair)
        else:
            reason = "未許可操作"
        if reason:
            errors[k] = reason
    return errors


def missing_targets(ops, errors, version=PIPELINE_VERSION):
    """明示された主体への辺や状態の対象を、操作の順序によらず検査する。"""
    valid = [o for o in ops if not o["hold"] and o["id"] not in errors]
    entities = {o["body"]["id"] for o in valid if o["op"] == "FACT" and o["body"]["kind"] == "Entity"}
    supported_facts = set()
    # 版5でも、確かな帰属を主張したのに参照先・関係が不正な場合は省略とみなさない。
    attributed = {
        o["body"]["a"] for o in ops if o["op"] == "REL" and o["body"]["type"] in AGENTS and not o["hold"]
    }
    for op in valid:
        b = op["body"]
        if op["op"] == "REL" and b["type"] in ("ACTOR", "PARTICIPANT", "STATE_OF") and b["b"] in entities:
            supported_facts.add(b["a"])
    return {
        o["id"]
        for o in valid
        if o["op"] == "FACT"
        and (
            o["body"]["kind"] == "State"
            or (o["body"]["kind"] == "Event" and (version < 5 or o["body"]["id"] in attributed))
        )
        and o["body"]["id"] not in supported_facts
    }


def partition(ops, errors, issues, version=PIPELINE_VERSION):
    ready = []
    held = list(issues)
    allowed = set()
    # 版1の保存記録を再現するときだけ当初の承認規則を維持する。
    blocked = missing_targets(ops, errors, version) if version >= 2 else set()
    for o in ops:
        reason = errors.get(o["id"]) or o["hold"]
        if o["id"] in blocked:
            reason = "主体または状態の対象が保留"
        if not reason and not set(o["deps"]) <= allowed:
            reason = "依存操作が保留"
        if reason:
            held.append({**o, "category": "invalid" if o["id"] in errors else "review", "hold": reason})
        else:
            allowed.add(o["id"])
            ready.append(o)
    return ready, held
