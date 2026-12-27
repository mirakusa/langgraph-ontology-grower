"""確定知識用のストア。ID は実行領域ごとに分離する。"""

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Protocol

from neo4j import GraphDatabase

from core.model import encode, norm

from .llm.base import Stop


class Reader(Protocol):
    def snapshot(self) -> dict: ...
    def candidates(self, nodes: list) -> dict: ...
    def revision(self) -> int: ...


def attrs(o):
    b = o["body"]
    props = {
        **b,
        "source": o["source"],
        "evidence": encode(o["evidence"]),
        "origin": o["origin"],
        "reason": o["reason"],
        "op_id": o["id"],
        "approval": o.get("approval", "auto"),
    }
    if o["op"] == "CONCEPT":
        props.update(aliases=[], terms=[norm(b["name"])])
    return props


def alias(c, name):
    if name != c["name"] and name not in c["aliases"]:
        c["aliases"].append(name)
        c["terms"].append(norm(name))


def candidates_for(nodes, concepts):
    result = {}
    for n in nodes:
        words = {norm(n["surface"]), norm(n["label"])}
        match = []
        for c in concepts:
            if c["kind"] != n["kind"]:
                continue
            score = 0 if words.intersection(c["terms"]) else 1
            if score and not any(w in t or t in w for w in words for t in c["terms"]):
                continue
            info = {k: c[k] for k in ("id", "name", "definition", "kind", "aliases")}
            if "role" in c:
                info["role"] = c["role"]
            info["parents"] = sorted(c["parents"])[:4]
            info["children"] = sorted(x["id"] for x in concepts if c["id"] in x["parents"])[:4]
            info["match"] = "partial" if score else "normalized"
            match.append((score, c["id"], info))
        result[n["id"]] = [v[2] for v in sorted(match)[:6]]
    return result


class Memory:
    """合成テスト・オフライン再生専用。"""

    def __init__(self):
        self.data = {"concepts": [], "facts": [], "edges": []}
        self.applied = {}

    def snapshot(self):
        return deepcopy(self.data)

    def ledger(self):
        return deepcopy(self.applied)

    def candidates(self, nodes):
        return candidates_for(nodes, self.data["concepts"])

    def revision(self):
        return len(self.applied)

    def has(self, key):
        return key in self.applied

    def commit(self, key, ops, revision):
        if self.has(key):
            if self.applied[key] != ops:
                raise Stop("change_conflict")
            return False
        if revision != self.revision():
            raise Stop("stale_graph")
        data = self.snapshot()
        by = {r["id"]: r for r in data["concepts"] + data["facts"]}
        for o in ops:
            op, b = o["op"], o["body"]
            if op in ("FACT", "CONCEPT"):
                row = attrs(o)
                if op == "CONCEPT":
                    row.update(parents=[])
                data["concepts" if op == "CONCEPT" else "facts"].append(row)
                by[row["id"]] = row
            elif op == "ALIAS":
                alias(by[b["id"]], b["name"])
            elif op in ("IS_A", "LINK", "REL") and b["a"] in by and b["b"] in by:
                if op == "IS_A":
                    by[b["a"]]["parents"].append(b["b"])
                data["edges"].append(dict(op=op, **attrs(o)))
            else:
                raise Stop("missing_endpoint")
        self.data = data
        self.applied[key] = deepcopy(ops)
        return True


# ラベル・関係名は固定。LLM 由来の文字列は全てパラメータ。
# 各抽出項目に対して完全一致を優先し、部分一致と合わせて最大6件。
READ_CANDIDATES = """UNWIND $items AS item
CALL (item) {
  MATCH (c:OBConcept {space:$s})
  WHERE c.kind=item.kind AND any(w IN item.words WHERE
    any(t IN c.terms WHERE t CONTAINS w OR w CONTAINS t))
  WITH c, CASE WHEN any(w IN item.words WHERE w IN c.terms) THEN 0 ELSE 1 END AS score
  ORDER BY score, c.id LIMIT 6
  RETURN c, score
}
CALL (c) {
  MATCH (c)-[:IS_A]->(p:OBConcept {space:$s})
  WITH p ORDER BY p.id LIMIT 4 RETURN collect(p.id) AS parents
}
CALL (c) {
  MATCH (c)<-[:IS_A]-(ch:OBConcept {space:$s})
  WITH ch ORDER BY ch.id LIMIT 4 RETURN collect(ch.id) AS children
}
RETURN item.id AS local, c{.id,.name,.kind,.aliases,.definition,.role,
  parents:parents,children:children,
  match:CASE score WHEN 0 THEN 'normalized' ELSE 'partial' END} AS candidate
ORDER BY local,score,c.id"""
READ_CONCEPTS = """MATCH (c:OBConcept {space:$s})
OPTIONAL MATCH (c)-[:IS_A]->(p:OBConcept {space:$s})
WITH c,collect(p.id) AS parents RETURN c{.*,parents:parents} AS row ORDER BY c.id"""
READ_FACTS = "MATCH (f:OBFact {space:$s}) RETURN properties(f) AS row ORDER BY f.id"
READ_EDGES = """MATCH (:OBNode {space:$s})-[r:IS_A|INSTANCE_OF|REL]->(:OBNode {space:$s})
RETURN properties(r) AS row ORDER BY r.op_id"""
WRITES = {
    "CONCEPT": "MERGE (n:OBNode {space:$s,id:$id}) ON CREATE SET n:OBConcept, n += $props RETURN n.id",
    "FACT": "MERGE (n:OBNode {space:$s,id:$id}) ON CREATE SET n:OBFact, n += $props RETURN n.id",
    "ALIAS": """MATCH (n:OBConcept {space:$s,id:$id})
SET n.aliases=CASE WHEN $name IN n.aliases OR n.name=$name THEN n.aliases ELSE n.aliases+[$name] END,
n.terms=CASE WHEN $term IN n.terms THEN n.terms ELSE n.terms+[$term] END RETURN n.id""",
}
for op, start, rel, end in (
    ("IS_A", "OBConcept", "IS_A", "OBConcept"),
    ("LINK", "OBFact", "INSTANCE_OF", "OBConcept"),
    ("REL", "OBFact", "REL", "OBFact"),
):
    WRITES[op] = f"""MATCH (a:{start} {{space:$s,id:$a}}),(b:{end} {{space:$s,id:$b}})
MERGE (a)-[r:{rel} {{op_id:$op_id}}]->(b) ON CREATE SET r += $props RETURN r.op_id"""


