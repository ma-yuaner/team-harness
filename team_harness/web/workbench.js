"use strict";

const byId = id => document.getElementById(id);
const labels = {
  ready: "等待执行", queued: "等待执行", running: "正在查询",
  needs_input: "需补充", failed: "查询失败", awaiting_review: "待验收",
  accepted: "已接受", rejected: "已退回",
};
const eventLabels = {created: "创建任务", run_tool: "选定指标并查数", review: "人工验收"};

let token = sessionStorage.getItem("workbench-token") || "";
let activeId = "";
let previousDetail = "";
let refreshing = false;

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
    button.append(element("span", statusLabel(task.status, task.job_status)));
    button.addEventListener("click", () => {
      activeId = task.id;
      previousDetail = "";
      refresh();
    });
    item.append(button);
    list.append(item);
  }
}

function addField(fields, label, value) {
  fields.append(element("dt", label, "muted"), element("dd", value));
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
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)),
      byte => byte.toString(16).padStart(2, "0")).join("");
    const payload = {kind: "review", key: id, revision: task.revision, decision};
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

function renderDetail(task) {
  const signature = JSON.stringify(task);
  if (signature === previousDetail) return;
  previousDetail = signature;
  const panel = byId("detail");
  panel.replaceChildren(
    element("h2", task.title),
    element("p", statusLabel(task.status, task.job?.status), "muted"),
  );
  if (task.job?.message) {
    panel.append(element("p", task.job.message));
    const retry = element("button", "用原问题创建新任务", "secondary");
    retry.type = "button";
    retry.addEventListener("click", () => {
      byId("question").value = task.title;
      byId("question").focus();
    });
    panel.append(retry);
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
  panel.append(element("h3", "执行记录"));
  const history = element("ol");
  for (const event of task.events) {
    let text = eventLabels[event.kind] || event.kind;
    if (event.kind === "run_tool" && result?.source) {
      text += " · " + result.source + " / " + result.metric;
    }
    if (event.kind === "review") {
      text += event.detail.decision === "accept" ? " · 已接受" : " · 已退回";
      if (event.detail.reason) text += " · " + event.detail.reason;
    }
    const time = new Date(event.recorded_at);
    const item = element("li", text);
    item.append(element("span", " · " + time.toLocaleString("zh-CN"), "muted"));
    history.append(item);
  }
  panel.append(history);
  if (task.status === "awaiting_review") panel.append(makeReviewActions(task));
}

async function refresh() {
  if (!token || refreshing) return;
  refreshing = true;
  try {
    const {tasks} = await api("/workbench/tasks");
    if (!tasks.some(task => task.id === activeId)) activeId = tasks[0]?.id || "";
    renderList(tasks);
    if (activeId) {
      const requested = activeId;
      const task = await api("/tasks/" + requested);
      if (activeId === requested && token) renderDetail(task);
    }
    if (token) showLogin(true);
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

byId("submit").addEventListener("submit", async event => {
  event.preventDefault();
  const input = byId("question");
  const question = input.value.trim();
  if (!question) return showNotice("请输入要查询的问题。");
  const button = event.submitter;
  button.disabled = true;
  try {
    const task = await api("/workbench/tasks", {question});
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

refresh();
setInterval(refresh, 2000);
