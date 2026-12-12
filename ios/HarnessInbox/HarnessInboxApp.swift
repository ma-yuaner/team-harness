import SwiftUI
import UserNotifications
import UIKit

@MainActor
final class PushDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate, ObservableObject {
    @Published var token: String?
    @Published var destination: String?
    @Published var issue: String?
    @Published var authorization = "正在检查"
    @Published var registration = "未开始"

    func refreshAuthorization() async -> UNAuthorizationStatus {
        let status = await UNUserNotificationCenter.current().notificationSettings().authorizationStatus
        switch status {
        case .authorized: authorization = "已允许"
        case .provisional, .ephemeral: authorization = "临时授权"
        case .denied: authorization = "已拒绝"
        case .notDetermined: authorization = "尚未授权"
        @unknown default: authorization = "未知"
        }
        return status
    }

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken data: Data) {
        issue = nil
        registration = "已取得令牌"
        token = data.map { String(format: "%02x", $0) }.joined()
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        registration = "注册失败"
        let detail = error as NSError
        issue = "系统未发放推送令牌（\(detail.domain) \(detail.code)）。\(detail.localizedDescription)"
    }

    func enable() async {
        do {
            let enabled = try await UNUserNotificationCenter.current()
                .requestAuthorization(options: [.alert, .badge, .sound])
            _ = await refreshAuthorization()
            if enabled {
                issue = nil
                registration = "正在注册"
                UIApplication.shared.registerForRemoteNotifications()
            } else {
                issue = "请在 iPhone 设置里允许 Team Harness 通知。"
            }
        } catch {
            issue = error.localizedDescription
        }
    }

    func resumeRegistration() async {
        let status = await refreshAuthorization()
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
