"""Calls (v0.6): ring the agent's number and talk the day through (docs/features/voice-and-messaging.md).

The number is the texting number (`sms`), answered by a Telnyx TeXML application whose webhooks point at
`/hooks/call/telnyx/<COS_HOOK_SECRET>/<step>`. Speech in and out is the carrier's (TeXML <Gather input="speech">
and <Say>) until speech moves in-house, so the call's audio passes through Telnyx; Settings says so.

Rules, the same as texting plus the phone-channel guards in approvals.md:
- Only the principal's number gets past the greeting.
- Every spoken approval or decline is read back, an email draft in full, and happens only after a "yes".
- Questions go to the agent as a message on channel "call"; it answers in short plain sentences, read aloud.
  An answer that takes too long is texted instead.
- After the call, a text sums up what was approved and what is still waiting.

Call state is kept in memory for the length of a call (one process serves the app).
"""

import re
import sqlite3
import threading
import time
from html import escape

from . import sms, speech, store
from .db import audit

STEPS = {"start", "turn", "wait", "status"}
DEFAULTS = {"enabled": False, "voice": "Polly.Joanna-Neural", "language": "en-US"}
WAIT_SECONDS = 40      # longer than this and the answer goes by text
SPOKEN_MAX = 700       # characters read aloud; the rest goes by text
CALL_TTL = 2 * 3600

YES = re.compile(r"^\s*(yes|yeah|yep|yup|sure|correct|right|go ahead|do it|please do|that's right|ok(ay)?)\b", re.I)
NO = re.compile(r"^\s*(no|nope|nah|cancel|stop|don't|do not|wait|never ?mind)\b", re.I)
BYE = re.compile(r"^\s*(bye|goodbye|that's (all|it)|nothing( else)?|no(pe)?,? (thanks|thank you|that's (all|it))|i'm (good|done)|all set)\b", re.I)
LIST = re.compile(r"\b(what'?s waiting|what is waiting|list|proposals|what needs my (ok|okay)|anything to approve)\b", re.I)

_calls: dict[str, dict] = {}
_lock = threading.Lock()


def settings(conn: sqlite3.Connection) -> dict:
    return DEFAULTS | (store.get_setting(conn, "calls", {}) or {})


def enabled(conn: sqlite3.Connection) -> bool:
    return bool(settings(conn)["enabled"]) and sms.configured(conn)


def state(call_id: str) -> dict:
    with _lock:
        now = time.time()
        for k in [k for k, v in _calls.items() if now - v["at"] > CALL_TTL]:
            del _calls[k]
        return _calls.setdefault(call_id, {"at": now, "confirm": None, "waiting": None, "reply": None,
                                           "asked": 0, "textReply": False, "approved": [], "declined": [],
                                           "results": [], "questions": 0})


def forget(call_id: str) -> dict | None:
    with _lock:
        return _calls.pop(call_id, None)


# TeXML

def _say(conn, text: str) -> str:
    s = settings(conn)
    return f'<Say voice="{escape(s["voice"])}" language="{escape(s["language"])}">{escape(text, quote=False)}</Say>'


def xml(*verbs: str) -> str:
    return '<?xml version="1.0" encoding="UTF-8"?><Response>' + "".join(verbs) + "</Response>"


def gather(conn, base: str, prompt: str) -> str:
    """Speak `prompt` and listen; silence ends the call politely."""
    s = settings(conn)
    return (f'<Gather input="speech" action="{escape(base)}/turn" method="POST" speechTimeout="auto" '
            f'language="{escape(s["language"])}">{_say(conn, prompt)}</Gather>'
            + _say(conn, "I didn't hear anything, so I'll hang up. Call back any time.") + "<Hangup/>")


def hang_up(conn, text: str) -> str:
    return xml(_say(conn, text), "<Hangup/>")


# What to say

def _count(n: int) -> str:
    return "nothing waiting for your OK" if not n else f"{n} thing{'s' if n != 1 else ''} waiting for your OK"


def spoken_list(conn: sqlite3.Connection) -> str:
    pending = sms.pending_by_number(conn)
    if not pending:
        return "There's nothing waiting for your OK."
    parts = [f"Number {n}: {speech.plain(p.get('title') or p.get('summary') or '')}"
             + (f", {p['when']}" if p.get("when") else "") for n, p in sorted(pending.items())]
    return "Waiting for your OK. " + ". ".join(parts) + ". Say approve or decline, and the numbers."


def readback(conn: sqlite3.Connection, status: str, picked: list[dict]) -> str:
    verb = "approve" if status == "approved" else "decline"
    parts = []
    for p in picked:
        line = f"number {p['n']}, {speech.plain(p.get('title') or p.get('summary') or '')}"
        if p.get("when"):
            line += f", {p['when']}"
        d = p.get("draft") or {}
        if status == "approved" and d.get("body"):  # an email is read in full before a yes sends it
            line += f". That sends an email to {d.get('to')}, saying: {speech.plain(p.get('draftBody') or d['body'])}"
        parts.append(line)
    return f"To check: {verb} " + "; and ".join(parts) + ". Should I go ahead?"


