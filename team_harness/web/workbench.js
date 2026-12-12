const categoryLabels = {report_change: "报表变更", data_analysis: "数据查询／分析", incident: "异常排查", system_change: "系统功能变更", unclassified: "待分类"};
"use strict";

const byId = id => document.getElementById(id);
const labels = {
  ready: "等待执行", queued: "等待执行", running: "正在执行", awaiting_instruction: "等待你的指令",
  needs_input: "需补充", failed: "查询失败", awaiting_review: "待验收",
  accepted: "已接受", rejected: "已退回",
};
const eventLabels = {created: "创建任务", run_tool: "选定指标并查数", development_run: "开发及测试完成", investigation_run: "只读调查完成", investigation_pending: "调查暂停，等待补充", start_investigation: "下令开始只读调查", clarify: "补充需求", review: "人工验收"};

let token = sessionStorage.getItem("workbench-token") || "";
const deepLink = new URLSearchParams(location.search).get("task") || "";
let activeId = /^[a-f0-9]{32}$/.test(deepLink) ? deepLink : "";
if (activeId) byId("task-drawer").open = true;
let previousDetail = "";
let refreshing = false;
let importSnapshot = null;
const taskTurns = new Map();

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function showNotice(message = "") {
  byId("notice").textContent = message;
  byId("notice").hidden = !message;
}

function showLogin(loggedIn) {
  byId("connect").hidden = loggedIn;
  byId("workbench").hidden = !loggedIn;
  byId("disconnect").hidden = !loggedIn;
}

async function api(path, payload) {
  const headers = {Authorization: "Bearer " + token};
  const options = {headers, cache: "no-store"};
  if (payload !== undefined) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(payload);
  }
  const response = await fetch(path, options);
  const body = await response.json();
  if (response.status === 401) {
    token = "";
    sessionStorage.removeItem("workbench-token");
    showLogin(false);
    throw new Error("令牌不匹配，请重新输入。");
  }
  if (!response.ok) throw new Error(body.error || "请求未完成，请重试。");
  return body;
}

function statusLabel(status, jobStatus) {
  return labels[status === "ready" && jobStatus ? jobStatus : status] || status;
}

function renderList(tasks) {
  const list = byId("tasks");
  list.replaceChildren();
  byId("no-tasks").hidden = tasks.length > 0;
  for (const task of tasks) {
    const item = element("li");
    const button = element("button", task.title, "task");
    button.type = "button";
    button.setAttribute("aria-current", String(task.id === activeId));
    button.append(element("span", [categoryLabels[task.category], statusLabel(task.status, task.job_status)].filter(Boolean).join(" · ")));
    button.addEventListener("click", () => {
      activeId = task.id;
      refresh();
    });
    item.append(button);
    list.append(item);
  }
}

function addField(fields, label, value) {
  fields.append(element("dt", label, "muted"), element("dd", value));
}

function commandKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, "0")).join("");
}

function makeClarificationForm(task) {
  const form = element("form", undefined, "review-form");
  const label = element("label", "补充需求");
  label.htmlFor = "clarification";
  const input = element("textarea");
  input.id = "clarification";
  input.rows = 2;
  input.maxLength = 400;
  input.required = true;
  const button = element("button", "提交补充并继续");
  button.type = "submit";
  form.append(label, input, button);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const answer = input.value.trim();
    if (!answer) return showNotice("请输入补充内容。");
    button.disabled = true;
    try {
      await api("/tasks/" + task.id + "/commands", {
        kind: "clarify", key: commandKey(), revision: task.revision, answer,
      });
      showNotice();
      await refresh();
    } catch (error) {
      showNotice(error.message);
      button.disabled = false;
    }
  });
  return form;
}

