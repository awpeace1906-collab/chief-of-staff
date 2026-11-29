"""In-process scheduler: the daily brief once a day at `brief.time`, the evening run (the Book, and the weekly
review on Sundays) at `evening.time` (6:47pm by default), the hourly check (approved proposals, new messages,
new mail) at :45 from 6:45am to 9:45pm by default (`check` setting), and the flight watch for legs near
departure (flights.py).
The check stays silent unless something fails; then it emails the principal, at most every 3 hours.

Enabled with COS_SCHEDULER=1. Checks every 30 seconds; if the server was down
at brief time, it runs as soon as it's back the same day. A failed run is
recorded and retried at most every 15 minutes, and at most 3 times a day, so a
persistent error can't run up model costs. A brief that was written but could
not be emailed counts as done for the day.
"""

import logging
import os
import sqlite3
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import accounts, agent, brain, brief, evening, flights, hosting, onetap, parity, sms, store
from .db import audit
from .google.api import Google

log = logging.getLogger("cos.scheduler")
CHECK_SECONDS = 30
RETRY_SECONDS = 15 * 60
MAX_ATTEMPTS_PER_DAY = 3


# Daily runs and the scheduler-state keys each keeps (the brief's are the original, unprefixed ones)
DAILY = {
    "brief": {"default": "08:25", "last": "lastBriefDay", "attempts": "attempts", "attemptsDay": "attemptsDay",
              "lastAttempt": "lastAttempt"},
    "evening": {"default": "18:47", "last": "lastEveningDay", "attempts": "eveningAttempts",
                "attemptsDay": "eveningAttemptsDay", "lastAttempt": "eveningLastAttempt"},
}


def due(conn: sqlite3.Connection, now: datetime | None = None, run: str = "brief") -> bool:
    keys = DAILY[run]
    tz = ZoneInfo(store.get_setting(conn, "timezone", "UTC"))
    now = (now or datetime.now(tz)).astimezone(tz)
    cfg = store.get_setting(conn, run, {}) or {}
    if cfg.get("enabled") is False:
        return False
    hh, mm = (int(x) for x in (cfg.get("time") or keys["default"]).split(":"))
    state = store.get_setting(conn, "scheduler", {})
    today = now.date().isoformat()
    if state.get(keys["last"]) == today:
        return False
    if state.get(keys["attemptsDay"]) == today and state.get(keys["attempts"], 0) >= MAX_ATTEMPTS_PER_DAY:
        return False
    if (now.hour, now.minute) < (hh, mm):
        return False
    return time.time() - state.get(keys["lastAttempt"], 0) >= RETRY_SECONDS


def _attempt(conn: sqlite3.Connection, run: str) -> None:
    keys, state = DAILY[run], store.get_setting(conn, "scheduler", {})
    tz = ZoneInfo(store.get_setting(conn, "timezone", "UTC"))
    today = datetime.now(tz).date().isoformat()
    attempts = state.get(keys["attempts"], 0) + 1 if state.get(keys["attemptsDay"]) == today else 1
    store.put_setting(conn, "scheduler", state | {keys["lastAttempt"]: time.time(), keys["attemptsDay"]: today,
                                                  keys["attempts"]: attempts}, actor="system")


def tick(conn: sqlite3.Connection, lock: threading.Lock, http=None, client=None) -> None:
    with lock:
        if not due(conn):
            return
        _attempt(conn, "brief")
        try:
            ms = accounts.microsoft_clients(conn, http) or None
            result = brief.run(conn, Google(conn, http), client=client, send=True, microsoft=ms)
            text_error = None
            if sms.configured(conn) and sms.settings(conn).get("briefByText"):
                try:
                    sms.send(conn, sms.brief_text(result, store.get_setting(conn, "appUrl")), http)
                except Exception as e:
                    text_error = f"brief text: {e.__class__.__name__}: {e}"
            store.put_setting(conn, "scheduler", store.get_setting(conn, "scheduler", {})
                              | {"lastBriefDay": result["day"], "lastError": result["sendError"] or text_error}, actor="system")
            onetap.notify_new(conn)  # the brief's proposals, to the phone (never raises)
            if parity.settings(conn)["enabled"]:  # cut-over: compare with the old setup's brief
                try:
                    parity.run(conn, Google(conn, http))
                except Exception as e:
                    audit(conn, "system", "parity.failed", error=f"{e.__class__.__name__}: {e}")
                    conn.commit()
        except Exception as e:  # record and retry later; never kill the server
            log.exception("scheduled brief failed")
            store.put_setting(conn, "scheduler", store.get_setting(conn, "scheduler", {})
                              | {"lastError": f"{e.__class__.__name__}: {e}"}, actor="system")
            audit(conn, "system", "brief.failed", error=str(e))
            conn.commit()


def evening_tick(conn: sqlite3.Connection, lock: threading.Lock, http=None, client=None) -> dict | None:
    """The Book for tomorrow (and the week card on Sundays). Needs Google; a failure is recorded and retried
    like the brief's, and shows in Settings."""
    with lock:
        if not due(conn, run="evening") or not google_connected(conn):
            return None
        _attempt(conn, "evening")
        try:
            result = evening.run(conn, Google(conn, http), client=client,
                                 microsoft=accounts.microsoft_clients(conn, http) or None)
            today = datetime.now(ZoneInfo(store.get_setting(conn, "timezone", "UTC"))).date().isoformat()
            store.put_setting(conn, "scheduler", store.get_setting(conn, "scheduler", {})
                              | {"lastEveningDay": today, "eveningError": None}, actor="system")
            return result
        except Exception as e:  # record and retry later; never kill the server
            log.exception("evening run failed")
            store.put_setting(conn, "scheduler", store.get_setting(conn, "scheduler", {})
                              | {"eveningError": f"{e.__class__.__name__}: {e}"}, actor="system")
            audit(conn, "system", "evening.failed", error=str(e))
            conn.commit()
            return None


