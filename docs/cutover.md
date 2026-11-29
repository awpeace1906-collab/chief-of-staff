# Cut-over: from the Claude Code setup to the hosted app

Stage 1 of the [transition plan](self-contained.md#transition-plan): host the app, run it beside the old setup (Claude Code scheduled tasks and the Claude-hosted page) for two weeks, then switch. Each step can be undone until the last one. The principal's own checklist (accounts, keys, numbers) lives in their memory repo's `notes/setup-tasks.md`.

## 1. Host it

Fly.io, per [deployment.md](deployment.md#hosting-the-app-today-v04), or a home machine with `install.sh` ([deployment.md](deployment.md#install-on-your-own-machine)). Then:

- Secrets: `COS_API_TOKEN`, `ANTHROPIC_API_KEY`, Google (and Microsoft) client ids and secrets. Set them yourself (`fly secrets set …` or `app/.env`); they never go in the repo or memory.
- `appUrl` (Settings → Advanced: hosting → Server address) set to the https address.
- Connect Google with send and calendar-write permissions (Settings → Connect).
- `cos hosting` reads READY, apart from the backup line until the first night.

## 2. Bring the data over

- **Memory:** copy `<agent>-memory` to the server (`/data/<agent>-memory` on Fly) and `cos import --memory <folder>`.
- **The page:** export its database to one `page.json` with the collections `items`, `proposals`, `messages`, `decisions`, `trips`, `binders`, `expenses`, the `brief` documents `today`, `tomorrow` and `week` (as `brief`, `tomorrow`, `week`), and `settings/profile` (as `settings`). Then `cos import --page page.json`. It's safe to run twice. To-dos keep their status (open, waiting, done, dropped).
- Check the counts it prints against the page, then delete `page.json`: it holds the principal's data.

## 3. Run side by side (two weeks)

- Give the app's brief its own subject prefix so the two can be told apart: `brief.subjectPrefix`, e.g. `"<Agent> (app):"`.
- Turn on the comparison: `parity: {"enabled": true}` (optionally `referencePrefix`, default `"<Agent>:"`; `threshold`, default 0.9; `days`, default 14).
- Each morning after its brief, the app finds the old brief in Gmail and logs what it missed and added (`cos parity`, `GET /api/parity`). `cos parity --run` compares now; `--day YYYY-MM-DD` compares an earlier day.
- Read the misses, not just the score. A miss the app should have caught becomes a fix in the core (generic) or a rule in memory (personal).
- Keep approving on the page during this time. The app's proposals are for comparison; approve there only what the page didn't also propose, or turn the app's hourly check off (`check.enabled: false`) so it doesn't act twice.

`cos parity` says READY after `days` days in a row at or above `threshold`.

## 4. Switch

In this order, each only after the one before works:

1. Approvals move to the app: turn its hourly check on, give the app's brief the old prefix back (`brief.subjectPrefix`), turn `parity.enabled` off.
2. Notifications and links: install the iPhone app or turn on web notifications (Settings → Notifications); brief emails now carry one-tap links.
3. Flight watches: the app's watch runs on its own with the scheduler (`AERODATABOX_KEY` optional).
4. Turn off the Claude Code scheduled tasks: the daily brief, evening setup, on-demand run and flight watches. Do this in the session that owns them.
5. Retire the page: leave it read-only for a week, then unpublish it.
6. Retire the agent inbox and any third-party brief service once their mail reaches the app (forwarding to the `+<agent>` address).

To undo before step 4: turn the app's check off; the old setup never stopped. After step 4: re-create the scheduled tasks from their prompts in `prompts/`.
