"""Where the app runs, and the upkeep that goes with it (docs/deployment.md, Settings → Advanced → Hosting).

- `mode`: cloud (a rented server), hybrid (a machine at home reached through a tunnel) or self-hosted (an office
  or home server on its own network). The same app runs in every mode; the mode decides what the readiness
  checklist asks for.
- `backup`: a nightly copy of the database (SQLite's online backup, so it's consistent while the app runs) into
  `dir` (default `$COS_DATA_DIR/backups`), keeping the newest `keep`. Copies hold OAuth tokens: owner-only files.
- `retention`: days to keep conversations, briefs, finished to-dos, answered proposals and the audit log.
  Unset (the default) keeps everything; nothing is deleted unless the principal sets a number.
"""

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import store
from .db import audit, default_path

MODES = {
    "cloud": "A rented server (Fly.io, a VPS). Simplest; the server's company can reach the disk.",
    "hybrid": "A machine at home, reached through a tunnel (Cloudflare). Data stays in the house.",
    "self-hosted": "An office or home server on its own network, run by you or your IT.",
}
RETENTION_KEYS = {"messagesDays": "Conversations", "briefsDays": "Briefs", "closedItemsDays": "Finished to-dos",
                  "proposalsDays": "Answered proposals", "auditDays": "Audit log"}
DEFAULTS = {"mode": "cloud", "backup": {"enabled": True, "dir": None, "keep": 14, "time": "03:15"},
            "retention": {k: None for k in RETENTION_KEYS}}
MIN_DAYS = 7  # a typo shouldn't wipe yesterday


def settings(conn: sqlite3.Connection) -> dict:
    s = store.get_setting(conn, "hosting", {}) or {}
    return {"mode": s.get("mode") if s.get("mode") in MODES else "cloud",
            "backup": DEFAULTS["backup"] | (s.get("backup") or {}),
            "retention": DEFAULTS["retention"] | (s.get("retention") or {})} | \
        {k: v for k, v in s.items() if k not in {"mode", "backup", "retention"}}


def validate(value: dict) -> dict:
    """Check a hosting setting before it's saved. Raises ValueError with what's wrong."""
    if not isinstance(value, dict):
        raise ValueError("hosting must be an object")
    if "mode" in value and value["mode"] not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    for k, v in (value.get("retention") or {}).items():
        if k not in RETENTION_KEYS:
            raise ValueError(f"unknown retention key '{k}'")
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < MIN_DAYS):
            raise ValueError(f"{k} must be empty (keep everything) or at least {MIN_DAYS} days")
    b = value.get("backup") or {}
    if "keep" in b and (not isinstance(b["keep"], int) or isinstance(b["keep"], bool) or not 1 <= b["keep"] <= 365):
        raise ValueError("backup.keep must be 1 to 365")
    if b.get("time") and not _hhmm(b["time"]):
        raise ValueError("backup.time must be HH:MM")
    return value


def _hhmm(s) -> tuple[int, int] | None:
    try:
        h, m = (int(x) for x in str(s).split(":"))
        return (h, m) if 0 <= h < 24 and 0 <= m < 60 else None
    except ValueError:
        return None


# Backups

def backup_dir(conn: sqlite3.Connection) -> Path:
    d = settings(conn)["backup"]["dir"]
    return Path(d) if d else Path(os.environ.get("COS_DATA_DIR") or default_path().parent) / "backups"


def backups(conn: sqlite3.Connection) -> list[Path]:
    d = backup_dir(conn)
    return sorted(d.glob("cos-*.db")) if d.is_dir() else []


def backup(conn: sqlite3.Connection, now: datetime | None = None) -> Path:
    """Copy the database now; keep the newest `keep` copies. Returns the new file."""
    d = backup_dir(conn)
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    path = d / f"cos-{stamp}.db"
    path.touch(mode=0o600, exist_ok=True)
    os.chmod(path, 0o600)
    out = sqlite3.connect(path)
    try:
        conn.backup(out)
    finally:
        out.close()
    keep = int(settings(conn)["backup"]["keep"])
    for old in backups(conn)[:-keep]:
        old.unlink(missing_ok=True)
    store.put_setting(conn, "scheduler", (store.get_setting(conn, "scheduler", {}) or {})
                      | {"lastBackup": {"at": store.now(), "file": path.name, "bytes": path.stat().st_size}}, actor="system")
    audit(conn, "system", "hosting.backup", file=path.name)
    conn.commit()
    return path


def last_backup(conn: sqlite3.Connection) -> dict:
    return (store.get_setting(conn, "scheduler", {}) or {}).get("lastBackup") or {}


# Retention

