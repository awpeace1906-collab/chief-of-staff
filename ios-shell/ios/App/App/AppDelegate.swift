import UIKit
import BackgroundTasks
import UserNotifications
import Capacitor

@UIApplicationMain
class AppDelegate: UIResponder, UIApplicationDelegate {

    /// Background task ids: the bundle id plus a suffix. Info.plist lists the same two under
    /// BGTaskSchedulerPermittedIdentifiers as $(PRODUCT_BUNDLE_IDENTIFIER).refresh / .process.
    static var bundleId: String { Bundle.main.bundleIdentifier ?? "chiefofstaff" }
    static var refreshTaskId: String { bundleId + ".refresh" }
    static var processTaskId: String { bundleId + ".process" }

    static let apnsTokenKey = "cos.apns.token"

    func application(_ application: UIApplication, didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?) -> Bool {
        registerBackgroundTasks()
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .badge, .sound]) { granted, _ in
            // Silent (content-available) pushes need only remote-notification registration, so register either way.
            DispatchQueue.main.async { application.registerForRemoteNotifications() }
            _ = granted
        }
        return true
    }

    /// Called by SceneDelegate.sceneDidEnterBackground (with scenes, applicationDidEnterBackground isn't).
    func scheduleBackgroundWork() {
        scheduleRefresh()
        scheduleProcessing()
    }

    // The local network prompt and the web view's first-load retry live in MainViewController.loadServerPageIfNeeded.

    // MARK: Scenes

    func application(_ application: UIApplication, configurationForConnecting connectingSceneSession: UISceneSession,
                     options: UIScene.ConnectionOptions) -> UISceneConfiguration {
        UISceneConfiguration(name: "Default Configuration", sessionRole: connectingSceneSession.role)
    }

    // MARK: Background tasks

    private func registerBackgroundTasks() {
        BGTaskScheduler.shared.register(forTaskWithIdentifier: Self.refreshTaskId, using: nil) { task in
            self.handle(task)
            self.scheduleRefresh()
        }
        BGTaskScheduler.shared.register(forTaskWithIdentifier: Self.processTaskId, using: nil) { task in
            self.handle(task)
        }
    }

    private func handle(_ task: BGTask) {
        let work = Task {
            await SyncEngine.shared.runOnce()
            task.setTaskCompleted(success: !Task.isCancelled)
        }
        task.expirationHandler = { work.cancel() }
    }

    func scheduleRefresh() {
        let request = BGAppRefreshTaskRequest(identifier: Self.refreshTaskId)
        request.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)  // no sooner than 15 minutes out
        try? BGTaskScheduler.shared.submit(request)
    }

    func scheduleProcessing() {
        let request = BGProcessingTaskRequest(identifier: Self.processTaskId)
        request.requiresNetworkConnectivity = true
        request.requiresExternalPower = false
        request.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(request)
    }

    // MARK: Remote notifications

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        let hex = deviceToken.map { String(format: "%02x", $0) }.joined()
        UserDefaults.standard.set(hex, forKey: Self.apnsTokenKey)
        // Hand it to Capacitor so the JS `registration` event fires (COSNative.registerPush posts it to the server).
        NotificationCenter.default.post(name: .capacitorDidRegisterForRemoteNotifications, object: deviceToken)
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        NotificationCenter.default.post(name: .capacitorDidFailToRegisterForRemoteNotifications, object: error)
    }

    func application(_ application: UIApplication, didReceiveRemoteNotification userInfo: [AnyHashable: Any],
                     fetchCompletionHandler completionHandler: @escaping (UIBackgroundFetchResult) -> Void) {
        Task {
            await SyncEngine.shared.runOnce()
            completionHandler(.newData)
        }
    }

    // MARK: Capacitor hooks (kept from the generated file; with scenes, SceneDelegate gets these first)

    func application(_ app: UIApplication, open url: URL, options: [UIApplication.OpenURLOptionsKey: Any] = [:]) -> Bool {
        return ApplicationDelegateProxy.shared.application(app, open: url, options: options)
    }

    func application(_ application: UIApplication, continue userActivity: NSUserActivity, restorationHandler: @escaping ([UIUserActivityRestoring]?) -> Void) -> Bool {
        return ApplicationDelegateProxy.shared.application(application, continue: userActivity, restorationHandler: restorationHandler)
    }

}