function makeReviewActions(task) {
  const wrapper = element("div");
  const actions = element("div", undefined, "actions");
  const accept = element("button", "接受结果");
  const reject = element("button", "退回并说明原因", "secondary");
  const form = element("form", undefined, "review-form");
  const label = element("label", "退回原因");
  label.htmlFor = "review-reason";
  const reason = element("textarea");
  reason.id = "review-reason";
  reason.rows = 2;
  reason.maxLength = 400;
  reason.required = true;
  const confirm = element("button", "确认退回");
  confirm.type = "submit";
  accept.type = reject.type = "button";
  form.hidden = true;
  form.append(label, reason, confirm);
  actions.append(accept, reject);
  wrapper.append(actions, form);

  async function review(decision) {
    const payload = {kind: "review", key: commandKey(), revision: task.revision, decision};
    if (decision === "reject") {
      payload.reason = reason.value.trim();
      if (!payload.reason) return showNotice("请输入退回原因。");
    }
    accept.disabled = reject.disabled = confirm.disabled = true;
    try {
      await api("/tasks/" + task.id + "/commands", payload);
      showNotice();
      await refresh();
    } catch (error) {
      showNotice(error.message);
      accept.disabled = reject.disabled = confirm.disabled = false;
    }
  }

  accept.addEventListener("click", () => review("accept"));
  reject.addEventListener("click", () => {
    form.hidden = false;
    reason.focus();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    review("reject");
  });
  return wrapper;
}

function renderRouting(task, panel) {
  if (!task.categories || !task.model_options) return;
  const classification = task.routing?.classification;
  const settings = task.routing?.settings || {};
  const provider = settings.provider || "codex";
  const fallback = settings.fallback ?? true;
  const locked = ["queued", "running"].includes(task.job?.status);
  const section = element("section", undefined, "evidence-details");
  section.append(element("h3", "任务分类与模型"));

  async function save(control, kind, data) {
    control.disabled = true;
    try {
      await api("/tasks/" + task.id + "/commands", {
        kind, ...data, key: commandKey(), revision: task.revision,
      });
      showNotice();
      await refresh();
    } catch (error) {
      showNotice(error.message);
      previousDetail = "";
      await refresh();
    } finally {
      control.disabled = false;
    }
  }

  function picker(label, choices, selected, change) {
    const wrapper = element("label", label + " ");
    const select = element("select");
    for (const [value, name] of Object.entries(choices)) {
      const option = element("option", name);
      option.value = value;
      select.append(option);
    }
    select.value = selected;
    select.disabled = locked;
    select.addEventListener("change", () => change(select));
    wrapper.append(select);
    const row = element("p");
    row.append(wrapper);
    section.append(row);
  }

  picker("任务类型", task.categories, classification?.category || "unclassified",
    select => save(select, "set_classification", {category: select.value}));
  const basis = [classification?.subtype, classification?.reason].filter(Boolean);
  if (basis.length) section.append(element("p", basis.join(" · ")));
  const models = Object.fromEntries(Object.entries(task.model_options).map(([key, model]) => [key, key + " · " + model]));
  picker("选用模型", models, provider, select => save(select, "set_model", {provider: select.value, fallback}));
  const toggle = element("input");
  toggle.type = "checkbox";
  toggle.checked = fallback;
  toggle.disabled = locked || provider !== "codex";
  toggle.addEventListener("change", () => save(toggle, "set_model", {provider, fallback: toggle.checked}));
  const label = element("label", "Codex 失败后用 DeepSeek ");
  label.append(toggle);
  section.append(label);
  for (const attempt of task.model_attempts || []) {
    const stage = attempt.stage === "classification" ? "分类" : "调查";
    const status = {succeeded: "已调用", failed: "失败", blocked: "未调用"}[attempt.result];
    section.append(element("p", [stage, attempt.provider, attempt.model, status, attempt.reason].filter(Boolean).join(" · ")));
  }
  panel.append(section);
}