def prune(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    """Delete what is older than the retention settings allow. Only finished things: new messages, open to-dos
    and pending proposals are never deleted. Returns counts per kind."""
    r, now = settings(conn)["retention"], now or datetime.now(timezone.utc)

    def cutoff(key):
        days = r.get(key)
        return (now - timedelta(days=days)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") if days else None

    counts = {}
    for key, sql in (
        ("messagesDays", "DELETE FROM messages WHERE at < ? AND status != 'new'"),
        ("briefsDays", "DELETE FROM briefs WHERE at < ?"),
        ("closedItemsDays", "DELETE FROM board_items WHERE updated_at < ? AND status IN ('done', 'dropped')"),
        ("proposalsDays", "DELETE FROM proposals WHERE day < substr(?, 1, 10) AND status != 'pending'"),
        ("auditDays", "DELETE FROM audit_log WHERE at < ?"),
    ):
        c = cutoff(key)
        if c:
            counts[key] = conn.execute(sql, (c,)).rowcount
    if any(counts.values()):
        audit(conn, "system", "hosting.prune", **counts)
    conn.commit()
    return counts


# The nightly run

def upkeep_due(conn: sqlite3.Connection, now: datetime | None = None) -> bool:
    tz = ZoneInfo(store.get_setting(conn, "timezone", "UTC") or "UTC")
    here = (now or datetime.now(timezone.utc)).astimezone(tz)
    h, m = _hhmm(settings(conn)["backup"]["time"]) or (3, 15)
    last = (store.get_setting(conn, "scheduler", {}) or {}).get("lastUpkeepDay")
    return (here.hour, here.minute) >= (h, m) and last != here.date().isoformat()


def upkeep(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    """Back up (when on), then prune. Marks the day done even on failure, and records the error for Settings."""
    tz = ZoneInfo(store.get_setting(conn, "timezone", "UTC") or "UTC")
    day = (now or datetime.now(timezone.utc)).astimezone(tz).date().isoformat()
    report = {"day": day}
    try:
        if settings(conn)["backup"]["enabled"]:
            report["backup"] = backup(conn, now).name
        report["pruned"] = prune(conn, now)
        error = None
    except Exception as e:
        error = f"{e.__class__.__name__}: {e}"
        audit(conn, "system", "hosting.upkeep_failed", error=error)
    store.put_setting(conn, "scheduler", (store.get_setting(conn, "scheduler", {}) or {})
                      | {"lastUpkeepDay": day, "upkeepError": error}, actor="system")
    conn.commit()
    return report | ({"error": error} if error else {})


# Readiness: what each mode needs, with the fix for each step

def readiness(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    from . import ai, speech, voice

    s, now = settings(conn), now or datetime.now(timezone.utc)
    url = (store.get_setting(conn, "appUrl") or "").rstrip("/")
    local = url.startswith(("http://localhost", "http://127.0.0.1"))
    checks = []

    def check(cid, ok, label, fix):
        checks.append({"id": cid, "ok": ok, "label": label, "fix": fix})

    check("address", bool(url) and (url.startswith("https://") or (local and s["mode"] == "self-hosted")),
          f"App address: {url or 'not set'}",
          "Set appUrl to the app's https address. Phones, Google sign-in and approval links need it.")
    check("key", bool(os.environ.get("COS_API_TOKEN")), "Access key set",
          "Set COS_API_TOKEN on the server; without it anyone who reaches the app can use it.")
    check("scheduler", os.environ.get("COS_SCHEDULER") == "1", "Scheduler running",
          "Set COS_SCHEDULER=1 on the server so the brief, checks and backups run by themselves.")
    providers = ai.ai_settings(conn).get("providers", {})
    has_ai = bool(os.environ.get("ANTHROPIC_API_KEY")) or any(
        p.get("enabled") and p.get("type") == "openai-compatible" for p in providers.values())
    check("ai", has_ai, "AI provider ready", "Set ANTHROPIC_API_KEY, or enable a local provider in the `ai` setting (docs/features/ai-providers.md).")
    last = last_backup(conn)
    fresh = bool(last.get("at")) and now - datetime.fromisoformat(last["at"]) < timedelta(hours=36)
    check("backup", fresh if s["backup"]["enabled"] else False,
          f"Last backup: {last.get('at', 'never')[:16].replace('T', ' ')}" if s["backup"]["enabled"] else "Backups off",
          "Tap Back up now, and keep the scheduler running for nightly copies." if s["backup"]["enabled"]
          else "Turn backups on.")
    if s["mode"] == "hybrid":
        check("tunnel", url.startswith("https://") and not local, "Reached through the tunnel",
              "Run the tunnel (installer: --tunnel) and set the address to the tunnel's https hostname.")
    if s["mode"] in {"hybrid", "self-hosted"}:
        check("speech", voice.available() or None, "Voice notes on this machine",
              "Optional: install the voice extra so voice notes stay in the house (docs/setup/voice.md).")
        check("piper", speech.available() or None, "Spoken replies on this machine",
              "Optional: add a Piper voice (docs/setup/voice.md).")
    return {"mode": s["mode"], "checks": checks, "ready": all(c["ok"] is not False for c in checks)}
