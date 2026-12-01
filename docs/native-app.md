# Native iPhone app (SwiftUI)

**Status:** planned. This page is the build plan. The iPhone app today is the Capacitor shell ([setup/ios.md](setup/ios.md)); [location](features/location.md) calls the native app "the target", and [self-contained.md](self-contained.md#local-first-server-when-needed) says location and full offline use come later. This is that later.

A session can start P0 from this page alone: it names every server call, the server changes to make first, the project layout and what "done" means for each phase.

## 1. Goals and non-goals

**The server stays the brain.** Capture, the brief, the evening run, the hourly check, the AI model, Google and Microsoft, texting and calls all stay on the server ([self-contained.md](self-contained.md)). The native app is the principal's interface to the agent. It works on the device whenever it can and calls the server when it must.

What native adds over the shell:

| | Shell today | Native |
|---|---|---|
| Reading offline | Blank or "Can't reach" page without the server | Today, To-do, Day, Talk and the Book from a local copy, with "as of" times |
| Acting offline | Lost unless the web app queued it | Approvals, to-do changes and messages go into an outbox and are sent when the server answers |
| Position | A Shortcuts automation posting to `/api/location` | The app works out the starting point on the phone and sends only that, only when a server task needs it ([location](features/location.md)) |
| Notifications | Silent push + Approve/Decline buttons (already native) | Same, plus a tap opens the exact proposal |
| Sign-in | Face ID fills in the access key on the web sign-in page | A revocable device token in the Keychain; Face ID locks the app |
| Speed and feel | A web view | Native lists, swipe actions, haptics, Dynamic Type, VoiceOver |
| Later | Not possible | Widgets, Siri and Shortcuts (App Intents), Live Activity for a movement |

Non-goals for version 1:

- No model on the phone and no agent logic on the phone. Ask and re-plan call the server.
- No direct Google or Microsoft access from the phone. EventKit stays a side input (section 3.8).
- No connecting accounts in the app. Google and Microsoft OAuth, texting setup and hosting stay in the web app's Settings; the native Settings screen links there.
- No Android. The PWA keeps serving Android and the desktop.
- No personal data in the app's code. The agent's name, divisions, colors' meaning, people and home come from the server's settings, as in the web app ([vision](vision.md#product-requirements)).

## 2. Version 1 screens and the calls they use

All calls are on the principal's own server (`https://<host>`), with `Authorization: Bearer <device token>` (gap G1). Field names are the server's, unchanged.

### Sign in

| Action | Call |
|---|---|
| Check the address | `GET /health` → `{ok, version}` (no auth) |
| Sign in with the access key | `POST /api/devices {key, name, platform:"ios"}` → `{id, token}` (**G1**) |
| Sign out | `DELETE /api/devices/<id>` (**G1**), then wipe the local store |

### Today

The web app's Today tab, top to bottom.

| Section | Data | Call |
|---|---|---|
| Header: agent name, clock in the principal's zone | `assistant.name`, `timezone` | `GET /api/settings` |
| **Situation Room** (open decisions) | `records` kind `decision` | `GET /api/records` → `{decision, trip, binder, expense, card}` |
| Choose an option | | `POST /api/decisions/<id>/choose {choice}` (409 if already decided) |
| **The Book** (evening until noon), **This week** | `card` ids `tomorrow`, `week` | `GET /api/records` |
| **Next movement** | `trip` records with legs | `GET /api/records` |
| **Needs your OK** | proposals `pending`, `approved`, `failed` (not acknowledged) | `GET /api/proposals` |
| Approve / Decline | | `PATCH /api/proposals/<id> {status:"approved"\|"declined"}` (409 if already answered) |
| Change… (approve with edits) | | `PATCH … {status:"approved", changes:"…"}` |
| Send (email draft, edited) | | `PATCH … {status:"approved", draftBody:"…"}` |
| Got it (failed) | | `PATCH … {acknowledged:true}` |
| **Recently handled** | `done`, `declined` in the last 3 days | same `GET /api/proposals` |
| **The brief** (markdown) | latest brief | `GET /api/brief/latest` (404 = none yet) |

### Day

| Section | Call |
|---|---|
| Events, free windows, planned blocks, protected time | `GET /api/day?date=YYYY-MM-DD&tz=<Area/City>` (409 without Google: show an empty day) |
| Division toggles and colors | `divisions`, `schedule` settings from `GET /api/settings` |
| Suggestions in the gaps | open board items (below); the web app's ordering, ported (`app.js`, [day view](features/day-view.md)) |
| Tick a suggestion done | `PATCH /api/board/<id> {status:"done"}` |
| Block a suggestion | `POST /api/schedule/block {itemId, start, end, timeZone}` |
| **Plans changed?** | `POST /api/replan {day, at, timeZone, what}` |
| Current **binder** | `GET /api/records` (`binder`) |
| Where the day starts from | `GET /api/location?date=YYYY-MM-DD` |

### To-do

| Section | Call |
|---|---|
| The board, with filters by division and group (Top 3, overdue, due soon, waiting on others, renewals, later) | `GET /api/board?status=open,proposed,waiting,snoozed,done` |
| Done, snooze (`snoozedUntil`), drop, star for Top 3 (`top` = this week's Monday), edit | `PATCH /api/board/<id> {…}` |
| Add | `POST /api/board {id, title, direction, division, due?}` (the app makes the `c-<ms>-<rand4>` id) |
| **Expenses** by trip, with totals | `GET /api/records` (`expense`) |

### Talk

| Section | Call |
|---|---|
| Conversation | `GET /api/messages?limit=60` |
| **Ask** (instant answer, no actions) | `POST /api/ask {question, history}` → `{answer}` (online only) |
| **Send to <agent>** (queued for the agent) | `POST /api/messages {id, text, voice?}` (client `id`: **G3**) |
| Speak (dictate) | on-device speech, or `POST /api/voice/transcribe` (multipart `audio`) (section 3.9) |
| Read a reply aloud | on-device speech, or `POST /api/voice/speak {text}` → WAV |
| What voice can do | `GET /api/voice` → `{transcribe, speak}` |

### Settings (native part)

| Row | Call |
|---|---|
| Server, version, signed-in device | `GET /health`, `GET /api/devices` (**G1**) |
| Connections at a glance (Google, Microsoft, Claude, texting, scheduler, last check) | `GET /api/status` |
| Notifications on/off, push status | `GET /api/push/status` |
| Location permission and the last point sent | `GET /api/location` |
| Run the check now | `POST /api/check/run` |
| Everything else (accounts, brief time, hosting, texting) | **Open in the web app**: `ASWebAuthenticationSession` or Safari to `<host>/`, which signs in with the access key as today |

### Server changes (API gaps)

Each gap is a small server change with its own tests in `app/tests/`, and docs updated in the same change (CLAUDE.md). G1–G3 come before the phase that needs them.

| # | Gap | Change | Needed by |
|---|---|---|---|
| **G1** | **Device sign-in.** Today there's one secret, `COS_API_TOKEN`, used by the web cookie, scripts, Shortcuts and the shell. A phone holding it can't be cut off without changing it everywhere. | `POST /api/devices {key, name, platform}`: checks the access key, returns a new random token once. Only a hash is stored (secrets table, key `device.<id>`), with `name`, `createdAt`, `lastSeenAt`. `require_token` accepts the access key, the cookie, or any live device token. `GET /api/devices`, `DELETE /api/devices/<id>` (from the app or the web app's Settings). `cos devices` lists and revokes. Audit `device.add`, `device.revoke`. | P0 |
| **G2** | **Incremental sync.** The web app reloads everything each time. | `GET /api/sync?since=<cursor>` → `{cursor, full, settings, board[], proposals[], records[], messages[], brief, deleted[{type, id}]}`. The cursor is the server's `updated_at` high-water mark (an opaque string to the app). `board_items`, `proposals` and `records` already have `updated_at`; `messages` gets one (status changes count). A `tombstones (type, id, at)` table records deletes (`DELETE /api/records/…`, retention pruning). If `since` is older than the oldest tombstone, or absent, the answer is `full: true` with everything the web app would load. `settings` is a fixed allow-list (assistant name, timezone, divisions, schedule, home, brief and evening times, `location`), never secrets. | P3 |
| **G3** | **Safe replays.** A queued write may reach the server twice. | `POST /api/messages` accepts a client `id` (`m-<ms>-<rand4>`; the store already uses `INSERT OR IGNORE`). `POST /api/board` already takes the client's `id`; make a repeat with the same id return the existing item, not a second one. Proposal answers and decision choices are already safe: a repeat gets 409, which the app treats as settled. | P3 |
| **G4** | **Push per device.** `POST /api/push/register {token}` has no device, bundle id or environment, and `APNS_BUNDLE`/`APNS_ENV` are one value per server, so the shell and the native app (or a sandbox and a TestFlight build) can't both get pushes. | Register takes `{token, device, topic, env}`; the sender uses each token's own topic and environment, falling back to `APNS_BUNDLE`/`APNS_ENV`. Revoking a device drops its push tokens. | P4 |
| **G5** | **Location from the app.** | `POST /api/location` already takes `{lat, lon, accuracy, at, place}`. Add `source: "app"` to the stored point so `whereabouts` can say where it came from, and document the coarse rounding the app does (section 3.7). No history, as today. | P4 |
| **G6** | **Day view ahead.** `/api/day` is one day per call, live from Google. | Optional `GET /api/day?from=…&to=…` (at most 8 days) so the app can cache today through next week in one call. | P3 (optional) |
| **G7** | **Contract fixtures.** Nothing checks that the Swift models match what the server sends. | A pytest that writes one JSON response per endpoint the app uses, from a seeded test database with made-up data, to `app/tests/fixtures/native/`. The Swift unit tests decode those same files. | P1 |
| **G8** | **A scratch server with demo data.** | `cos demo --db <file>`: imports `examples/memory`, then files made-up board items, proposals (one of each kind), records, messages and a brief. No personal data; `check_core.py` passes. Used by the UI tests and for screenshots. | P1 |

The one-tap links (`/a/<link>`) don't change. The notification buttons keep posting to them (section 3.6).

## 3. Architecture

### 3.1 App structure

- **SwiftUI, Observation (`@Observable`), Swift concurrency, SwiftData.** Minimum **iOS 18** is recommended over 17: SwiftData on 17 lacks `#Unique`/`#Index` and history tracking and had store bugs fixed in 18, and this is a one-principal app whose phone runs a current iOS. iOS 17 works if that's preferred (decision D1); `@Attribute(.unique)` covers the unique ids there.
- Swift 6 language mode, strict concurrency on.
- **Most code lives in a local Swift package, `CosKit`,** so the app, the widget extension (P5) and the tests share it, and the Xcode project file stays small:

| Module | Holds | Depends on |
|---|---|---|
| `CosModels` | Codable value types mirroring the server's JSON (3.2), date parsing, sorting and grouping rules ported from `app.js` (To-do groups, Day suggestions) | — |
| `CosAPI` | `APIClient` (3.3), endpoints, errors | `CosModels` |
| `CosStore` | SwiftData `@Model` classes, the `ModelContainer` in the App Group, mapping to and from `CosModels` | `CosModels` |
| `CosSync` | `SyncEngine` (pull), `Outbox` (push), triggers (3.4) | `CosAPI`, `CosStore` |
| `CosUI` | Theme tokens, fonts, shared views (cards, division chips, markdown) | `CosModels` |

- The app target holds screens, the app lifecycle, notifications, location, voice and EventKit.
- One `@Observable final class AppModel` owns the session (signed in or not, server URL, device id), the `SyncEngine` and connectivity. Screens read SwiftData with `@Query` and call `AppModel` for actions. No view talks to `APIClient` directly.
- Navigation: a `TabView` with Today, Day, To-do, Talk, and Settings in a sheet from the header (as the web app). Deep links `cos://proposal/<id>`, `cos://day/<date>`, `cos://talk`.

### 3.2 Models

Value types in `CosModels`, decoded leniently: unknown keys are ignored, missing optional keys are nil, and each value also keeps its raw JSON (`raw: Data`) so a field the app doesn't know yet survives in the store and in the next release. The app only ever sends the fields it changes (PATCH), so it never drops a field the server added.

| Type | Server shape | Key fields |
|---|---|---|
| `BoardItem` | `cos-board/v1` item ([schemas/board.schema.json](../schemas/board.schema.json)) | `id`, `title`, `direction` (`i-owe` \| `owed-to-me` \| `deadline` \| `household`), `division`, `status` (`open` \| `proposed` \| `waiting` \| `snoozed` \| `done` \| `dropped`), `due` (date or date-time), `dueConfidence`, `snoozedUntil`, `counterparty`, `promise`, `nudges`, `top`, `kind`, `expires`, `source {kind, ref, url}`, `notes`, `createdAt`, `updatedAt` |
| `Proposal` | [approvals.md](features/approvals.md#proposal-shape-page) | `id` (`<day>-<n>`), `day`, `n`, `kind`, `division`, `calendar`, `title`, `when`, `where`, `change`, `summary`, `status` (`pending` \| `approved` \| `declined` \| `done` \| `failed`), `acknowledgedAt`, `changes`, `result`, `draft {to, subject, body, threadId}`, `draftBody`, `eventId`, `start`, `end`, `timeZone`, `source`, `itemId` |
| `Record` | `records` rows ([evening-and-week.md](features/evening-and-week.md#the-app)) | `kind` (`decision` \| `trip` \| `binder` \| `expense` \| `card`), `id`, `data` decoded per kind: `Decision {question, options, deadline, recommendation, choice, actions}`, `Trip {title, start, end, base, legs[{flight, date, from, to, …}]}`, `Binder`, `Expense`, `Card` (`tomorrow`, `week`) |
| `Message` | `messages` | `id`, `at`, `from` (`owner` \| `assistant`), `status` (`new` \| `handled`), `text`, `channel`, `kind` (`text` \| `replan`), `data` |
| `Brief` | `GET /api/brief/latest` | `id`, `at`, `day`, `subject`, `markdown`, `proposals`, `sent` |
| `DayView` | `GET /api/day` | events, free windows, planned blocks, `protected` |
| `Whereabouts` | `GET /api/location` | `label`, `source` (`phone` \| `trip` \| `home` \| `unknown`), `lat`, `lon`, `asOf`, `note` |
| `AppSettings` | allow-listed settings | agent name, timezone, divisions (key, label, order → color), schedule, home, brief and evening times, `location.freshHours`, `location.homeRadiusKm` |

Dates: the server mixes `YYYY-MM-DD` and ISO 8601 date-times with offsets. One `CosDate` type decodes either and remembers which it was, so a date-only due never shifts across a time zone. Day boundaries use the principal's `timezone` setting, as the web app does; the Day view shows the phone's zone with home time alongside ([day view](features/day-view.md)).

Records' `data` is open-ended. Decode the fields the screens use and show the rest generically (label/value rows), so a new field from the agent still shows.

### 3.3 Networking

- `APIClient` is an `actor` over `URLSession` (async/await), with the server URL and a token provider. JSON in and out; `Accept: application/json`.
- Errors map to the server's meaning: `401` → signed out (stop sync, show sign-in); `409` → conflict, already answered, or Google not connected (the caller decides); `422` → bad input (show `detail`); `410` → link expired; `501` → feature not on this server (voice); `502` → the server couldn't reach Google, Microsoft or the model (show it, retry later). The server's `{"detail": "…"}` becomes the message.
- Timeouts: 20 s for calls, 60 s for Ask and transcription.
- HTTPS only, except `http://localhost`, `*.local` and private addresses in Debug builds (`NSAllowsLocalNetworking`, as the shell).
- The server URL is entered at sign-in (pre-filled from the build's `COS_SERVER_URL` in Debug) and kept in `UserDefaults` in the App Group. Moving servers is sign out, sign in; no rebuild, unlike the shell.

### 3.4 Local store, sync and the outbox

**Store.** SwiftData in the App Group container (so the widget can read it), one `ModelContainer`:

| `@Model` | Unique key | Notes |
|---|---|---|
| `StoredItem` | `id` | indexed `status`, `division`, `due`; `raw` |
| `StoredProposal` | `id` | indexed `status`, `day` |
| `StoredRecord` | `kind + id` | |
| `StoredMessage` | `id` | `pending` flag while in the outbox |
| `StoredBrief` | singleton | the latest only |
| `StoredDay` | `date` | cached `/api/day`, today through +7, with `fetchedAt` |
| `StoredSettings` | singleton | |
| `OutboxOp` | `id` (UUID) | see below |
| `SyncState` | singleton | `cursor`, `lastSyncAt`, `lastError` |

Signing out deletes the store file. Nothing in it is a secret, but it is the principal's data, so the store uses `NSFileProtectionCompleteUntilFirstUserAuthentication` (readable for background sync after the first unlock).

**Pull (`SyncEngine`).** Until G2 lands (P1–P2), a pull is the web app's set of calls (`settings`, `board`, `proposals`, `messages?limit=60`, `brief/latest`, `records`) written into the store. From P3 it's `GET /api/sync?since=<cursor>`: upsert what came back, delete what's in `deleted`, replace everything on `full: true`, then save the new cursor. A pull runs:

1. at launch and on coming to the foreground;
2. on a silent push (`content-available`, as the server sends after every check);
3. in a `BGAppRefreshTask` (best effort, as in the shell);
4. when the network comes back (`NWPathMonitor`);
5. on pull-to-refresh;
6. right after the outbox empties.

Only one pull at a time (the engine is an actor). Every screen shows "as of <time>" when the last good pull is over 10 minutes old, or "Offline" when there's no path.

**Push (`Outbox`).** Every write goes through the outbox, online or not:

1. The action is applied to the local store at once (optimistic), so the screen updates.
2. An `OutboxOp {id, entity, entityId, method, path, body, createdAt, attempts, lastError, state}` is saved in the same SwiftData transaction.
3. The outbox sends ops one at a time, oldest first. Ops for the same entity keep their order.
4. Results:
   - `2xx`: replace the local copy with the server's answer and drop the op.
   - `409`: the server already has a different answer (a proposal answered by text or a link, a decision already made). Drop the op, pull, and show "Already answered" on the card.
   - `401`: pause the outbox and ask to sign in; ops wait.
   - Other `4xx`: mark the op failed, roll the local change back on the next pull, and list it in Settings → **Couldn't send** with the server's reason and **Retry** / **Discard**.
   - Network error or `5xx`: keep it, back off (5 s, 30 s, 2 min, 10 min, then each trigger).
5. Then pull.

What works offline:

| Action | Offline |
|---|---|
| Read everything already synced | Yes |
| Approve, decline, change, send a draft, Got it | Queued; the card says **Waiting to send**. It's carried out only when it reaches the server, and the card says so. |
| To-do: add, done, snooze, drop, star, edit | Queued |
| Send to the agent, Plans changed? | Queued |
| Choose in the Situation Room | Queued |
| Block a suggestion | Queued, shown as Planned |
| Ask | Needs the server (the model); the button says so |
| Day view | Cached days only |
| Voice | On-device speech works offline (section 3.9) |

The rule from [approvals](features/approvals.md) holds: a queued approval is not an action. Nothing happens until the server has it, and the server still checks the proposal is pending.

### 3.5 Sign-in and Face ID

1. **Sign in:** server address and the access key. The app calls `POST /api/devices` (G1) with the key and the phone's name, and gets a device token back. The token goes in the Keychain (`kSecClassGenericPassword`, service `cos.device`, `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`, shared with the widget through a Keychain access group). **The access key itself is never stored.**
2. **Face ID locks the app, not the token.** Background sync needs the token while the phone is locked, so the token isn't behind biometrics. Instead, `LocalAuthentication` (`.deviceOwnerAuthentication`: Face ID, Touch ID or passcode) is asked when the app opens or comes back after more than 5 minutes (setting). Until then the screens show a blurred cover. Whether it is on by default is decision D6 (on is recommended).
3. **Notification actions** keep `.authenticationRequired`, so Approve and Decline from the lock screen need the phone unlocked, as today.
4. **Revoked or expired:** any `401` signs the app out (token deleted, store kept until the principal signs in again or signs out explicitly, so nothing is lost offline).
5. **Before G1 lands** (only if P0 starts first): the app can send the access key as the bearer token, which the server already accepts, and must switch to a device token before P3.

The shell's saved key (`cos.api.token`) isn't carried over; the native app signs in once.

### 3.6 Notifications (APNs)

Same server behavior as today ([setup/apns.md](setup/apns.md)); the native app takes over the shell's handling.

- Ask for alerts, sounds and badges after sign-in, then `registerForRemoteNotifications`; post the token with `POST /api/push/register {token, device, topic, env}` (G4) on every launch while signed in, and on sign-out ask the server to drop it (revoking the device does).
- Categories, as `ProposalActions` in `ios-shell/ios/App/App/MainViewController.swift`:
  - `PROPOSAL`: **Approve** and **Decline** (`.authenticationRequired`; Decline also `.destructive`). The payload carries `approve` and `decline` (signed one-tap links) and `pid`. The button posts the link to `<server>/a/<link>?via=apns` with `Accept: application/json` from the notification handler, without opening the app, then shows a local "Approved" / "Couldn't answer that". `409` means already answered; `410` means expired. Then mark the proposal locally and queue a pull.
  - `PROPOSAL_OPEN`: no buttons (an email draft or "N more waiting").
- Tapping any alert opens `cos://proposal/<pid>` (Today, scrolled to the card, a draft opened in full); "N more" opens Today.
- Silent pushes (`content-available`) run one pull in the 30 seconds iOS allows.
- Foreground alerts show as banners and update the list.
- Badge: the count of pending proposals, set by the app after each pull (the server doesn't send one).

### 3.7 Location

From [location](features/location.md): the app works out the starting point on the device; only that point goes to the server, and only when a server task needs it.

- **Permission:** When In Use at first, asked when the principal turns on **Share my position** in Settings, with the reason ("so drive times start from where you are"). Always is optional, for updating overnight (decision D5).
- **On the device:** a `CLLocationUpdate.liveUpdates()` read when the app is open, plus `CLMonitor` significant-location changes if Always is granted. The app turns a fix into a **position**: within `location.homeRadiusKm` of `home` → "home"; otherwise the city from `CLGeocoder` (on-device where available) and the point rounded to 2 decimal places (about 1 km). Nothing is stored but the last position.
- **When it's sent** (`POST /api/location {lat, lon, accuracy, at, place, source:"app"}`):
  - before a server run that needs it: the morning brief and the evening run (their times come with the settings), from a `BGAppRefreshTask` scheduled ahead of each, best effort;
  - when the position label changes (home ↔ a city) while the app is open, or by significant change with Always;
  - never as a stream, never a history. If the position is home and the server already thinks home, nothing is sent.
- **On screen:** the Day tab shows the server's `whereabouts` ("From <city>, phone, 7:10"), so the principal can see what the agent will use and correct it.
- The Shortcuts automation in location.md becomes optional once this works.

### 3.8 Calendar (EventKit)

Google and Microsoft on the server stay the source of truth ([setup/ios.md](setup/ios.md#limits)). EventKit (`requestFullAccessToEvents`) is used for two things only, both optional:

1. **Phone-only calendars on the Day view** (a calendar that's only on the phone, such as a work calendar synced by an MDM profile): shown in their own column, read on the device, never sent to the server.
2. **Add to my phone's calendar** on an approved block, for principals who keep a local calendar.

Decision D7 decides whether v1 includes either.

### 3.9 Voice

- **Dictate (Talk → Speak):** `SFSpeechRecognizer` with `requiresOnDeviceRecognition = true` turns speech into text on the phone, offline, and the words land in the message box to Ask or Send. If on-device recognition isn't available for the language, fall back to recording (`AVAudioRecorder`, AAC `.m4a`, as `VoicePlugin.swift`) and `POST /api/voice/transcribe`, where local Whisper transcribes and nothing is stored ([voice-and-messaging](features/voice-and-messaging.md#privacy)). Decision D4 picks the default.
- **Read aloud:** `AVSpeechSynthesizer` on the phone, or the server's Piper (`POST /api/voice/speak` → WAV through `AVAudioPlayer`) so it sounds the same as calls. `GET /api/voice` says what the server has.
- Microphone and speech-recognition usage strings name the purpose; audio is never kept on the phone after it's transcribed.

### 3.10 Theming

The design tokens are the web app's (`app/cos/web/index.html`, `:root` and the dark block). The native app uses the same values so both look like one product, in light and dark mode:

| Token | Light | Dark | Use |
|---|---|---|---|
| `bg` | `#eef1f4` | `#0f1215` | screen background |
| `surface` | `#ffffff` | `#181c21` | cards |
| `raised` | `#f6f8fa` | `#1f242a` | inputs, nested cards |
| `ink` | `#15191e` | `#e8ecf0` | text |
| `muted` | `#5b6672` | `#98a3ae` | secondary text |
| `line` | `#d5dbe2` | `#2a3038` | separators |
| `signBg` / `signFg` / `signDim` | `#16191d` / `#f5c400` / `#aeb5bd` | `#050607` / `#f5c400` / `#8d959e` | the dark signage header |
| `d0`…`d5` | `#b86e00 #6a4bb5 #13776f #a1356b #2f6f9f #6b7a16` | `#f0a23a #a98cf0 #3fbfb4 #ec7fb5 #6fb3ea #b8c94a` | division colors, by the order of the divisions setting (`d0` is the principal's) |
| `ok` / `warn` / `focus` | `#217a3c` / `#b3261e` / `#1f6feb` | `#5fc27a` / `#f2786f` / `#79a8ff` | states |

- A small script, `tools/tokens_to_swift.py`, reads the two CSS blocks and writes the color sets into `ios-native/App/Assets.xcassets/Colors/` (each with Any and Dark appearances), so a token change in the web app is one command for the app. `CosUI.Theme` exposes them as `Color.cos.bg` etc.
- Type: the web app names Barlow Condensed (display), Atkinson Hyperlegible (body) and JetBrains Mono, all under the SIL Open Font License, but doesn't load them, so it shows the system fonts. Decision D8: bundle the three (registered with `UIAppFonts`, scaled with `@ScaledMetric` / `Font.custom(_:size:relativeTo:)`) or use SF Pro, SF Pro Condensed and SF Mono. Either way, everything follows Dynamic Type.
- The icon is the compass already in `ios-shell/ios/App/App/Assets.xcassets/AppIcon.appiconset` (one 1024 PNG); copy it. The launch screen is the icon small on `#16191D`, as the shell.
- Settings has Appearance: System (default), Light, Dark, matching the web app's `data-theme`.

## 4. Repo layout

A new folder beside the shell. The shell stays until it's retired (section 5).

```
ios-native/
  README.md                       how to build and run (moves into docs/setup/ios-native.md at P0)
  ChiefOfStaff.xcodeproj          app, widget (P5) and UI test targets only; logic is in CosKit
  Config/
    Base.xcconfig                 deployment target, Swift settings
    Signing.xcconfig              committed placeholders; includes Signing.local.xcconfig if present
    Signing.local.xcconfig.example  PRODUCT_BUNDLE_IDENTIFIER, DEVELOPMENT_TEAM, APP_GROUP
    Debug.xcconfig                COS_SERVER_URL default (http://localhost:8700)
  App/
    ChiefOfStaffApp.swift         @main, ModelContainer, AppModel, scene phase → sync
    AppModel.swift
    Screens/Today/ Day/ Todo/ Talk/ Settings/ SignIn/
    System/Notifications.swift  Location.swift  Voice.swift  Calendar.swift  AppLock.swift  Background.swift
    Assets.xcassets               AppIcon (from the shell), Colors (generated), Splash
    Info.plist                    usage strings, UIBackgroundModes, BGTaskSchedulerPermittedIdentifiers
    ChiefOfStaff.entitlements     push, App Group, Keychain group ($(APP_GROUP) from xcconfig)
  Packages/CosKit/
    Package.swift
    Sources/CosModels/ CosAPI/ CosStore/ CosSync/ CosUI/
    Tests/CosModelsTests/ CosAPITests/ CosSyncTests/   (read ../../../app/tests/fixtures/native/)
  Widgets/                        P5: widget extension, App Intents
  UITests/
  scripts/
    scratch-server.sh             starts a throwaway server on :8711 with `cos demo` data and a random key
    test.sh                       xcodebuild test for CosKit and the app, on a named simulator
```

- **Targets:** `ChiefOfStaff` (app), `ChiefOfStaffWidgets` (widget extension, P5), `ChiefOfStaffUITests`. Unit tests are the package's test targets (`swift test` for pure logic, or `xcodebuild test` on a simulator for SwiftData).
- **Signing stays local** exactly as the shell ([setup/ios.md](setup/ios.md#signing)): `Signing.local.xcconfig` is git-ignored; the bundle id, team id and App Group never enter the repo. Add `ios-native/Config/Signing.local.xcconfig` to `.gitignore` at P0, and keep `DEVELOPMENT_TEAM` out of `project.pbxproj`.
- **Bundle id:** decision D2. Recommended: a separate id while building (`<shell id>.native`), so both apps sit side by side on the phone; at retirement the native app takes the shell's id (section 5).
- Capabilities: Push Notifications, Background Modes (remote notifications, background fetch), App Groups, Keychain Sharing.
- `tools/check_core.py` already scans the whole repo; nothing personal goes in `ios-native/` (no names, calendar ids, server address or team id).
- New docs at P0: `docs/setup/ios-native.md` (build, sign, run against a local or hosted server), linked from this page.

## 5. Phases

Each phase ends with its done-when checks passing in the Simulator against a scratch server, and on the principal's phone against the hosted server. Each phase is its own PR, with server changes and their tests in the same PR as the app code that needs them, or just before.

### P0: project and sign-in

- Server: **G1** (device tokens), with tests; `GET/DELETE /api/devices`; a Devices list with **Revoke** in the web app's Settings; `cos devices`.
- App: the Xcode project, `CosKit` with its five modules, xcconfigs and local signing, the theme (generated colors, fonts per D8), app icon and launch screen, sign-in, Keychain, Face ID lock, sign-out, an empty tab bar with the header.
- Docs: `docs/setup/ios-native.md`; this page's status line.

**Done when:**
- A fresh install in the Simulator signs in to a local server (`cos serve`) with the access key and lands on the empty Today tab.
- The access key is in neither the Keychain, `UserDefaults` nor the store (checked by a unit test over the sign-in flow and by searching the app container).
- The device shows in `GET /api/devices`; revoking it there sends the app back to sign-in on its next call.
- The app relocks after 5 minutes in the background and opens with Face ID (Simulator: Features → Face ID → Matching Face).
- Light and dark mode both render with the tokens; Dynamic Type at the largest size doesn't clip the header.
- `python tools/check_core.py --memory ../<agent>-memory` reports clean.

### P1: read-only Today, To-do, Day

- Server: **G7** (contract fixtures) and **G8** (`cos demo`).
- App: models, `APIClient`, the SwiftData store as a read cache, the full-fetch pull, and the Today (decisions, Book, week, next movement, Needs your OK, recently handled, brief), To-do (groups and filters, expenses) and Day (events, free windows, suggestions, protected time, binder, whereabouts) screens. Pull to refresh; "as of" times.

**Done when:**
- Every fixture in `app/tests/fixtures/native/` decodes in the Swift tests.
- Against `cos demo`, each screen shows the same items, in the same order and groups, as the web app on the same server (checked side by side and by a UI test that counts cards per section).
- With the server stopped, the app opens to the last data with "as of" and no error alerts.
- A date-only due shows the same day in two different phone time zones.

### P2: approvals and actions

- App: Approve, Decline, Change…, Send (the full draft, editable), Got it; choose in the Situation Room; To-do done, snooze, drop, star, edit, add; block a suggestion; Plans changed?; Talk with Ask and Send. Online only in this phase: a failed call shows the server's reason and leaves the screen as it was.

**Done when:**
- Each action, done in the app against `cos demo`, shows the same result in the web app and in `/api/...` (UI tests for approve, decline, change, send draft, choose, done, block, send message).
- Answering a proposal that was already answered by a one-tap link shows "Already answered" (409), not an error.
- An email draft can't be approved without its full text on screen.

### P3: offline and the outbox

- Server: **G2** (`/api/sync` with tombstones and the `messages.updated_at` column), **G3** (client ids), optionally **G6**.
- App: incremental pull, the outbox (3.4), `NWPathMonitor`, background refresh, the **Couldn't send** list, cached Day view for a week.

**Done when:**
- With the app forced offline (a launch argument that makes `APIClient` fail every call, since the Simulator can't drop its network on its own), approving 2 proposals, ticking a to-do and sending a message all show at once and say **Waiting to send**; back online, the server has each exactly once and the cards clear.
- An op replayed twice (killed mid-send) doesn't make a second message or item.
- A record deleted on the server disappears from the app on the next pull; a pull after the tombstones were pruned does a full resync.
- A pull with nothing new returns no rows (checked in the server test).

### P4: notifications, location, voice

- Server: **G4** (push per device), **G5** (`source: "app"`).
- App: APNs registration, the two categories, buttons answering through `/a/<link>?via=apns`, deep links to a proposal, silent push → pull, the badge; Share my position (3.7); Speak and read-aloud (3.9); EventKit per D7.

**Done when:**
- On the phone (pushes don't reach the Simulator from APNs; use `xcrun simctl push` with a sample payload there): a brief that files a proposal alerts; **Approve** from the lock screen, after Face ID, approves it without opening the app; the audit log shows `onetap.answer` with `via: apns`.
- Tapping an alert opens that proposal; an email-draft alert has no buttons and opens the full draft.
- `POST /api/check/run` with the phone locked updates the app's data by the next open, without a pull-to-refresh.
- With position sharing on, away from home: `GET /api/location` shows the city with `source: phone` and a point rounded to 2 decimals, and the evening run's Book names it. At home, nothing new is sent.
- Dictation works in airplane mode (on-device) and the words land in the message box.

### P5: widgets and Siri

- Widget extension reading the shared store: **Needs your OK** (count and the first title, interactive Approve/Decline via App Intents with `authenticationPolicy = .requiresAuthentication`), **Next** (next event and next movement with leave-by), lock-screen accessory with the pending count.
- App Intents and App Shortcuts: Ask the agent, What's next, Add a to-do, Open Needs your OK. Shortcut phrases are fixed when the app is built, so they use the app's name ("Ask Chief of Staff …"), not the agent's (the agent's name is the principal's and changes; it can't go in the code).
- Later in this phase or after: a Live Activity for a movement (flight leg status from the flight watch), and Control Center controls.

**Done when:** the widget's count matches the app after a pull; Approve from the widget asks for Face ID and approves on the server; "Hey Siri, add a to-do in Chief of Staff" files a board item that the web app shows.

### Retiring the shell

When P4's checks pass on the principal's phone and the native app has been the only phone app for two weeks with no trip back to the shell:

1. Move the native app to the shell's bundle id (D2), so App Store or TestFlight installs update in place and `APNS_BUNDLE` stays the same; or keep the native id and change `APNS_BUNDLE`.
2. Delete `ios-shell/`, `app/cos/web/static/voice-ios.js` and the sign-in-page hook the shell's Face ID listens to; remove the shell from `docs/setup/ios.md` (it becomes the native app's setup page) and [self-contained.md](self-contained.md).
3. Keep the PWA: it stays the interface on the desktop, Android and any browser, and the web Settings stays where accounts are connected.
4. Revoke the shell's saved key by changing `COS_API_TOKEN` if it was ever stored on a phone that's gone; device tokens make this rare from then on.

## 6. Testing

**Unit (CosKit, `xcodebuild test` on a simulator):**
- Models: decode every contract fixture (G7); round-trip `raw`; `CosDate` for date-only and offset date-times across zones; record kinds with missing and unknown fields.
- Rules ported from `app.js`: To-do grouping and order, Day suggestions' order and one-gap-per-item, Book shown evening until noon. Table tests with the same cases as `app/tests/test_dayview.py` and `test_accountability.py`.
- `APIClient` with a stub `URLProtocol`: status codes → errors, `detail` messages, bearer header, timeouts.
- Outbox state machine: optimistic apply, order per entity, 409 → settled, 401 → paused, other 4xx → failed and rolled back, backoff, replays with the same client id.
- Sync merge: upsert, tombstones, `full: true`, cursor saved only after a successful save.
- Position: home radius, rounding, "send only on change", freshness.
- Store tests use an in-memory `ModelContainer`.

**UI (XCUITest in the Simulator, against a scratch server):**
- `ios-native/scripts/scratch-server.sh` makes a temporary database, runs `cos demo` (G8) and `cos serve` on port 8711 with a random access key and `COS_SCHEDULER=0`, `COS_SECURE_COOKIE=0`, and prints the key for the test run. Nothing touches the principal's server or data.
- The UI tests get the address and key through launch environment, sign in, and cover: each tab renders; approve, decline, change, send a draft; choose a decision; add and finish a to-do; send a message; offline queue and replay (with the forced-offline launch argument); sign out wipes the store.
- Screenshots in light and dark at the default and largest text size, attached to the PR.

**Server (pytest):** each gap G1–G8 has its own tests in `app/tests/` (device add, use, revoke and hash-only storage; sync cursors, tombstones and full resync; idempotent message and item posts; push topic and environment per token; location `source`).

**On the phone:** each phase's done-when checks that need a real device (push, Face ID, location, background) are run by the principal, as with the shell ([setup/ios.md](setup/ios.md#check-it-on-the-iphone)).

## Decisions for the principal

| # | Decision | Options | Recommended |
|---|---|---|---|
| D1 | Minimum iOS | 17 · 18 | **18**: steadier SwiftData; the principal's phone is current |
| D2 | Bundle id while building | Separate (`<shell id>.native`), side by side · the shell's id from day one | **Separate**, then take over the shell's id at retirement |
| D3 | Sign-in | Device tokens (G1) first · the access key as bearer at first | **Device tokens first**: revocable, and the key never sits on the phone |
| D4 | Speech to text | On the phone (Apple, offline) · the server's Whisper | **On the phone**, with the server as fallback |
| D5 | Location permission | When In Use · Always (overnight updates, arrivals) | **When In Use** first; Always as an opt-in |
| D6 | Face ID lock | On by default · off by default | **On**, relock after 5 minutes |
| D7 | EventKit in v1 | Phone-only calendars on Day · Add to phone calendar · neither | **Neither in v1**; add in P4 if a calendar is phone-only |
| D8 | Fonts | Bundle Barlow Condensed, Atkinson Hyperlegible, JetBrains Mono · SF system fonts | **Bundle them**: the look the web app intends, and Atkinson reads well small |
| D9 | Settings in the app | Status and phone settings natively, the rest in the web app · all of it natively | **Split**: OAuth and hosting stay on the web |
| D10 | Distribution | Xcode builds on the principal's phone · TestFlight | **TestFlight** from P2 (needs the paid account the push already needs); Xcode before |