def summary(conn: sqlite3.Connection, st: dict) -> str | None:
    """The after-call text, or None when nothing happened worth a text."""
    lines = []
    for r in st["results"]:
        p = store.get_proposal(conn, r["id"]) or {}
        mark = "✓" if r["status"] == "done" else "·" if r["status"] == "declined" else "✗"
        lines.append(f"{mark} {p.get('title') or r['id']}: {r['result']}")
    done = {r["id"] for r in st["results"]}
    for pid in st["approved"]:
        if pid not in done:
            lines.append(f"· {(store.get_proposal(conn, pid) or {}).get('title') or pid}: approved, still working on it")
    for pid in st["declined"]:
        lines.append(f"· {(store.get_proposal(conn, pid) or {}).get('title') or pid}: declined")
    if not (lines or st["questions"]):
        return None
    left = len(sms.pending_by_number(conn))
    head = "After our call:" if lines else f"Thanks for the call. I answered {st['questions']} question{'s' if st['questions'] != 1 else ''}."
    return "\n".join([head, *lines, f"Still waiting for your OK: {left}." if left else "Nothing else is waiting for your OK."])


# Steps. Each returns (TeXML, background job or None); the route starts the job after answering.

def start(conn: sqlite3.Connection, call_id: str, caller: str, base: str):
    if not enabled(conn) or not sms.is_owner(conn, caller):
        audit(conn, "system", "call.refused", caller=sms.digits(caller)[-4:])
        conn.commit()
        return hang_up(conn, "Sorry, this line only takes calls from its owner. Goodbye."), None
    state(call_id)
    audit(conn, "user", "call.start")
    conn.commit()
    name = store.assistant_name(conn)
    n = len(sms.pending_by_number(conn))
    return xml(gather(conn, base, f"Hi, it's {name}. You have {_count(n)}. What do you need?")), None


def turn(conn: sqlite3.Connection, call_id: str, caller: str, heard: str, base: str):
    if not (enabled(conn) and sms.is_owner(conn, caller)):
        return hang_up(conn, "Goodbye."), None
    st, heard = state(call_id), (heard or "").strip()
    if not heard:
        return xml(gather(conn, base, "Sorry, I didn't catch that. What do you need?")), None

    if st["confirm"]:  # answering "Should I go ahead?"
        c, st["confirm"] = st["confirm"], None
        if YES.match(heard) and not NO.match(heard):
            ids = []
            for pid in c["ids"]:
                try:
                    store.update_proposal(conn, pid, {"status": c["status"]}, actor="user")
                    ids.append(pid)
                except (KeyError, ValueError):
                    pass  # answered elsewhere meanwhile
            audit(conn, "user", "call.answer", status=c["status"], ids=ids)
            conn.commit()
            if c["status"] == "approved":
                st["approved"] += ids
                said = "Done. I'm on it, and I'll text you how it went."
                return xml(gather(conn, base, f"{said} Anything else?")), ("execute", ids)
            st["declined"] += ids
            return xml(gather(conn, base, "Declined. Anything else?")), None
        return xml(gather(conn, base, "Okay, nothing changed. What do you need?")), None

    if BYE.match(heard):
        return hang_up(conn, "Talk soon. Bye."), None
    if LIST.search(heard) and not sms.COMMAND.match(sms.spoken(heard)):
        return xml(gather(conn, base, spoken_list(conn) + " What else?")), None
    m = sms.COMMAND.match(sms.spoken(heard))
    if m:
        verb, which = m.group(1).lower(), m.group(2).lower()
        pending = sms.pending_by_number(conn)
        numbers = sorted(pending) if which == "all" else [int(x) for x in re.findall(r"\d+", which)]
        picked = [pending[n] for n in numbers if n in pending]
        missing = [n for n in numbers if n not in pending]
        if not picked:
            return xml(gather(conn, base, f"There's no number {', '.join(map(str, missing))} waiting. "
                                          + spoken_list(conn))), None
        status = "approved" if verb in {"approve", "ok", "yes"} else "declined"
        st["confirm"] = {"status": status, "ids": [p["id"] for p in picked]}
        note = f"There's no number {', '.join(map(str, missing))}, so I'll skip it. " if missing else ""
        return xml(gather(conn, base, note + readback(conn, status, picked))), None

    # Anything else is a question or a request for the agent
    msg = store.add_message(conn, "owner", heard, channel="call")
    st.update(waiting=msg["id"], reply=None, asked=time.time(), textReply=False)
    st["questions"] += 1
    return xml(_say(conn, "One moment."), f'<Redirect method="POST">{escape(base)}/wait</Redirect>'), ("answer", msg["id"])


def wait(conn: sqlite3.Connection, call_id: str, base: str):
    st = state(call_id)
    if st["reply"]:
        text, st["reply"], st["waiting"] = st["reply"], None, None
        words = speech.plain(text)
        if len(words) > SPOKEN_MAX:
            cut = words.rfind(". ", 0, SPOKEN_MAX)
            words = words[:cut + 1 if cut > 200 else SPOKEN_MAX] + " I'll text you the rest."
            return xml(gather(conn, base, words + " Anything else?")), ("text", text)
        return xml(gather(conn, base, words + " Anything else?")), None
    if not st["waiting"]:
        return xml(gather(conn, base, "What do you need?")), None
    if time.time() - st["asked"] > WAIT_SECONDS:
        st["textReply"], st["waiting"] = True, None
        return xml(gather(conn, base, "That's taking a while, so I'll text you the answer. Anything else?")), None
    return xml('<Pause length="2"/>', f'<Redirect method="POST">{escape(base)}/wait</Redirect>'), None

