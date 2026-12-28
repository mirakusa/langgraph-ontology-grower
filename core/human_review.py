"""保存された保留の閲覧と人の判定。CLI の確定履歴とは別に記録する。"""

import fcntl
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import StringConstraints

from core.files import lines, now, read
from core.model import Strict, encode, uid
from core.pending import aggregate_pending
from core.review import pending_cases
from core.review_context import context, resolve
from domains.review import LABELS

RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,70}")
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class Selection(Strict):
    domain: str
    run: str


class Revision(Strict):
    name: Name
    candidate_id: str | None = None


class Judgment(Selection):
    review_id: str
    version: str
    previous_id: str | None
    decision: Literal["approve", "revise", "reject", "hold"]
    reason: Reason | None = None
    reviewer_reason_code: Literal["alias_broader", "alias_narrower", "distinct", "other"] | None = None
    reviewer_reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] | None = None
    submission_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9-]{36}$")] | None = None
    prerequisites_version: str | None = None
    revision: Revision | None = None


class Conflict(Exception):
    """表示後に原文・提案・未解決状態・判定履歴のいずれかが変化した。"""


def check_path(path):
    if path.is_symlink():
        raise ValueError("リンクは使用できません")
    return path


def settings_for(root):
    if not RUN_ID.fullmatch(root.name) or not check_path(root).is_dir():
        raise ValueError("実行ID不正")
    settings = read(check_path(root / "settings.json"))
    if not settings or settings["run"] != root.name or not check_path(root / "manifest.json").is_file():
        raise ValueError("実行記録なし")
    return settings


def catalog(runs):
    result = {domain: dict(**labels, runs=[]) for domain, labels in LABELS.items()}
    for root in sorted(runs.glob("*")):
        try:
            domain = settings_for(root)["domain"]["name"]
            result[domain]["runs"].append(root.name)
        except (OSError, ValueError, KeyError, TypeError):
            continue  # 集計出力など実行以外のディレクトリもある
    return {key: entry for key, entry in result.items() if entry["runs"]}


def run_settings(runs, selection):
    if selection.domain not in LABELS or not RUN_ID.fullmatch(selection.run):
        raise ValueError("対象不正")
    settings = settings_for(runs / selection.run)
    if settings["domain"]["name"] != selection.domain:
        raise ValueError("分野不一致")
    return settings


def snapshot(runs, selection):
    domain, run = selection.domain, selection.run
    settings = run_settings(runs, selection)
    root = runs / run
    inputs = read(check_path(root / "inputs.json"))
    cli = {r["id"]: r["decision"] for r in lines(check_path(root / "reviews.jsonl"))}
    confirmed = {rid: "cli" for rid, decision in cli.items() if decision == "approve"}
    saved = read(check_path(root / "snapshot.json"), {})
    known = {
        c["id"]: {k: c[k] for k in ("name", "definition", "id") if k in c}
        for c in saved.get("concepts", [])
    }
    folder = check_path(root / "cases")
    for sid in read(root / "manifest.json"):
        if not RUN_ID.fullmatch(sid):
            raise ValueError("出典ID不正")
        check_path(folder / (sid + ".json"))

    # 集約と詳細で同じ未解決キューを共有。承認済みの CLI 項目は復活させない。
    cases = list(pending_cases(root, decisions=cli))
    result = aggregate_pending(root, cases=cases)
    result.update(domain=domain, sources={}, scope=settings["domain"].get("scope_note"))
    for sid, case, queue in cases:
        source = case["source"]
        input_version = uid(source)
        if (
            source["source_id"] != sid
            or case["domain"]["name"] != domain
            or input_version != settings["input_versions"].get(sid)
            or inputs is None
            or inputs.get(sid) != source
        ):
            raise Conflict
        result["sources"][sid] = dict(fields=source["fields"], url=source.get("metadata", {}).get("url"))
        ops = {op["id"]: op for op in case.get("approved", []) + case["held"]}
        confirmed.update({uid(sid, op["id"]): "initial" for op in case.get("approved", [])})
        facts = {op["body"]["id"]: op["body"] for op in ops.values() if op.get("op") == "FACT"}
        concepts = known | {
            op["body"]["id"]: op["body"] for op in ops.values() if op.get("op") == "CONCEPT"
        }
        # CLI が同じ事例の別項目を解決しても、残った提案の判定は有効。
        version = uid(domain, run, settings["pipeline_version"], case)
        for rid, proposal in queue:
            row = result["items"][rid]
            context(case, row, ops, concepts, facts)
            row.update(
                proposal=proposal,
                input_version=input_version,
                proposal_version=uid(proposal),
                version=uid(version, rid),
                history=[],
                other_deps=[],
            )
            for key in row["deps"]:
                dep_id = uid(sid, key)
                if dep_id not in row["pending_deps"]:
                    op = ops.get(key, {})
                    body = op.get("body", {})
                    row["other_deps"].append(
                        dict(
                            op=op.get("op"),
                            name=body.get("label") or body.get("name"),
                            status=cli.get(dep_id, confirmed.get(dep_id, "unknown")),
                        )
                    )
    return result, confirmed


