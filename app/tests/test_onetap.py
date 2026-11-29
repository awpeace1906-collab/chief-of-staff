import email
import re
import threading

import pytest
from fastapi.testclient import TestClient

from cos import brief, db, onetap, push, scheduler, store, webpush
from cos.main import create_app
from test_brief import BRIEF, FakeClaude, env  # noqa: F401  (env is a fixture)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "cos.db")
    store.put_setting(c, "appUrl", "https://cos.example.com")
    yield c
    c.close()


def proposal(c, **kw):
    return store.add_proposal(c, {"title": "Add: Dentist", "when": "Tue 3:00 PM", "kind": "calendar"} | kw)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("COS_API_TOKEN", "secret-token")
    ran = []
    with TestClient(create_app(str(tmp_path / "cos.db"), runner=lambda fn: ran.append(fn))) as client:
        client.ran, client.db_path = ran, str(tmp_path / "cos.db")
        yield client


# Links

def test_link_round_trip_and_tampering(conn):
    p = proposal(conn)
    t = onetap.make(conn, p["id"], "a")
    assert onetap.read(conn, t) == (p["id"], "approved")
    assert onetap.read(conn, onetap.make(conn, p["id"], "d")) == (p["id"], "declined")
    pid, action, exp, sig = t.split(".")
    for bad in (f"{pid}.d.{exp}.{sig}", f"{pid}.a.{int(exp) + 1}.{sig}", t[:-2] + "xx", "nonsense", ""):
        with pytest.raises(onetap.BadLink):
            onetap.read(conn, bad)


def test_links_expire_and_rotation_kills_them(conn):
    p = proposal(conn)
    t = onetap.make(conn, p["id"], "a", now=1000)
    with pytest.raises(onetap.Expired):
        onetap.read(conn, t, now=1000 + 49 * 3600)
    fresh = onetap.make(conn, p["id"], "a")
    onetap.rotate(conn)
    with pytest.raises(onetap.BadLink):
        onetap.read(conn, fresh)


def test_answer_works_once(conn):
    p = proposal(conn)
    t = onetap.links(conn, p)
    assert onetap.answer(conn, t["approve"], via="link")["status"] == "approved"
    with pytest.raises(ValueError):
        onetap.answer(conn, t["decline"], via="link")  # already answered: the other link is dead too
    assert store.get_proposal(conn, p["id"])["status"] == "approved"


def test_email_section(conn):
    p = proposal(conn)
    d = proposal(conn, title="Send: Reply to Ross", kind="email", draft={"to": "r@example.com", "body": "Yes, thanks."})
    text = onetap.email_section(conn, store.list_proposals(conn, ("pending",)))
    assert "Needs your OK" in text and text.count("https://cos.example.com/a/") == 4
    assert f"{p['n']}. Add: Dentist (Tue 3:00 PM)" in text
    assert "Review and send:" in text and f"{d['n']}. Send: Reply to Ross" in text
    store.put_setting(conn, "oneTap", {"email": False})
    assert onetap.email_section(conn, store.list_proposals(conn)) == ""
    store.put_setting(conn, "oneTap", {})
    store.put_setting(conn, "appUrl", "")
    assert onetap.email_section(conn, store.list_proposals(conn)) == ""  # no address, no links


def test_brief_email_carries_the_links(env):  # noqa: F811
    store.put_setting(env.conn, "appUrl", "https://cos.example.com")
    brief.run(env.conn, env.google, client=FakeClaude({"changes": [], "questions": []}, BRIEF), send=True)
    msg = email.message_from_string(env.fake.sent[0])
    body = msg.get_payload(decode=True).decode()
    links = re.findall(r"https://cos\.example\.com/a/(\S+)", body)
    assert len(links) == 2 and "Needs your OK" in body
    assert {onetap.read(env.conn, link)[1] for link in links} == {"approved", "declined"}


# The confirm page