function renderDetail(task) {
  const signature = JSON.stringify(task);
  if (signature === previousDetail) return;
  previousDetail = signature;
  const panel = byId("detail");
  panel.replaceChildren(
    element("h2", task.title),
    element("p", statusLabel(task.status, task.job?.status), "muted"),
  );
  renderRouting(task, panel);
  if (task.source) {
    const source = element("details", undefined, "evidence-details");
    source.append(element("summary", "需求系统来源 · " + task.source.demand_id + " · 版本 " + task.source.version),
      element("pre", task.source.requirement));
    for (const [index] of (task.source.images || []).entries()) {
      const item = element("button", "查看原图 " + (index + 1), "secondary");
      item.type = "button";
      item.addEventListener("click", async () => {
        try {
          const response = await fetch("/tasks/" + task.id + "/images/" + index, {
            headers: {Authorization: "Bearer " + token},
          });
          if (!response.ok) throw new Error("图片读取失败");
          const url = URL.createObjectURL(await response.blob());
          const preview = element("img");
          preview.alt = "需求系统报表原图 " + (index + 1);
          preview.style.maxWidth = "100%";
          preview.addEventListener("load", () => URL.revokeObjectURL(url), {once: true});
          preview.addEventListener("error", () => URL.revokeObjectURL(url), {once: true});
          preview.src = url;
          item.replaceWith(preview);
        } catch {
          item.textContent = "图片读取失败，点击重试";
        }
      });
      source.append(item);
    }
    panel.append(source);
  }
  if (task.job?.message) {
    panel.append(element("p", task.job.message));
    if (task.job.status === "awaiting_instruction" || (task.job.kind === "report_investigation" && task.job.status === "failed")) {
      const start = element("button", "开始调查");
      start.type = "button";
      start.addEventListener("click", async () => {
        start.disabled = true;
        try {
          await api("/tasks/" + task.id + "/commands", {
            kind: "start_investigation", key: commandKey(), revision: task.revision,
          });
          showNotice();
          await refresh();
        } catch (error) {
          showNotice(error.message);
          start.disabled = false;
        }
      });
      panel.append(start);
    } else if (["development_demo", "report_investigation", "classify_demand"].includes(task.job.kind) && task.job.status === "needs_input") {
      panel.append(makeClarificationForm(task));
    } else if (task.job.kind !== "report_investigation") {
      const retry = element("button", "用原问题创建新任务", "secondary");
      retry.type = "button";
      retry.addEventListener("click", () => {
        byId("kind").value = task.job.kind;
        updateQuestionLabel();
        byId("question").value = task.title;
        byId("question").focus();
      });
      panel.append(retry);
    }
  }
  const run = task.events.find(event => event.kind === "run_tool");
  const result = run?.detail?.result;
  const evidence = result?.evidence;
  if (evidence) {
    const card = element("div", undefined, "result");
    const value = evidence.value !== null ? String(evidence.value)
      : evidence.status === "no_data" ? "该日无数据" : "该日指标为空";
    const fields = element("dl");
    addField(fields, "业务日期", result.date);
    addField(fields, "数据来源", evidence.source_description);
    addField(fields, "统计口径", evidence.metric_description);
    card.append(element("p", value, "value"), fields);
    panel.append(card);
  }
  const delivery = task.events.find(event => event.kind === "development_run")?.detail;
  if (delivery) {
    const card = element("div", undefined, "result");
    const fields = element("dl");
    addField(fields, "任务类型", delivery.task_type);
    addField(fields, "需求判断", delivery.assessment);
    if (delivery.executor) addField(fields, "执行者", delivery.executor);
    addField(fields, "修改范围", delivery.scope);
    const criteria = element("ol");
    for (const criterion of delivery.criteria) criteria.append(element("li", criterion));
    const steps = element("ol");
    for (const step of delivery.steps) steps.append(element("li", step));
    card.append(element("h3", "模拟交付"), fields, element("h3", "验收标准"), criteria,
      element("h3", "执行步骤"), steps);
    for (const [label, content] of [["查看代码差异", delivery.diff],
      ["查看测试证据", delivery.test_command + "\n" + delivery.test_output]]) {
      const details = element("details", undefined, "evidence-details");
      details.append(element("summary", label), element("pre", content));
      card.append(details);
    }
    panel.append(card);
  }
  const investigation = [...task.events].reverse().find(event =>
    ["investigation_run", "investigation_pending"].includes(event.kind))?.detail;
  if (investigation) {
    const card = element("div", undefined, "result");
    const fields = element("dl");
    if (investigation.engine) addField(fields, "判断模式", investigation.engine);
    addField(fields, "项目", investigation.project);
    addField(fields, "脚本", investigation.scope);
    addField(fields, "定位依据", investigation.match);
    addField(fields, "Git 基线", investigation.baseline);
    if (investigation.platform) {
      addField(fields, "平台", investigation.platform.name + " / " + investigation.platform.code);
      addField(fields, "字典来源", investigation.platform.source);
    }
    addField(fields, "已加载知识", investigation.knowledge.map(item => item.path + " · " + item.sha256.slice(0, 12)).join("、"));
    card.append(element("h3", "只读调查与变更计划"), fields);
    for (const [label, values] of [["拟改范围", investigation.changes], ["验收标准", investigation.criteria],
      ["项目规则", investigation.project_rules || []]]) {
      const list = element("ul");
      for (const value of values) list.append(element("li", value));
      card.append(element("h4", label), list);
    }
    if (investigation.trajectory?.length) {
      const evidence = element("details", undefined, "evidence-details");
      evidence.append(element("summary", "调查步骤与证据"));
      const steps = element("ol");
      for (const step of investigation.trajectory) {
        const locations = step.lines?.length ? " · 行 " + step.lines.join(", ") : "";
        steps.append(element("li", step.id + " · " + step.action + " · " + step.query + " → " + step.outcome + locations));
      }
      evidence.append(steps);
      card.append(evidence);
    }
    card.append(element("p", investigation.review, "muted"));
    panel.append(card);
  }
  panel.append(element("h3", "执行记录"));
  const history = element("ol");
  for (const event of task.events) {
    let text = eventLabels[event.kind] || event.kind;
    let itemDetail = "";
    if (event.kind === "run_tool" && result?.source) {
      text += " · " + result.source + " / " + result.metric;
    }
    if (event.kind === "clarify") {
      itemDetail = "追问：" + event.detail.question + " 回复：" + event.detail.answer;
    }
    if (event.kind === "review") {
      text += event.detail.decision === "accept" ? " · 已接受" : " · 已退回";
      if (event.detail.reason) text += " · " + event.detail.reason;
    }
    const time = new Date(event.recorded_at);
    const item = element("li", text);
    if (itemDetail) item.append(element("p", itemDetail, "muted"));
    item.append(element("span", " · " + time.toLocaleString("zh-CN"), "muted"));
    history.append(item);
  }
  panel.append(history);
  if (task.can_develop && ((task.job?.kind === "report_investigation" &&
      ["accepted", "awaiting_review"].includes(task.status)) ||
      (task.job?.kind === "report_delivery" && task.job?.status === "failed"))) {
    const start = element("button", task.status === "awaiting_review" ? "接受计划并开始开发" : "开始开发与测试");
    start.addEventListener("click", async () => {
      start.disabled = true;
      try {
        await api("/tasks/" + task.id + "/commands", {
          kind: "start_development", key: commandKey(), revision: task.revision,
        });
        await refresh();
      } catch (error) {
        showNotice(error.message);
        start.disabled = false;
      }
    });
    panel.append(start);
  }
  const report = task.events.findLast(event => event.kind === "report_delivery")?.detail;
  if (report) {
    const result = element("div", undefined, "result");
    result.append(element("h3", report.data_mode === "fixture" ? "合成数据预览" : "真实数据预览"),
      element("p", report.preview_date), ...report.checks.map(check => element("p", check)));
    const diff = element("details", undefined, "evidence-details");
    diff.append(element("summary", "查看代码差异"), element("pre", report.diff));
    const preview = element("button", "查看报表预览", "secondary");
    preview.addEventListener("click", async () => {
      try {
        const response = await fetch("/tasks/" + task.id + "/preview", {
          headers: {Authorization: "Bearer " + token},
        });
        if (!response.ok) throw new Error("暂时无法读取报表预览。");
        const url = URL.createObjectURL(await response.blob());
        const image = element("img");
        image.alt = "报表预览";
        image.style.maxWidth = "100%";
        image.onload = image.onerror = () => URL.revokeObjectURL(url);
        image.src = url;
        preview.replaceWith(image);
      } catch (error) { showNotice(error.message); }
    });
    result.append(diff, preview);
    panel.append(result);
  }
  if ((report?.data_mode === "fixture" && task.status === "accepted") ||
      (task.job?.kind === "report_delivery_live" && task.job.status === "failed")) {
    if (!task.real_preview_ready) {
      panel.append(element("p", "等待工作台配置 demo_metrics 只读连接。", "muted"));
    } else {
      const real = element("button", "用真实数据复验");
      real.addEventListener("click", async () => {
        real.disabled = true;
        try {
          await api("/tasks/" + task.id + "/commands", {
            kind: "start_real_preview", key: commandKey(), revision: task.revision,
          });
          await refresh();
        } catch (error) {
          showNotice(error.message);
          real.disabled = false;
        }
      });
      panel.append(real);
    }
  }
  const candidate = task.release_candidate;
  if (candidate) {
    const section = element("div", undefined, "result");
    const approve = element("button", "批准发版演练");
    approve.addEventListener("click", async () => {
      approve.disabled = true;
      try {
        await api("/tasks/" + task.id + "/commands", {
          kind: "approve_release_rehearsal", candidate_id: candidate.id,
          key: commandKey(), revision: task.revision,
        });
        await refresh();
      } catch (error) {
        showNotice(error.message);
        approve.disabled = false;
      }
    });
    section.append(element("h3", "发版审批"), element("p", candidate.target),
      element("p", "代码基线 " + candidate.baseline.slice(0, 12)),
      element("p", "补丁摘要 " + candidate.patch_sha256.slice(0, 12)), approve);
    panel.append(section);
  }
  const rehearsal = task.events.find(event => event.kind === "release_rehearsal")?.detail;
  if (rehearsal) {
    const section = element("div", undefined, "result");
    section.append(element("h3", rehearsal.outcome),
      ...rehearsal.checks.map(value => element("p", value)), element("p", rehearsal.production_status));
    panel.append(section);
  }
  const publication = task.publication_candidate;
  if (publication || task.can_verify_publication) {
    const section = element("div", undefined, "result");
    const command = element("button", publication ? "批准发版" : "核验正式日报");
    command.addEventListener("click", async () => {
      if (publication && !window.confirm("批准当前版本正式发布到 " + publication.target + "？")) return;
      command.disabled = true;
      try {
        await api("/tasks/" + task.id + "/commands", {
          kind: publication ? "approve_publication" : "verify_publication",
          ...(publication ? {candidate_id: publication.id} : {}),
          key: commandKey(), revision: task.revision,
        });
        await refresh();
      } catch (error) {
        showNotice(error.message);
        command.disabled = false;
      }
    });
    section.append(element("h3", "正式发版"));
    if (publication) section.append(element("p", publication.target), element("p", publication.procedure),
      element("p", publication.evidence), element("p", publication.patch_sha256.slice(0, 12)));
    section.append(command);
    panel.append(section);
  }
  const release = task.events.findLast(event => ["publication_run", "publication_verify"].includes(event.kind))?.detail;
  if (release) {
    const labels = {deployed: "已部署，等待正式日报", verified: "正式日报核验通过", pending: "等待首份正式日报",
                    unknown: "待核对发布状态"};
    const section = element("div", undefined, "result");
    section.append(element("h3", labels[release.status] || "正式发布回执"));
    for (const item of [release.reason, release.receipt, release.report_reference]) {
      if (item) section.append(element("p", item));
    }
    panel.append(section);
  }
  if (task.status === "awaiting_review") panel.append(makeReviewActions(task));
}

