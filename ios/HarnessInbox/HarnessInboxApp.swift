import SwiftUI
import UserNotifications
import UIKit

@MainActor
final class PushDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate, ObservableObject {
    @Published var token: String?
    @Published var destination: String?
    @Published var issue: String?

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken data: Data) {
        issue = nil
        token = data.map { String(format: "%02x", $0) }.joined()
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        issue = "系统未发放推送令牌。请检查签名和 Push Notifications 能力。"
    }

    func enable() async {
        do {
            let enabled = try await UNUserNotificationCenter.current()
                .requestAuthorization(options: [.alert, .badge, .sound])
            if enabled {
                issue = nil
                UIApplication.shared.registerForRemoteNotifications()
            } else {
                issue = "请在 iPhone 设置里允许 Team Harness 通知。"
            }
        } catch {
            issue = error.localizedDescription
        }
    }

    func resumeRegistration() async {
        let status = await UNUserNotificationCenter.current().notificationSettings().authorizationStatus
        if [.authorized, .provisional, .ephemeral].contains(status) {
            UIApplication.shared.registerForRemoteNotifications()
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            didReceive response: UNNotificationResponse) async {
        guard let id = response.notification.request.content.userInfo["task_id"] as? String,
              HarnessAPI.validTaskID(id) else { return }
        await MainActor.run { destination = id }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        [.banner, .list, .sound]
    }
}

@main
struct HarnessInboxApp: App {
    @UIApplicationDelegateAdaptor(PushDelegate.self) private var push

    var body: some Scene {
        WindowGroup { InboxView(push: push) }
    }
}