def test_get_never_answers_and_post_does(app):
    r = app.post("/api/proposals", json={"title": "Add: Dentist", "when": "Tue 3:00 PM", "kind": "calendar"},
                 headers={"Authorization": "Bearer secret-token"})
    pid = r.json()["id"]
    link = _links_via_db(app, pid)  # signed with the app's own key, which lives in its database
    page = app.get(f"/a/{link['approve']}")  # no sign-in needed
    assert page.status_code == 200 and "Add: Dentist" in page.text and "<form method=\"post\"" in page.text
    assert page.headers["cache-control"] == "no-store" and page.headers["referrer-policy"] == "no-referrer"
    assert _status(app, pid) == "pending"  # opening it (a mail scanner, a preview) did nothing
    done = app.post(f"/a/{link['approve']}")
    assert done.status_code == 200 and "Approved" in done.text
    assert _status(app, pid) == "approved" and len(app.ran) == 1  # carried out in the background
    again = app.post(f"/a/{link['decline']}")
    assert "Already approved." in again.text and _status(app, pid) == "approved"
    assert app.post(f"/a/{link['decline']}", headers={"Accept": "application/json"}).status_code == 409


def test_json_answers_and_bad_links(app):
    pid = app.post("/api/proposals", json={"title": "Add: Swim"}, headers={"Authorization": "Bearer secret-token"}).json()["id"]
    link = _links_via_db(app, pid)
    r = app.post(f"/a/{link['decline']}?via=apns", headers={"Accept": "application/json"})
    assert r.json() == {"id": pid, "status": "declined"} and app.ran == []  # nothing to carry out
    assert app.get("/a/forged.a.1.x").status_code == 410
    assert app.post("/a/forged.a.1.x", headers={"Accept": "application/json"}).status_code == 410


def test_draft_page_shows_the_whole_email(app):
    pid = app.post("/api/proposals", json={"title": "Send: Reply", "kind": "email",
                                           "draft": {"to": "r@example.com", "subject": "Re: CA1", "body": "Yes <please>."}},
                   headers={"Authorization": "Bearer secret-token"}).json()["id"]
    page = app.get(f"/a/{_links_via_db(app, pid)['approve']}")
    assert "Send it" in page.text and "Yes &lt;please&gt;." in page.text and "r@example.com" in page.text


def _db(app):
    return db.connect(app.db_path)


def _links_via_db(app, pid):
    c = _db(app)
    try:
        return onetap.links(c, store.get_proposal(c, pid))
    finally:
        c.close()


def _status(app, pid):
    c = _db(app)
    try:
        return store.get_proposal(c, pid)["status"]
    finally:
        c.close()


# Notifications

class Apns:
    def __init__(self):
        self.calls = []

    def post(self, url, headers, json):
        self.calls.append((headers["apns-push-type"], json))
        return type("R", (), {"status_code": 200, "json": lambda s: {}})()

    def close(self):
        pass


@pytest.fixture
def devices(conn, monkeypatch):
    for v in push.ENV_VARS:
        monkeypatch.setenv(v, "x")
    monkeypatch.setattr(push, "_provider_token", lambda: "jwt")
    push.register(conn, "ab" * 32)
    webpush.subscribe(conn, {"endpoint": "https://push.example.com/1", "keys": {"p256dh": "k", "auth": "a"}})


def test_notify_new_alerts_once(conn, devices):
    p = proposal(conn)
    d = proposal(conn, title="Send: Reply", kind="email", draft={"to": "r@example.com", "body": "Hi"})
    apns, sent = Apns(), []
    out = onetap.notify_new(conn, apns_client=apns, webpush_send=lambda sub, payload: sent.append(payload) or 201)
    assert out == {"proposals": 2, "apns": 1, "webpush": 1}
    plain, draft = (j for _, j in apns.calls)
    assert plain["aps"]["category"] == "PROPOSAL" and onetap.read(conn, plain["approve"]) == (p["id"], "approved")
    assert draft["aps"]["category"] == "PROPOSAL_OPEN" and "approve" not in draft  # a draft is read in full first
    assert all(t == "alert" for t, _ in apns.calls)
    assert "approve" in sent[0] and "approve" not in sent[1] and sent[1]["pid"] == d["id"]
    assert onetap.notify_new(conn, apns_client=apns, webpush_send=lambda s, p: 201)["proposals"] == 0  # no repeats