async function refresh() {
  if (!token || refreshing) return;
  refreshing = true;
  try {
    const {tasks} = await api("/workbench/tasks");
    if (!activeId) activeId = tasks[0]?.id || "";
    renderList(tasks);
    if (activeId) {
      const requested = activeId;
      const task = await api("/tasks/" + requested);
      if (activeId === requested && token) {
        renderDetail(task);
        renderChatTask(task);
      }
    }
    if (token) {
      showLogin(true);
      await refreshMobile();
    }
  } catch (error) {
    showNotice(error.message);
  } finally {
    refreshing = false;
  }
}

byId("connect").addEventListener("submit", event => {
  event.preventDefault();
  token = byId("token").value.trim();
  sessionStorage.setItem("workbench-token", token);
  byId("token").value = "";
  showNotice();
  refresh();
});

byId("disconnect").addEventListener("click", () => {
  token = "";
  activeId = "";
  previousDetail = "";
  sessionStorage.removeItem("workbench-token");
  showLogin(false);
  showNotice();
});

function updateQuestionLabel() {
  const development = byId("kind").value === "development_demo";
  byId("question-label").textContent = development ? "要改什么？" : "要查什么？";
  byId("question").placeholder = development
    ? "例如：给任务列表加状态筛选，支持待验收、已接受和已退回"
    : "例如：查 2026-12-06 的出票量";
}

