import Capacitor
import UserNotifications

/// Capacitor 6 doesn't auto-register plugins compiled into the app target, so register them here.
/// Main.storyboard's Bridge View Controller uses this class (Custom Class: MainViewController, Module: App).
class MainViewController: CAPBridgeViewController {
    override open func capacitorDidLoad() {
        bridge?.registerPluginInstance(CalendarPlugin())
        bridge?.registerPluginInstance(VoicePlugin())
        // Capacitor's notification router is the notification-center delegate by now; wrap it.
        ProposalActions.shared.install()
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