def statements(space, ops):
    for o in ops:
        b = o["body"]
        params = {"s": space}
        if o["op"] == "ALIAS":
            params.update(id=b["id"], name=b["name"], term=norm(b["name"]))
        elif o["op"] in ("CONCEPT", "FACT"):
            params.update(id=b["id"], props=attrs(o))
        else:
            params.update(a=b["a"], b=b["b"], op_id=o["id"], props=dict(op=o["op"], **attrs(o)))
        yield WRITES[o["op"]], params


class Neo:
    def __init__(self, space):
        env = {}
        if Path(".env").is_file():
            env = dict(
                s.split("=", 1)
                for s in Path(".env").read_text().splitlines()
                if s.startswith(("NEO4J_PASSWORD=", "NEO4J_BOLT_PORT="))
            )
        password = os.getenv("NEO4J_PASSWORD") or env.get("NEO4J_PASSWORD")
        if not password:
            raise Stop("neo4j_password_missing")
        port = int(os.getenv("NEO4J_BOLT_PORT") or env.get("NEO4J_BOLT_PORT", "17687"))
        self.driver = GraphDatabase.driver(
            f"bolt://127.0.0.1:{port}",
            auth=("neo4j", password),
            connection_timeout=5,
            max_transaction_retry_time=0,
        )
        self.space = space

    def close(self):
        self.driver.close()

    def query(self, q, **params):
        with self.driver.session(database="neo4j") as session:
            return session.run(q, s=self.space, **params).data()

    def init(self):
        foreign = self.query(
            "MATCH (n) WHERE NOT (n:OBNode OR n:OBSpace OR n:OBChange) RETURN count(n) AS total"
        )
        if foreign[0]["total"]:
            raise Stop("not_dedicated")
        for label in ("OBNode", "OBSpace", "OBChange"):
            self.query(
                f"CREATE CONSTRAINT ob_{label} IF NOT EXISTS FOR (n:{label}) REQUIRE (n.space,n.id) IS UNIQUE"
            )
        self.query("MERGE (n:OBSpace {space:$s,id:'root'}) ON CREATE SET n.rev=0")

    def has(self, key):
        return bool(self.query("MATCH (c:OBChange {space:$s,id:$key}) RETURN c.id", key=key))

    def ledger(self):
        rows = self.query("MATCH (c:OBChange {space:$s}) RETURN c.id AS id,c.diff AS diff ORDER BY c.rev")
        return {r["id"]: json.loads(r["diff"]) for r in rows}

    def revision(self):
        rows = self.query("MATCH (n:OBSpace {space:$s,id:'root'}) RETURN n.rev AS r")
        if not rows:
            raise Stop("init_required")
        return rows[0]["r"]

    def snapshot(self):
        return {
            k: [r["row"] for r in self.query(q)]
            for k, q in (("concepts", READ_CONCEPTS), ("facts", READ_FACTS), ("edges", READ_EDGES))
        }

    def candidates(self, nodes):
        items = [
            dict(id=n["id"], kind=n["kind"], words=[norm(n["surface"]), norm(n["label"])]) for n in nodes
        ]
        choices = {n["id"]: [] for n in nodes}
        for row in self.query(READ_CANDIDATES, items=items):
            # 既存分野の応答キーには role=null も加えない。
            if row["candidate"].get("role") is None:
                row["candidate"].pop("role", None)
            choices[row["local"]].append(row["candidate"])
        return choices

    def commit(self, key, ops, revision):
        with self.driver.session(database="neo4j") as session, session.begin_transaction() as tx:
            # 領域の更新ロックを取ってから適用記録を確認。失敗時は自動 rollback。
            def one(q, **params):
                row = tx.run(q, **params).single()
                if row is None:
                    raise Stop("missing_endpoint")
                return row[0]

            rev = one("MATCH (n:OBSpace {space:$s,id:'root'}) SET n.rev=n.rev+0 RETURN n.rev", s=self.space)
            previous = tx.run(
                "MATCH (c:OBChange {space:$s,id:$key}) RETURN c.diff", s=self.space, key=key
            ).single()
            if previous:
                if previous[0] != encode(ops):
                    raise Stop("change_conflict")
                return False
            if revision != rev:
                raise Stop("stale_graph")
            for q, p in statements(self.space, ops):
                one(q, **p)
            one(
                """MATCH (n:OBSpace {space:$s,id:'root'}) SET n.rev=n.rev+1
                CREATE (c:OBChange {space:$s,id:$key,diff:$diff,rev:n.rev,at:datetime()}) RETURN c.id""",
                s=self.space,
                key=key,
                diff=encode(ops),
            )
            tx.commit()
            return True
