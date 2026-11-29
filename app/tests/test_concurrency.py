"""Requests and background work share one SQLite connection; overlapping use must not break it."""

import threading

from fastapi.testclient import TestClient

from cos import db, store
from cos.main import create_app


def test_parallel_requests(tmp_path):
    with TestClient(create_app(str(tmp_path / "cos.db"))) as c:
        errors, start = [], threading.Barrier(8)

        def hit(path):
            try:
                start.wait()
                for _ in range(15):
                    r = c.get(path)
                    assert r.status_code == 200, (path, r.status_code, r.text[:200])
            except BaseException as e:  # noqa: BLE001 - reported below
                errors.append(e)

        threads = [threading.Thread(target=hit, args=(p,))
                   for p in ["/api/status", "/api/proposals", "/api/settings", "/api/board"] * 2]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        assert not errors, errors[0]


def test_threads_sharing_one_connection(tmp_path):
    """Background jobs and the scheduler write while requests read, all on the same connection."""
    conn, errors = db.connect(tmp_path / "cos.db"), []
    start = threading.Barrier(6)

    def writer(n):
        try:
            start.wait()
            for i in range(100):
                store.put_setting(conn, f"k{n}", i)
                db.audit(conn, "system", "test.write", n=n, i=i)
                conn.commit()
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    def reader():
        try:
            start.wait()
            for _ in range(200):
                store.get_setting(conn, "k0", None)
                list(conn.execute("SELECT id FROM audit_log ORDER BY id DESC LIMIT 5"))
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(3)] + \
              [threading.Thread(target=reader) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors, errors[0]
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'test.write'").fetchone()[0] == 300
    assert [store.get_setting(conn, f"k{n}") for n in range(3)] == [99, 99, 99]
    conn.close()
