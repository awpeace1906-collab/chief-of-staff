import os
from datetime import datetime, timedelta, timezone

import pytest

from cos import db, hosting, store


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("COS_DATA_DIR", str(tmp_path))
    c = db.connect(tmp_path / "cos.db")
    yield c
    c.close()


def test_validate():
    hosting.validate({"mode": "hybrid", "retention": {"messagesDays": 30, "auditDays": None}, "backup": {"keep": 7, "time": "02:30"}})
    for bad in ({"mode": "moon"}, {"retention": {"messagesDays": 1}}, {"retention": {"nope": 30}},
                {"backup": {"keep": 0}}, {"backup": {"time": "25:00"}}, {"retention": {"briefsDays": True}}):
        with pytest.raises(ValueError):
            hosting.validate(bad)


def test_backup_keeps_newest_and_is_private(conn):
    store.put_setting(conn, "hosting", {"backup": {"keep": 2}})
    t = datetime(2026, 11, 29, 3, 0, tzinfo=timezone.utc)
    for i in range(3):
        path = hosting.backup(conn, now=t + timedelta(minutes=i))
    names = [p.name for p in hosting.backups(conn)]
    assert names == ["cos-20261129-030100.db", "cos-20261129-030200.db"] and path.name == names[-1]
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert hosting.last_backup(conn)["file"] == names[-1]


def test_prune_only_old_finished_things(conn):
    old, new = "2025-01-01T00:00:00.000Z", db.now()
    store.add_message(conn, "owner", "old handled", at=old, status="handled")
    store.add_message(conn, "owner", "old but new", at=old)
    store.add_message(conn, "owner", "recent", at=new, status="handled")
    assert hosting.prune(conn) == {}  # nothing set: keep everything
    store.put_setting(conn, "hosting", {"retention": {"messagesDays": 30}})
    assert hosting.prune(conn) == {"messagesDays": 1}
    assert sorted(m["text"] for m in store.list_messages(conn)) == ["old but new", "recent"]


def test_upkeep_runs_once_a_day(conn):
    store.put_setting(conn, "timezone", "America/Denver")
    early = datetime(2026, 11, 29, 9, 0, tzinfo=timezone.utc)   # 02:00 Denver
    late = datetime(2026, 11, 29, 11, 0, tzinfo=timezone.utc)   # 04:00 Denver
    assert not hosting.upkeep_due(conn, early) and hosting.upkeep_due(conn, late)
    r = hosting.upkeep(conn, late)
    assert r["backup"].startswith("cos-") and not hosting.upkeep_due(conn, late + timedelta(hours=1))


def test_readiness(conn, monkeypatch):
    for v in ("COS_API_TOKEN", "COS_SCHEDULER", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    r = hosting.readiness(conn)
    assert not r["ready"] and {c["id"] for c in r["checks"]} == {"address", "key", "scheduler", "ai", "backup"}
    monkeypatch.setenv("COS_API_TOKEN", "k"); monkeypatch.setenv("COS_SCHEDULER", "1"); monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    store.put_setting(conn, "appUrl", "https://cos.example.com")
    store.put_setting(conn, "hosting", {"mode": "hybrid"})
    hosting.backup(conn)
    r = hosting.readiness(conn)
    assert r["ready"] and "tunnel" in {c["id"] for c in r["checks"]}


def test_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from cos.main import create_app
    monkeypatch.delenv("COS_API_TOKEN", raising=False)
    monkeypatch.setenv("COS_DATA_DIR", str(tmp_path))
    with TestClient(create_app(str(tmp_path / "cos.db"))) as c:
        h = c.get("/api/hosting").json()
        assert h["settings"]["mode"] == "cloud" and set(h["modes"]) == {"cloud", "hybrid", "self-hosted"}
        assert c.put("/api/settings/hosting", json={"mode": "moon"}).status_code == 422
        assert c.put("/api/settings/hosting", json={"retention": {"messagesDays": 2}}).status_code == 422
        assert c.put("/api/settings/hosting", json={"mode": "hybrid", "retention": {"messagesDays": 90}}).status_code == 200
        assert c.put("/api/settings/appUrl", json="https://cos.example.com").status_code == 200
        r = c.post("/api/hosting/backup").json()
        assert r["file"].startswith("cos-") and r["backups"] == 1
        h = c.get("/api/hosting").json()
        assert h["settings"]["mode"] == "hybrid" and h["settings"]["retention"]["messagesDays"] == 90
        assert h["appUrl"] == "https://cos.example.com" and h["lastBackup"]["file"] == r["file"]
