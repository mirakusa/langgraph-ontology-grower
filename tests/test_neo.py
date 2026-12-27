import os
import uuid

import pytest
from test_workflow import DEFINITIONS, Fake, execute, source

from core.model import uid
from providers.llm import Stop
from providers.store import Neo


@pytest.mark.skipif(os.getenv("TEST_NEO4J") != "1", reason="専用 DB の明示指定時だけ実行")
def test_neo(tmp_path):
    db = Neo("synthetic-" + uuid.uuid4().hex)
    try:
        db.init()
        out = execute(tmp_path, db, Fake())
        assert len(db.snapshot()["edges"]) == 5
        assert not db.commit(out["change_id"], out["approved"], 0)
        second = execute(tmp_path, db, Fake(), source("fixture-02"))
        assert second["candidates"]["E1"][0]["name"] == "台車"
        candidate = second["candidates"]["V"][0]
        assert candidate["definition"] == DEFINITIONS["接触"] and "reason" not in candidate
        before = db.snapshot()
        concept = next(c for c in before["concepts"] if c["id"] == candidate["id"])
        assert concept["definition"] == candidate["definition"] and concept["reason"] == "合成テスト"
        ops = [
            dict(out["approved"][0], body=dict(out["approved"][0]["body"], id="rollback")),
            dict(out["approved"][-1], body=dict(a="bad", b="bad", type="OBJECT")),
        ]
        with pytest.raises(Stop, match="missing_endpoint"):
            db.commit(uid(ops), ops, db.revision())
        assert db.snapshot() == before and db.revision() == 2
    finally:
        db.close()
