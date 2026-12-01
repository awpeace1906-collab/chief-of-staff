# iPhone app (iOS shell)

The iPhone app is a thin native shell, built with Capacitor 8, around the same web app the PWA runs. It lives in `ios-shell/` at the repo root as its own Node project. It adds four things the PWA can't do:

| Native feature | What it does | Where |
|---|---|---|
| Silent push | The server wakes the app after each hourly check | `AppDelegate.swift`, server `cos/push.py` ([apns.md](apns.md)) |
| Background sync | Replays queued API calls and keeps the session warm, on a push or a background refresh | `SyncEngine.swift` |
| Calendar (EventKit) | Reads and adds events on the phone's own calendars | `CalendarPlugin.swift` |
| Voice | Records a voice note; the server transcribes it with local Whisper | `VoicePlugin.swift`, server `cos/voice.py` |

Pages in the web app reach these through `window.COSNative` (`app/cos/web/static/voice-ios.js`). Inside the shell, that script also registers the iPhone for pushes once you're signed in, and adds a **🎤 Speak** button to the Talk tab: tap to record, tap **Stop**, and the words land in the message box to Ask or Send. In a browser the script does nothing, so the PWA is unchanged.

## The server URL

The shell does **not** bundle the web app. Its WebView loads the live server, so relative `/api/...` calls and the sign-in cookie work exactly as in the PWA. A change to the web app goes live without a new iPhone build; only Swift changes need one.

The URL is set when you sync, from `COS_SERVER_URL` (default `http://localhost:8700`):

| Where the app runs | `COS_SERVER_URL` |
|---|---|
| Simulator, server on the same Mac | `http://localhost:8700` |
| iPhone on the same Wi-Fi as the Mac | `http://<Mac name>.local:8700` (System Settings → General → Sharing → Local hostname), or `http://<Mac's LAN IP>:8700` |
| Hosted | `https://<your host>` (production must be HTTPS) |

Always include the port for the Mac (`:8700`); without it the app asks port 80 and gets nothing. The URL is baked into the build: after you change it, or when the Mac's IP address changes, sync and run the app from Xcode again. To see what an installed build points at, read `server.url` in `ios-shell/ios/App/App/capacitor.config.json`. A hosted HTTPS address avoids the local network entirely: no Local Network prompt, no Wi-Fi to share, and no `COS_SECURE_COOKIE=0`.

### Moving to another server

The phone only knows the URL, so moving the server (for example from a cloud host to a computer at home) is a sync and rebuild: `COS_SERVER_URL=<new address> npx cap sync ios`, then run the app from Xcode. Push and background sync follow, because `SyncEngine` falls back to the same URL. You'll sign in again on the new server, and the iPhone registers for pushes there once you're signed in. For a computer at home, give it an HTTPS address (Cloudflare Tunnel or Caddy, see the hosting docs) instead of `http://<name>.local:8700`: the phone then works away from home and the local network issues above don't apply.

`ios-shell/www/index.html` is only the "Can't reach your Chief of Staff server" page (`server.errorPath`), shown when a load fails instead of a blank screen.

### When the page doesn't load

At launch and each time the app comes back to the foreground, `MainViewController.loadServerPageIfNeeded()` checks that the web view shows a page from the server. If not (the first load failed while the Local Network prompt was up, or the server or Wi-Fi was down), it pings `/health` from the app every 5 seconds for a minute and loads the server URL as soon as it answers. The ping is also what makes iOS show the Local Network prompt. Past that minute, switch away from the app and back to start again.

Run a development server on the Mac:

```bash
cd app && python3.12 -m venv .venv && source .venv/bin/activate   # Python 3.12 or newer
pip install -e '.[push,voice]'
COS_SECURE_COOKIE=0 COS_API_TOKEN=<your key> COS_SCHEDULER=0 cos serve   # port 8700
```

For an iPhone on Wi-Fi, the server must listen on the network, not just the Mac itself: add `COS_HOST=0.0.0.0`. Then sync with the Mac's address and rebuild:

```bash
COS_SERVER_URL=http://<Mac name>.local:8700 npx cap sync ios
```

The first launch asks to find devices on your local network; allow it. The app makes that request itself (the `/health` ping above), because iOS may block the web view's own requests on the local network without ever showing the prompt. If the app stays on the "Can't reach" page:

1. The phone and the Mac must be on the same Wi-Fi network. A USB cable doesn't count: the app's own requests can reach the Mac over the cable's link-local address (169.254.x.x), but the web view's can't.
2. Safari on the phone must open the same URL plus `/health` (for example `http://<Mac name>.local:8700/health`).
3. Settings → Privacy & Security → Local Network → Chief of Staff must be on.
4. For the details, turn on Settings → Apps → Safari → Advanced → Web Inspector on the phone, then on the Mac open Safari → Develop → [the iPhone] → the app's page and read the Console and Network tabs. Xcode's console shows the app's own lines, starting with ⚡️. `Info.plist` has `NSAllowsLocalNetworking` so plain `http` works for `.local` names and IP addresses only; anything on the internet must be HTTPS.

`COS_SECURE_COOKIE=0` is for plain-`http` development only. By default the sign-in cookie is marked Secure (HTTPS only), and the iOS WebView drops Secure cookies on `http://localhost`, so sign-in loops back to the access key page. A hosted HTTPS server keeps the default.

## Build it (on a Mac)