byId("kind").addEventListener("change", updateQuestionLabel);

byId("demand-file").addEventListener("change", async event => {
  const input = event.target;
  const file = input.files[0];
  const preview = byId("demand-preview");
  const button = byId("import-button");
  importSnapshot = null;
  preview.hidden = true;
  button.disabled = true;
  if (!file) return;
  try {
    if (file.size > 24000) throw new Error("需求文件过大。");
    const snapshot = JSON.parse(await file.text());
    if (input.files[0] !== file) return;
    if (snapshot?.schema !== "team-harness-demand-v1" || snapshot.system !== "demand_intake") {
      throw new Error("请选择需求系统导出的需求文件。");
    }
    importSnapshot = snapshot;
    preview.textContent = snapshot.title + "\n" + snapshot.demand_id + " · 版本 " + snapshot.version
      + "\n\n" + snapshot.requirement;
    preview.hidden = false;
    button.disabled = false;
    showNotice();
  } catch (error) {
    if (input.files[0] === file) showNotice(error instanceof SyntaxError ? "需求文件不是有效 JSON。" : error.message);
  }
});

byId("import-demand").addEventListener("submit", async event => {
  event.preventDefault();
  if (!importSnapshot) return;
  const button = byId("import-button");
  button.disabled = true;
  try {
    const task = await api("/workbench/import", importSnapshot);
    activeId = task.id;
    showNotice(task.reused ? "已打开该版本的原任务。" : "需求已接单。");
    await refresh();
  } catch (error) {
    showNotice(error.message);
  } finally {
    button.disabled = false;
  }
});
byId("submit").addEventListener("submit", async event => {
  event.preventDefault();
  const input = byId("question");
  const question = input.value.trim();
  if (!question) return showNotice("请输入要查询的问题。");
  const button = event.submitter;
  button.disabled = true;
  try {
    const task = await api("/workbench/tasks", {question, kind: byId("kind").value});
    activeId = task.id;
    input.value = "";
    showNotice();
    await refresh();
  } catch (error) {
    showNotice(error.message);
  } finally {
    button.disabled = false;
  }
});

