"""Brief parity during the cut-over (docs/self-contained.md, stage 1: two weeks of matching briefs, side by side).

While the old setup still writes the daily brief, the app writes its own under a different subject prefix
(`brief.subjectPrefix`, e.g. "<Agent> (app):"). Each morning after its own brief, the app finds the old brief in
Gmail (subject starting with `parity.referencePrefix`, default "<Agent>:", and not with the app's own prefix),
compares the two line by line, and logs what the app missed and what it added. The log is for the principal to
judge; `ready` only says the numbers have been good for long enough.

Matching is by words, not exact text: two lines match when most of their meaningful words agree.
"""

import re
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import store
from .db import audit

DEFAULTS = {"enabled": False, "referencePrefix": None, "threshold": 0.9, "days": 14}
LOG_KEY = "parityLog"
STOP = set("a an the and or of to for in on at by with from is are be it this that your you i me my our we "
           "today tomorrow due before after about into per as".split())


def settings(conn: sqlite3.Connection) -> dict:
    return DEFAULTS | (store.get_setting(conn, "parity", {}) or {})


def _prefix(conn) -> str:
    return settings(conn)["referencePrefix"] or f"{store.assistant_name(conn)}:"


def _app_prefix(conn) -> str:
    return (store.get_setting(conn, "brief", {}) or {}).get("subjectPrefix") or f"{store.assistant_name(conn)}:"


def lines(markdown: str) -> list[str]:
    """The brief's substantive lines: bullets and sentences, without headings, links or formatting."""
    out = []
    for raw in (markdown or "").splitlines():
        t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", raw)
        t = re.sub(r"https?://\S+|[*_`>#]+", "", t).strip(" -•\t")
        if len(words(t)) >= 2 and not t.endswith(":"):
            out.append(t)
    return out


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP and len(w) > 1}


def similar(a: str, b: str) -> float:
    wa, wb = words(a), words(b)
    return len(wa & wb) / min(len(wa), len(wb)) if wa and wb else 0.0


def compare(app_md: str, ref_md: str, cutoff: float = 0.5) -> dict:
    """Which reference lines the app's brief covers. `score` is the share of reference lines matched."""
    app, ref = lines(app_md), lines(ref_md)
    used, missed = set(), []
    for r in ref:
        best = max(((similar(r, a), i) for i, a in enumerate(app) if i not in used), default=(0.0, None))
        if best[0] >= cutoff:
            used.add(best[1])
        else:
            missed.append(r)
    extra = [a for i, a in enumerate(app) if i not in used]
    score = (len(ref) - len(missed)) / len(ref) if ref else 1.0
    return {"score": round(score, 3), "reference": len(ref), "app": len(app), "missed": missed, "extra": extra}


def reference(conn: sqlite3.Connection, google, day: date) -> dict | None:
    """The old setup's brief for `day`, from Gmail: newest message with the reference prefix, not the app's."""
    prefix, mine = _prefix(conn), _app_prefix(conn)
    after, before = day - timedelta(days=1), day + timedelta(days=1)
    q = f'subject:"{prefix}" after:{after:%Y/%m/%d} before:{before:%Y/%m/%d}'
    for m in google.search(q, limit=10):
        subject = m.get("subject") or ""
        if subject.startswith(prefix) and not (mine != prefix and subject.startswith(mine)):
            return m
    return None


def run(conn: sqlite3.Connection, google, day: date | None = None) -> dict:
    """Compare today's (or `day`'s) briefs and add the result to the log. Never raises for a missing brief:
    the entry says what was missing."""
    day = day or datetime.now(ZoneInfo(store.get_setting(conn, "timezone", "UTC") or "UTC")).date()
    mine = conn.execute("SELECT subject, markdown FROM briefs WHERE day = ? ORDER BY id DESC LIMIT 1",
                        (day.isoformat(),)).fetchone()
    entry = {"day": day.isoformat(), "at": store.now()}
    if _app_prefix(conn) == _prefix(conn):
        entry["problem"] = "the app's brief uses the same subject prefix as the old one; set brief.subjectPrefix"
    elif mine is None:
        entry["problem"] = "the app wrote no brief that day"
    else:
        ref = reference(conn, google, day)
        if ref is None:
            entry["problem"] = f"no reference brief in Gmail with a subject starting “{_prefix(conn)}”"
        else:
            r = compare(mine["markdown"], ref.get("body") or "")
            entry |= {k: r[k] for k in ("score", "reference", "app")} | {"missed": r["missed"][:20], "extra": r["extra"][:20]}
    log = [e for e in (store.get_setting(conn, LOG_KEY, []) or []) if e.get("day") != entry["day"]]
    store.put_setting(conn, LOG_KEY, (log + [entry])[-60:], actor="system")
    audit(conn, "system", "parity.run", day=entry["day"], score=entry.get("score"), problem=entry.get("problem"))
    conn.commit()
    return entry


def status(conn: sqlite3.Connection, today: date | None = None) -> dict:
    """The log, and whether the last `days` days in a row all reached `threshold`."""
    s, log = settings(conn), store.get_setting(conn, LOG_KEY, []) or []
    by_day = {e["day"]: e for e in log}
    if today is None and log:
        today = date.fromisoformat(log[-1]["day"])
    streak, d = 0, today
    while d and (e := by_day.get(d.isoformat())) and e.get("score") is not None and e["score"] >= s["threshold"]:
        streak += 1
        d -= timedelta(days=1)
    return {"enabled": s["enabled"], "threshold": s["threshold"], "days": s["days"], "streak": streak,
            "ready": streak >= s["days"], "referencePrefix": _prefix(conn), "appPrefix": _app_prefix(conn),
            "log": log[-s["days"] * 2:]}
