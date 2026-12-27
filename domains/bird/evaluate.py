"""種別解説の登録内容を点検する。未記載・未確定は否定と解釈しない。"""

from core.files import read, write
from core.rules import valid_relation


def evaluate(root, reader, comparison=None):
    snap = reader.snapshot()
    config = read(root / "settings.json")["domain"]
    concepts = {c["id"]: c for c in snap["concepts"]}
    links = {e["a"]: e["b"] for e in snap["edges"] if e["op"] == "LINK"}
    checks = {}
    for sid in read(root / "manifest.json"):
        case = read(root / "cases" / f"{sid}.json")
        if not case:
            checks[sid] = {
                "result": "missing" if (root / "missing" / f"{sid}.json").exists() else "unprocessed"
            }
            continue
        source = case["source"]
        species = source["fields"]["species"]
        facts = {f["id"]: f for f in snap["facts"] if f["source"] == sid}
        subjects = [k for k, f in facts.items() if f["role"] == "species"]
        relations = [e for e in snap["edges"] if e["source"] == sid and e["op"] == "REL"]
        checks[sid] = dict(
            result=case["result"],
            species=species,
            url=source["metadata"]["url"],
            subject_ok=len(subjects) == 1 and facts[subjects[0]]["surface"] == species,
            classified_as=[concepts[links[k]]["name"] for k in subjects if k in links],
            relations_ok=all(
                e["a"] in facts
                and e["b"] in facts
                and valid_relation(config, e["type"], facts[e["a"]], facts[e["b"]])
                for e in relations
            ),
            targets={
                kind: [
                    facts[e["b"]]["label"]
                    for e in relations
                    if e["a"] in subjects and e["type"] == kind and e["b"] in facts
                ]
                for kind in ("INHABITS", "EATS")
            },
            initial_holds=len(case["held"]),
        )
    write(root / "verification.json", checks)
    return checks