const chatHistory = [];

function renderChatTask(task) {
  const summary = taskTurns.get(task.id);
  if (!summary) return;
  const metric = task.events.find(event => event.kind === "run_tool")?.detail?.result;
  const evidence = metric?.evidence;
  let text = statusLabel(task.status, task.job?.status);
  if (evidence) {
    const value = evidence.value === null ? "无可用数值" : String(evidence.value);
    text += " · " + metric.date + " · " + evidence.metric_description + " · " + value;
  } else if (task.job?.message) {
    text += " · " + task.job.message;
  }
  summary.textContent = text;
}

function addTurn(role, text) {
  const turn = element("article", undefined, "turn " + role);
  turn.setAttribute("aria-label", role === "user" ? "你" : "助手");
  turn.append(element("p", text));
  byId("messages").append(turn);
  return turn;
}

byId("chat").addEventListener("submit", async event => {
  event.preventDefault();
  const input = byId("chat-message");
  const message = input.value.trim();
  if (!message) return;
  const button = event.submitter;
  button.disabled = true;
  const userTurn = addTurn("user", message);
  const pending = addTurn("assistant", "正在处理…");
  try {
    const response = await api("/workbench/chat", {message, history: chatHistory.slice(-6)});
    input.value = "";
    pending.querySelector("p").textContent = response.reply;
    chatHistory.push({role: "user", text: message}, {role: "assistant", text: response.reply.slice(0, 500)});
    if (response.demand) {
      const demand = response.demand;
      const reference = demand.demand_id + " · 版本 " + demand.version + " · " + demand.title;
      pending.append(element("p", reference), element("p", demand.requirement));
      chatHistory[chatHistory.length - 1].text = reference;
    }
    if (response.task) {
      activeId = response.task.id;
      const summary = element("p", statusLabel(response.task.status), "muted");
      taskTurns.set(response.task.id, summary);
      const open = element("button", "查看任务与证据", "secondary");
      open.type = "button";
      open.addEventListener("click", () => {
        activeId = response.task.id;
        byId("task-drawer").open = true;
        byId("task-drawer").scrollIntoView({block: "start"});
        refresh();
      });
      pending.append(summary, open);
      refresh();
    }
    showNotice();
  } catch (error) {
    pending.remove();
    userTurn.remove();
    showNotice(error.message);
  } finally {
    button.disabled = false;
  }
});

