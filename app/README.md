# Chief of Staff app

v0.4: its own web app, plus Microsoft 365. One process, one SQLite file.

## What it does

- Stores settings, rules (the assistant's memory) and the commitments board in `$COS_DATA_DIR/cos.db`.
- Reads the agent's memory, which lives outside this repo: renaming the agent (Settings or `cos rename <name>`) keeps its id and moves `<agent>-memory` to the new name.
- Imports the agent's memory (`<agent>-memory/memory.json` and `digests.json`; [docs/memory.md](../docs/memory.md)), a Brain export, a board export.
- Exports everything in portable formats (`brain/v1`, `cos-board/v1`), so nothing is locked in.
- Serves an HTTP API and a status page; every API call needs `COS_API_TOKEN` when it's set.
- Stores and validates AI routes ([docs/features/ai-providers.md](../docs/features/ai-providers.md)).
- **v0.4:** serves the Chief of Staff web app at `/`, installable on a phone's home screen. It has three tabs:
  - **Today:** the brief, plus proposals to Approve, Change… or Decline.
  - **To-do:** the board, with filters by person, snooze and swipe to finish.
  - **Talk:** **Ask** answers right away from the board and brief; **Send** queues a message for the assistant.

  Sign-in uses the access key (`COS_API_TOKEN`); the device then stays signed in for 90 days. `cos import --page` brings over the old Claude-hosted page's data.
- **Hosting** ([docs](../docs/deployment.md#install-on-your-own-machine)): `install.sh` sets up Docker Compose on macOS or Linux, with Caddy HTTPS or a Cloudflare Tunnel; Settings → Advanced: hosting picks the mode and sets the address, nightly backups (`cos backup`) and data retention (`cos prune`), with a readiness checklist (`cos hosting`).
- **v0.6 voice** ([setup](../docs/setup/voice.md)): voice notes by text (Telnyx MMS) or 🎤 in Talk, transcribed on this server by Whisper and handled like a typed message; ▶ Play reads replies aloud with local Piper; and calls to the agent's number through a Telnyx TeXML application, where every spoken approval is read back for a yes and a text follows the call. Audio is never kept.
- **One-tap approvals:** the brief email ends with an Approve and a Decline link per proposal, and new proposals arrive as notifications with Approve and Decline buttons, on the iPhone app (APNs) and the installed web app (Web Push, turned on in Settings). Links are signed, expire after 48 hours, work once, and only answer when their page's button is tapped; `cos links rotate` kills them all ([docs](../docs/features/approvals.md#one-tap-email-and-notifications)).
- **Memory connector** (off by default): the agent's memory over MCP at `/mcp` for Claude Code: `today`, `week`, `recall`, and with `scope: "propose"` also `remember` and `propose`, which only file messages and pending proposals ([docs](../docs/features/memory-connector.md)).
- **Flight watch:** live flight status (AeroDataBox, `AERODATABOX_KEY`) and the FAA's public airport status feed (ground stops, delays, closures), checked every 20 minutes from 6 hours before each trip leg. A real change messages the principal and files a re-plan; a cancellation or an overnight delay also emails a 3-line alert It runs in the background on the scheduler ([docs](../docs/features/planning-on-the-fly.md#live-flight-status-and-public-atc-data-the-app)).
- **Catch-up:** the page's newer features, in the engine, the web app and the app's own runs ([docs/features/evening-and-week.md](../docs/features/evening-and-week.md#the-app)):
  - **The runs file them:** capture files trips (flight legs included), binders and expenses from mail; the brief files Situation Room decisions and reply drafts; the **evening run** (`evening.time`, default 18:47; `cos evening`) writes the Book and, on Sundays, the weekly review.
  - **Decisions:** filed as records; the principal's choice (`POST /api/decisions/<slug>/choose`) becomes next steps straight away.
  - **Records** for trips, binders, expenses and the tomorrow and week cards (`/api/records/<kind>`).
  - **Email drafts:** an approved Send: goes out exactly as shown, from the principal's Gmail, only with `email.sendApprovedDrafts` on.
  - **Re-plan** (`POST /api/replan`) proposes **Move:**s; an approved Move: changes the event.
  - **Location** (`POST /api/location` from a phone automation, `GET /api/location`): where the principal is, so drive times never start from a guess ([location](../docs/features/location.md)).
  - **Protected time** (`schedule.protect`), **renewals** at 60/30/7 days, and the week's **top 3** in the accountability review.
  - **Web app:** Decide, Tomorrow / This week / Next movement cards, draft emails with Send, Top 3 and Waiting on others, Expenses, the day's binder, hatched protected time, and Plans changed?
- **v0.5:** **texting** through Telnyx or VoIP.ms ([docs/setup/sms.md](../docs/setup/sms.md)). It only answers the principal's number. You can:
  - text "list", "approve 1, 3" or "decline 2", and approved proposals are carried out right away;
  - text anything else to reach the assistant, which answers by text;
  - get the daily brief by text.

  The web app gains a **Settings** tab: connection status with connect buttons, the assistant's name, brief time and check hours, and "run the check now".
- **v0.4.1:** runs its own **hourly check** (`check` setting; default :45 from 6:45am to 9:45pm). The check is silent unless something fails, and then it emails the principal. It:
  - carries out approved calendar proposals, applying your Change… notes (it never invites anyone);
  - answers Talk messages with tools, editing the list directly and turning anything else into a proposal;
  - turns email you send to the `+<agent>` address into messages, and replies by email too;
  - captures new mail;
  - syncs with Brain once a day when `BRAIN_GIST_TOKEN` is set.

  It also supports a **local AI provider** (OpenAI-compatible, e.g. Ollama) for the structured routes.
- **More accounts:** besides the main Google account, any number of other **Google** and **Microsoft 365** accounts can be connected from Settings ("Add a Google account", "Add a Microsoft 365 account"). They're watch-only: their mail goes through capture and the calendars you pick join a division's agenda; nothing is ever sent from them ([docs/setup/google.md](../docs/setup/google.md#more-accounts-to-watch)).
- **v0.4:** connects to **Microsoft 365** through Microsoft Graph, with personal or work accounts and read-only access. Outlook mail goes into capture, and the Outlook calendar and To Do go into the brief. Setup: [docs/setup/microsoft.md](../docs/setup/microsoft.md).
- **v0.3:** captures commitments from new mail with Claude (Haiku), writes the daily brief (Opus), saves it, emails it to the principal, and can run it on a schedule. Logs token use and estimated cost per route.
- **v0.2:** signs in to Google itself (OAuth with PKCE, read-only Calendar + Gmail), shows the agenda by division, searches Gmail, and reads the digest intake address. Setup: [docs/setup/google.md](../docs/setup/google.md).

## Run it

```bash
cd app
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

export COS_DATA_DIR=./data COS_API_TOKEN=change-me
cos import --memory                       # finds <agent>-memory beside this repo (or COS_MEMORY_DIR / COS_MEMORY_BASE)
# no memory yet? start from the example: cp -r ../examples/memory ../../juno-memory
cos serve                                 # http://127.0.0.1:8700 → sign in with COS_API_TOKEN
```

Local testing over plain http needs `COS_SECURE_COOKIE=0`, because the sign-in cookie is HTTPS-only by default. Hosting: [docs/deployment.md](../docs/deployment.md#hosting-the-app-today-v04) (`fly.toml` included).

Optional imports:

```bash
cos import --brain brain-data.json   # the agent's entries from Brain (tagged with its id)
cos import --board cos-board.json                       # an existing board
cos import --page page.json                             # the old Claude-hosted page (to-dos, proposals, messages, brief)
cos export > backup.json
```

Google (after [docs/setup/google.md](../docs/setup/google.md)):

```bash
export GOOGLE_CLIENT_ID=... GOOGLE_CLIENT_SECRET=...
cos serve    # then open http://127.0.0.1:8700/oauth/google/start?token=$COS_API_TOKEN
cos google status
cos agenda --days 7
cos mail search "newer_than:1d is:important"
cos mail intake
cos google disconnect
```

Microsoft 365 (after [docs/setup/microsoft.md](../docs/setup/microsoft.md)):

```bash
export MS_CLIENT_ID=... MS_CLIENT_SECRET=... MS_TENANT=consumers
cos serve    # then open /oauth/microsoft/start while signed in
cos microsoft status | calendars | agenda | todo
```

Brief (needs `ANTHROPIC_API_KEY`; reconnect Google once for the send permission):

```bash
export ANTHROPIC_API_KEY=...
cos capture           # new mail → board
cos brief             # capture + brief, printed
cos brief --send      # ... and emailed to you
cos usage             # tokens and estimated $ per route
cos check             # the hourly check, now
cos brain             # sync rules with Brain (BRAIN_GIST_TOKEN)
COS_SCHEDULER=1 cos serve   # brief every day at brief.time
```

With Docker:

```bash
cd app
printf "COS_API_TOKEN=change-me\nCOS_MEMORY_DIR=/path/to/<agent>-memory\n" > .env
docker compose up -d --build
docker compose exec cos cos import --memory
```

## API

| Method | Path | |
|---|---|---|
| GET | `/health` | No token needed |
| GET | `/api/settings` | All settings |
| PUT | `/api/settings/{key}` | Replace one setting (`ai` is validated) |
| GET | `/api/ai/routes` | Each route's provider, model and whether it can run |
| GET | `/api/rules` | The assistant's rules and preferences |
| GET | `/api/board?status=open,waiting` | Board items (default: open, proposed, waiting) |
| POST | `/api/board` | Add an item |
| PATCH | `/api/board/{id}` | Update an item |
| GET | `/api/export` | Everything, portable (never includes tokens) |
| GET | `/oauth/google/start?token=…` | Begin Google sign-in (browser) |
| GET | `/oauth/google/callback` | Google redirects here |
| GET | `/api/google/status` | Connected, scopes |
| POST | `/api/google/disconnect` | Revoke and forget the token |
| GET | `/api/calendar/calendars` | Calendars the account can see |
| GET | `/api/calendar/agenda?days=7` | Events by division, sorted, with per-calendar errors |
| GET | `/api/mail/search?q=…&limit=25` | Gmail search, plain-text bodies |
| GET | `/api/mail/intake?days=2` | Mail sent to the intake plus-address |
| POST | `/api/capture/run` | New mail → board changes |
| POST | `/api/brief/run?send=false` | Capture + write the brief (and email it with `send=true`) |
| GET | `/api/brief/latest` | Most recent brief |
| GET | `/api/ai/usage?days=30` | Tokens and estimated cost per route |
| GET | `/` | The web app (redirects to `/login` until signed in) |
| POST | `/login`, `/logout` | Access-key sign-in; sets an HTTP-only cookie the API also accepts |
| GET | `/api/proposals?days=3` | Pending, approved and failed proposals, plus those done or declined in the last `days` |
| POST | `/api/proposals` | The assistant adds one (numbered after the day's others) |
| PATCH | `/api/proposals/{id}` | Principal: `approved` (optionally with `changes`) or `declined`; assistant (`?as_assistant=1`): `done` or `failed` with `result` |
| GET/POST | `/api/messages` | The Talk thread; principal messages start as `new` |
| PATCH | `/api/messages/{id}` | Mark `handled` |
| POST | `/api/ask` | Quick answer from the board, proposals and brief (`chat` route); never acts |
| POST | `/api/import/page` | Import the old page's export |
| POST | `/api/check/run` | Run the hourly check now |
| POST | `/api/evening/run` | Write the Book for tomorrow now (and the week card on a Sunday) |
| GET/POST | `/api/people` | The people tracked and the names noticed; add someone `{name, role, division}` ([people](../docs/features/people.md)) |
| GET | `/api/accounts` | The main Google account and every watched account, plus the divisions to map calendars to |
| PATCH | `/api/accounts/{provider}/{id}` | A watched account's `label`, `mail` (capture on/off) or `calendars` (`{name: {id, division}}`) |
| DELETE | `/api/accounts/{provider}/{id}` | Stop watching an account (Google access is revoked) |
| GET | `/api/accounts/{provider}/{id}/calendars` | That account's calendars, to pick from |
| GET | `/api/status` | Connections, schedule and 30-day AI cost (the Settings screen) |
| POST | `/api/push/register` | The iPhone app registers its APNs device token `{token}` (hex, 64+ characters) ([setup](../docs/setup/apns.md)) |
| GET | `/api/push/status` | `{configured, tokens}`: whether the `APNS_*` variables are set, and how many iPhones are registered |
| POST | `/api/voice/transcribe` | Multipart `audio` → `{text}`, with local Whisper (`pip install -e '.[voice]'`); 501 if it isn't installed |
| GET/POST | `/hooks/sms/{telnyx\|voipms}/{COS_HOOK_SECRET}` | Inbound texts from the carrier |
| POST | `/api/brain/sync` | Sync rules with Brain |
| GET | `/oauth/microsoft/start` | Begin Microsoft sign-in (browser) |
| GET | `/api/microsoft/status` · `/calendars` · `/agenda?days=7` · `/mail/search?q=` · `/todo` | Microsoft 365 reads (agenda and To Do across all accounts; the rest from the first) |
| POST | `/api/microsoft/disconnect` | Forget every Microsoft account's tokens |
| GET | `/status` | Plain status page |

## Tests

```bash
pytest
```

## Layout

| File | |
|---|---|
| `cos/db.py` | Schema, connection, audit log, secrets |
| `cos/store.py` | Settings, rules, board, proposals, messages |
| `cos/ai.py` | AI providers and per-task routes |
| `cos/importer.py` | Import current setup; export everything |
| `cos/main.py` | HTTP API, sign-in, web app and status page |
| `cos/web/` | The web app: `index.html`, `login.html`, `sw.js`, `static/` (app.js, voice-ios.js for the iPhone app, manifest, icons) |
| `cos/microsoft/oauth.py` | Microsoft sign-in (PKCE), rotating refresh tokens |
| `cos/microsoft/api.py` | Outlook calendar (by division), mail search, To Do |
| `cos/google/oauth.py` | Google sign-in, token refresh, revoke |
| `cos/google/api.py` | Calendar (agenda by division) and Gmail (search, message text, intake) |
| `cos/llm.py` | Model calls (structured output, caching, fallbacks), usage log and cost estimate |
| `cos/capture.py` | New mail → board changes |
| `cos/brief.py` | The daily brief |
| `cos/scheduler.py` | Daily brief at `brief.time`; the hourly check; error emails |
| `cos/agent.py` | Carry out approved proposals; answer messages; email intake; the check |
| `cos/brain.py` | Two-way Brain sync (brain/v1) |
| `cos/sms.py` | Texting: providers, owner-only inbound, approve/decline by number, brief text |
| `cos/push.py` | Silent APNs pushes to the iPhone app after each check; device tokens |
| `cos/voice.py` | Speech to text with local Whisper (faster-whisper, `base.en`) |
| `cos/cli.py` | `cos serve`, `import`, `export`, `google`, `microsoft`, `agenda`, `mail`, `capture`, `brief`, `usage` |
