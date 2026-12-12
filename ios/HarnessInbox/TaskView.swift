import SwiftUI
import UIKit

struct TaskView: View {
    let api: HarnessAPI
    let id: String
    @State private var detail: TaskDetail?
    @State private var error: String?
    @State private var answer = ""
    @State private var reason = ""
    @State private var addingReason = false
    @State private var busy = false
    @State private var confirmRelease = false
    @State private var confirmPublication = false
    @State private var image: UIImage?
    @State private var preview: UIImage?
    @State private var receipt: PendingCommand?

    private struct PendingCommand {
        let signature: String
        let key: String
    }

    var body: some View {
        List {
            if let detail {
                Section {
                    Text(detail.title).font(.title2.weight(.semibold))
                    Text(status(detail)).font(.subheadline).foregroundStyle(.tint)
                    if let job = detail.job, !job.message.isEmpty { Text(job.message).foregroundStyle(.secondary) }
                }
                routingControls(detail)
                if let source = detail.source {
                    Section("需求系统需求 · 版本 \(source.version)") {
                        Text(source.requirement)
                        ForEach(0..<(source.images?.count ?? 0), id: \.self) { index in
                            Button("查看原图 \(index + 1)") { Task { await loadImage(index) } }
                        }
                        if let image {
                            Image(uiImage: image).resizable().scaledToFit().accessibilityLabel("需求系统原图")
                        }
                    }
                }
                if let investigation = detail.investigation {
                    Section("调查结果") {
                        if let match = investigation.match, !match.isEmpty { Text(match) }
                        if let assessment = investigation.assessment { Text(assessment) }
                        if let platform = investigation.platform {
                            Text(platform.name + " · " + platform.code).font(.headline)
                            Text(platform.source).font(.footnote).foregroundStyle(.secondary)
                        }
                        if let result = investigation.result, let evidence = result.evidence {
                            if let description = evidence.metricDescription { Text(description) }
                            Text(evidence.value?.formatted() ?? "无可用数值").font(.headline)
                        }
                        if let test = investigation.testOutput {
                            DisclosureGroup("测试结论") { Text(test).font(.footnote.monospaced()) }
                        }
                        if let scope = investigation.scope, !scope.isEmpty { Text(scope).font(.footnote.monospaced()) }
                        if let changes = investigation.changes, !changes.isEmpty {
                            Text("拟改范围").font(.headline)
                            ForEach(Array(changes.enumerated()), id: \.offset) { Text($0.element) }
                        }
                        if let criteria = investigation.criteria, !criteria.isEmpty {
                            Text("验收标准").font(.headline)
                            ForEach(Array(criteria.enumerated()), id: \.offset) { Text($0.element) }
                        }
                        if let steps = investigation.trajectory, !steps.isEmpty {
                            DisclosureGroup("调查步骤与证据") {
                                ForEach(steps) { Text($0.id + " · " + $0.action + " · " + $0.outcome) }
                            }
                        }
                    }
                }
                if let delivery = detail.events.last(where: { $0.kind == "report_delivery" })?.detail {
                    Section("开发与测试结果") {
                        Text(delivery.dataMode == "fixture" ? "合成数据预览" : "真实数据预览")
                            .font(.headline)
                        if let date = delivery.previewDate { Text("测试日期 " + date) }
                        ForEach(delivery.checks ?? [], id: \.self) { Text($0) }
                        if let diff = delivery.diff {
                            DisclosureGroup("查看代码差异") { Text(diff).font(.caption.monospaced()) }
                        }
                        Button("查看报表预览") { Task { await loadPreview() } }
                        if let preview {
                            Image(uiImage: preview).resizable().scaledToFit().accessibilityLabel("报表预览")
                        }
                    }
                }
                if let receipt = detail.events.last(where: { $0.kind == "release_rehearsal" })?.detail {
                    Section("发版演练回执") {
                        Text(receipt.outcome ?? "已完成").font(.headline)
                        ForEach(receipt.checks ?? [], id: \.self) { Text($0) }
                        if let status = receipt.productionStatus { Text(status).foregroundStyle(.secondary) }
                    }
                }
                if let published = detail.events.last(where: {
                    ["publication_run", "publication_verify"].contains($0.kind)
                })?.detail {
                    Section("正式发布回执") {
                        switch published.status {
                        case "deployed": Text("已部署，等待正式日报核验")
                        case "verified": Text("正式日报核验通过")
                        case "pending": Text("等待首份正式日报")
                        default: Text(published.reason ?? "待核对发布状态")
                        }
                        if let receipt = published.receipt, !receipt.isEmpty { Text(receipt) }
                        if let reference = published.reportReference, !reference.isEmpty { Text(reference) }
                    }
                }
                actions(detail)
            } else if error == nil {
                ProgressView("加载任务")
            }
            if let error {
                Section {
                    Text(error).foregroundStyle(.red)
                    Button("刷新任务") { Task { await load() } }
                }
            }
        }
        .navigationTitle("任务详情")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await load() }
        .task {
            await load()
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(3))
                if Task.isCancelled { return }
                if !busy && (detail?.job?.status == "running" || detail?.job?.status == "queued") { await load() }
            }
        }
    }

    @ViewBuilder
    private func routingControls(_ detail: TaskDetail) -> some View {
        if let categories = detail.categories, let models = detail.modelOptions {
            let classification = detail.routing?.classification
            let provider = detail.routing?.settings.provider ?? "codex"
            let fallback = detail.routing?.settings.fallback ?? true
            let locked = busy || ["queued", "running"].contains(detail.job?.status ?? "")
            Section("任务分类与模型") {
                Menu {
                    ForEach(categories.keys.sorted(), id: \.self) { category in
                        Button(categories[category] ?? category) {
                            Task { await send(detail, "set_classification", category: category) }
                        }
                    }
                } label: {
                    LabeledContent("任务类型", value: categories[classification?.category ?? "unclassified"] ?? "待分类")
                }.disabled(locked)
                if let subtype = classification?.subtype, !subtype.isEmpty { Text(subtype) }
                if let reason = classification?.reason { Text(reason).foregroundStyle(.secondary) }
                Menu {
                    ForEach(models.keys.sorted(), id: \.self) { next in
                        Button("\(next) · \(models[next] ?? "")") {
                            Task { await send(detail, "set_model", provider: next, fallback: fallback) }
                        }
                    }
                } label: {
                    LabeledContent("选用模型", value: "\(provider) · \(models[provider] ?? "")")
                }.disabled(locked)
                Toggle("Codex 失败后用 DeepSeek", isOn: Binding(get: { fallback }, set: { value in
                    Task { await send(detail, "set_model", provider: provider, fallback: value) }
                })).disabled(locked || provider != "codex")
                ForEach(detail.modelAttempts ?? []) { attempt in
                    let stage = attempt.stage == "classification" ? "分类" : "调查"
                    let result = ["succeeded": "已调用", "failed": "失败", "blocked": "未调用"][attempt.result] ?? attempt.result
                    Text("\(stage) · \(attempt.provider) · \(attempt.model) · \(result)")
                    if !attempt.reason.isEmpty { Text(attempt.reason).foregroundStyle(.secondary) }
                }
            }
        }
    }

    @ViewBuilder
    private func actions(_ detail: TaskDetail) -> some View {
        if detail.job?.status == "awaiting_instruction" ||
            (detail.job?.kind == "report_investigation" && detail.job?.status == "failed") {
            Button("开始调查") { Task { await send(detail, "start_investigation") } }.disabled(busy)
        } else if detail.job?.status == "needs_input" {
            Section("补充需求") {
                TextField("输入回复", text: $answer, axis: .vertical)
                Button("补充并继续") { Task { await send(detail, "clarify", answer: answer) } }
                    .disabled(busy || answer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        } else if detail.canDevelop == true && detail.job?.kind == "report_investigation"
                    && ["accepted", "awaiting_review"].contains(detail.status) {
            Button(detail.status == "accepted" ? "开始开发与测试" : "接受计划并开始开发") {
                Task { await send(detail, "start_development") }
            }.disabled(busy)
        } else if detail.canDevelop == true && detail.job?.kind == "report_delivery"
                    && detail.job?.status == "failed" {
            Button("重试开发与测试") { Task { await send(detail, "start_development") } }.disabled(busy)
        } else if (detail.job?.kind == "report_delivery" && detail.status == "accepted" &&
                   detail.events.last(where: { $0.kind == "report_delivery" })?.detail.dataMode == "fixture") ||
                    (detail.job?.kind == "report_delivery_live" && detail.job?.status == "failed") {
            if detail.realPreviewReady == true {
                Button("用真实数据复验") { Task { await send(detail, "start_real_preview") } }.disabled(busy)
            } else {
                Text("等待工作台配置 demo_metrics 只读连接。").font(.footnote).foregroundStyle(.secondary)
            }
        } else if let candidate = detail.publicationCandidate {
            Section("正式发版") {
                LabeledContent("目标", value: candidate.target)
                LabeledContent("代码基线", value: String(candidate.baseline.prefix(12)))
                LabeledContent("补丁摘要", value: String(candidate.patchSha256.prefix(12)))
                if let procedure = candidate.procedure { Text(procedure) }
                if let evidence = candidate.evidence { Text(evidence).foregroundStyle(.secondary) }
                Button("批准发版") { confirmPublication = true }.disabled(busy)
                    .confirmationDialog("批准当前版本正式发布到 (candidate.target)？",
                                        isPresented: $confirmPublication, titleVisibility: .visible) {
                        Button("批准发版") {
                            Task { await send(detail, "approve_publication", candidateID: candidate.id) }
                        }
                    }
            }
        } else if detail.canVerifyPublication == true {
            Button("核验正式日报") { Task { await send(detail, "verify_publication") } }.disabled(busy)
        } else if let candidate = detail.releaseCandidate {
            Section("发版审批") {
                LabeledContent("目标", value: candidate.target)
                LabeledContent("代码基线", value: String(candidate.baseline.prefix(12)))
                LabeledContent("补丁摘要", value: String(candidate.patchSha256.prefix(12)))
                Button("批准发版演练") { confirmRelease = true }.disabled(busy)
                    .confirmationDialog("批准这个版本进行本地发版演练？",
                                        isPresented: $confirmRelease, titleVisibility: .visible) {
                        Button("批准发版演练") {
                            Task { await send(detail, "approve_release_rehearsal", candidateID: candidate.id) }
                        }
                    }
            }
        } else if detail.status == "awaiting_review" {
            Section("验收") {
                Button("接受结果") { Task { await send(detail, "review", decision: "accept") } }.disabled(busy)
                if addingReason {
                    TextField("退回原因", text: $reason, axis: .vertical)
                    Button("确认退回", role: .destructive) {
                        Task { await send(detail, "review", decision: "reject", reason: reason) }
                    }.disabled(busy || reason.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                } else {
                    Button("退回并说明原因", role: .destructive) { addingReason = true }.disabled(busy)
                }
            }
        }
    }

    private func status(_ detail: TaskDetail) -> String {
        switch detail.status {
        case "awaiting_review": return "待验收"
        case "accepted": return "已接受"
        case "rejected": return "已退回"
        case "published": return "已发布并核验"
        case "release_pending":
            if ["queued", "running"].contains(detail.job?.status ?? "") { return "发布或核验中" }
            return "等待上线核验"
        default: break
        }
        switch detail.job?.status {
        case "awaiting_instruction": return "等待你的指令"
        case "needs_input": return "等待补充"
        case "running" where detail.job?.kind == "release_rehearsal": return "正在发版演练"
        case "queued" where detail.job?.kind == "release_rehearsal": return "等待发版演练"
        case "running": return ["report_delivery", "report_delivery_live"].contains(detail.job?.kind ?? "") ? "正在开发与测试" : "正在调查"
        case "queued": return ["report_delivery", "report_delivery_live"].contains(detail.job?.kind ?? "") ? "等待开发" : "准备调查"
        case "failed": return "执行失败"
        default: return "等待处理"
        }
    }

    private func load() async {
        do {
            let updated = try await api.task(id)
            if updated.events.last(where: { $0.kind == "report_delivery" })?.revision !=
                detail?.events.last(where: { $0.kind == "report_delivery" })?.revision {
                preview = nil
            }
            detail = updated
            error = nil
        }
        catch { self.error = error.localizedDescription }
    }

    private func loadImage(_ index: Int) async {
        do {
            let data = try await api.image(id, index: index)
            guard let preview = UIImage(data: data) else { throw APIError.message("无法打开这张图片。") }
            image = preview
        } catch { self.error = error.localizedDescription }
    }

    private func loadPreview() async {
        do {
            let data = try await api.preview(id)
            guard let image = UIImage(data: data) else { throw APIError.message("无法打开报表预览。") }
            preview = image
        } catch { self.error = error.localizedDescription }
    }

    private func send(_ task: TaskDetail, _ kind: String, answer: String? = nil,
                      decision: String? = nil, reason: String? = nil, candidateID: String? = nil,
                      category: String? = nil, provider: String? = nil, fallback: Bool? = nil) async {
        busy = true
        defer { busy = false }
        let signature = [String(task.revision), kind, answer ?? "", decision ?? "", reason ?? "", candidateID ?? "", category ?? "", provider ?? "", fallback.map { String($0) } ?? ""].joined(separator: "\u{0}")
        let key = receipt.flatMap { $0.signature == signature ? $0.key : nil } ?? UUID().uuidString
        receipt = PendingCommand(signature: signature, key: key)
        do {
            try await api.command(task, kind: kind, key: key, answer: answer, decision: decision, reason: reason, candidateID: candidateID,
                                  category: category, provider: provider, fallback: fallback)
            receipt = nil
            self.answer = ""
            self.reason = ""
            addingReason = false
            await load()
        } catch { self.error = error.localizedDescription }
    }
}
