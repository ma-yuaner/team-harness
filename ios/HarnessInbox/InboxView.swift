import SwiftUI
import UIKit

private let accent = Color(red: 0.09, green: 0.38, blue: 0.37)

struct InboxView: View {
    @ObservedObject var push: PushDelegate
    @Environment(\.scenePhase) private var phase
    @State private var connection = ConnectionKeychain.load()
    @State private var address = ""
    @State private var credential = ""
    @State private var notices: [Notice] = []
    @State private var path: [String] = []
    @State private var message: String?
    @State private var busy = false
    @State private var registeredToken: String?
    @State private var showSettings = false
    @AppStorage("nativePushEnabled") private var pushEnabled = false

    var body: some View {
        NavigationStack(path: $path) {
            Group {
                if let connection {
                    inbox
                        .navigationDestination(for: String.self) {
                            TaskView(api: HarnessAPI(connection: connection), id: $0)
                        }
                } else {
                    signIn
                }
            }
            .toolbar {
                if connection != nil {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("设置", systemImage: "gearshape") { showSettings = true }
                            .labelStyle(.iconOnly)
                    }
                }
            }
        }
        .tint(accent)
        .sheet(isPresented: $showSettings) { settings }
        .task(id: connection?.address) {
            if connection != nil {
                await reload()
                if pushEnabled { await push.resumeRegistration() }
                openPush()
            }
        }
        .onChange(of: push.destination) { _, _ in openPush() }
        .onChange(of: push.token) { _, _ in Task { await registerDevice() } }
        .onChange(of: phase) { _, value in
            if value == .active && connection != nil { Task { await reload() } }
        }
    }

    private var signIn: some View {
        Form {
            Section {
                TextField("https://你的 Harness 地址", text: $address)
                    .keyboardType(.URL).textContentType(.URL)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                SecureField("手机访问凭据", text: $credential)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
            } header: { Text("连接工作台") }
            if let message { Text(message).foregroundStyle(.red) }
            Button("连接 Harness") { Task { await connect() } }.disabled(busy)
        }
        .navigationTitle("Team Harness")
    }

    private var inbox: some View {
        List {
            if let message { Text(message).font(.footnote).foregroundStyle(.red) }
            if notices.isEmpty {
                ContentUnavailableView("暂无通知", systemImage: "tray",
                                       description: Text("需求系统提交的新需求会出现在这里。"))
            }
            ForEach(notices) { notice in
                NavigationLink(value: notice.taskId) {
                    HStack(alignment: .top, spacing: 13) {
                        Image(systemName: icon(for: notice.kind))
                            .foregroundStyle(notice.kind == "failed" ? Color.red : accent)
                            .frame(width: 24)
                            .accessibilityHidden(true)
                        VStack(alignment: .leading, spacing: 5) {
                            Text(notice.title).font(.headline)
                            Text([notice.categoryLabel, notice.label].compactMap { $0 }.joined(separator: " · ")).font(.subheadline).foregroundStyle(.secondary)
                            if let date = noticeDate(notice.createdAt) {
                                Text(date.formatted(.dateTime.month().day().hour().minute()))
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                    .padding(.vertical, 6)
                }
            }
        }
        .listStyle(.plain)
        .navigationTitle("任务收件箱")
        .refreshable { await reload() }
    }

    private var settings: some View {
        NavigationStack {
            Form {
                if let connection { Text(connection.address.host ?? connection.address.absoluteString) }
                LabeledContent("系统授权", value: push.authorization)
                LabeledContent("APNs 令牌", value: push.registration)
                LabeledContent("服务端登记", value: registeredToken == nil ? "未登记" : "已登记")
                Button("开启系统通知") {
                    Task {
                        pushEnabled = true
                        await push.enable()
                        await registerDevice()
                    }
                }
                if let issue = push.issue { Text(issue).foregroundStyle(.red).font(.footnote) }
                if registeredToken != nil {
                    Button("撤销此设备的推送") { Task { await revokeDevice() } }
                }
                if let message { Text(message).foregroundStyle(.red).font(.footnote) }
                Button("退出连接", role: .destructive) { Task { await disconnect() } }
            }
            .task { _ = await push.refreshAuthorization() }
            .navigationTitle("连接与通知")
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("完成") { showSettings = false } } }
        }
    }

    private func noticeDate(_ timestamp: String) -> Date? {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = formatter.date(from: timestamp) { return date }
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.date(from: timestamp)
    }

    private func icon(for kind: String) -> String {
        switch kind {
        case "new_request": return "tray"
        case "needs_input": return "questionmark.bubble"
        case "delivery_ready": return "checkmark.circle"
        default: return "exclamationmark.circle"
        }
    }

    private func connect() async {
        busy = true
        defer { busy = false }
        do {
            let candidate = try Connection(address: address, token: credential.trimmingCharacters(in: .whitespacesAndNewlines))
            notices = try await HarnessAPI(connection: candidate).notices()
            try ConnectionKeychain.save(candidate)
            connection = candidate
            credential = ""
            message = nil
            await registerDevice()
        } catch { message = error.localizedDescription }
    }

    private func reload() async {
        guard let connection else { return }
        do {
            let incoming = try await HarnessAPI(connection: connection).notices()
            guard self.connection == connection else { return }
            notices = incoming
            message = nil
        } catch {
            if self.connection == connection { message = error.localizedDescription }
        }
    }

    private func openPush() {
        guard connection != nil, let id = push.destination else { return }
        path = [id]
        push.destination = nil
        Task { await reload() }
    }

    private func registerDevice() async {
        guard pushEnabled, let connection, let token = push.token, token != registeredToken else { return }
        do {
            try await HarnessAPI(connection: connection).device(token)
            if self.connection == connection { registeredToken = token }
        } catch { message = error.localizedDescription }
    }

    private func revokeDevice() async {
        guard let connection, let token = registeredToken ?? push.token else { return }
        do {
            try await HarnessAPI(connection: connection).device(token, remove: true)
            pushEnabled = false
            UIApplication.shared.unregisterForRemoteNotifications()
            registeredToken = nil
            push.token = nil
            message = nil
        } catch { message = error.localizedDescription }
    }

    private func disconnect() async {
        do {
            if let connection, let token = registeredToken ?? push.token {
                try await HarnessAPI(connection: connection).device(token, remove: true)
            }
            try ConnectionKeychain.remove()
            pushEnabled = false
            UIApplication.shared.unregisterForRemoteNotifications()
            registeredToken = nil
            push.token = nil
            connection = nil
            notices = []
            path = []
            showSettings = false
            message = nil
        } catch { message = error.localizedDescription }
    }
}
