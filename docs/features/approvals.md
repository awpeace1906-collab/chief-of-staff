# Propose → approve

**Status:** live. In the app (v0.4), proposals live in its own database and the web app's Today tab is where the principal approves them. The app's hourly check carries out approved calendar proposals itself. It applies the principal's Change… notes; "hold" means nothing changes. It never invites or notifies anyone. Email proposals ("Send:") show the full draft; Change… edits it and Send approves it. The approved text is sent exactly as shown from the principal's Gmail, on the thread.

**Until the app is hosted:** the Chief of Staff page (a Claude-hosted page) carries approvals. There's no hourly polling. Tapping **Approve** or sending a message wakes the agent straight away through an on-demand scheduled task. Taps close together share one run, with at most one more per 90 seconds. Anything that can't wake the agent (a declined connector permission, say) is picked up by the next daily brief.

## How it works

1. The agent lists every action it wants to take as a numbered proposal: a calendar block, a draft email, a reschedule.
2. The principal answers on the page's Today tab (**Approve**, **Change…** to approve with edits, or **Decline**), or in the Claude session: `approve 1, 3`, `approve all`, or edits ("approve 2 but make it 7pm").
3. Only then does the agent create the event, send the email or change the calendar, and confirm what it did.

## When the agent couldn't do it

A proposal the agent couldn't carry out (the slot passed before approval, a connector failed, it was superseded) is marked `failed` with the reason in `result`, and stays under **Needs your OK** with a **Got it** button. Tapping it sets `acknowledgedAt`: the card leaves the list and shows for two days under Recently handled, marked "seen". The record is never deleted, so the history of what didn't happen and why stays in the page's memory. The app's web app does the same: **Got it** sends `PATCH /api/proposals/<id>` with `{"acknowledged": true}` (only on a failed proposal), which records `acknowledgedAt` and an audit entry.

## No duplicates

A proposal never adds an event that's already on a calendar. The agent checks all division calendars first; when the email and the existing event disagree, it proposes fixing the existing event (see `calendarRules` in memory).

Planned: an **Always** answer that turns an approval into a standing rule, traced to the person who gave it, with tiers that keep outward actions always asking. See [agent-number-approvals-vault.md](agent-number-approvals-vault.md).

## Never without approval

- Creating, moving or deleting calendar events
- Sending email to anyone other than the principal
- Changing anything on someone else's calendar

## Allowed without approval

- Reading calendars and email
- Sending the brief to the principal
- Saving rules the principal states to Brain and memory

## App notes

- Exact proposals run without a model call: a day-view block (`start`, `end`), a **Move:** (`eventId`, `start`, `end`) and an email draft.
- An approved email draft is sent only when the `email` setting has `sendApprovedDrafts: true`. It's off until the principal turns it on; until then an approved draft fails with that reason.

## One tap: email and notifications

Every pending proposal can be answered in one tap, without opening the app or signing in.

- **The brief email** ends with **Needs your OK**: each proposal with an **Approve** and a **Decline** link. An email draft's link is **Review and send**.
- **Notifications** (the iPhone app through APNs, and the installed web app through Web Push) arrive when the brief or the hourly check files new proposals: up to four, one by one, then "N more waiting". Each has **Approve** and **Decline** buttons. Both need the phone unlocked, and the iPhone answers without opening the app, then confirms ("Approved", or "Couldn't answer that"). Safari's web notifications have no buttons; tapping opens the proposal. A proposal is alerted once.
- **An email draft never gets an Approve button on a notification**, because its text isn't shown there. Tapping it opens the app, where the whole draft is.

How the links stay safe:
- Each link names one proposal and one answer, is signed with a key kept only on the server (`onetap.key` in the secrets table), and works for `oneTap.hours` (default 48).
- A link works once. Answering needs the proposal to still be pending, so after any answer, by link, text or the app, both of its links do nothing.
- **Opening a link never answers anything.** Mail scanners and link previews open links on their own, so the link shows the proposal (an email draft in full) with one button, and only that button answers it. The page is not cached, sends no referrer and asks not to be indexed.
- An approved proposal is carried out straight away, in the background, as an approval by text is. If that fails, it stays approved for the next check.
- `cos links rotate` makes a new key; every link already sent stops working. Use it if a brief email is forwarded by mistake.
- Every answer is in the audit log as `onetap.answer`, with `via`: `link`, `apns` or `webpush`.

Settings (memory key `oneTap`): `email` and `push` (both on by default) and `hours`. Links need `appUrl`, the app's public https address; without it the email has no links. Notifications need APNs ([setup/apns.md](../setup/apns.md)) or a browser that turned them on (Settings → Notifications → Turn on).

## Proposal shape (page)

`proposals/<YYYY-MM-DD>-<n>`: `day`, `n`, `kind` (calendar | email | list | other), `division` (a key from memory's divisions), `calendar` (name), `title` (starts with a verb: "Add: …", "Fix: …", "Move: …", "Send: …"), `when` (home time, plus local when traveling), `where`, `change` (for edits: "old → new"), `summary` (one line: why), `status` (pending | approved | declined | done | failed), `acknowledgedAt` (a failed proposal the principal has seen), `changes` (the principal's edits when approving with changes), `result`. Also `draft {to, subject, body, threadId}` and `draftBody` (the principal's edit) for Send:, and `eventId`, `start`, `end`, `timeZone` for Move: and day-view blocks.

The page shows the agent's name from `settings/profile.agentName`; it's the principal's choice, not hard-coded.
