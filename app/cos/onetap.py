"""One-tap approvals: signed links in the brief email and in notifications (docs/features/approvals.md).

A link names one proposal and one answer (approve or decline). It is signed with a key that lives only in the
server's secrets table, expires after `oneTap.hours` (default 48), and works once: answering needs the
proposal to still be pending, so a second tap, or a tap after the web app or a text already answered, does
nothing. Rotating the key (`cos links rotate`) kills every link already sent.

Opening a link (GET) never answers anything. Mail scanners and link previews fetch links on their own, so GET
shows the proposal, in full for an email draft, with one button; only that button's POST answers it.
"""

import base64
import hashlib
import hmac
import secrets
import sqlite3
import time
from urllib.parse import quote

from . import store
from .db import audit, get_secret, put_secret

KEY = "onetap.key"
ACTIONS = {"a": "approved", "d": "declined"}
DEFAULTS = {"email": True, "push": True, "hours": 48}


class BadLink(ValueError):
    """The link is malformed, forged, or signed with a rotated key."""


class Expired(ValueError):
    pass


def settings(conn: sqlite3.Connection) -> dict:
    return DEFAULTS | (store.get_setting(conn, "oneTap", {}) or {})


def _key(conn: sqlite3.Connection) -> bytes:
    k = get_secret(conn, KEY)
    if not k:
        k = secrets.token_urlsafe(32)
        put_secret(conn, KEY, k)
        conn.commit()
    return k.encode()


def rotate(conn: sqlite3.Connection) -> None:
    """A new signing key: every link already sent stops working."""
    put_secret(conn, KEY, secrets.token_urlsafe(32))
    audit(conn, "user", "onetap.rotate")
    conn.commit()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sig(key: bytes, pid: str, action: str, exp: int) -> str:
    return _b64(hmac.new(key, f"{pid}|{action}|{exp}".encode(), hashlib.sha256).digest())


def make(conn: sqlite3.Connection, proposal_id: str, action: str, now: float | None = None) -> str:
    """A signed token for `action` ("a" approve, "d" decline) on one proposal."""
    if action not in ACTIONS:
        raise ValueError(f"unknown action '{action}'")
    exp = int((now or time.time()) + float(settings(conn)["hours"]) * 3600)
    return f"{_b64(proposal_id.encode())}.{action}.{exp}.{_sig(_key(conn), proposal_id, action, exp)}"


def read(conn: sqlite3.Connection, token: str, now: float | None = None) -> tuple[str, str]:
    """(proposal id, status the link sets). Raises BadLink or Expired."""
    try:
        pid_b64, action, exp_s, sig = token.split(".")
        pid, exp = _unb64(pid_b64).decode(), int(exp_s)
    except (ValueError, UnicodeDecodeError):
        raise BadLink("not a link this app made")
    if action not in ACTIONS or not hmac.compare_digest(sig, _sig(_key(conn), pid, action, exp)):
        raise BadLink("not a link this app made, or it was replaced")
    if (now or time.time()) > exp:
        raise Expired("this link has expired")
    return pid, ACTIONS[action]


def url(conn: sqlite3.Connection, token: str) -> str | None:
    base = (store.get_setting(conn, "appUrl") or "").rstrip("/")
    return f"{base}/a/{quote(token)}" if base else None


def answer(conn: sqlite3.Connection, token: str, via: str) -> dict:
    """Answer the proposal the link names. Raises BadLink, Expired, KeyError (gone) or ValueError (already
    answered)."""
    pid, status = read(conn, token)
    p = store.update_proposal(conn, pid, {"status": status}, actor="user")
    audit(conn, "user", "onetap.answer", id=pid, status=status, via=via)
    conn.commit()
    return p


def links(conn: sqlite3.Connection, p: dict) -> dict:
    """{"approve": token, "decline": token} for one proposal."""
    return {"approve": make(conn, p["id"], "a"), "decline": make(conn, p["id"], "d")}


# The brief email's "Needs your OK" section

def label(p: dict) -> str:
    return p.get("title") or p.get("summary") or "Proposal"


def email_section(conn: sqlite3.Connection, proposals: list[dict]) -> str:
    """Plain text with an Approve and a Decline link per pending proposal; "" when off or no app address."""
    pending = [p for p in proposals if p.get("status") == "pending"]
    if not (pending and settings(conn)["email"] and store.get_setting(conn, "appUrl")):
        return ""
    hours = settings(conn)["hours"]
    lines = ["", "", "Needs your OK", "",
             f"Each link opens the proposal with one button to confirm. Links work once, for {hours:g} hours."]
    for p in sorted(pending, key=lambda x: (x.get("day", ""), x.get("n", 0))):
        t = links(conn, p)
        bits = [b for b in (p.get("when"), p.get("calendar")) if b]
        lines += ["", f"{p.get('n', '•')}. {label(p)}" + (f" ({', '.join(bits)})" if bits else "")]
        lines.append(f"   {'Review and send' if p.get('draft') else 'Approve'}: {url(conn, t['approve'])}")
        lines.append(f"   Decline: {url(conn, t['decline'])}")
    return "\n".join(lines)


# Notifications for new proposals

def unalerted(conn: sqlite3.Connection) -> list[dict]:
    return [p for p in store.list_proposals(conn, ("pending",)) if not p.get("alertedAt")]


def notify_new(conn: sqlite3.Connection, apns_client=None, webpush_send=None) -> dict:
    """Alert every device about pending proposals not alerted yet: up to 4 one by one, then a summary.

    An email draft gets no Approve button on the notification (its text isn't shown there); tapping it opens
    the full draft. Never raises: a failure is audited and the proposals stay unalerted for next time."""
    from . import push, webpush

    out = {"proposals": 0, "apns": 0, "webpush": 0}
    if not settings(conn)["push"]:
        return out
    todo = unalerted(conn)
    have_apns = push.configured() and push.tokens(conn)
    have_web = webpush.subscriptions(conn)
    if not todo or not (have_apns or have_web):
        return out
    name = store.assistant_name(conn)
    notes = []
    for p in todo[:4]:
        t = links(conn, p)
        body = " · ".join(b for b in (p.get("when"), p.get("summary")) if b) or "Needs your OK"
        notes.append({"id": p["id"], "title": f"{name}: {label(p)}", "body": body[:180],
                      "draft": bool(p.get("draft")), "approve": t["approve"], "decline": t["decline"]})
    if len(todo) > 4:
        notes.append({"id": "more", "title": f"{name}: {len(todo) - 4} more waiting",
                      "body": "Open Today to see them.", "draft": True, "approve": None, "decline": None})
    try:
        if have_apns:
            out["apns"] = push.notify_alerts(conn, notes, client=apns_client)["sent"]
        if have_web:
            out["webpush"] = webpush.notify(conn, notes, send=webpush_send)["sent"]
    except Exception as e:
        audit(conn, "system", "onetap.notify_failed", error=f"{e.__class__.__name__}: {e}")
        conn.commit()
        return out
    stamp = store.now()
    for p in todo:
        p["alertedAt"] = stamp
        store._write_proposal(conn, p)
    out["proposals"] = len(todo)
    audit(conn, "system", "onetap.notify", **out)
    conn.commit()
    return out