def test_notify_caps_and_can_be_off(conn, devices):
    for i in range(6):
        proposal(conn, title=f"Add: Thing {i}")
    apns = Apns()
    onetap.notify_new(conn, apns_client=apns, webpush_send=lambda s, p: 201)
    titles = [j["aps"]["alert"]["title"] for _, j in apns.calls]
    assert len(titles) == 5 and titles[-1].endswith("2 more waiting")
    proposal(conn, title="Add: Later")
    store.put_setting(conn, "oneTap", {"push": False})
    assert onetap.notify_new(conn, apns_client=apns)["proposals"] == 0


def test_notify_failure_keeps_them_unalerted(conn, devices):
    proposal(conn)

    def boom(sub, payload):
        raise RuntimeError("down")
    onetap.notify_new(conn, apns_client=Apns(), webpush_send=boom)
    assert len(onetap.unalerted(conn)) == 1


def test_scheduler_alerts_after_the_brief(env, monkeypatch):  # noqa: F811
    called = []
    monkeypatch.setattr(onetap, "notify_new", lambda c: called.append(1))
    monkeypatch.setattr(scheduler, "due", lambda conn, now=None: True)
    scheduler.tick(env.conn, threading.Lock(), http=env.google.http, client=FakeClaude({"changes": [], "questions": []}, BRIEF))
    assert called == [1]


# Web Push subscriptions

def test_webpush_subscriptions(app):
    auth = {"Authorization": "Bearer secret-token"}
    key = app.get("/api/webpush/key", headers=auth).json()
    assert len(key["publicKey"]) == 87 and key["subscriptions"] == 0  # 65-byte P-256 point, base64url
    assert app.get("/api/webpush/key", headers=auth).json()["publicKey"] == key["publicKey"]  # kept
    assert app.post("/api/webpush/subscribe", json={"endpoint": "http://x"}, headers=auth).status_code == 422
    sub = {"endpoint": "https://push.example.com/1", "keys": {"p256dh": "k", "auth": "a"}, "expirationTime": None}
    assert app.post("/api/webpush/subscribe", json=sub, headers=auth).json()["subscriptions"] == 1
    assert app.post("/api/webpush/subscribe", json=sub, headers=auth).json()["subscriptions"] == 1  # same browser
    assert app.post("/api/webpush/subscribe", json=sub).status_code == 401
    assert app.post("/api/webpush/unsubscribe", json={"endpoint": sub["endpoint"]}, headers=auth).json()["subscriptions"] == 0


def test_webpush_drops_gone_subscriptions(conn):
    for i in (1, 2):
        webpush.subscribe(conn, {"endpoint": f"https://push.example.com/{i}", "keys": {"p256dh": "k", "auth": "a"}})
    out = webpush.notify(conn, [{"id": "x", "title": "t", "body": "b"}],
                         send=lambda sub, payload: 410 if sub["endpoint"].endswith("1") else 201)
    assert out == {"sent": 1, "dropped": 1, "failed": 0}
    assert [s["endpoint"] for s in webpush.subscriptions(conn)] == ["https://push.example.com/2"]


def test_webpush_real_sender_signs_and_encrypts(conn, monkeypatch):
    import pywebpush
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import serialization
    import base64

    browser = ec.generate_private_key(ec.SECP256R1())
    p256dh = base64.urlsafe_b64encode(browser.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).rstrip(b"=").decode()
    sub = {"endpoint": "https://push.example.com/1", "keys": {"p256dh": p256dh, "auth": "c2VjcmV0c2VjcmV0MTI"}}
    seen = {}

    class Resp:
        status_code, text, headers = 201, "", {}

    monkeypatch.setattr(pywebpush.requests, "post", lambda url, **kw: seen.update(url=url, **kw) or Resp())
    assert webpush._send(conn)(sub, {"title": "t"}) == 201
    assert seen["url"] == sub["endpoint"] and seen["headers"]["Authorization"].startswith("vapid t=")
    assert seen["headers"]["Content-Encoding"] == "aes128gcm"
