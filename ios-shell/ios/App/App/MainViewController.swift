import Capacitor
import UserNotifications

/// Capacitor 8 doesn't auto-register plugins compiled into the app target, so register them here.
/// Main.storyboard's Bridge View Controller uses this class (Custom Class: MainViewController, Module: App).
class MainViewController: CAPBridgeViewController {
    private let faceIDSignIn = FaceIDSignIn()

    override open func capacitorDidLoad() {
        bridge?.registerPluginInstance(CalendarPlugin())
        bridge?.registerPluginInstance(VoicePlugin())
        // Before the first page loads, so its script sees the sign-in page too.
        if let webView = webView { faceIDSignIn.install(in: self, webView: webView) }
        // Capacitor's notification router is the notification-center delegate by now; wrap it.
        ProposalActions.shared.install()
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        // Fires at launch and on every return to the foreground.
        NotificationCenter.default.addObserver(self, selector: #selector(loadServerPageIfNeeded),
                                               name: UIApplication.didBecomeActiveNotification, object: nil)
    }

    // MARK: First load

    private var checkingServerPage = false

    /// Make sure the web view shows the server's page, not a black screen or the "Can't reach" page.
    ///
    /// The web view's first load can fail while the Local Network prompt is still up (iOS may block it without
    /// ever showing the prompt), or because the server or Wi-Fi was down. Pinging `/health` from the app itself
    /// makes iOS show the prompt. Until the page is the server's, this pings every 5 seconds for a minute and loads
    /// the server URL as soon as it answers. It loads the URL rather than calling `reload()`, because after a
    /// failed first navigation the web view has no URL and `reload()` does nothing.
    @objc func loadServerPageIfNeeded() {
        guard !checkingServerPage, let server = bridge?.config.serverURL else { return }
        checkingServerPage = true
        Task { @MainActor in
            defer { checkingServerPage = false }
            for attempt in 0..<12 {
                if await showingServerPage(server) { return }
                // Give a load already under way ten seconds before replacing it.
                let stalled = !(webView?.isLoading ?? false) || attempt >= 2
                if await SyncEngine.shared.pingServer(server), stalled {
                    CAPLog.print("⚡️  Loading \(server.absoluteString) (first load failed or stalled)")
                    webView?.load(URLRequest(url: server))
                    return
                }
                try? await Task.sleep(nanoseconds: 5_000_000_000)
            }
        }
    }

    /// True when the committed page is from the server's origin. `webView.url` can't tell: during a stalled load
    /// it already shows the server URL while the screen is still blank.
    @MainActor private func showingServerPage(_ server: URL) async -> Bool {
        guard let webView = webView else { return true }
        let origin = try? await webView.evaluateJavaScript("location.origin") as? String
        return origin == Self.origin(of: server)
    }

    static func origin(of url: URL) -> String? {
        guard let scheme = url.scheme?.lowercased(), let host = url.host?.lowercased() else { return nil }
        let defaultPort = (scheme == "http" && url.port == 80) || (scheme == "https" && url.port == 443)
        if let port = url.port, !defaultPort { return "\(scheme)://\(host):\(port)" }
        return "\(scheme)://\(host)"
    }
}

/// Approve and Decline on a proposal alert (server: cos/push.py `alert_payload`, docs/setup/apns.md).
///
/// Category PROPOSAL carries the two buttons and two signed one-tap links; the button posts its link to
/// `<server>/a/<link>?via=apns` straight from the notification, without opening the app. Both buttons need the
/// phone unlocked. PROPOSAL_OPEN (an email draft, whose text isn't on the notification, or a summary) has no
/// buttons. Everything else, including a tap on the notification itself, goes on to Capacitor, so the web app's
/// `pushNotificationActionPerformed` still fires.
final class ProposalActions: NSObject, UNUserNotificationCenterDelegate {
    static let shared = ProposalActions()
    static let approveId = "APPROVE"
    static let declineId = "DECLINE"

    private weak var next: UNUserNotificationCenterDelegate?
    private var installed = false

    func install() {
        guard !installed else { return }
        installed = true
        let center = UNUserNotificationCenter.current()
        let approve = UNNotificationAction(identifier: Self.approveId, title: "Approve", options: [.authenticationRequired])
        let decline = UNNotificationAction(identifier: Self.declineId, title: "Decline",
                                           options: [.authenticationRequired, .destructive])
        center.setNotificationCategories([
            UNNotificationCategory(identifier: "PROPOSAL", actions: [approve, decline], intentIdentifiers: []),
            UNNotificationCategory(identifier: "PROPOSAL_OPEN", actions: [], intentIdentifiers: []),
        ])
        next = center.delegate
        center.delegate = self
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        if let next = next, next.responds(to: #selector(userNotificationCenter(_:willPresent:withCompletionHandler:))) {
            next.userNotificationCenter?(center, willPresent: notification, withCompletionHandler: completionHandler)
        } else {
            completionHandler([.banner, .list, .sound])
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        let info = response.notification.request.content.userInfo
        let key = response.actionIdentifier == Self.approveId ? "approve" :
                  response.actionIdentifier == Self.declineId ? "decline" : nil
        guard let key = key, let link = info[key] as? String else {
            if let next = next, next.responds(to: #selector(userNotificationCenter(_:didReceive:withCompletionHandler:))) {
                next.userNotificationCenter?(center, didReceive: response, withCompletionHandler: completionHandler)
            } else {
                completionHandler()
            }
            return
        }
        let title = response.notification.request.content.title
        Task {
            let ok = await Self.answer(link: link)
            Self.confirm(ok: ok, approved: key == "approve", title: title)
            completionHandler()
        }
    }

    /// POST the signed link. No API token: the link is the authorization, and it works once.
    static func answer(link: String) async -> Bool {
        guard let base = SyncEngine.baseURL(),
              let escaped = link.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "/a/\(escaped)?via=apns", relativeTo: base) else { return false }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.timeoutInterval = 20
        guard let (_, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse else { return false }
        return http.statusCode == 200
    }

    /// A short local notification saying whether it worked, so the principal never has to wonder.
    static func confirm(ok: Bool, approved: Bool, title: String) {
        let content = UNMutableNotificationContent()
        content.title = ok ? (approved ? "Approved" : "Declined") : "Couldn't answer that"
        content.body = ok ? title : "It may have been answered already, or the link expired. Open the app to check."
        content.threadIdentifier = "proposals"
        let req = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(req)
    }
}
