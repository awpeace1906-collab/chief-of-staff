"""Web Push for the installed web app (PWA): proposal alerts with Approve and Decline where the browser shows
buttons (Chrome, Edge, Android); elsewhere (Safari on iPhone) tapping opens the proposal.

The VAPID key pair is made on first use and kept in the secrets table, like the browsers' subscriptions, so
neither ever reaches settings, `/api/export` or memory. Needs the `push` extra (pywebpush).
"""

import base64
import json
import sqlite3

from . import store
from .db import audit, get_secret, put_secret

VAPID_KEY = "webpush.vapid"
SUBS_KEY = "webpush.subscriptions"


def _keypair(conn: sqlite3.Connection) -> dict:
    kp = get_secret(conn, VAPID_KEY)
    if not kp:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        raw = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        kp = {"private": pem, "public": base64.urlsafe_b64encode(raw).rstrip(b"=").decode()}
        put_secret(conn, VAPID_KEY, kp)
        conn.commit()
    return kp


def public_key(conn: sqlite3.Connection) -> str:
    """The application server key a browser subscribes with (base64url, uncompressed P-256 point)."""
    return _keypair(conn)["public"]


def subscriptions(conn: sqlite3.Connection) -> list[dict]:
    return list(get_secret(conn, SUBS_KEY) or [])


def valid(sub) -> bool:
    keys = (sub or {}).get("keys") if isinstance(sub, dict) else None
    return (isinstance(sub, dict) and isinstance(sub.get("endpoint"), str) and sub["endpoint"].startswith("https://")
            and isinstance(keys, dict) and all(isinstance(keys.get(k), str) and keys[k] for k in ("p256dh", "auth")))


def subscribe(conn: sqlite3.Connection, sub: dict) -> int:
    """Keep one browser's subscription; returns how many are stored. Raises ValueError if malformed."""
    if not valid(sub):
        raise ValueError("a subscription needs an https endpoint and keys.p256dh and keys.auth")
    sub = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["keys"]["p256dh"], "auth": sub["keys"]["auth"]}}
    have = [s for s in subscriptions(conn) if s["endpoint"] != sub["endpoint"]] + [sub]
    put_secret(conn, SUBS_KEY, have)
    audit(conn, "user", "webpush.subscribe", count=len(have))
    conn.commit()
    return len(have)


def unsubscribe(conn: sqlite3.Connection, endpoint: str) -> int:
    have = [s for s in subscriptions(conn) if s["endpoint"] != endpoint]
    put_secret(conn, SUBS_KEY, have)
    conn.commit()
    return len(have)


def _send(conn: sqlite3.Connection):
    """The real sender: (subscription, payload dict) -> HTTP status."""
    from py_vapid import Vapid02
    from pywebpush import WebPushException, webpush

    vapid = Vapid02.from_pem(_keypair(conn)["private"].encode())
    sub_claim = (store.get_setting(conn, "appUrl") or "https://localhost").rstrip("/")

    def send(sub: dict, payload: dict) -> int:
        try:
            r = webpush(sub, json.dumps(payload), vapid_private_key=vapid, vapid_claims={"sub": sub_claim},
                        ttl=12 * 3600, timeout=10)
            return getattr(r, "status_code", 201)
        except WebPushException as e:
            return getattr(e.response, "status_code", 0) or 0

    return send


def notify(conn: sqlite3.Connection, notes: list[dict], send=None) -> dict:
    """One notification per note to every subscribed browser. Gone subscriptions (404, 410) are dropped.
    An email draft's note carries no links: the browser only opens the app for it."""
    have = subscriptions(conn)
    if not (have and notes):
        return {"sent": 0, "dropped": 0, "failed": 0}
    send = send or _send(conn)
    keep, sent, failed = [], 0, 0
    for sub in have:
        status = 201
        for n in notes:
            actionable = bool(n.get("approve")) and not n.get("draft")
            payload = {"title": n["title"], "body": n["body"], "pid": n["id"]} | (
                {"approve": n["approve"], "decline": n["decline"]} if actionable else {})
            status = send(sub, payload)
            if status not in (200, 201, 202):
                break
        if status in (404, 410):
            continue
        keep.append(sub)
        sent += status in (200, 201, 202)
        failed += status not in (200, 201, 202)
    dropped = len(have) - len(keep)
    if dropped:
        put_secret(conn, SUBS_KEY, keep)
    audit(conn, "system", "webpush.notify", notes=len(notes), sent=sent, dropped=dropped, failed=failed)
    conn.commit()
    return {"sent": sent, "dropped": dropped, "failed": failed}
