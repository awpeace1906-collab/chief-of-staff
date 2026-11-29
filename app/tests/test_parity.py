from datetime import date

import pytest

from cos import db, parity, store

REF = """**You owe**
- Reply to Northfield about the reserved CA1 spot (due Fri)
- Book school photos for the kids
**Coverage**
- Thursday: Sam has the kids after 3pm
Waiting for your OK:
1. Add: Dentist Tue 3pm"""

APP = """## You owe
- Reply to [Northfield](https://mail) re reserved CA1 spot, due Friday
- Thursday coverage: Sam has kids after 3pm
- Renew the car registration
1. Add: Dentist, Tue 3pm"""


class Gmail:
    def __init__(self, messages):
        self.messages, self.queries = messages, []

    def search(self, q, limit=25):
        self.queries.append(q)
        return self.messages


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "cos.db")
    store.put_setting(c, "assistant", {"name": "Juno"})
    store.put_setting(c, "brief", {"subjectPrefix": "Juno (app):"})
    yield c
    c.close()


def add_brief(c, day, md):
    c.execute("INSERT INTO briefs (at, day, subject, markdown, proposals, capture) VALUES (?, ?, 'Juno (app): x', ?, '[]', '{}')",
              (db.now(), day, md))
    c.commit()


def test_compare():
    r = parity.compare(APP, REF)
    assert r["reference"] == 4 and r["missed"] == ["Book school photos for the kids"]
    assert r["extra"] == ["Renew the car registration"] and r["score"] == 0.75
    assert parity.compare("", "")["score"] == 1.0


def test_run_finds_the_old_brief_not_the_apps(conn):
    add_brief(conn, "2026-11-29", APP)
    gmail = Gmail([{"subject": "Juno (app): today", "body": APP}, {"subject": "Juno: Northfield reply due", "body": REF}])
    e = parity.run(conn, gmail, date(2026, 11, 29))
    assert e["score"] == 0.75 and e["missed"] == ["Book school photos for the kids"]
    assert 'subject:"Juno:" after:2026/11/28 before:2026/11/30' == gmail.queries[0]


def test_problems_are_logged_not_raised(conn):
    assert parity.run(conn, Gmail([]), date(2026, 11, 29))["problem"] == "the app wrote no brief that day"
    add_brief(conn, "2026-11-29", APP)
    assert "no reference brief" in parity.run(conn, Gmail([]), date(2026, 11, 29))["problem"]
    store.put_setting(conn, "brief", {})
    assert "same subject prefix" in parity.run(conn, Gmail([]), date(2026, 11, 29))["problem"]
    assert len(store.get_setting(conn, parity.LOG_KEY)) == 1  # one entry per day, the latest wins


def test_ready_after_a_streak(conn):
    store.put_setting(conn, "parity", {"days": 3, "threshold": 0.9})
    store.put_setting(conn, parity.LOG_KEY, [{"day": f"2026-11-{d}", "score": s} for d, s in
                                             ((25, 0.5), (26, 0.95), (27, 1.0), (28, 0.92))])
    st = parity.status(conn)
    assert st["streak"] == 3 and st["ready"]
    store.put_setting(conn, parity.LOG_KEY, [{"day": "2026-11-27", "score": 1.0}, {"day": "2026-11-29", "score": 1.0}])
    assert parity.status(conn)["streak"] == 1  # a missing day breaks the streak


def test_page_import_keeps_dropped_and_waiting(conn):
    from cos.importer import import_page
    import_page(conn, {"items": [{"id": "a", "title": "Dropped one", "status": "dropped"},
                                 {"id": "b", "title": "Waiting one", "status": "waiting"},
                                 {"id": "c", "title": "Odd one", "status": "someday"}]})
    got = {i["title"]: i["status"] for i in store.list_items(conn, statuses=tuple(store.BOARD_STATUSES))}
    assert got == {"Dropped one": "dropped", "Waiting one": "waiting", "Odd one": "open"}