byId("disconnect").addEventListener("click", () => {
  chatHistory.length = 0;
  taskTurns.clear();
  byId("messages").replaceChildren();
  byId("chat-message").value = "";
});


let pushPublicKey = null;
let pushRegistration;
let noticesSignature = "";

async function refreshMobile() {
  const {items, push_public_key: publicKey} = await api("/workbench/notices");
  if (!token) return;
  pushPublicKey = publicKey;
  const canPush = publicKey && window.isSecureContext && "serviceWorker" in navigator
    && "PushManager" in window && "Notification" in window;
  byId("enable-push").hidden = !canPush;
  if (canPush && !pushRegistration) {
    pushRegistration = navigator.serviceWorker.register("/mobile-worker.js")
      .then(() => navigator.serviceWorker.ready)
      .catch(() => null);
  }
  const signature = JSON.stringify(items);
  if (signature === noticesSignature) return;
  noticesSignature = signature;
  byId("mobile-inbox-title").textContent = items.length ? "通知（" + items.length + "）" : "通知";
  byId("mobile-empty").hidden = items.length > 0;
  const list = byId("mobile-notices");
  list.replaceChildren();
  for (const notice of items) {
    const item = element("li");
    const button = element("button", notice.label, "secondary mobile-notice");
    button.type = "button";
    button.append(element("span", notice.title));
    button.addEventListener("click", () => {
      activeId = notice.task_id;
      byId("task-drawer").open = true;
      byId("task-drawer").scrollIntoView({block: "start"});
      refresh();
    });
    item.append(button);
    list.append(item);
  }
}

function applicationServerKey(value) {
  const padded = value.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(value.length / 4) * 4, "=");
  return Uint8Array.from(atob(padded), char => char.charCodeAt(0));
}

byId("enable-push").addEventListener("click", async event => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    if (await Notification.requestPermission() !== "granted") {
      throw new Error("手机未允许推送。任务仍会显示在通知中心。");
    }
    const registration = await pushRegistration;
    if (!registration) throw new Error("无法注册网页推送。");
    const current = await registration.pushManager.getSubscription();
    const subscription = current || await registration.pushManager.subscribe({
      userVisibleOnly: true, applicationServerKey: applicationServerKey(pushPublicKey),
    });
    const {endpoint, keys} = subscription.toJSON();
    await api("/workbench/push-subscription", {endpoint, keys});
    showNotice("已开启本设备推送。");
  } catch (error) {
    showNotice(error.message);
  } finally {
    button.disabled = false;
  }
});

refresh();
setInterval(refresh, 2000);
