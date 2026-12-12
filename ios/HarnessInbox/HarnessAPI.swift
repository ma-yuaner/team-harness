import Foundation
import Security

struct Connection: Codable, Equatable {
    let address: URL
    let token: String

    init(address: String, token: String) throws {
        guard let parts = URLComponents(string: address.trimmingCharacters(in: .whitespacesAndNewlines)),
              parts.scheme?.lowercased() == "https", parts.host != nil,
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              parts.path.isEmpty || parts.path == "/", let url = parts.url,
              token.range(of: #"^[A-Za-z0-9]{32,}$"#, options: .regularExpression) != nil else {
            throw APIError.message("请输入 HTTPS 服务地址和有效的手机凭据。")
        }
        self.address = url
        self.token = token
    }
}

enum APIError: LocalizedError {
    case message(String)
    var errorDescription: String? {
        switch self { case .message(let text): return text }
    }
}

enum ConnectionKeychain {
    static let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: Bundle.main.bundleIdentifier ?? "com.example.harnessinbox",
        kSecAttrAccount as String: "harness-connection",
    ]

    static func load() -> Connection? {
        var result: CFTypeRef?
        let request = query.merging([kSecReturnData as String: true]) { _, new in new }
        guard SecItemCopyMatching(request as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data else { return nil }
        return try? JSONDecoder().decode(Connection.self, from: data)
    }

    static func save(_ connection: Connection) throws {
        let data = try JSONEncoder().encode(connection)
        let values: [String: Any] = [kSecValueData as String: data]
        let status = SecItemUpdate(query as CFDictionary, values as CFDictionary)
        if status == errSecSuccess { return }
        if status == errSecItemNotFound {
            var item = query.merging(values) { _, new in new }
            item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            if SecItemAdd(item as CFDictionary, nil) == errSecSuccess { return }
        }
        throw APIError.message("无法把连接保存到钥匙串。")
    }

    static func remove() throws {
        let status = SecItemDelete(query as CFDictionary)
        if status != errSecSuccess && status != errSecItemNotFound {
            throw APIError.message("无法从钥匙串清除连接。")
        }
    }
}

struct Notice: Decodable, Identifiable {
    let id: Int
    let taskId: String
    let kind: String
    let title: String
    let label: String
    let createdAt: String
    let apnsDelivery: String?
    let category: String?

    var categoryLabel: String? {
        ["report_change": "报表变更", "data_analysis": "数据查询／分析", "incident": "异常排查",
         "system_change": "系统功能变更", "unclassified": "待分类"][category ?? ""]
    }
}

struct TaskDetail: Decodable {
    struct Job: Decodable {
        let status: String
        let message: String
        let kind: String?
    }
    struct Source: Decodable {
        struct Image: Decodable { let size: Int }
        let demandId: String
        let version: Int
        let requirement: String
        let images: [Image]?
    }
    struct Event: Decodable, Identifiable {
        struct Detail: Decodable {
            let scope: String?
            let match: String?
            let question: String?
            let changes: [String]?
            let criteria: [String]?
            let trajectory: [Step]?
            let assessment: String?
            let testOutput: String?
            let platform: Platform?
            let result: ToolResult?
            let dataMode: String?
            let previewDate: String?
            let diff: String?
            let checks: [String]?
            let outcome: String?
            let productionStatus: String?
            let status: String?
            let reason: String?
            let receipt: String?
            let reportReference: String?
        }
        let revision: Int
        let kind: String
        let detail: Detail
        var id: Int { revision }
    }
    struct Platform: Decodable {
        let name: String
        let code: String
        let source: String
    }
    struct ToolResult: Decodable {
        struct Evidence: Decodable {
            let value: Double?
            let metricDescription: String?
        }
        let date: String?
        let evidence: Evidence?
    }
    struct ReleaseCandidate: Decodable {
        let id: String
        let target: String
        let baseline: String
        let patchSha256: String
        let procedure: String?
        let evidence: String?
    }
    struct Step: Decodable, Identifiable {
        let id: String
        let action: String
        let outcome: String
    }
    let id: String
    let title: String
    let status: String
    let revision: Int
    struct Routing: Decodable {
        struct Classification: Decodable {
            let category: String?
            let subtype: String?
            let reason: String?
        }
        struct Settings: Decodable {
            let provider: String?
            let fallback: Bool?
        }
        let classification: Classification
        let settings: Settings
    }