Needs Node 18+, Xcode 15+ and CocoaPods (`brew install cocoapods`). Push and running on a phone need a paid Apple Developer account.

```bash
cd ios-shell
npm install
COS_SERVER_URL=http://localhost:8700 npx cap sync ios   # also runs pod install
npx cap open ios                                         # opens Xcode
```

The project is already set up:
- The Swift files are in the App target.
- The app icon (`Assets.xcassets/AppIcon.appiconset`, one 1024×1024 PNG with no transparency) is the compass, the same design as the web app's `static/icon-*.png`. The launch screen shows it small on the icon's dark background (`#16191D`), in `Splash.imageset` and `LaunchScreen.storyboard`.
- The app uses the UIScene lifecycle (`UIApplicationSceneManifest` in `Info.plist`). `SceneDelegate` forwards URL opens and universal links to Capacitor's `SceneDelegateProxy`, and schedules the background tasks when the app goes to the background. `Main.storyboard` is the scene's storyboard.
- `Main.storyboard`'s Bridge View Controller uses `MainViewController`, which registers the Calendar and Voice plugins (Capacitor 8 doesn't register plugins compiled into the app by itself) and the Approve and Decline buttons on proposal alerts.
- `Info.plist` has the calendar and microphone usage strings, `UIBackgroundModes` (`remote-notification`, `fetch`, `processing`), and `BGTaskSchedulerPermittedIdentifiers`. The task ids are `$(PRODUCT_BUNDLE_IDENTIFIER).refresh` and `.process`, so they follow the bundle id.

## Signing

Your bundle id and Apple team id stay out of the repo. `ios-shell/ios/App/Signing.xcconfig` (committed) has placeholders and includes `Signing.local.xcconfig` if it's there. That file is git-ignored:

```bash
cd ios-shell/ios/App
cp Signing.local.xcconfig.example Signing.local.xcconfig   # then set both values
```

`PRODUCT_BUNDLE_IDENTIFIER` must match the App ID in the Apple Developer portal; set the same value as `appId` in `ios-shell/capacitor.config.ts`. `DEVELOPMENT_TEAM` is the 10-character Team ID (Apple Developer → Membership). If you pick a Team in Xcode's Signing & Capabilities instead, Xcode writes it into `project.pbxproj`; don't commit that line.

## In Xcode

1. In the left sidebar (the Project navigator), click the blue **App** project, then the **App** target under TARGETS.
2. Go to **Signing & Capabilities**:
   - **Automatically manage signing** should be checked, and the Team should already show the one from `Signing.local.xcconfig`.
   - Click **+ Capability** and add **Push Notifications**.
   - Click **+ Capability** again and add **Background Modes**. Check **Remote notifications**, **Background fetch** and **Background processing**.
3. Check the setup:
   - Open `App/Base.lproj/Main.storyboard`, select the view controller, and open the Identity inspector (right sidebar). Custom Class should be `MainViewController`, Module `App`.
   - Select each new `.swift` file. In the File inspector, **Target Membership: App** should be checked.
4. Run it in the Simulator (pick a simulator in the toolbar, then ▶) for the UI and sign-in. Then plug in your iPhone, pick it in the toolbar, and run again. The first time, trust the developer certificate on the phone under Settings → General → VPN & Device Management.

## Sign in with Face ID

The first time you sign in by typing the access key, the app offers to keep it in the iPhone's Keychain (**Use Face ID** or **Not now**). From then on, whenever the server shows the sign-in page (the 90-day session ran out, or you signed out), the app signs in for you after Face ID, Touch ID or the phone's passcode (`FaceIDSignIn.swift`).

- After **Sign out**, it doesn't ask right away; tap **Sign in with Face ID** on the page.
- If the key was reset on the server, the saved one fails once; the app forgets it and asks you to type the new key, then offers to save that one.
- The key is stored once, as `cos.api.token`, which is also the token background sync uses. Saving it sets up background sync too.
- A short script on the server's pages tells the app when the sign-in page shows and when a form is submitted. The app only listens to the server's own address.

## Background sync settings

`SyncEngine` uses these:
- The server address: `cos.api.base` in UserDefaults, falling back to the server URL the app was synced with.
- The API token: `cos.api.token`, stored in the **Keychain**, never in UserDefaults or the WebView's localStorage.

Choosing **Use Face ID** at sign-in sets the token (above). Otherwise set them with `SyncEngine.configure(base:token:)` from the Xcode debugger.

## Check it on the iPhone

- **Push:** after you sign in and allow notifications, `/api/push/status` shows at least one token. Then `POST /api/check/run` from the Mac should wake the phone.
- **Calendar:** in Safari → Develop → [your iPhone] → the app's page, run `COSNative.calendarAccess('full')`, then `COSNative.createEvent({title, start, end})`. The event appears in the Calendar app.
- **Voice:** in the Talk tab, tap **🎤 Speak**, say something, tap **Stop**. The text appears in the message box. From the console: `COSNative.startRecording()`, then `COSNative.stopRecording()`.
- **Background:** lock the phone, trigger a check, then open the app and confirm the data is fresh.

## Limits

- Silent pushes are best effort, and iOS throttles them. Background refresh only speeds things up; opening the app is what reliably gets fresh data.
- EventKit only sees calendars synced to the phone. Google and Microsoft on the server stay the source of truth.
- Apple rejects plain web wrappers. The native features are what make the app acceptable for the App Store.