def changes(row, request):
    if request.decision == "reject":
        if request.reviewer_reason_code and not (
            row["op"] == "ALIAS" and row["body"].get("name") and row["right"]
        ):
            raise ValueError("別名の両方の名称が必要です")
        if request.reason and request.reviewer_reason:
            raise ValueError("理由が重複しています")
    elif not request.reason or request.reviewer_reason_code or request.reviewer_reason is not None:
        raise ValueError("判断理由を確認してください")
    if request.decision == "approve" and not row["can_approve"]:
        raise ValueError("この操作は承認できません")
    if request.decision != "revise":
        if request.revision is not None:
            raise ValueError("修正以外に変更は指定できません")
        return None
    edit = request.revision
    if not row["before"] or not edit or "\n" in edit.name or "\r" in edit.name:
        raise ValueError("修正案を確認してください")
    after = edit.model_dump(exclude_unset=True)
    if after.keys() != row["before"].keys() or after == row["before"]:
        raise ValueError("修正項目または変更内容が不正です")
    if edit.candidate_id is not None and edit.candidate_id not in {c["id"] for c in row["candidates"]}:
        raise ValueError("候補外です")
    return after


def append_record(path, record):
    # 途中の書き込み失敗で直前までの履歴を壊さない。元の行はバイト単位で保持する。
    old = path.read_bytes() if path.exists() else b""
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as temp:
        temp.write(old)
        if old and not old.endswith(b"\n"):
            temp.write(b"\n")
        temp.write((encode(record) + "\n").encode())
        temp.flush()
        os.fsync(temp.fileno())
        temp.close()
        os.replace(temp.name, path)


class Reviews:
    def __init__(self, runs=Path("runs"), storage=None):
        self.runs = runs
        self.storage = storage or runs / "review-decisions"

    def path(self, selection):
        folder = check_path(self.storage)
        if (folder / "settings.json").exists():
            raise ValueError("判定の保存先が実行と重複しています")
        for part in (selection.domain, selection.run, "decisions.jsonl"):
            folder = check_path(folder / part)
        return folder

    def load(self, selection):
        data, confirmed = snapshot(self.runs, selection)
        path = self.path(selection)
        if path.exists():
            for line in path.read_bytes().splitlines():
                entry = json.loads(line)
                if (entry["domain"], entry["run"]) != (selection.domain, selection.run):
                    raise ValueError("履歴の対象が一致しません")
                if row := data["items"].get(entry["review_id"]):
                    row["history"].append(entry)
        resolve(data["items"], confirmed)
        return data

    def save(self, request):
        run_settings(self.runs, request)
        path = self.path(request)
        folder = path.parent
        folder.mkdir(parents=True, exist_ok=True)
        # 複数タブ・複数プロセスとも、直前判定の照合から追記までを直列化する。
        with check_path(folder / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self.load(request)
            row = data["items"].get(request.review_id)
            if not row or request.version != row["version"]:
                raise Conflict
            previous = row["history"][-1]["decision_id"] if row["history"] else None
            if previous != request.previous_id:
                raise Conflict
            if (
                request.prerequisites_version is not None
                and request.prerequisites_version != row["prerequisites_version"]
            ):
                raise Conflict
            after = changes(row, request)
            record = dict(
                **request.model_dump(
                    exclude={"revision", "prerequisites_version", "previous_id"}, exclude_none=True
                ),
                previous_id=previous,
                decision_id=uuid4().hex,
                at=now(),
                source=row["source"],
                proposal_id=row["proposal_id"],
                proposal=row["proposal"],
                input_version=row["input_version"],
                proposal_version=row["proposal_version"],
                before=row["before"],
                after=after,
            )
            if not request.reviewer_reason:
                record.pop("reviewer_reason", None)
            if request.decision == "approve":
                record["approved_by"] = row["approved_by"]
            append_record(path, record)
            return record
