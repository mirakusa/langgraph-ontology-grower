"""python -m builder --help"""

import argparse
import os
import re
from pathlib import Path

from core.audit import audit
from core.batch import batch
from core.files import lines, read
from core.model import domain, encode
from core.pending import aggregate_pending, pending_markdown
from core.quality import Questions, evaluate_run
from core.quality_report import compare_runs, markdown
from core.recheck import recheck
from core.report import command, report
from domains.bird import input as bird
from domains.bird.evaluate import evaluate as verify_bird
from domains.hiyari import input as hiyari
from domains.hiyari.evaluate import evaluate as verify_hiyari
from providers.llm import Stop, create
from providers.llm.codex import doctor
from providers.store import Memory, Neo

DOMAINS = {"hiyari": (hiyari, verify_hiyari), "bird": (bird, verify_bird)}


def check_domain(root, name):
    settings = read(root / "settings.json")
    if settings and settings["domain"]["name"] != name:
        raise Stop("domain_mismatch: --domain と実行IDを確認してください")


def folder(name):
    if not name or not re.fullmatch("[A-Za-z0-9_-]{1,70}", name):
        raise Stop("run_id")
    return Path("runs") / name


def main():
    p = argparse.ArgumentParser()
    p.add_argument(
        "cmd",
        choices=[
            "doctor",
            "status",
            "fetch",
            "validate",
            "init",
            "run",
            "report",
            "review",
            "search",
            "replay",
            "verify",
            "audit",
            "recheck",
            "quality",
        ],
    )
    p.add_argument("--domain", choices=DOMAINS, default="hiyari")
    p.add_argument("--run")
    p.add_argument("--from-run")
    p.add_argument("--comparison")
    p.add_argument("--questions", type=Path, help="品質評価用の検索条件 JSON")
    p.add_argument("--from-questions", type=Path, help="比較元だけ別条件で評価")
    p.add_argument("--format", choices=["json", "markdown"], default="json")
    p.add_argument("--manifest", type=Path)
    p.add_argument("--input", type=Path)
    p.add_argument("--title-only", action="store_true")
    p.add_argument("--limit", type=int)
    p.add_argument("--included-usage-confirmed", action="store_true")
    p.add_argument("--decision", choices=["approve", "reject", "hold"])
    p.add_argument("--grouped", action="store_true", help="review: 未解決の上位概念案と依存保留を集計")
    p.add_argument("--id")
    p.add_argument("--terms", nargs="+")
    a = p.parse_args()
    if a.limit is not None and a.limit < 1:
        p.error("--limit must be positive")
    adapter, evaluate = DOMAINS[a.domain]
    if a.domain != "hiyari" and (a.title_only or a.comparison):
        p.error("--title-only と --comparison は hiyari 専用です")
    if a.run is None:
        a.run = "sample" if a.domain == "hiyari" else a.domain + "-sample"
    root = folder(a.run)
    if a.cmd not in ("doctor", "fetch", "validate"):
        check_domain(root, a.domain)
        for other in (a.from_run, a.comparison):
            if other:
                check_domain(folder(other), a.domain)
    if a.grouped:
        if a.cmd != "review" or a.decision or a.id is not None:
            p.error("--grouped は review の一覧専用です。--decision、--id は指定できません")
        if not (root / "manifest.json").is_file():
            raise Stop("unknown_run")
        result = aggregate_pending(root)
        print(pending_markdown(result) if a.format == "markdown" else encode(result))
        return
    if a.cmd == "quality":
        if a.from_questions and not a.from_run:
            p.error("--from-questions には --from-run が必要です")
        try:
            questions = Questions.model_validate_json(a.questions.read_text()) if a.questions else None
            result = dict(after=evaluate_run(root, questions))
            if a.from_run:
                if a.from_questions:
                    questions = Questions.model_validate_json(a.from_questions.read_text())
                result["before"] = evaluate_run(folder(a.from_run), questions)
                result["diff"] = compare_runs(result["before"], result["after"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            p.error(f"quality: {e}")
        print(markdown(result) if a.format == "markdown" else encode(result))
        return
    if a.cmd == "status":
        order = read(root / "manifest.json")
        if not order:
            raise Stop("unknown_run")
        progress = read(root / "progress.json", {"completed": 0, "next_id": order[0]})
        calls = lines(root / "calls.jsonl")
        print(
            encode(
                dict(
                    total=len(order),
                    **progress,
                    provider_calls=sum(c["mode"] == "call" for c in calls),
                    last_response=calls[-1] if calls else None,
                )
            )
        )
        return
    if a.cmd == "doctor":
        print(encode(doctor(os.getenv("CODEX_BIN", "codex"))))
        print("追加クレジット設定は本人確認が必要です。推論なし。")
        return
    if a.cmd in ("fetch", "validate", "run"):
        catalog = adapter.manifest(a.manifest or adapter.MANIFEST)
        if a.cmd == "fetch":
            print(adapter.fetch(catalog))
            return
        data = adapter.rows(a.input or adapter.INPUT, catalog)
        ids = list(catalog)
        if a.cmd == "validate":
            print(
                "manifest",
                len(ids),
                "available",
                sum(k in data for k in ids),
                adapter.DETAIL,
                sum(bool(data.get(k, {}).get(adapter.DETAIL)) for k in ids),
            )
            return
        if a.title_only:
            ids = ids[:1]
        config = domain(Path(adapter.__file__).with_name("domain.yaml"))
        if config["name"] != a.domain:
            raise Stop("domain_config_mismatch")
        docs = {k: adapter.adapt(data[k], a.title_only) if k in data else None for k in ids}
        if not any(docs.values()):
            raise Stop("no_input")
        if os.getenv("LLM_PROVIDER") == "replay":
            raise Stop("use replay command")
        provider = create(a.included_usage_confirmed)
    if a.cmd == "replay":
        src = folder(a.from_run)
        if src == root or root.exists() or os.getenv("LLM_PROVIDER") != "replay":
            raise Stop("LLM_PROVIDER=replay と新しい再生先を指定してください")
        origin = read(src / "settings.json")
        if not origin or origin["mode"] in ("recheck", "replay"):
            raise Stop("推論した元の実行を指定してください")
        replay = Memory()
        batch(
            root,
            read(src / "inputs.json"),
            origin["domain"],
            create(replay=src),
            replay,
            a.limit,
            "replay",
        )
        print(encode(report(root, replay.snapshot())))
        return
    # 従来の領域はそのまま。他分野には run ID に使えない区切り文字で名前空間を付ける。
    db = Neo(a.run if a.domain == "hiyari" else f"{a.domain}:{a.run}")
    try:
        if a.cmd == "init":
            db.init()
            print("revision", db.revision())
        elif a.cmd == "run":
            batch(
                root,
                docs,
                config,
                provider,
                db,
                a.limit,
                "title" if a.title_only else "normal",
                read(adapter.LOCAL / "fetch_errors.json", {}),
                show_progress=True,
            )
            print(encode(report(root, db.snapshot())))
        elif a.cmd == "recheck":
            recheck(folder(a.from_run), root, db)
            print(encode(report(root, db.snapshot())))
        elif a.cmd == "verify":
            print(encode(evaluate(root, db, folder(a.comparison) if a.comparison else None)))
        elif a.cmd == "audit":
            result = audit(root, db, folder(a.from_run) if a.from_run else None)
            print(encode(result))
            if result["errors"]:
                raise Stop("audit_failed")
        else:
            command(a, root, db)
    finally:
        db.close()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except Stop as e:
        raise SystemExit(str(e))
    except Exception as e:
        raise SystemExit(type(e).__name__ + " (実行設定と進捗を確認してください)") from None
