import os
import uuid

import pytest
from test_workflow import Fake, execute, source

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
        before = db.snapshot()
        ops = [
            dict(out["approved"][0], body=dict(out["approved"][0]["body"], id="rollback")),
            dict(out["approved"][-1], body=dict(a="bad", b="bad", type="OBJECT")),
        ]
        with pytest.raises(Stop, match="missing_endpoint"):
            db.commit(uid(ops), ops, db.revision())
        assert db.snapshot() == before and db.revision() == 2
    finally:
        db.close()