    struct ModelAttempt: Decodable, Identifiable {
        let id: Int
        let stage: String
        let provider: String
        let model: String
        let result: String
        let reason: String
    }

    let routing: Routing?
    let categories: [String: String]?
    let modelOptions: [String: String]?
    let modelAttempts: [ModelAttempt]?
    let canDevelop: Bool?
    let releaseCandidate: ReleaseCandidate?
    let publicationCandidate: ReleaseCandidate?
    let canVerifyPublication: Bool?
    let realPreviewReady: Bool?
    let job: Job?
    let source: Source?
    let events: [Event]

    var investigation: Event.Detail? {
        events.last(where: { ["investigation_run", "investigation_pending", "development_run", "run_tool"].contains($0.kind) })?.detail
    }
}

private final class NoRedirect: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

struct HarnessAPI {
    struct Notices: Decodable { let items: [Notice] }
    struct Reply: Decodable { let status: String }
    struct ErrorReply: Decodable { let error: String }

    let connection: Connection
    private static let session = URLSession(configuration: .ephemeral, delegate: NoRedirect(), delegateQueue: nil)

    static func validTaskID(_ id: String) -> Bool {
        id.range(of: #"^[a-f0-9]{32}$"#, options: .regularExpression) != nil
    }

    func notices() async throws -> [Notice] {
        let response: Notices = try await read("ios/notices")
        return response.items
    }

    func task(_ id: String) async throws -> TaskDetail {
        try requireTask(id)
        return try await read("ios/tasks/\(id)")
    }

    func image(_ id: String, index: Int) async throws -> Data {
        try requireTask(id)
        guard (0...9).contains(index) else { throw APIError.message("找不到这张图片。") }
        return try await request("ios/tasks/\(id)/images/\(index)")
    }

    func preview(_ id: String) async throws -> Data {
        try requireTask(id)
        return try await request("ios/tasks/\(id)/preview")
    }

    func command(_ task: TaskDetail, kind: String, key: String, answer: String? = nil,
                 decision: String? = nil, reason: String? = nil, candidateID: String? = nil,
                 category: String? = nil, provider: String? = nil, fallback: Bool? = nil) async throws {
        try requireTask(task.id)
        var body: [String: Any] = ["kind": kind, "key": key, "revision": task.revision]
        body["answer"] = answer
        body["decision"] = decision
        body["reason"] = reason
        body["candidate_id"] = candidateID
        body["category"] = category
        body["provider"] = provider
        body["fallback"] = fallback
        _ = try await request("ios/tasks/\(task.id)/commands", method: "POST", body: body)
    }

    func device(_ token: String, remove: Bool = false) async throws {
        _ = try await request("ios/device", method: remove ? "DELETE" : "POST", body: ["device_token": token])
    }

    private func requireTask(_ id: String) throws {
        guard Self.validTaskID(id) else { throw APIError.message("任务编号无效。") }
    }

    private func read<T: Decodable>(_ path: String) async throws -> T {
        let data = try await request(path)
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(T.self, from: data)
    }

    private func request(_ path: String, method: String = "GET", body: [String: Any]? = nil) async throws -> Data {
        var request = URLRequest(url: connection.address.appendingPathComponent(path))
        request.timeoutInterval = 15
        request.httpMethod = method
        request.setValue("Bearer " + connection.token, forHTTPHeaderField: "Authorization")
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let (data, response) = try await Self.session.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            let reply = try? JSONDecoder().decode(ErrorReply.self, from: data)
            throw APIError.message(reply?.error ?? "服务连接失败，请核对地址或刷新任务。")
        }
        return data
    }
}
