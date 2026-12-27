"""厚生労働省の指定ページだけを取得。オフラインファイルでも同じ入力にする。"""

import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from core.files import lines, read, write
from core.model import Source, Strict, encode

MANIFEST = Path("projects/hiyari_sample/manifest.json")
LOCAL = Path("data/local")
INPUT = LOCAL / "hiyari.jsonl"
DETAIL = "situation"
URL = "https://anzeninfo.mhlw.go.jp/hiyari/hiy_{}.html"


class Row(Strict):
    id: str
    title: str
    situation: str | None
    url: str
    retrieved_at: str


def manifest(path=MANIFEST):
    data = read(path)
    ids = data["ids"]
    if (
        not ids
        or not all(isinstance(i, str) and re.fullmatch("[0-9]{4}", i) for i in ids)
        or len(set(ids)) != len(ids)
        or len(ids) != data["expected_count"]
    ):
        raise ValueError("manifest")
    return ids


def parse(raw):
    soup = BeautifulSoup(raw, "html.parser", from_encoding="cp932" if b"shift_jis" in raw.lower() else None)
    wrapper = soup.select_one("#hiyari_wrapper")
    title = wrapper.select_one("#title_hirari") if wrapper else None
    box = wrapper.select_one("#clear_box_left") if wrapper else None
    if not title or not title.get_text(strip=True) or not box:
        raise ValueError("parse_title_or_structure")
    marker = box.find("img", alt=re.compile("状況"))
    if not marker:
        if not box.find("img", alt=re.compile("業種|対策|原因")) or "状況" in box.get_text():
            raise ValueError("parse_fields")
        situation = None
    else:
        body = marker.find_next_sibling()
        if not body or body.name != "p":
            raise ValueError("parse_situation")
        situation = body.get_text("", strip=True) or None
    return title.get_text("", strip=True), situation


def rows(path, manifest_ids=None):
    result = {}
    for row in lines(path):
        r = Row.model_validate(row)
        if (
            r.id in result
            or not re.fullmatch("[0-9]{4}", r.id)
            or r.url != URL.format(r.id)
            or not r.title.strip()
            or (r.situation is not None and not r.situation.strip())
        ):
            raise ValueError("input")
        datetime.fromisoformat(r.retrieved_at)
        result[r.id] = row
    if manifest_ids is None:
        return result
    return {sid: result[sid] for sid in manifest_ids if sid in result}


def adapt(row, title_only=False):
    fields = {"title": row["title"]}
    if row["situation"] and not title_only:
        fields["situation"] = row["situation"]
    return Source(
        source_id=row["id"],
        fields=fields,
        metadata=dict(
            url=row["url"],
            retrieved_at=row["retrieved_at"],
            situation_missing=row["situation"] is None,
            title_only=title_only,
        ),
    ).model_dump()


def fetch(ids, local=LOCAL):
    html = local / "html"
    html.mkdir(parents=True, exist_ok=True)
    path = local / "hiyari.jsonl"
    existing = rows(path)
    errors = {}
    robot = None
    delay = 3
    agent = "OntologyBuilderStudy"
    blocked = False
    with httpx.Client(headers={"User-Agent": agent}, timeout=25) as client:
        for k in ids:
            if k in existing:
                continue
            cached = html / (k + ".html")
            url = URL.format(k)
            try:
                if not cached.exists():
                    if blocked:
                        raise ValueError("access_restricted")
                    if robot is None:
                        robot = RobotFileParser()
                        res = client.get("https://anzeninfo.mhlw.go.jp/robots.txt")
                        if res.status_code not in (200, 404, 410):
                            blocked = True
                            raise ValueError("robots_unavailable")
                        robot.parse(res.text.splitlines() if res.status_code == 200 else [])
                        delay = max(delay, robot.crawl_delay(agent) or 0)
                    if not robot.can_fetch(agent, url):
                        raise ValueError("robots_denied")
                    time.sleep(delay)
                    res = client.get(url)
                    if res.status_code in (429, 403):
                        blocked = True
                    res.raise_for_status()
                    cached.write_bytes(res.content)
                title, situation = parse(cached.read_bytes())
                existing[k] = dict(
                    id=k,
                    title=title,
                    situation=situation,
                    url=url,
                    retrieved_at=datetime.fromtimestamp(cached.stat().st_mtime, timezone.utc).isoformat(),
                )
            except httpx.HTTPError as e:
                errors[k] = "fetch_" + str(
                    e.response.status_code if isinstance(e, httpx.HTTPStatusError) else type(e).__name__
                )
            except ValueError as e:
                errors[k] = str(e)
            temp = path.with_suffix(".tmp")
            temp.write_text(
                "".join(
                    encode(existing[x]) + "\n" for x in dict.fromkeys(ids + list(existing)) if x in existing
                )
            )
            os.replace(temp, path)
            write(local / "fetch_errors.json", errors)
            print(
                k, errors.get(k, "ok" if existing.get(k, {}).get("situation") else "title_only"), flush=True
            )
    return errors


if __name__ == "__main__":
    fetch(manifest())
