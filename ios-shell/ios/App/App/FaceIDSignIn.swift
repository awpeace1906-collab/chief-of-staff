import UIKit
import WebKit
import LocalAuthentication
import Capacitor

/// Sign in with Face ID (or Touch ID, or the phone's passcode) instead of typing the access key.
///
/// After the principal signs in by typing the key, the app offers to keep it. It stores it once, in the Keychain
/// under `SyncEngine.tokenKey` (the access key is also the API token background sync uses), and sets
/// `cos.signin.faceid`. From then on, whenever the server shows `/login` (the 90-day session ran out, or the key
/// was reset), the app asks for Face ID and submits the saved key itself. Signing out skips the automatic prompt
/// once; a "Sign in with Face ID" button stays on the page. A saved key the server rejects is forgotten.
///
/// A small script on the server's pages reports page loads and form submits through the `cosSignIn` message
/// handler. Messages are only accepted from the main frame on the server's own origin.
final class FaceIDSignIn: NSObject, WKScriptMessageHandler {
    static let enabledKey = "cos.signin.faceid"
    private static let handlerName = "cosSignIn"

    private weak var controller: MainViewController?
    private var typedKey: String?        // typed into the form; saved only if that sign-in works
    private var autoSubmitted = false    // the last /login submit was ours, with the saved key
    private var skipAutoPrompt = false   // the principal just signed out
    private var prompting = false

    static var enabled: Bool {
        UserDefaults.standard.bool(forKey: enabledKey) && Keychain.get(SyncEngine.tokenKey) != nil
    }

    func install(in controller: MainViewController, webView: WKWebView) {
        self.controller = controller
        let content = webView.configuration.userContentController
        content.add(WeakHandler(self), name: Self.handlerName)
        content.addUserScript(WKUserScript(source: Self.pageScript, injectionTime: .atDocumentEnd, forMainFrameOnly: true))
    }

    private static let pageScript = """
    (function () {
      var h = window.webkit && webkit.messageHandlers && webkit.messageHandlers.\(handlerName);
      if (!h) return;
      document.addEventListener('submit', function (e) {
        var action = e.target.getAttribute('action');
        if (action === '/logout') h.postMessage({event: 'signedOut'});
        if (action === '/login') {
          var k = e.target.querySelector('input[name=key]');
          if (k && k.value) h.postMessage({event: 'submitted', key: k.value});
        }
      }, true);
      h.postMessage({event: 'page', path: location.pathname, error: /[?&]error=/.test(location.search)});
    })();
    """

    // MARK: Messages from the page

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame,
              let server = controller?.bridge?.config.serverURL,
              Self.origin(message.frameInfo.securityOrigin) == MainViewController.origin(of: server),
              let body = message.body as? [String: Any],
              let event = body["event"] as? String else { return }
        switch event {
        case "submitted":
            typedKey = body["key"] as? String
            autoSubmitted = false
        case "signedOut":
            skipAutoPrompt = true
        case "faceid":
            signIn()
        case "page":
            if body["path"] as? String == "/login" {
                loginPageShown(rejected: body["error"] as? Bool ?? false)
            } else {
                signedIn()
            }
        default:
            break
        }
    }

    private func loginPageShown(rejected: Bool) {
        if rejected && autoSubmitted {
            // The key was reset on the server; forget the saved one so the principal types the new key once.
            autoSubmitted = false
            forget()
            alert(title: "Type your access key", message: "The saved access key no longer works. Sign in with the new one, and the app will offer to save it.")
            return
        }
        if rejected { typedKey = nil }
        guard Self.enabled else { return }
        addFaceIDButton()
        if !rejected && !skipAutoPrompt { signIn() }
        skipAutoPrompt = false
    }

    private func signedIn() {
        autoSubmitted = false
        skipAutoPrompt = false
        guard let key = typedKey else { return }
        typedKey = nil
        if Self.enabled {
            if Keychain.get(SyncEngine.tokenKey) != key { save(key) }   // a new key after a reset
        } else {
            offerToSave(key)
        }
    }

    // MARK: Face ID

    private func signIn() {
        guard !prompting, Self.enabled else { return }
        prompting = true
        let context = LAContext()
        context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: "Sign in to Chief of Staff") { ok, _ in
            DispatchQueue.main.async {
                self.prompting = false
                guard ok, let key = Keychain.get(SyncEngine.tokenKey) else { return }
                self.submit(key)
            }
        }
    }

    private func submit(_ key: String) {
        guard let data = try? JSONSerialization.data(withJSONObject: [key]),
              let json = String(data: data, encoding: .utf8) else { return }
        autoSubmitted = true
        let js = "(function (k) { var i = document.querySelector('input[name=key]'); if (!i) return; i.value = k; i.form.submit(); })(\(json)[0]);"
        controller?.webView?.evaluateJavaScript(js)
    }

    private func addFaceIDButton() {
        let label = Self.methodName()
        let js = """
        (function () {
          var f = document.querySelector('form[action="/login"]');
          if (!f || document.getElementById('cos-faceid')) return;
          var b = document.createElement('button');
          b.type = 'button'; b.id = 'cos-faceid'; b.textContent = 'Sign in with \(label)';
          b.onclick = function () { webkit.messageHandlers.\(Self.handlerName).postMessage({event: 'faceid'}); };
          f.insertBefore(b, f.firstChild);
        })();
        """
        controller?.webView?.evaluateJavaScript(js)
    }

    // MARK: Saving the key

    private func offerToSave(_ key: String) {
        let method = Self.methodName()
        let sheet = UIAlertController(title: "Use \(method) to sign in?",
            message: "Keep your access key in this iPhone's Keychain and sign in with \(method) when your session ends, instead of typing it.",
            preferredStyle: .alert)
        sheet.addAction(UIAlertAction(title: "Not now", style: .cancel))
        sheet.addAction(UIAlertAction(title: "Use \(method)", style: .default) { _ in self.save(key) })
        controller?.present(sheet, animated: true)
    }

    private func save(_ key: String) {
        SyncEngine.configure(base: nil, token: key)
        UserDefaults.standard.set(true, forKey: Self.enabledKey)
    }

    private func forget() {
        Keychain.set(SyncEngine.tokenKey, "")
        UserDefaults.standard.set(false, forKey: Self.enabledKey)
    }

    private func alert(title: String, message: String) {
        let a = UIAlertController(title: title, message: message, preferredStyle: .alert)
        a.addAction(UIAlertAction(title: "OK", style: .default))
        controller?.present(a, animated: true)
    }

    // MARK: Helpers

    static func methodName() -> String {
        let context = LAContext()
        _ = context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: nil)
        switch context.biometryType {
        case .faceID: return "Face ID"
        case .touchID: return "Touch ID"
        default: return "Passcode"
        }
    }

    static func origin(_ o: WKSecurityOrigin) -> String {
        let defaultPort = o.port == 0 || (o.protocol == "http" && o.port == 80) || (o.protocol == "https" && o.port == 443)
        return defaultPort ? "\(o.protocol)://\(o.host.lowercased())" : "\(o.protocol)://\(o.host.lowercased()):\(o.port)"
    }
}

/// WKUserContentController keeps its handlers alive; this keeps it from keeping the controller alive.
private final class WeakHandler: NSObject, WKScriptMessageHandler {
    weak var target: WKScriptMessageHandler?
    init(_ target: WKScriptMessageHandler) { self.target = target }
    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        target?.userContentController(c, didReceive: m)
    }
}
