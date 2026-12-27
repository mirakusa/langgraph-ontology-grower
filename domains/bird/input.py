"""東京都建設局の種別ページから、種名と解説だけを入力にする。"""

import re
import time
from datetime import datetime
from pathlib import Path
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from core.files import lines, now, read, write
from core.model import Source, Strict, encode

MANIFEST = Path("projects/bird_sample/manifest.json")
LOCAL = Path("data/local/bird")
INPUT = LOCAL / "bird.jsonl"
DETAIL = "description"
SITE = "https://www.kensetsu.metro.tokyo.lg.jp"
INDEX = SITE + "/ja/river/kankyo/ikimono/ikimono/bird"


class Row(Strict):
    id: str
    species: str
    description: str
    url: str
    retrieved_at: str


def manifest(path=MANIFEST):
    data = read(path)
    pairs = data["species"]
    names = dict(pairs)
    if (
        data["source"] != INDEX
        or data["fields"] != ["species", DETAIL]
        or not 1 <= data["pilot_count"] <= len(names)
        or len(names) != len(pairs)
        or len(names) != data["expected_count"]
        or len(set(names.values())) != len(names)
        or not all(re.fullmatch("[0-9]{6}", k) and v.strip() for k, v in pairs)
    ):
        raise ValueError("manifest")
    return names


def parse(raw, sid, species):
    soup = BeautifulSoup(raw, "html.parser", from_encoding="utf-8")
    title = soup.select_one(".journal-content-article h1")
    article = soup.select_one(".journal-content-article .orlfr-article")
    if (
        not title
        or title.get_text(strip=True) != species
        or not article
        or sid not in article.stripped_strings
    ):
        raise ValueError("page_identity")
    marker = article.find("strong", string=re.compile(r"^\s*＜解説＞\s*$"))
    section = marker.parent.parent.find_next_sibling("div") if marker else None
    body = section.select_one('div[valign="top"]') if section else None
    if not body or body.find(["strong", "picture"]) or not body.get_text(strip=True):
        raise ValueError("parse_description")
    return "\n".join(body.stripped_strings)


def rows(path, names):
    result = {}
    for data in lines(path):
        row = Row.model_validate(data)
        if (
            row.id in result
            or not re.fullmatch("[0-9]{6}", row.id)
            or not row.species.strip()
            or (row.id in names and names[row.id] != row.species)
            or row.url != f"{INDEX}/{row.id}"
            or not row.description.strip()
        ):
            raise ValueError("input")
        datetime.fromisoformat(row.retrieved_at)
        result[row.id] = data
    return result


def adapt(row, title_only=False):
    if title_only:
        raise ValueError("title_only")
    return Source(
        source_id=row["id"],
        fields={k: row[k] for k in ("species", DETAIL)},
        metadata=dict(url=row["url"], retrieved_at=row["retrieved_at"], scope="species_profile"),
    ).model_dump()


def fetch(names, local=LOCAL):
    # 写真・図・分類表や HTML は保存しない。取得済みの本文は再取得しない。
    path = local / INPUT.name
    existing = rows(path, names)
    errors = {}
    agent = "OntologyBuilderStudy"
    robot = None
    blocked = False
    with httpx.Client(headers={"User-Agent": agent}, timeout=25) as client:
        for sid, species in names.items():
            if sid in existing:
                continue
            url = f"{INDEX}/{sid}"
            try:
                if blocked:
                    raise ValueError("access_restricted")
                if robot is None:
                    blocked = True
                    response = client.get(SITE + "/robots.txt").raise_for_status()
                    robot = RobotFileParser()
                    robot.parse(response.text.splitlines())
                    blocked = False
                if not robot.can_fetch(agent, url):
                    raise ValueError("robots_denied")
                time.sleep(max(3, robot.crawl_delay(agent) or 0))
                response = client.get(url)
                blocked = response.status_code in (403, 429)
                response.raise_for_status()
                description = parse(response.content, sid, species)
                record = Row(id=sid, species=species, description=description, url=url, retrieved_at=now())
                existing[sid] = record.model_dump()
                local.mkdir(parents=True, exist_ok=True)
                temp = path.with_suffix(".tmp")
                temp.write_text("".join(encode(r) + "\n" for r in existing.values()))
                temp.replace(path)
            except httpx.HTTPStatusError as exc:
                errors[sid] = f"fetch_{exc.response.status_code}"
            except httpx.HTTPError as exc:
                errors[sid] = type(exc).__name__
            except ValueError as exc:
                errors[sid] = str(exc)
            write(local / "fetch_errors.json", errors)
            print(sid, errors.get(sid, "ok"), flush=True)
    return errors
