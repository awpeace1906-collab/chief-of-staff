"""HTTP API and status page."""

import hashlib
import html
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import Body, Cookie, Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import (__version__, accounts, agent, ai, brain, brief, capture, connector, db, evening, llm, location,
               calls, hosting, onetap, parity, people, push, schedule, scheduler, sms, speech, store, voice, webpush)
from .google import oauth
from .google.api import Google
from .importer import export_all, import_page
from .microsoft import oauth as ms_oauth
from .microsoft.api import Microsoft

OAUTH_PENDING_TTL = 600
WEB = Path(__file__).parent / "web"
SESSION_COOKIE = "cos_session"
SESSION_DAYS = 90


def _same_host(origin: str, host: str) -> bool:
    """An Origin header is allowed only from the app's own host or this machine."""
    from urllib.parse import urlsplit
    o = (urlsplit(origin).hostname or "").lower()
    return o in {"localhost", "127.0.0.1", "::1"} or o == host.split(":")[0].lower()


def _session_value(token: str) -> str:
    """What the sign-in cookie holds: a keyed hash of the API token, never the token itself."""
    return hashlib.sha256(f"cos-session:{token}".encode()).hexdigest()


def create_app(db_path: str | None = None, http: httpx.Client | None = None, client=None, runner=None) -> FastAPI:
    """`http` overrides the outbound HTTP client, `client` the Anthropic client, and `runner` how background
    work is started (default: a thread); tests pass fakes."""
    runner = runner or (lambda fn: threading.Thread(target=fn, daemon=True).start())
    conn: sqlite3.Connection | None = None
    pending: dict[str, dict] = {}  # OAuth state -> {verifier, at, watch}
    run_lock = threading.Lock()  # one capture/brief at a time, manual or scheduled

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        nonlocal conn
        conn = db.connect(db_path)
        stop = scheduler.start(conn, run_lock) if os.environ.get("COS_SCHEDULER") == "1" else None
        yield
        if stop:
            stop.set()
        conn.close()

    app = FastAPI(title="Chief of Staff", version=__version__, lifespan=lifespan)

    def get_conn() -> sqlite3.Connection:
        return conn

    def require_token(authorization: str | None = Header(default=None),
                      cos_session: str | None = Cookie(default=None)) -> None:
        """API calls carry the token (the scheduled assistant, scripts) or the web app's sign-in cookie."""
        token = os.environ.get("COS_API_TOKEN")
        if not token:
            return
        sent = (authorization or "").removeprefix("Bearer ").strip()
        if sent and secrets.compare_digest(sent, token):
            return
        if cos_session and secrets.compare_digest(cos_session, _session_value(token)):
            return
        raise HTTPException(401, "missing or wrong API token")

    def signed_in(cos_session: str | None) -> bool:
        token = os.environ.get("COS_API_TOKEN")
        return not token or bool(cos_session and secrets.compare_digest(cos_session, _session_value(token)))

    api = [Depends(require_token)]

    def google_call(fn):
        try:
            return fn()
        except oauth.GoogleNotConnected as e:
            raise HTTPException(409, str(e))
        except llm.ModelError as e:
            raise HTTPException(502, str(e))
        except httpx.HTTPStatusError as e:
            raise HTTPException(502, f"Google returned {e.response.status_code}")
        except httpx.HTTPError as e:
            raise HTTPException(502, f"could not reach Google: {e.__class__.__name__}")

    @app.get("/health")
    def health():
        return {"ok": True, "version": __version__}

    @app.api_route("/mcp", methods=["GET", "POST", "DELETE"])
    async def mcp(request: Request, authorization: str | None = Header(default=None),
                  origin: str | None = Header(default=None), user_agent: str | None = Header(default=None)):
        """The memory connector (docs/features/memory-connector.md): MCP over Streamable HTTP, JSON responses,
        stateless. Bearer token only (never the web app's cookie), and browsers from other sites are refused."""
        c = conn
        if not connector.settings(c)["enabled"]:
            raise HTTPException(404, "the memory connector is off (Settings: connector.enabled)")
        token = os.environ.get("COS_API_TOKEN")
        sent = (authorization or "").removeprefix("Bearer ").strip()
        if token and not (sent and secrets.compare_digest(sent, token)):
            raise HTTPException(401, "missing or wrong API token", headers={"WWW-Authenticate": "Bearer"})
        if origin and not _same_host(origin, request.headers.get("host", "")):
            raise HTTPException(403, "cross-site requests are refused")
        if request.method != "POST":
            return Response(status_code=405, headers={"Allow": "POST"})
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}},
                                status_code=400)
        client = (user_agent or "")[:80]
        if isinstance(body, list):
            out = [r for r in (connector.handle(c, m, client) for m in body) if r is not None]
            return JSONResponse(out) if out else Response(status_code=202)
        out = connector.handle(c, body, client)
        return JSONResponse(out) if out is not None else Response(status_code=202)

    @app.get("/api/settings", dependencies=api)
    def get_settings(c=Depends(get_conn)):
        return store.all_settings(c)

    @app.put("/api/settings/{key}", dependencies=api)
    def put_settings(key: str, value: Any = Body(...), c=Depends(get_conn)):
        if key == "ai":
            try:
                ai.validate(value)
            except ValueError as e:
                raise HTTPException(422, str(e))
        if key == "hosting":
            try:
                hosting.validate(value)
            except ValueError as e:
                raise HTTPException(422, str(e))
        if key == "assistant" and isinstance(value, dict):
            # a new alias is a rename: same agent (id), memory directory follows the name
            current = store.get_setting(c, "assistant", {}) or {}
            store.put_setting(c, key, current | {k: v for k, v in value.items() if k not in {"name", "id", "formerNames"}})
            try:
                store.rename_assistant(c, value.get("name") or current.get("name") or "Assistant")
            except (ValueError, OSError) as e:
                raise HTTPException(422, str(e))
            return {"ok": True}
        store.put_setting(c, key, value)
        return {"ok": True}

    @app.get("/api/ai/routes", dependencies=api)
    def ai_routes(c=Depends(get_conn)):
        out = {}
        for route, purpose in ai.ROUTES.items():
            try:
                r = ai.resolve(c, route)
                out[route] = {"purpose": purpose, "provider": r["provider"], "model": r["model"], "ready": True}
            except RuntimeError as e:
                out[route] = {"purpose": purpose, "ready": False, "error": str(e)}
        return out

    @app.get("/api/rules", dependencies=api)
    def rules(include_archived: bool = False, c=Depends(get_conn)):
        return store.list_rules(c, include_archived)

    @app.get("/api/board", dependencies=api)
    def board(status: str | None = None, c=Depends(get_conn)):
        statuses = tuple(status.split(",")) if status else store.ACTIVE_STATUSES
        return store.list_items(c, statuses)

    @app.post("/api/board", dependencies=api, status_code=201)
    def add_board_item(item: dict, c=Depends(get_conn)):
        try:
            return store.add_item(c, item, actor="user")
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.patch("/api/board/{item_id}", dependencies=api)
    def patch_board_item(item_id: str, patch: dict, c=Depends(get_conn)):
        try:
            return store.update_item(c, item_id, patch)
        except KeyError:
            raise HTTPException(404, "no such item")
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.get("/api/export", dependencies=api)
    def export(c=Depends(get_conn)):
        return export_all(c)

    # Google: connect, status, Calendar, Gmail

    def remember(state: str, verifier: str, watch: bool = False) -> None:
        now_ = time.time()
        for k in [k for k, v in pending.items() if now_ - v["at"] > OAUTH_PENDING_TTL]:
            del pending[k]
        pending[state] = {"verifier": verifier, "at": now_, "watch": watch}

    def recall(state: str) -> dict:
        entry = pending.pop(state, None)
        if entry is None or time.time() - entry["at"] > OAUTH_PENDING_TTL:
            raise HTTPException(400, "unknown or expired sign-in attempt; start again")
        return entry

    def done_page(text: str) -> str:
        return f"<!doctype html><meta name=viewport content='width=device-width'><p>{html.escape(text)} You can close this tab.</p>"

    @app.get("/oauth/google/start")
    def google_start(token: str | None = None, add: bool = False, cos_session: str | None = Cookie(default=None),
                     c=Depends(get_conn)):
        """Opened in a browser: signed in to the web app, or the API token as ?token=. `add=1` connects another
        Google account to watch (read-only) instead of the main one."""
        require_token(f"Bearer {token}" if token else None, cos_session)
        url, state, verifier = google_call(lambda: oauth.start(c, watch=add))
        remember(state, verifier, watch=add)
        return RedirectResponse(url)

    @app.get("/oauth/google/callback", response_class=HTMLResponse)
    def google_callback(state: str, code: str | None = None, error: str | None = None, c=Depends(get_conn)):
        entry = recall(state)
        if error or not code:
            raise HTTPException(400, f"Google sign-in failed: {error or 'no code'}")
        if not entry["watch"]:
            google_call(lambda: oauth.finish(c, code, entry["verifier"], http))
            return done_page("Google connected.")
        temp = f"{oauth.TOKEN_KEY}/pending-{secrets.token_hex(4)}"
        stored = google_call(lambda: oauth.finish(c, code, entry["verifier"], http, key=temp))
        try:
            account = accounts.adopt(c, "google", temp, stored.get("account") or "")
        except ValueError as e:
            db.put_secret(c, temp, None)
            c.commit()
            raise HTTPException(400, str(e))
        return done_page(f"{account['email']} connected. {store.assistant_name(c)} will watch its mail and calendar.")

    @app.get("/api/google/status", dependencies=api)
    def google_status(c=Depends(get_conn)):
        return oauth.status(c)

    @app.post("/api/google/disconnect", dependencies=api)
    def google_disconnect(c=Depends(get_conn)):
        google_call(lambda: oauth.disconnect(c, http))
        return {"ok": True}

    @app.get("/api/calendar/calendars", dependencies=api)
    def calendars(c=Depends(get_conn)):
        return google_call(lambda: Google(c, http).calendars())

    @app.get("/api/calendar/agenda", dependencies=api)
    def agenda(days: int = 7, c=Depends(get_conn)):
        return google_call(lambda: Google(c, http).agenda(max(0, min(days, 31))))

    @app.get("/api/day", dependencies=api)
    def day_view(date: str | None = None, tz: str | None = None, c=Depends(get_conn)):
        """One day for the day view, in the viewer's time zone (it follows them when they travel)."""
        from datetime import date as Date
        try:
            zone = ZoneInfo(tz or store.get_setting(c, "timezone", "UTC"))
            now_here = datetime.now(zone)
            the_day = Date.fromisoformat(date) if date else now_here.date()
        except (ValueError, KeyError) as e:
            raise HTTPException(422, f"bad date or time zone: {e}")
        # a day in the viewer's zone can start the evening before in the principal's: read one day either side
        ag = google_call(lambda: Google(c, http).agenda(2, today=the_day - timedelta(days=1)))
        return schedule.day(ag, the_day, zone, schedule.settings(c), store.list_proposals(c, ("pending", "approved")), now=now_here)

    @app.post("/api/schedule/block", dependencies=api, status_code=201)
    def block(body: dict = Body(...), c=Depends(get_conn)):
        """The principal picked a free window for a to-do. Their tap is the approval: store it as an
        approved calendar proposal and put it on the calendar now if Google is connected."""
        item = store.get_item(c, str(body.get("itemId") or ""))
        if item is None:
            raise HTTPException(404, "unknown to-do")
        try:
            start = datetime.fromisoformat(str(body["start"]).replace("Z", "+00:00"))
            end = datetime.fromisoformat(str(body["end"]).replace("Z", "+00:00"))
            zone = ZoneInfo(body.get("timeZone") or store.get_setting(c, "timezone", "UTC"))
        except (KeyError, ValueError) as e:
            raise HTTPException(422, f"bad block: {e}")
        if not (start.tzinfo and end > start) or end - start > timedelta(hours=8):
            raise HTTPException(422, "a block needs a time zone and a sensible length")
        local = start.astimezone(zone)
        p = store.add_proposal(c, {
            "kind": "calendar", "division": item["division"], "calendar": schedule.settings(c).get("blockCalendar") or "",
            "title": "Add: " + item["title"], "summary": "Time to get it done, picked on the day view.",
            "when": local.strftime("%a %b %-d, %-I:%M %p ") + (local.tzname() or ""),
            "start": start.isoformat(), "end": end.isoformat(), "timeZone": zone.key, "itemId": item["id"], "source": "schedule",
        }, actor="user")
        p = store.update_proposal(c, p["id"], {"status": "approved"}, actor="user")
        if oauth.status(c).get("canWriteCalendar"):  # otherwise it waits, approved, for the next check
            try:
                agent.execute_approved(c, Google(c, http), only={p["id"]})
            except Exception:
                pass  # left approved: the next check carries it out
        return store.get_proposal(c, p["id"])

    @app.get("/api/mail/search", dependencies=api)
    def mail_search(q: str, limit: int = 25, c=Depends(get_conn)):
        return google_call(lambda: Google(c, http).search(q, max(1, min(limit, 100))))

    @app.get("/api/mail/intake", dependencies=api)
    def mail_intake(days: int = 2, c=Depends(get_conn)):
        try:
            return google_call(lambda: Google(c, http).intake(max(1, min(days, 30))))
        except RuntimeError as e:
            raise HTTPException(409, str(e))

    # Capture, brief, AI usage

    def exclusive(fn):
        if not run_lock.acquire(blocking=False):
            raise HTTPException(409, "a capture or brief is already running")
        try:
            return google_call(fn)
        finally:
            run_lock.release()

    def microsoft_if_connected(c):
        return accounts.microsoft_clients(c, http) or None

    @app.post("/api/capture/run", dependencies=api)
    def capture_run(c=Depends(get_conn)):
        return exclusive(lambda: capture.run(c, Google(c, http), client=client, microsoft=microsoft_if_connected(c)))

    @app.post("/api/brief/run", dependencies=api)
    def brief_run(send: bool = False, c=Depends(get_conn)):
        return exclusive(lambda: brief.run(c, Google(c, http), client=client, send=send,
                                           microsoft=microsoft_if_connected(c)))

    @app.post("/api/evening/run", dependencies=api)
    def evening_run(c=Depends(get_conn)):
        """Write the Book for tomorrow now (and the week card, on a Sunday)."""
        return exclusive(lambda: evening.run(c, Google(c, http), client=client, microsoft=microsoft_if_connected(c)))

    @app.post("/api/check/run", dependencies=api)
    def check_run(c=Depends(get_conn)):
        """Run the hourly check now: approved proposals, new messages, new mail."""
        return exclusive(lambda: agent.check(c, Google(c, http), client=client, microsoft=microsoft_if_connected(c)))

    # The iOS shell: device tokens for silent pushes, and speech to text

    @app.post("/api/push/register", dependencies=api)
    def push_register(body: dict = Body(...), c=Depends(get_conn)):
        try:
            n = push.register(c, body.get("token"))
        except ValueError as e:
            raise HTTPException(422, str(e))
        return {"ok": True, "tokens": n}

    @app.get("/api/push/status", dependencies=api)
    def push_status(c=Depends(get_conn)):
        return {"configured": push.configured(), "tokens": len(push.tokens(c))}

    # Web Push for the installed web app

    @app.get("/api/webpush/key", dependencies=api)
    def webpush_key(c=Depends(get_conn)):
        return {"publicKey": webpush.public_key(c), "subscriptions": len(webpush.subscriptions(c))}

    @app.post("/api/webpush/subscribe", dependencies=api)
    def webpush_subscribe(body: dict = Body(...), c=Depends(get_conn)):
        try:
            return {"ok": True, "subscriptions": webpush.subscribe(c, body)}
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.post("/api/webpush/unsubscribe", dependencies=api)
    def webpush_unsubscribe(body: dict = Body(...), c=Depends(get_conn)):
        return {"ok": True, "subscriptions": webpush.unsubscribe(c, str(body.get("endpoint") or ""))}

    # One-tap answers from the brief email and notifications (onetap.py). The signed link is the
    # authorization, so no sign-in; GET only shows the proposal, and only the POST answers it.

    NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}

    def answer_page(heading: str, content: str, status: int = 200) -> HTMLResponse:
        page = (WEB / "answer.html").read_text()
        page = page.replace("<!--heading-->", html.escape(heading)).replace("<!--content-->", content)
        return HTMLResponse(page, status_code=status, headers=NO_STORE)

    def proposal_html(p: dict) -> str:
        e = html.escape
        parts = [f"<h1>{e(onetap.label(p))}</h1>"]
        facts = "".join(f"<dt>{k}</dt><dd>{e(str(p[f]))}</dd>" for k, f in
                        (("When", "when"), ("Where", "where"), ("Calendar", "calendar"), ("Change", "change")) if p.get(f))
        if facts:
            parts.append(f"<dl>{facts}</dl>")
        if p.get("title") and p.get("summary"):
            parts.append(f'<p class="why">{e(p["summary"])}</p>')
        d = p.get("draft") or {}
        if d.get("body"):
            parts.append(f'<p class="note">To: {e(d.get("to") or "")}' + (f" · {e(d['subject'])}" if d.get("subject") else "") + "</p>")
            parts.append(f'<pre class="draft">{e(p.get("draftBody") or d["body"])}</pre>')
        return "".join(parts)

    def answered_note(p: dict) -> str:
        e, name = html.escape, html.escape(store.assistant_name(conn))
        said = {"approved": f"Already approved. {name} is on it.", "done": "Already approved and done.",
                "declined": "Already declined.",
                "failed": f"Already approved, but {name} couldn't do it: {e(p.get('result') or 'no reason given')}"}
        return (f'<p class="msg">{said.get(p["status"], "Already answered.")}</p>'
                + (f'<p class="note">{e(p["result"])}</p>' if p["status"] == "done" and p.get("result") else "")
                + '<a class="btn quiet" href="/">Open the app</a>')

    def link_problem(err: Exception) -> HTMLResponse:
        name = html.escape(store.assistant_name(conn))
        why = ("This link has expired." if isinstance(err, onetap.Expired) else
               "That proposal is no longer here." if isinstance(err, KeyError) else
               "This link doesn't work. It may have been replaced by a newer one.")
        return answer_page("link", f'<p class="msg warn">{why}</p><p class="note">Open the app to see what {name} '
                                   f'is waiting on.</p><a class="btn quiet" href="/">Open the app</a>', 410)

    def after_answer(c, pid: str) -> None:
        """Carry out a proposal approved by link, in the background (as a text approval is)."""
        try:
            with run_lock:
                agent.execute_approved(c, Google(c, http), client=client, only={pid})
        except Exception as e:  # left approved: the next check carries it out
            db.audit(c, "system", "onetap.followup_failed", id=pid, error=f"{e.__class__.__name__}: {e}")
            c.commit()

    @app.get("/a/{token}", response_class=HTMLResponse)
    def onetap_show(token: str, c=Depends(get_conn)):
        try:
            pid, status = onetap.read(c, token)
            p = store.get_proposal(c, pid)
            if p is None:
                raise KeyError(pid)
        except (onetap.BadLink, onetap.Expired, KeyError) as e:
            return link_problem(e)
        if p["status"] != "pending":
            return answer_page("already answered", proposal_html(p) + answered_note(p))
        verb = ("Send it" if p.get("draft") else "Approve") if status == "approved" else "Decline"
        cls = "" if status == "approved" else ' class="decline"'
        form = (f'<form method="post" action="/a/{html.escape(token)}"><button type="submit"{cls}>{verb}</button></form>'
                f'<p class="note">Nothing happens until you tap {verb}.</p>')
        return answer_page(verb.lower(), proposal_html(p) + form)

    @app.post("/a/{token}")
    def onetap_answer(token: str, request: Request, via: str = "link", c=Depends(get_conn)):
        wants_json = "application/json" in (request.headers.get("accept") or "")
        via = via if via in {"link", "apns", "webpush"} else "link"
        try:
            p = onetap.answer(c, token, via=via)
        except (onetap.BadLink, onetap.Expired, KeyError) as e:
            if wants_json:
                raise HTTPException(410, str(e) if not isinstance(e, KeyError) else "that proposal is no longer here")
            return link_problem(e)
        except ValueError as e:  # already answered
            if wants_json:
                raise HTTPException(409, str(e))
            pid, _ = onetap.read(c, token)
            p = store.get_proposal(c, pid)
            return answer_page("already answered", proposal_html(p) + answered_note(p))
        if p["status"] == "approved":
            runner(lambda: after_answer(c, p["id"]))
        if wants_json:
            return JSONResponse({"id": p["id"], "status": p["status"]}, headers=NO_STORE)
        name = html.escape(store.assistant_name(c))
        msg = (f"Approved. {name} is on it; the app shows when it's done." if p["status"] == "approved" else "Declined.")
        return answer_page(p["status"], proposal_html(p) + f'<p class="msg ok">{msg}</p><a class="btn quiet" href="/">Open the app</a>')

    @app.post("/api/voice/transcribe", dependencies=api)
    def voice_transcribe(audio: UploadFile = File(...)):
        data = audio.file.read()
        if not data:
            raise HTTPException(422, "empty audio")
        suffix = Path(audio.filename or "").suffix or ".m4a"
        try:
            return {"text": voice.transcribe(data, suffix=suffix)}
        except voice.VoiceUnavailable as e:
            raise HTTPException(501, str(e))
        except Exception as e:  # say what failed instead of a bare 500
            raise HTTPException(500, f"transcription failed: {e.__class__.__name__}: {e}")

    # Cut-over: the app's brief beside the old one (parity.py)

    @app.get("/api/parity", dependencies=api)
    def parity_status(c=Depends(get_conn)):
        return parity.status(c)

    @app.post("/api/parity/run", dependencies=api)
    def parity_run(day: str | None = None, c=Depends(get_conn)):
        from datetime import date as _date
        try:
            the_day = _date.fromisoformat(day) if day else None
        except ValueError:
            raise HTTPException(422, "day must be YYYY-MM-DD")
        return google_call(lambda: parity.run(c, Google(c, http), the_day))

    # Hosting: mode, readiness, backups and retention (Settings → Advanced → Hosting)

    @app.get("/api/hosting", dependencies=api)
    def hosting_status(c=Depends(get_conn)):
        return {"settings": hosting.settings(c), "modes": hosting.MODES, "retentionKeys": hosting.RETENTION_KEYS,
                "appUrl": store.get_setting(c, "appUrl") or "", "readiness": hosting.readiness(c),
                "lastBackup": hosting.last_backup(c), "backups": len(hosting.backups(c)),
                "upkeepError": (store.get_setting(c, "scheduler", {}) or {}).get("upkeepError")}

    @app.post("/api/hosting/backup", dependencies=api)
    def hosting_backup(c=Depends(get_conn)):
        try:
            path = hosting.backup(c)
        except OSError as e:
            raise HTTPException(500, f"backup failed: {e.__class__.__name__}: {e}")
        return {"file": path.name, "bytes": path.stat().st_size, "backups": len(hosting.backups(c))}

    @app.get("/api/voice", dependencies=api)
    def voice_status():
        """What the Talk tab can offer. No database access, so it can run beside anything."""
        return {"transcribe": voice.available(), "speak": speech.available()}

    @app.post("/api/voice/speak", dependencies=api)
    def voice_speak(body: dict = Body(...)):
        """A reply read aloud by local Piper, as WAV. Not stored."""
        try:
            audio = speech.synthesize(str(body.get("text") or ""))
        except ValueError as e:
            raise HTTPException(422, str(e))
        except speech.SpeechUnavailable as e:
            raise HTTPException(501, str(e))
        return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    # Text messaging: inbound webhook, and what happens next

    def after_text(c, result: dict) -> None:
        """Runs in the background so the provider gets its 200 at once."""
        try:
            if result["reply"]:
                sms.send(c, result["reply"], http)
            if result["approved"]:
                with run_lock:
                    done = agent.execute_approved(c, Google(c, http), client=client, only=set(result["approved"]))
                lines = [f"{'✓' if r['status'] == 'done' else '·' if r['status'] == 'declined' else '✗'} "
                         f"{store.get_proposal(c, r['id']).get('title') or r['id']}: {r['result']}" for r in done]
                if lines:
                    sms.send(c, "\n".join(lines), http)
            if result["message"]:
                with run_lock:
                    agent.handle_messages(c, Google(c, http), client=client, only={result["message"]}, http=http)
        except Exception as e:  # never surface to the carrier; the hourly check retries messages
            db.audit(c, "system", "sms.followup_failed", error=f"{e.__class__.__name__}: {e}")
            c.commit()

    def after_voice_note(c, sender: str, typed: str, audio: list[dict]) -> None:
        """A voice note by text: transcribe it here (the audio is never stored), then treat the words as a text.
        Nothing is downloaded for anyone but the principal."""
        if not sms.is_owner(c, sender):
            db.audit(c, "system", "sms.ignored", sender=sms.digits(sender)[-4:], voice=True)
            c.commit()
            return
        try:
            heard = []
            for item in audio:
                data, suffix = sms.fetch_audio(item, http)
                heard.append(voice.transcribe(data, suffix=suffix))
                del data
            words = " ".join(w for w in [typed.strip(), *heard] if w).strip()
        except voice.VoiceUnavailable:
            words = None
            reply = "I got a voice note, but this server can't transcribe yet. Could you type it?"
        except Exception as e:
            words = None
            reply = "I couldn't hear that voice note. Could you try again, or type it?"
            db.audit(c, "system", "sms.voice_failed", error=f"{e.__class__.__name__}: {e}")
            c.commit()
        if not words:
            try:
                sms.send(c, reply if words is None else "That voice note sounded empty. Could you try again?", http)
            except Exception:
                pass
            return
        db.audit(c, "user", "sms.voice_note", chars=len(words))
        result = sms.handle_inbound(c, sender, words, voice=True)
        if result["message"]:  # say what was heard, so a mishearing shows straight away
            result["reply"] = f"Heard: \u201c{words[:300]}{'…' if len(words) > 300 else ''}\u201d On it."
        after_text(c, result)

    @app.api_route("/hooks/sms/{provider}/{secret}", methods=["GET", "POST"])
    async def sms_hook(provider: str, secret: str, request: Request, c=Depends(get_conn)):
        expected = os.environ.get("COS_HOOK_SECRET")
        if not expected or not secrets.compare_digest(secret, expected):
            raise HTTPException(404)
        raw = await request.body() if request.method == "POST" else b""
        if provider == "telnyx" and not sms.verify_telnyx(raw, request.headers):
            db.audit(c, "system", "sms.bad_signature")
            c.commit()
            raise HTTPException(403, "bad signature")
        if request.method == "POST" and request.headers.get("content-type", "").startswith("application/json"):
            try:
                payload = json.loads(raw or b"{}")
            except ValueError:
                raise HTTPException(400, "bad JSON")
        elif request.method == "POST":
            from urllib.parse import parse_qsl
            payload = dict(parse_qsl(raw.decode("utf-8", "replace")))
        else:
            payload = dict(request.query_params)
        try:
            parsed = sms.parse_inbound(provider, payload)
        except ValueError:
            raise HTTPException(404)
        audio = sms.audio_media(provider, payload) if parsed else []
        if parsed and audio:
            runner(lambda: after_voice_note(c, parsed[0], parsed[1], audio))
        elif parsed:
            result = sms.handle_inbound(c, *parsed)
            if result["reply"] or result["approved"] or result["message"]:
                runner(lambda: after_text(c, result))
        return {"ok": True}

    # Calls through a Telnyx TeXML application (calls.py)

    def call_job(c, st: dict, job) -> None:
        """Background work a call step asked for; the call is answered first."""
        kind, arg = job
        try:
            if kind == "execute":
                with run_lock:
                    results = agent.execute_approved(c, Google(c, http), client=client, only=set(arg))
                if st.get("ended"):  # the call is over and its summary went out: text the results now
                    lines = [f"{'✓' if r['status'] == 'done' else '✗'} {store.get_proposal(c, r['id']).get('title') or r['id']}: "
                             f"{r['result']}" for r in results]
                    if lines:
                        sms.send(c, "\n".join(lines), http)
                else:
                    st["results"] += results
            elif kind == "answer":
                with run_lock:
                    out = agent.handle_messages(c, Google(c, http), client=client, only={arg}, http=http)
                reply = next((r.get("reply") for r in out if r["id"] == arg and r.get("reply")), None) \
                    or "Sorry, I couldn't answer that just now. I'll try again at the next check and text you."
                if st.get("ended") or st["textReply"]:
                    sms.send(c, reply, http)
                else:
                    st["reply"] = reply
            elif kind == "text":
                sms.send(c, arg, http)
            elif kind == "summary":
                with run_lock:  # after any approval still being carried out
                    pass
                text = calls.summary(c, st)
                if text:
                    sms.send(c, text, http)
        except Exception as e:
            db.audit(c, "system", "call.followup_failed", kind=kind, error=f"{e.__class__.__name__}: {e}")
            c.commit()

    @app.post("/hooks/call/{provider}/{secret}/{step}")
    async def call_hook(provider: str, secret: str, step: str, request: Request, c=Depends(get_conn)):
        expected = os.environ.get("COS_HOOK_SECRET")
        if not expected or not secrets.compare_digest(secret, expected) or provider != "telnyx" or step not in calls.STEPS:
            raise HTTPException(404)
        raw = await request.body()
        if not sms.verify_telnyx(raw, request.headers):
            db.audit(c, "system", "call.bad_signature")
            c.commit()
            raise HTTPException(403, "bad signature")
        from urllib.parse import parse_qsl
        form = dict(parse_qsl(raw.decode("utf-8", "replace")))
        call_id = (form.get("CallSid") or form.get("CallControlId") or "")[:128]
        if not call_id:
            raise HTTPException(422, "no call id")
        base = (store.get_setting(c, "appUrl") or str(request.base_url)).rstrip("/") + f"/hooks/call/telnyx/{secret}"
        caller = form.get("From") or ""
        job = None
        if step == "status":
            if form.get("CallStatus") in {"completed", "busy", "failed", "no-answer", "canceled"}:
                st = calls.forget(call_id)
                if st:
                    st["ended"] = True
                    db.audit(c, "user", "call.end", questions=st["questions"], approved=len(st["approved"]))
                    c.commit()
                    runner(lambda: call_job(c, st, ("summary", None)))
            return {"ok": True}
        if step == "start":
            body, job = calls.start(c, call_id, caller, base)
        elif step == "turn":
            body, job = calls.turn(c, call_id, caller, form.get("SpeechResult") or "", base)
        else:
            body, job = calls.wait(c, call_id, base)
        if job:
            st = calls.state(call_id)
            runner(lambda: call_job(c, st, job))
        return Response(body, media_type="application/xml")

    @app.get("/api/sms/readiness", dependencies=api)
    def sms_readiness(request: Request, live: bool = False, c=Depends(get_conn)):
        """Each go-live step for texting, with its fix. The webhook secret is masked here."""
        base = store.get_setting(c, "appUrl") or str(request.base_url).rstrip("/")
        return sms.readiness(c, base=base, live=live, http=http)

    @app.post("/api/sms/test", dependencies=api)
    def sms_test(c=Depends(get_conn)):
        """Text the principal a hello, to prove the number works end to end."""
        try:
            return {"parts": sms.test_text(c, http)}
        except sms.SmsNotConfigured as e:
            raise HTTPException(409, str(e))
        except httpx.HTTPError as e:
            raise HTTPException(502, f"the provider refused it: {e.__class__.__name__}")

    @app.get("/api/status", dependencies=api)
    def status_all(c=Depends(get_conn)):
        """Everything the Settings screen shows: connections, schedule, costs."""
        routes = {}
        for route in ai.ROUTES:
            try:
                r = ai.resolve(c, route)
                routes[route] = {"model": r["model"], "provider": r["provider"], "ready": True}
            except RuntimeError as e:
                routes[route] = {"ready": False, "error": str(e)}
        sched = store.get_setting(c, "scheduler", {}) or {}
        return {
            "version": __version__,
            "assistant": store.get_setting(c, "assistant", {}) or {},
            "google": oauth.status(c),
            "microsoft": ms_oauth.status(c),
            "accounts": accounts.list_accounts(c),
            "anthropicKey": bool(os.environ.get("ANTHROPIC_API_KEY")),
            "ai": routes,
            "brain": {"configured": bool(os.environ.get("BRAIN_GIST_TOKEN")),
                      "lastSync": (store.get_setting(c, "brain", {}) or {}).get("lastSync")},
            "voice": {"transcribe": voice.available(), "speak": speech.available()},
            "calls": {"enabled": calls.enabled(c)},
            "sms": {"configured": sms.configured(c), "provider": sms.settings(c).get("provider"),
                    "briefByText": bool(sms.settings(c).get("briefByText"))},
            "scheduler": {"running": os.environ.get("COS_SCHEDULER") == "1", "lastBriefDay": sched.get("lastBriefDay"),
                          "lastCheckSlot": sched.get("lastCheckSlot"), "lastError": sched.get("lastError"),
                          "lastEveningDay": sched.get("lastEveningDay"), "eveningError": sched.get("eveningError")},
            "brief": store.get_setting(c, "brief", {}) or {},
            "evening": {"time": scheduler.DAILY["evening"]["default"], "enabled": True}
                       | (store.get_setting(c, "evening", {}) or {}),
            "check": scheduler.CHECK_DEFAULT | (store.get_setting(c, "check", {}) or {}),
            "connector": connector.settings(c),
            "usage30d": llm.usage_summary(c, 30)["estimatedUsd"],
        }

    @app.post("/api/brain/sync", dependencies=api)
    def brain_sync(c=Depends(get_conn)):
        try:
            return brain.sync(c, http)
        except brain.BrainUnavailable as e:
            raise HTTPException(409, str(e))
        except httpx.HTTPStatusError as e:
            raise HTTPException(502, f"GitHub returned {e.response.status_code}")

    @app.get("/api/brief/latest", dependencies=api)
    def brief_latest(c=Depends(get_conn)):
        latest = brief.latest(c)
        if latest is None:
            raise HTTPException(404, "no brief yet")
        return latest

    @app.get("/api/ai/usage", dependencies=api)
    def ai_usage(days: int = 30, c=Depends(get_conn)):
        return llm.usage_summary(c, max(1, min(days, 365)))

    # Proposals, messages, Ask: the web app's data

    @app.get("/api/proposals", dependencies=api)
    def proposals(status: str | None = None, days: int = 3, c=Depends(get_conn)):
        since = (datetime.now(_tz(c)) - timedelta(days=max(0, min(days, 365)))).date().isoformat()
        active = store.list_proposals(c, ("pending", "approved", "failed"))
        if status:
            return store.list_proposals(c, tuple(status.split(",")))
        recent = store.list_proposals(c, ("done", "declined"), since_day=since)
        return active + recent

    @app.post("/api/proposals", dependencies=api, status_code=201)
    def add_proposal(proposal: dict, c=Depends(get_conn)):
        try:
            return store.add_proposal(c, proposal, actor="assistant")
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.patch("/api/proposals/{proposal_id}", dependencies=api)
    def patch_proposal(proposal_id: str, patch: dict, as_assistant: bool = False, c=Depends(get_conn)):
        """The web app approves/declines; the assistant (?as_assistant=1) records done/failed."""
        try:
            return store.update_proposal(c, proposal_id, patch, actor="assistant" if as_assistant else "user")
        except KeyError:
            raise HTTPException(404, "no such proposal")
        except ValueError as e:
            raise HTTPException(409, str(e))

    # Decisions, trips, binders, expenses, cards; re-planning a day

    def record_kind(kind: str) -> str:
        if kind not in store.RECORD_KINDS:
            raise HTTPException(404, f"unknown record kind '{kind}'")
        return kind

    @app.get("/api/records", dependencies=api)
    def all_records(c=Depends(get_conn)):
        return {kind: store.list_records(c, kind) for kind in sorted(store.RECORD_KINDS)}

    @app.get("/api/records/{kind}", dependencies=api)
    def records(kind: str, c=Depends(get_conn)):
        return store.list_records(c, record_kind(kind))

    @app.put("/api/records/{kind}/{record_id}", dependencies=api)
    def put_record(kind: str, record_id: str, data: dict = Body(...), c=Depends(get_conn)):
        """The assistant (or a script) files a record; the web app only reads them and makes decisions."""
        try:
            return store.put_record(c, record_kind(kind), record_id, data)
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.delete("/api/records/{kind}/{record_id}", dependencies=api)
    def delete_record(kind: str, record_id: str, c=Depends(get_conn)):
        try:
            store.delete_record(c, record_kind(kind), record_id)
        except KeyError:
            raise HTTPException(404, "no such record")
        return {"ok": True}

    def in_background(c, label: str, fn) -> None:
        """Do the follow-up now, off the request; on failure the next check picks it up."""
        def go():
            try:
                with run_lock:
                    fn()
            except Exception as e:
                db.audit(c, "system", f"{label}.failed", error=f"{e.__class__.__name__}: {e}")
                c.commit()
        runner(go)

    @app.post("/api/decisions/{decision_id}/choose", dependencies=api)
    def choose(decision_id: str, body: dict = Body(...), c=Depends(get_conn)):
        """The principal's tap is the decision. The assistant sets up the next steps straight away."""
        try:
            d = store.choose(c, decision_id, str(body.get("choice") or ""))
        except KeyError:
            raise HTTPException(404, "no such decision")
        except ValueError as e:
            raise HTTPException(409, str(e))
        in_background(c, "decision", lambda: agent.act_on_decisions(c, Google(c, http), client=client, only={decision_id}))
        return d

    @app.post("/api/replan", dependencies=api, status_code=201)
    def replan(body: dict = Body(...), c=Depends(get_conn)):
        """Plans changed: ask the assistant to re-plan a day. Moves come back as proposals."""
        what = str(body.get("what") or "").strip()[:500]
        try:
            day = datetime.fromisoformat(str(body.get("day") or "")).date().isoformat()
            zone = ZoneInfo(body.get("timeZone") or store.get_setting(c, "timezone", "UTC"))
        except (ValueError, KeyError) as e:
            raise HTTPException(422, f"bad day or time zone: {e}")
        if not what:
            raise HTTPException(422, "say what changed")
        at = str(body.get("at") or "")[:5]
        m = store.add_message(c, "owner", f"Re-plan {day}" + (f" (it's {at})" if at else "") + f": {what}",
                              kind="replan", data={"day": day, "at": at, "timeZone": zone.key})
        in_background(c, "replan", lambda: agent.handle_messages(c, Google(c, http), client=client, only={m["id"]}, http=http))
        return m

    @app.post("/api/location", dependencies=api, status_code=201)
    def location_ping(body: dict = Body(...), c=Depends(get_conn)):
        """The principal's phone reports where it is (e.g. an iOS Shortcuts automation). Only the latest is kept."""
        try:
            return location.record(c, body.get("lat"), body.get("lon"), at=body.get("at"),
                                   accuracy=body.get("accuracy"), place=body.get("place") or "")
        except (TypeError, ValueError) as e:
            raise HTTPException(422, f"bad location: {e}")

    @app.get("/api/location", dependencies=api)
    def where(date: str | None = None, c=Depends(get_conn)):
        """Where the assistant thinks the principal is (or will start from on `date`), and why."""
        try:
            day = datetime.fromisoformat(date).date() if date else None
        except ValueError:
            raise HTTPException(422, "date must be YYYY-MM-DD")
        return location.whereabouts(c, day)

    @app.get("/api/messages", dependencies=api)
    def messages(limit: int = 40, status: str | None = None, c=Depends(get_conn)):
        return store.list_messages(c, max(1, min(limit, 200)), status)

    @app.post("/api/messages", dependencies=api, status_code=201)
    def add_message(body: dict, c=Depends(get_conn)):
        sender = body.get("from", "owner")
        try:
            mine = str(sender).lower() in {"assistant", store.assistant_name(c).lower()}
            spoken = {"voice": True} if body.get("voice") and not mine else None  # dictated in Talk
            return store.add_message(c, "assistant" if mine else "owner", body.get("text", ""), data=spoken)
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.patch("/api/messages/{message_id}", dependencies=api)
    def patch_message(message_id: str, body: dict, c=Depends(get_conn)):
        try:
            store.mark_message(c, message_id, body.get("status", "handled"))
        except KeyError:
            raise HTTPException(404, "no such message")
        except ValueError as e:
            raise HTTPException(422, str(e))
        return {"ok": True}

    @app.post("/api/ask", dependencies=api)
    def ask(body: dict, c=Depends(get_conn)):
        """A quick answer from the board, proposals and latest brief (the `chat` route). Takes no actions."""
        question = (body.get("question") or "").strip()[:2000]
        if not question:
            raise HTTPException(422, "ask needs a question")
        history = [m for m in body.get("history", [])[-8:] if isinstance(m, dict)]
        latest = brief.latest(c)
        name = store.assistant_name(c)
        system = (f"You are {name}, the principal's chief of staff, answering inside the Chief of Staff app. "
                  f"Answer briefly and plainly from the data in the message only; if something isn't there, say "
                  f"you don't know. You can't take actions from here: for anything that needs doing (calendar, "
                  f"email, changes), tell the principal to tap \"Send to {name}\". Never include clinical or patient details.")
        user = json.dumps({
            "now": datetime.now(_tz(c)).isoformat(),
            "openItems": store.list_items(c),
            "proposals": store.list_proposals(c, ("pending", "approved")),
            "brief": {k: latest[k] for k in ("day", "subject", "markdown")} if latest else None,
            "conversation": [{"from": m.get("from"), "text": str(m.get("text", ""))[:2000]} for m in history],
            "question": question,
        }, ensure_ascii=False, default=str)
        schema = {"type": "object", "properties": {"answer": {"type": "string"}},
                  "required": ["answer"], "additionalProperties": False}
        try:
            return llm.complete(c, "chat", system, user, schema, max_tokens=2000, client=client)
        except llm.ModelError as e:
            raise HTTPException(502, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))

    @app.post("/api/import/page", dependencies=api)
    def import_page_data(data: dict, c=Depends(get_conn)):
        """Move data over from the old Claude-hosted page (items, proposals, messages, brief)."""
        return import_page(c, data)

    # Microsoft 365: connect, status, Outlook calendar and mail, To Do

    def ms_call(fn):
        try:
            return fn()
        except ms_oauth.MicrosoftNotConnected as e:
            raise HTTPException(409, str(e))
        except httpx.HTTPStatusError as e:
            raise HTTPException(502, f"Microsoft returned {e.response.status_code}")
        except httpx.HTTPError as e:
            raise HTTPException(502, f"could not reach Microsoft: {e.__class__.__name__}")

    @app.get("/oauth/microsoft/start")
    def microsoft_start(token: str | None = None, cos_session: str | None = Cookie(default=None), c=Depends(get_conn)):
        """Connect a Microsoft 365 account to watch. Each sign-in adds one (or refreshes one already listed)."""
        require_token(f"Bearer {token}" if token else None, cos_session)
        url, state, verifier = ms_call(lambda: ms_oauth.start(c))
        remember(state, verifier)
        return RedirectResponse(url)

    @app.get("/oauth/microsoft/callback", response_class=HTMLResponse)
    def microsoft_callback(state: str, code: str | None = None, error: str | None = None,
                           error_description: str | None = None, c=Depends(get_conn)):
        entry = recall(state)
        if error or not code:
            raise HTTPException(400, f"Microsoft sign-in failed: {error_description or error or 'no code'}")
        temp = f"{ms_oauth.TOKEN_KEY}/pending-{secrets.token_hex(4)}"
        ms_call(lambda: ms_oauth.finish(c, code, entry["verifier"], http, key=temp))
        try:
            me = ms_call(lambda: Microsoft(c, http, key=temp).me())
            account = accounts.adopt(c, "microsoft", temp, me.get("mail") or me.get("userPrincipalName") or "")
        except (HTTPException, ValueError) as e:
            db.put_secret(c, temp, None)
            c.commit()
            raise e if isinstance(e, HTTPException) else HTTPException(400, str(e))
        return done_page(f"Microsoft 365 connected ({account['email']}).")

    @app.get("/api/microsoft/status", dependencies=api)
    def microsoft_status(c=Depends(get_conn)):
        """The first Microsoft 365 account, for older clients; /api/accounts lists them all."""
        clients = accounts.entries(c, "microsoft")
        return ms_oauth.status(c, clients[0]["tokenKey"]) if clients else {"connected": False}

    @app.post("/api/microsoft/disconnect", dependencies=api)
    def microsoft_disconnect(c=Depends(get_conn)):
        """Disconnect every Microsoft 365 account (DELETE /api/accounts/microsoft/{id} removes one)."""
        for a in accounts.entries(c, "microsoft"):
            accounts.remove(c, "microsoft", a["id"])
        return {"ok": True}

    # People the agent tracks, and names it noticed

    @app.get("/api/people", dependencies=api)
    def list_people(c=Depends(get_conn)):
        return {"people": people.known(c), "candidates": store.get_setting(c, "peopleCandidates", {}) or {}}

    @app.post("/api/people", dependencies=api, status_code=201)
    def add_person(body: dict = Body(...), c=Depends(get_conn)):
        """{name, role, division}: the principal adds someone directly."""
        try:
            return {"result": people.add(c, str(body.get("name") or ""), str(body.get("role") or "other"),
                                         str(body.get("division") or ""))}
        except ValueError as e:
            raise HTTPException(422, str(e))

    # Connected accounts: the main Google account plus every watched Google and Microsoft 365 account

    def account_or_404(c, provider: str, account_id: str) -> dict:
        if provider not in accounts.PROVIDERS:
            raise HTTPException(404, f"unknown provider '{provider}'")
        try:
            return accounts.get(c, provider, account_id)
        except KeyError:
            raise HTTPException(404, "no such account")

    @app.get("/api/accounts", dependencies=api)
    def list_accounts(c=Depends(get_conn)):
        return {"accounts": accounts.list_accounts(c),
                "divisions": {k: d.get("label", k) for k, d in store.divisions(c).items()}
                or {store.owner_division(c): "Me"}}

    @app.patch("/api/accounts/{provider}/{account_id}", dependencies=api)
    def update_account(provider: str, account_id: str, patch: dict = Body(...), c=Depends(get_conn)):
        """{label?, mail?, calendars?: {name: {id, division}}}"""
        account_or_404(c, provider, account_id)
        try:
            return accounts.update(c, provider, account_id, patch)
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.delete("/api/accounts/{provider}/{account_id}", dependencies=api)
    def remove_account(provider: str, account_id: str, c=Depends(get_conn)):
        account_or_404(c, provider, account_id)
        accounts.remove(c, provider, account_id, http)
        return {"ok": True}

    @app.get("/api/accounts/{provider}/{account_id}/calendars", dependencies=api)
    def account_calendars(provider: str, account_id: str, c=Depends(get_conn)):
        """The account's calendars, to pick which ones join a division."""
        a = account_or_404(c, provider, account_id)
        if provider == "google":
            return google_call(lambda: Google(c, http, key=a["tokenKey"]).calendars())
        return ms_call(lambda: Microsoft(c, http, key=a["tokenKey"], account=a).calendars())

    def first_microsoft(c) -> Microsoft:
        clients = accounts.microsoft_clients(c, http)
        if not clients:
            raise HTTPException(409, "Microsoft 365 is not connected; open /oauth/microsoft/start")
        return clients[0]

    @app.get("/api/microsoft/calendars", dependencies=api)
    def microsoft_calendars(c=Depends(get_conn)):
        return ms_call(lambda: first_microsoft(c).calendars())

    @app.get("/api/microsoft/agenda", dependencies=api)
    def microsoft_agenda(days: int = 7, c=Depends(get_conn)):
        """All Microsoft 365 accounts' calendars, by division."""
        clients = accounts.microsoft_clients(c, http)
        if not clients:
            raise HTTPException(409, "Microsoft 365 is not connected; open /oauth/microsoft/start")
        tz = ZoneInfo(store.get_setting(c, "timezone", "UTC"))
        return accounts.outlook_agenda(clients, max(0, min(days, 31)), datetime.now(tz).date())

    @app.get("/api/microsoft/mail/search", dependencies=api)
    def microsoft_mail(q: str, limit: int = 25, c=Depends(get_conn)):
        return ms_call(lambda: first_microsoft(c).search(q, max(1, min(limit, 50))))

    @app.get("/api/microsoft/todo", dependencies=api)
    def microsoft_todo(c=Depends(get_conn)):
        clients = accounts.microsoft_clients(c, http)
        if not clients:
            raise HTTPException(409, "Microsoft 365 is not connected; open /oauth/microsoft/start")
        return ms_call(lambda: [t for ms in clients for t in ms.todo()])

    # The web app (installable on a phone's home screen)

    @app.get("/login", response_class=HTMLResponse)
    def login_page(error: str | None = None):
        page = (WEB / "login.html").read_text()
        return page.replace("<!--error-->", '<p class="err">That key didn\'t match. Try again.</p>' if error else "")

    @app.post("/login")
    def login(key: str = Form(...)):
        token = os.environ.get("COS_API_TOKEN")
        if token and not secrets.compare_digest(key.strip(), token):
            return RedirectResponse("/login?error=1", status_code=303)
        resp = RedirectResponse("/", status_code=303)
        if token:
            resp.set_cookie(SESSION_COOKIE, _session_value(token), max_age=SESSION_DAYS * 86400, httponly=True,
                            samesite="lax", secure=os.environ.get("COS_SECURE_COOKIE", "1") == "1")
        return resp

    @app.post("/logout")
    def logout():
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(SESSION_COOKIE)
        return resp

    @app.get("/", response_class=HTMLResponse)
    def home(cos_session: str | None = Cookie(default=None)):
        if not signed_in(cos_session):
            return RedirectResponse("/login", status_code=303)
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/sw.js")
    def service_worker():
        # Served from the root so it can cover the whole app.
        return FileResponse(WEB / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")

    @app.get("/status", response_class=HTMLResponse, dependencies=api)
    def status_page(c=Depends(get_conn)):
        name = html.escape(store.assistant_name(c))
        open_items = len(store.list_items(c))
        rules_n = len(store.list_rules(c))
        google = "connected" if oauth.status(c)["connected"] else "not connected"
        n = sum(1 for a in accounts.list_accounts(c) if a["role"] == "watch" and a["connected"])
        microsoft = f"{n} more account{'s' if n != 1 else ''} watched" if n else "no other accounts"
        return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Chief of Staff · status</title>
<style>body{{font:16px system-ui;margin:2rem auto;max-width:36rem;padding:0 1rem}}</style></head>
<body><h1>Chief of Staff</h1><p>Assistant: <b>{name}</b> · v{__version__}</p>
<p>{open_items} open board items · {rules_n} rules · Google {google} · {microsoft}</p></body></html>"""

    def _tz(c) -> ZoneInfo:
        return ZoneInfo(store.get_setting(c, "timezone", "UTC"))

    return app


app = create_app()