CHECK_DEFAULT = {"enabled": True, "minute": 45, "firstHour": 6, "lastHour": 21}
ERROR_NOTICE_SECONDS = 3 * 3600


def check_slot(conn: sqlite3.Connection, now: datetime | None = None) -> str | None:
    """The hour slot ('YYYY-MM-DDTHH') the check should run for now, or None."""
    cfg = CHECK_DEFAULT | (store.get_setting(conn, "check", {}) or {})
    if not cfg["enabled"]:
        return None
    tz = ZoneInfo(store.get_setting(conn, "timezone", "UTC"))
    now = (now or datetime.now(tz)).astimezone(tz)
    if not (cfg["firstHour"] <= now.hour <= cfg["lastHour"]) or now.minute < cfg["minute"]:
        return None
    slot = now.strftime("%Y-%m-%dT%H")
    return None if store.get_setting(conn, "scheduler", {}).get("lastCheckSlot") == slot else slot


def check_tick(conn: sqlite3.Connection, lock: threading.Lock, http=None, client=None) -> dict | None:
    with lock:
        slot = check_slot(conn)
        if slot is None:
            return None
        store.put_setting(conn, "scheduler", store.get_setting(conn, "scheduler", {}) | {"lastCheckSlot": slot}, actor="system")
        google = Google(conn, http)
        connected = google_connected(conn)
        ms = accounts.microsoft_clients(conn, http) or None
        try:
            report = agent.check(conn, google, client=client, microsoft=ms, capture_mail=connected) if connected \
                else {"errors": ["Google isn't connected, so approvals, messages and mail are waiting"]}
        except Exception as e:  # never kill the server
            log.exception("hourly check failed")
            report = {"errors": [f"{e.__class__.__name__}: {e}"]}
        today = slot[:10]
        if os.environ.get("BRAIN_GIST_TOKEN") and store.get_setting(conn, "brain", {}).get("lastSync", "")[:10] != today:
            try:
                report["brain"] = brain.sync(conn, http)
            except Exception as e:
                report["errors"].append(f"brain sync: {e.__class__.__name__}: {e}")
        report["errors"] += [f"capture {e}" for e in (report.get("capture") or {}).get("errors", [])]
        if report["errors"]:
            notify_errors(conn, google, report["errors"])
        return report


def google_connected(conn) -> bool:
    from .google import oauth
    return oauth.status(conn)["connected"]


def notify_errors(conn: sqlite3.Connection, google: Google, errors: list[str]) -> bool:
    """Email the principal about failures, at most every 3 hours. Returns whether it sent."""
    state = store.get_setting(conn, "scheduler", {})
    if time.time() - state.get("lastErrorNotice", 0) < ERROR_NOTICE_SECONDS:
        return False
    name = store.assistant_name(conn)
    try:
        google.send_to_owner(f"{name}: something needs a look",
                             "The hourly check hit a problem:\n\n" + "\n".join(f"- {e}" for e in errors[:10]))
    except Exception:
        log.exception("couldn't email the error notice")
        return False
    store.put_setting(conn, "scheduler", store.get_setting(conn, "scheduler", {}) | {"lastErrorNotice": time.time()}, actor="system")
    return True


def flight_tick(conn: sqlite3.Connection, lock: threading.Lock, http=None, client=None) -> dict | None:
    """Watch flights in their window (see flights.py). A change that needs a re-plan is handled
    straight away when Google is connected, so the moves are proposed before the principal lands."""
    if not any(flights.due(leg, datetime.now(ZoneInfo("UTC")), flights.settings(conn)) for _, _, leg in flights.legs(conn)):
        return None
    with lock:
        google = Google(conn, http) if google_connected(conn) else None
        try:
            report = flights.check(conn, http, google=google)
            if report["replans"] and google is not None:
                agent.handle_messages(conn, google, client=client, only=set(report["replans"]), http=http)
        except Exception as e:  # never kill the server
            log.exception("flight watch failed")
            report = {"errors": [f"{e.__class__.__name__}: {e}"]}
        if report["errors"]:
            audit(conn, "system", "flights.errors", errors=report["errors"][:5])
            conn.commit()
        return report


def upkeep_tick(conn: sqlite3.Connection, lock: threading.Lock) -> dict | None:
    """Nightly backup and retention (hosting.py), once a day after `hosting.backup.time`."""
    if not hosting.upkeep_due(conn):
        return None
    with lock:
        return hosting.upkeep(conn)


def start(conn: sqlite3.Connection, lock: threading.Lock) -> threading.Event:
    stop = threading.Event()

    def loop():
        while not stop.wait(CHECK_SECONDS):
            tick(conn, lock)
            evening_tick(conn, lock)
            check_tick(conn, lock)
            flight_tick(conn, lock)
            upkeep_tick(conn, lock)

    threading.Thread(target=loop, name="cos-scheduler", daemon=True).start()
    return stop
