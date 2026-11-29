"""Command line: serve, import, export, google, microsoft, accounts, agenda, mail, capture, brief, evening, usage."""

import argparse
import json
import os
import sys

import httpx

from . import accounts, agent, brain, brief, capture, db, evening, hosting, llm, memory, onetap, parity, sms, store
from .google import oauth
from .google.api import Google
from .importer import export_all, import_board, import_brain, import_config, import_page
from .microsoft import oauth as ms_oauth
from .microsoft.api import Microsoft


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cos", description="Chief of Staff")
    parser.add_argument("--db", help="database file (default: $COS_DATA_DIR/cos.db)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    serve = sub.add_parser("serve", help="run the server")
    serve.add_argument("--host", default=os.environ.get("COS_HOST", "127.0.0.1"))
    serve.add_argument("--port", type=int, default=int(os.environ.get("COS_PORT", "8700")))

    imp = sub.add_parser("import", help="import existing setup")
    imp.add_argument("--config", help="directory with the assistant config and digests.json")
    imp.add_argument("--memory", nargs="?", const="", help="the agent's memory directory (default: find <alias>-memory)")
    imp.add_argument("--brain", help="brain-data.json export")
    imp.add_argument("--brain-tag", help="Brain tag that marks the assistant's entries (default: the assistant's id)")
    imp.add_argument("--board", help="cos-board/v1 export")
    imp.add_argument("--page", help="export of the old Claude-hosted page (items, proposals, messages, brief)")

    sub.add_parser("export", help="print everything as portable JSON")

    ren = sub.add_parser("rename", help="give the agent a new alias (same agent; <alias>-memory follows)")
    ren.add_argument("name")

    g = sub.add_parser("google", help="Google connection status")
    g.add_argument("action", choices=["status", "disconnect"])

    ms = sub.add_parser("microsoft", help="Microsoft 365: status, calendars, To Do")
    ms.add_argument("action", choices=["status", "disconnect", "calendars", "agenda", "todo"])
    ms.add_argument("--days", type=int, default=7)

    acc = sub.add_parser("accounts", help="connected accounts (add more in the web app's Settings)")
    acc.add_argument("action", choices=["list", "remove"], nargs="?", default="list")
    acc.add_argument("provider", nargs="?", choices=list(accounts.PROVIDERS))
    acc.add_argument("id", nargs="?")

    ag = sub.add_parser("agenda", help="calendar by division")
    ag.add_argument("--days", type=int, default=7)

    m = sub.add_parser("mail", help="read Gmail")
    m.add_argument("action", choices=["search", "intake"])
    m.add_argument("query", nargs="?", help="Gmail search query (for search)")
    m.add_argument("--limit", type=int, default=10)

    smsp = sub.add_parser("sms", help="texting: go-live checklist, or a test text to you")
    smsp.add_argument("action", choices=["status", "test"])
    smsp.add_argument("--live", action="store_true", help="also check the number and webhook on Telnyx")
    smsp.add_argument("--show-webhook", action="store_true", help="print the full webhook URL to paste into Telnyx")

    par = sub.add_parser("parity", help="cut-over: compare the app's brief with the old setup's")
    par.add_argument("--day", help="YYYY-MM-DD (default today); runs the comparison first")
    par.add_argument("--run", action="store_true", help="compare today's briefs now")
    sub.add_parser("backup", help="copy the database now (also nightly; Settings → Advanced → Hosting)")
    sub.add_parser("prune", help="delete what is older than the retention settings allow")
    sub.add_parser("hosting", help="the hosting readiness checklist for this server")
    lk = sub.add_parser("links", help="one-tap approval links: rotate the key to kill every link already sent")
    lk.add_argument("action", choices=["rotate"])

    sub.add_parser("capture", help="read new mail and update the board")
    sub.add_parser("check", help="the hourly check now: approvals, messages, new mail")
    sub.add_parser("brain", help="sync rules with Brain (needs BRAIN_GIST_TOKEN)")

    b = sub.add_parser("brief", help="capture, then write the daily brief")
    b.add_argument("--send", action="store_true", help="also email it to the principal")
    sub.add_parser("evening", help="write the Book for tomorrow (and the weekly review on Sundays)")

    u = sub.add_parser("usage", help="AI token use and estimated cost")
    u.add_argument("--days", type=int, default=30)

    args = parser.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn

        from .main import create_app

        uvicorn.run(create_app(args.db), host=args.host, port=args.port)
        return 0

    conn = db.connect(args.db)
    if args.cmd == "import":
        if not (args.config or args.memory is not None or args.brain or args.board or args.page):
            parser.error("import needs --memory, --config, --brain, --board and/or --page")
        if args.memory is not None:
            path = memory.locate() if args.memory == "" else args.memory
            print("memory:", path, import_config(conn, path))
        if args.config:
            print("config:", import_config(conn, args.config))
        if args.brain:
            print("brain entries:", import_brain(conn, args.brain, args.brain_tag or store.assistant_id(conn)))
        if args.board:
            print("board items:", import_board(conn, args.board))
        if args.page:
            print("page:", import_page(conn, json.loads(open(args.page).read())))
    elif args.cmd == "rename":
        _print(store.rename_assistant(conn, args.name))
    elif args.cmd == "export":
        _print(export_all(conn))
    elif args.cmd == "google":
        if args.action == "disconnect":
            oauth.disconnect(conn)
        _print(oauth.status(conn))
    elif args.cmd == "microsoft":  # the first account; `cos accounts` lists them all
        first = (accounts.entries(conn, "microsoft") or [{"tokenKey": ms_oauth.TOKEN_KEY}])[0]
        ms = Microsoft(conn, key=first["tokenKey"], account=first if first.get("id") else None)
        if args.action == "disconnect":
            if first.get("id"):
                accounts.remove(conn, "microsoft", first["id"])
            _print({"connected": False})
        elif args.action == "status":
            _print(ms_oauth.status(conn, first["tokenKey"]))
        elif args.action == "calendars":
            _print(ms.calendars())
        elif args.action == "agenda":
            _print(ms.agenda(args.days))
        else:
            _print(ms.todo())
    elif args.cmd == "accounts":
        if args.action == "remove":
            if not (args.provider and args.id):
                parser.error("accounts remove needs a provider and an account id")
            accounts.remove(conn, args.provider, args.id)
        _print(accounts.list_accounts(conn))
    elif args.cmd == "agenda":
        _print(Google(conn).agenda(args.days))
    elif args.cmd == "mail":
        g = Google(conn)
        if args.action == "search":
            if not args.query:
                parser.error("mail search needs a query")
            msgs = g.search(args.query, args.limit)
        else:
            msgs = g.intake(limit=args.limit)
        _print([{k: m[k] for k in ("date", "from", "subject", "snippet", "url")} for m in msgs])
    elif args.cmd == "sms":
        if args.action == "test":
            _print({"parts": sms.test_text(conn)})
        else:
            r = sms.readiness(conn, live=args.live, reveal=args.show_webhook)
            for ch in r["checks"]:
                mark = "✓" if ch["ok"] else "·" if ch["ok"] is None else "✗"
                print(f"{mark} {ch['label']}" + (f"\n    → {ch['fix']}" if ch["fix"] and ch["ok"] is not True else ""))
            print(("READY" if r["ready"] else "NOT READY") + (f"  ·  webhook: {r['webhook']}" if r["webhook"] else ""))
            return 0 if r["ready"] else 1
    elif args.cmd == "parity":
        if args.run or args.day:
            from datetime import date as _date
            _print(parity.run(conn, Google(conn), _date.fromisoformat(args.day) if args.day else None))
        st = parity.status(conn)
        for e in st["log"]:
            print(f"{e['day']}  " + (f"{e['score']:.0%} of {e['reference']} lines" if "score" in e else e.get("problem", "")))
        print(f"streak {st['streak']}/{st['days']} days at {st['threshold']:.0%}: " + ("READY" if st["ready"] else "not yet"))
        return 0 if st["ready"] else 1
    elif args.cmd == "backup":
        print(hosting.backup(conn))
    elif args.cmd == "prune":
        _print(hosting.prune(conn))
    elif args.cmd == "hosting":
        r = hosting.readiness(conn)
        for ch in r["checks"]:
            mark = "✓" if ch["ok"] else "·" if ch["ok"] is None else "✗"
            print(f"{mark} {ch['label']}" + (f"\n    → {ch['fix']}" if ch["ok"] is not True else ""))
        print(f"{r['mode']}: " + ("READY" if r["ready"] else "NOT READY"))
        return 0 if r["ready"] else 1
    elif args.cmd == "links":
        onetap.rotate(conn)
        print("New signing key: every approval link already sent (email or notification) no longer works.")
    elif args.cmd == "check":
        _print(agent.check(conn, Google(conn), microsoft=accounts.microsoft_clients(conn) or None))
    elif args.cmd == "brain":
        _print(brain.sync(conn))
    elif args.cmd == "capture":
        _print(capture.run(conn, Google(conn), microsoft=accounts.microsoft_clients(conn) or None))
    elif args.cmd == "evening":
        result = evening.run(conn, Google(conn), microsoft=accounts.microsoft_clients(conn) or None)
        print(result["tomorrow"])
        if result.get("week"):
            print("\n" + result["week"])
    elif args.cmd == "brief":
        result = brief.run(conn, Google(conn), send=args.send, microsoft=accounts.microsoft_clients(conn) or None)
        print(result["subject"], "\n")
        print(result["markdown"])
        if result["sent"]:
            print("\n(emailed)")
    elif args.cmd == "usage":
        _print(llm.usage_summary(conn, args.days))
    return 0


def _print(data) -> None:
    json.dump(data, sys.stdout, indent=2)
    print()


def run() -> int:
    """Entry point: friendly one-line errors instead of tracebacks."""
    try:
        return main()
    except (oauth.GoogleNotConnected, ms_oauth.MicrosoftNotConnected, llm.ModelError, RuntimeError) as e:  # BrainUnavailable too
        print(f"cos: {e}", file=sys.stderr)
    except httpx.HTTPError as e:
        print(f"cos: request failed ({e.__class__.__name__}: {e})", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(run())
