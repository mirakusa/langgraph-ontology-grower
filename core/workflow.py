"""事例ごとに一つの LangGraph スレッド。クライアントは closure だけに置く。"""

import sys
from time import monotonic
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from core.files import append, write
from core.model import uid
from core.rules import issue, partition, propose, validate_changes, validate_extraction
from providers.llm import ask, pipeline_version
from providers.store import Neo, statements


class WorkflowState(TypedDict, total=False):
    source: dict
    version: str
    domain: dict
    attempts: dict
    raw: dict | None
    extraction: dict
    extract_errors: list
    candidates: dict
    revision: int
    alignment: dict | None
    operations: list
    align_errors: list
    errors: dict
    approved: list
    held: list
    change_id: str | None
    applied: bool
    skip: str
    result: str


def workflow(root, domain, provider, db, saver, *, show_progress=False):
    version = pipeline_version(provider)

    def load(s):
        return dict(
            version=uid(s["source"]),
            domain=domain,
            attempts={"Extract": 0, "Align": 0},
            extract_errors=[],
            align_errors=[],
            operations=[],
            errors={},
            candidates={},
            change_id=None,
            applied=False,
            skip="",
        )

    def call(s, task, extra, output):
        tries = s["attempts"].copy()
        tries[task] += 1
        payload = dict(fields=s["source"]["fields"], policy=domain, **extra)
        answer = ask(root, provider, s["source"]["source_id"], task, payload, tries[task])
        return {output: answer, "attempts": tries}

    def extract(s):
        return call(s, "Extract", dict(corrections=s["extract_errors"]), "raw")

    def check_extract(s):
        if s["raw"] is None:
            clean, errors = dict(nodes=[], relationships=[], evidence=[]), [issue("JSON/schema 不正", {})]
        else:
            clean, errors = validate_extraction(s["raw"], s["source"]["fields"], domain, version)
        return dict(extraction=clean, extract_errors=errors, skip="" if clean["nodes"] else "抽出対象なし")

    def after_extract(s):
        if s["extract_errors"] and s["attempts"]["Extract"] < 3:
            return "Extract"
        return "Review" if s["skip"] else "Retrieve"

    def retrieve(s):
        rev = db.revision()
        choices = db.candidates(s["extraction"]["nodes"])
        return dict(candidates=choices, revision=rev)

    def align(s):
        # 中断中に承認があれば候補を更新してから送信する。
        fresh = retrieve(s) if db.revision() != s["revision"] else {}
        result = call(
            s,
            "Align",
            dict(
                extraction=s["extraction"],
                candidates=fresh.get("candidates", s["candidates"]),
                corrections=s["align_errors"] + list(s["errors"].values()),
            ),
            "alignment",
        )
        return {**fresh, **result}

    def build(s):
        ops, issues = propose(
            s["source"]["source_id"],
            s["extraction"],
            (s["alignment"] or {}).get("decisions", []),
            s["candidates"],
            domain,
            version,
        )
        if not s["alignment"]:
            issues.append(issue("JSON/schema 不正", {}))
        return dict(operations=ops, align_errors=issues)

    def check_changes(s):
        if db.revision() != s["revision"]:
            return dict(errors={"revision": "候補が更新された"})
        errors = validate_changes(
            s["operations"], db.snapshot(), s["source"]["source_id"], s["source"]["fields"], domain, version
        )
        return dict(errors=errors)

    def after_changes(s):
        if "revision" in s["errors"]:
            return "Retrieve"
        if (s["errors"] or any(i["category"] == "invalid" for i in s["align_errors"])) and s["attempts"][
            "Align"
        ] < 3:
            return "Align"
        return "Review"

    def review(s):
        ready, held = partition(
            s["operations"], s["errors"], s["extract_errors"] + s["align_errors"], version
        )
        return dict(
            approved=ready, held=held, change_id=uid(root.name, s["version"], ready) if ready else None
        )

    def commit(s):
        if isinstance(db, Neo):
            write(root / "cypher" / (s["change_id"] + ".json"), list(statements(db.space, s["approved"])))
        db.commit(s["change_id"], s["approved"], s["revision"])
        return dict(applied=True)

    def record(s):
        result = ("partial" if s["approved"] else "held") if s["held"] else "complete"
        out = {**s, "result": result}
        write(root / "cases" / (s["source"]["source_id"] + ".json"), out)
        return dict(result=result)

    graph = StateGraph(WorkflowState)

    progress_labels = {"Extract": "事実・関係の抽出", "Align": "概念の照合・提案"}

    def traced(name, fn):
        def run(state):
            sid = state["source"]["source_id"]
            label = progress_labels.get(name) if show_progress else None
            if label:
                started = monotonic()
                print(f"[{sid}] {label}を開始", file=sys.stderr, flush=True)
            update = fn(state)
            append(
                root / "nodes.jsonl",
                source=sid,
                node=name,
                input=state,
                output=update,
            )
            if label:
                print(
                    f"[{sid}] {label}の応答取得（{monotonic() - started:.1f}秒）",
                    file=sys.stderr,
                    flush=True,
                )
            if show_progress and name == "Record":
                concepts = sum(op["op"] == "CONCEPT" for op in state["approved"])
                print(
                    f"[{sid}] 処理完了：新規概念{concepts}件、保留{len(state['held'])}件",
                    file=sys.stderr,
                    flush=True,
                )
            return update

        return run

    steps = dict(
        Load=load,
        Extract=extract,
        ValidateExtraction=check_extract,
        Retrieve=retrieve,
        Align=align,
        Propose=build,
        ValidateChanges=check_changes,
        Review=review,
        Commit=commit,
        Record=record,
    )
    for name, fn in steps.items():
        graph.add_node(name, traced(name, fn))
    for a, b in [
        (START, "Load"),
        ("Load", "Extract"),
        ("Extract", "ValidateExtraction"),
        ("Retrieve", "Align"),
        ("Align", "Propose"),
        ("Propose", "ValidateChanges"),
        ("Commit", "Record"),
        ("Record", END),
    ]:
        graph.add_edge(a, b)
    graph.add_conditional_edges("ValidateExtraction", after_extract, ["Extract", "Review", "Retrieve"])
    graph.add_conditional_edges("ValidateChanges", after_changes, ["Align", "Review", "Retrieve"])
    graph.add_conditional_edges(
        "Review", lambda s: "Commit" if s["approved"] else "Record", ["Commit", "Record"]
    )
    return graph.compile(checkpointer=saver)


def run_case(graph, root, source, db):
    sid = source["source_id"]
    config = {"configurable": {"thread_id": f"{root.name}:{sid}:{uid(source)}"}, "recursion_limit": 60}
    state = graph.get_state(config)
    if state.values and not state.next:
        return state.values
    if state.next and state.next[0] in ("Propose", "ValidateChanges", "Review", "Commit"):
        old = state.values
        if "revision" in old and old["revision"] != db.revision() and not db.has(old.get("change_id")):
            graph.update_state(config, {"errors": {}, "align_errors": []}, as_node="ValidateExtraction")
    return graph.invoke(None if state.next else {"source": source}, config)
