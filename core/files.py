import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .model import encode


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def lines(path):
    return [json.loads(s) for s in path.read_text().splitlines() if s] if path.exists() else []


def write(path: Path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def append(path, **row):
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("a") as f:
        f.write(encode({"at": now(), **row}) + "\n")
        f.flush()
        os.fsync(f.fileno())
