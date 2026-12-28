import importlib.metadata

from langgraph.checkpoint.sqlite import SqliteSaver

from core.files import append, lines, read, write
from core.model import contract, contract_ids, uid
from core.workflow import run_case, workflow
from providers.llm import Stop, pipeline_version


def verify_first(root, ids, db):
    models, _ = contract(read(root / "settings.json")["pipeline_version"])
    cases = [read(root / "cases" / (sid + ".json")) for sid in ids]
    report = {}
    snap = db.snapshot()
    known = {x["op_id"] for k in snap for x in snap[k]}
    for sid, c in zip(ids, cases):
        if not c:
            report[sid] = "input_missing"
            continue
        if c["raw"] is not None:
            models["Extract"].model_validate(c["raw"])
        if c.get("alignment"):
            models["Align"].model_validate(c["alignment"])
        if c["approved"] and (
            not db.has(c["change_id"])
            or any(o["id"] not in known for o in c["approved"] if o["op"] != "ALIAS")
        ):
            raise Stop("commit_check_failed")
        report[sid] = c["result"]
    if all(cases):
        initial = {o["body"]["id"] for o in cases[0]["approved"] if o["op"] == "CONCEPT"}
        found = {c["id"] for opts in cases[1]["candidates"].values() for c in opts}
        report["retrieved_from_first"] = sorted(initial & found)
        if cases[1].get("extraction"):
            expected = db.candidates(cases[1]["extraction"]["nodes"])
            if not found and any(c["id"] in initial for opts in expected.values() for c in opts):
                raise Stop("candidate_check_failed")
    write(root / "first-two.json", report)


def batch(
    root, docs, domain, provider, db, limit=None, mode="normal", missing=None, *, show_progress=False
):
    version = pipeline_version(provider)
    ids = list(docs)
    root.mkdir(exist_ok=True, parents=True)
    config = dict(
        run=root.name,
        mode=mode,
        llm=provider.config,
        domain=domain,
        order=ids,
        input_versions={k: uid(v) for k, v in docs.items()},
        **contract_ids(version),
        langgraph=importlib.metadata.version("langgraph"),
        pipeline_version=version,
    )
    old = read(root / "settings.json")
    if old and old != config:
        raise Stop("version_or_provider_changed: 新規 run ID を指定してください")
    if not old:
        if db.revision():
            raise Stop("space_not_empty")
        write(root / "settings.json", config)
        write(root / "inputs.json", docs)
        write(root / "manifest.json", ids)
    with SqliteSaver.from_conn_string(str(root / "state.sqlite")) as saver:
        graph = workflow(root, domain, provider, db, saver, show_progress=show_progress)
        for pos, sid in enumerate(ids[:limit], 1):
            path = root / "cases" / (sid + ".json")
            try:
                if not docs[sid]:
                    write(
                        root / "missing" / (sid + ".json"),
                        {"reason": (missing or {}).get(sid, "input_missing")},
                    )
                else:
                    saved = read(path)
                    if saved and saved["change_id"] and not db.has(saved["change_id"]):
                        raise Stop("missing_ledger")
                    state = run_case(graph, root, docs[sid], db)
                    history = lines(root / "changes.jsonl")
                    if not any(r["source"] == sid for r in history):
                        append(
                            root / "changes.jsonl",
                            source=sid,
                            result=state["result"],
                            change_id=state["change_id"],
                            approved=state["approved"],
                            held=state["held"],
                        )
                    print(
                        pos,
                        sid,
                        state["result"],
                        state["attempts"],
                        "approved",
                        len(state["approved"]),
                        "held",
                        len(state["held"]),
                        flush=True,
                    )
                if pos == 2 and not (root / "first-two.json").exists():
                    verify_first(root, ids[:2], db)
                write(
                    root / "progress.json",
                    dict(completed=pos, next_id=ids[pos] if pos < len(ids) else None),
                )
            except Exception as e:
                reason = str(e) if isinstance(e, Stop) else type(e).__name__
                write(root / "progress.json", dict(completed=pos - 1, next_id=sid, error=reason))
                append(root / "stops.jsonl", source=sid, reason=reason)
                raise
    write(root / "snapshot.json", db.snapshot())
