"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  token: "",
  currentTask: "",
  currentView: "workbench",
  pollTimer: null,
  taskRoutes: {},
  localDownloadUrl: "",
  localDownloadPath: "",
  offline: true,
  modelAvailable: false,
};

function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2), value);
    } else if (value !== false && value !== null && value !== undefined) {
      node.setAttribute(key, value === true ? "" : String(value));
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

function toast(message) {
  const box = $("toast");
  box.textContent = message;
  box.classList.remove("hidden");
  window.clearTimeout(toast._timer);
  toast._timer = window.setTimeout(() => box.classList.add("hidden"), 4200);
}

async function api(path, options = {}) {
  const headers = { "X-Nexus-Token": state.token };
  const init = { ...options, headers: { ...headers, ...(options.headers || {}) } };
  if (options.body && typeof options.body !== "string") {
    init.body = JSON.stringify(options.body);
    init.headers["Content-Type"] = "application/json";
  }
  const response = await fetch(path, init);
  let payload = {};
  try {
    payload = await response.json();
  } catch (_error) {
    payload = {};
  }
  if (!response.ok) {
    const error = new Error(payload.error || `HTTP ${response.status}`);
    error.status = response.status;
    error.payload = payload;
    throw error;
  }
  return payload;
}

function formatJSON(value) {
  try {
    return JSON.stringify(value, null, 2);
  } catch (_error) {
    return String(value);
  }
}

function bytesFromBase64(encoded) {
  const raw = atob(encoded || "");
  const bytes = new Uint8Array(raw.length);
  for (let index = 0; index < raw.length; index += 1) {
    bytes[index] = raw.charCodeAt(index);
  }
  return bytes;
}

function base64FromArrayBuffer(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  const chunk = 0x8000;
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode(...bytes.subarray(index, index + chunk));
  }
  return btoa(binary);
}

function downloadBlob(bytes, filename) {
  const blob = new Blob([bytes], { type: "application/octet-stream" });
  const url = URL.createObjectURL(blob);
  const link = h("a", { href: url, download: filename || "download.bin" });
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function boot() {
  try {
    const current = await api("/api/state");
    renderHeader(current);
    await loadSettings();
    setView("workbench");
    state.pollTimer = window.setInterval(backgroundTick, 1800);
  } catch (error) {
    if (error.status === 401) showTokenGate("访问令牌无效或已失效");
    else toast(error.message);
  }
}

function showTokenGate(message = "") {
  $("app").classList.add("hidden");
  $("token-gate").classList.remove("hidden");
  $("token-error").textContent = message;
  $("token-input").focus();
}

function renderHeader(status) {
  const provider = status.provider || "未配置";
  const model = status.model || "未选择模型";
  const availability = status.model_available ? "就绪" : "未就绪";
  state.offline = Boolean(status.offline);
  state.modelAvailable = Boolean(status.model_available);
  $("header-meta").textContent =
    `${model} · ${provider} · ${status.offline ? "离线" : "在线"} · ${availability} · v${status.server_version || ""}`;
  $("mode-button").textContent = status.offline ? "切换到在线" : "切换到离线";
}

async function refreshHeader() {
  try {
    renderHeader(await api("/api/state"));
  } catch (error) {
    if (error.status === 401) showTokenGate("访问令牌已失效");
  }
}

const loaders = {
  workbench: async () => {},
  tasks: loadTasks,
  models: loadModels,
  tools: loadTools,
  files: () => loadFiles($("file-path").value || "."),
  ssh: loadSSH,
  settings: loadSettings,
  logs: loadLogs,
};

function setView(view) {
  state.currentView = view;
  for (const button of document.querySelectorAll(".nav button")) {
    button.classList.toggle("active", button.dataset.view === view);
  }
  for (const section of document.querySelectorAll(".view")) {
    section.classList.toggle("active", section.id === `view-${view}`);
  }
  const loader = loaders[view];
  if (loader) loader().catch((error) => toast(error.message));
}

async function backgroundTick() {
  if (!state.token) return;
  await refreshHeader();
  try {
    await loadApprovals();
    if (state.currentTask) await pollTask(state.currentTask);
  } catch (error) {
    if (error.status === 401) showTokenGate("访问令牌已失效");
  }
}

/* --------------------------------------------------------------- workbench */
const TASK_STATUS_LABELS = {
  running: "运行中",
  completed: "已完成",
  finished: "已完成",
  failed: "失败",
  error: "失败",
  interrupted: "已中断",
  cancelled: "已取消",
};

function taskStatusBadge(status) {
  const good = ["completed", "finished"].includes(status);
  const bad = ["failed", "error"].includes(status);
  const cls = good ? "ok" : bad ? "bad" : "warn";
  return h("span", {
    class: `badge ${cls}`,
    text: TASK_STATUS_LABELS[status] || status,
  });
}

function appendChatMessage(role, content, y) {
  const thread = $("chat-thread");
  const bubble = h("div", { class: "bubble" });
  if (typeof content === "string") bubble.append(h("p", { text: content }));
  else if (content) bubble.append(content);
  const message = h("article", { class: `message ${role}` },
    h("div", { class: "avatar", text: role === "user" ? "你" : "N" }),
    bubble,
  );
  if (y !== null && y !== undefined) bubble.id = y;
  thread.append(message);
  thread.scrollTop = thread.scrollHeight;
  return message;
}

const STEP_DETAIL_LIMIT = 8000;

function stepTraceDetail(step) {
  if (!step.ok) return String(step.error || "步骤失败");
  let text = String(step.output || "").trim();
  try {
    const value = JSON.parse(text);
    if (value && typeof value === "object" && !Array.isArray(value)) {
      if (value.summary) {
        text = String(value.summary).trim();
      } else {
        const stdout = String(value.stdout || "").trim();
        const stderr = String(value.stderr || "").trim();
        if (stdout || stderr) {
          text = [stdout, stderr].filter(Boolean).join("\n");
        }
      }
    }
  } catch (_error) {
    // Plain-text tool output is already suitable for display.
  }
  if (text.length > STEP_DETAIL_LIMIT) {
    text = `${text.slice(0, STEP_DETAIL_LIMIT - 32).trimEnd()}\n…（执行轨迹已截断，完整内容保留在任务记录中）`;
  }
  return text || "no output";
}

function renderTaskInChat(task) {
  let bubble = document.getElementById(`chat-task-${task.id}`);
  if (!bubble) {
    const message = appendChatMessage("assistant", null, `chat-task-${task.id}`);
    bubble = message.querySelector(".bubble");
  }
  bubble.replaceChildren();
  const route = state.taskRoutes[task.id];
  bubble.append(
    h("strong", { text: "NEXUS" }),
    h("div", { class: "task-meta" },
      taskStatusBadge(task.status),
      route ? h("span", { class: "badge", text: `路由 ${route}` }) : null,
    ),
  );
  if (task.summary) {
    bubble.append(h("p", { text: task.summary }));
  } else if (task.status === "running") {
    bubble.append(h("p", { class: "muted", text: "正在处理，请稍候…" }));
  }
  if (task.error) {
    bubble.append(h("p", { class: "error", text: task.error }));
  }
  const steps = task.steps || [];
  if (steps.length) {
    const list = h("div", { class: "task-steps" });
    steps.forEach((step, index) => {
      const detail = stepTraceDetail(step);
      list.append(h("div", { class: "step-item" },
        h("span", { class: "step-index", text: `#${step.index || index + 1}` }),
        h("div", {},
          h("span", {
            class: `step-tool ${step.ok ? "" : "error"}`,
            text: `${step.tool}${step.ok ? "" : " · 失败"}`,
          }),
          h("div", { class: "step-detail", text: detail }),
        ),
      ));
    });
    bubble.append(list);
  }
  const thread = $("chat-thread");
  thread.scrollTop = thread.scrollHeight;
}

async function showTaskInWorkbench(taskId, goal = "") {
  state.currentTask = taskId;
  clear($("chat-thread"));
  appendChatMessage("assistant",
    "你好，我是 NEXUS。直接输入任务即可；普通聊天不会误调工具，计算和文件操作会按任务需要启用。");
  if (goal) appendChatMessage("user", goal);
  setView("workbench");
  try {
    await pollTask(taskId);
  } catch (error) {
    toast(error.message);
  }
}

async function startTask() {
  const goal = $("goal").value.trim();
  if (!goal) return toast("请输入任务");
  $("run-task").disabled = true;
  try {
    appendChatMessage("user", goal);
    const result = await api("/api/tasks", {
      method: "POST",
      body: { goal, plan: true },
    });
    state.currentTask = result.task_id;
    state.taskRoutes[result.task_id] = result.route;
    $("route-hint").textContent =
      `路由：${result.route} · ${result.route_reason}`;
    $("cancel-task").disabled = false;
    $("goal").value = "";
    await pollTask(result.task_id);
  } catch (error) {
    toast(error.message);
    if (error.status === 503) setView("models");
  } finally {
    $("run-task").disabled = false;
  }
}

async function pollTask(taskId) {
  const task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
  const active = ["running", "interrupted"].includes(task.status);
  $("cancel-task").disabled = !active;
  $("task-status").textContent = formatJSON({
    id: task.id,
    status: task.status,
    goal: task.goal,
    error: task.error,
    updated: task.updated,
  });
  const steps = task.steps || [];
  const result = {
    summary: task.summary || "",
    steps,
  };
  $("task-result").textContent = formatJSON(result);
  renderTaskInChat(task);
}

async function cancelCurrentTask() {
  if (!state.currentTask) return;
  try {
    const result = await api(
      `/api/tasks/${encodeURIComponent(state.currentTask)}/cancel`,
      { method: "POST", body: {} },
    );
    toast(result.cancelled ? "已发送取消请求" : "任务已结束");
  } catch (error) {
    toast(error.message);
  }
}

async function loadApprovals() {
  const panel = $("approval-panel");
  const list = clear($("approval-list"));
  const data = await api("/api/approvals");
  if (!data.items.length) {
    panel.classList.add("hidden");
    return;
  }
  panel.classList.remove("hidden");
  for (const item of data.items) {
    list.append(h("div", { class: "item" },
      h("div", {},
        h("strong", { text: item.action }),
        h("div", { class: "meta", text: item.detail }),
        h("div", { class: "meta", text: `任务：${item.task_id || "手动操作"}` }),
      ),
      h("div", { class: "row" },
        h("button", {
          class: "primary",
          text: "允许",
          onclick: () => decideApproval(item.id, true),
        }),
        h("button", {
          class: "danger",
          text: "拒绝",
          onclick: () => decideApproval(item.id, false),
        }),
      ),
    ));
  }
}

async function decideApproval(id, approved) {
  try {
    await api(`/api/approvals/${encodeURIComponent(id)}`, {
      method: "POST",
      body: { approved },
    });
    await loadApprovals();
  } catch (error) {
    toast(error.message);
  }
}

/* ------------------------------------------------------------------- tasks */
async function loadTasks() {
  const data = await api("/api/tasks?limit=100");
  const root = clear($("tasks-list"));
  if (!data.items.length) {
    root.append(h("div", { class: "card muted", text: "暂无任务记录" }));
    return;
  }
  for (const task of data.items) {
    const actions = h("div", { class: "row" });
    actions.append(h("button", {
      text: "查看",
      onclick: () => showTaskInWorkbench(task.id, task.goal),
    }));
    if (["running", "interrupted"].includes(task.status)) {
      actions.append(h("button", {
        text: "取消",
        onclick: async () => {
          await api(`/api/tasks/${encodeURIComponent(task.id)}/cancel`,
            { method: "POST", body: {} });
          await loadTasks();
        },
      }));
    }
    if (["interrupted", "running"].includes(task.status)) {
      actions.append(h("button", {
        text: "恢复",
        onclick: async () => {
          try {
            const resumed = await api(
              `/api/tasks/${encodeURIComponent(task.id)}/resume`,
              { method: "POST", body: {} },
            );
            state.currentTask = resumed.task_id;
            setView("workbench");
            toast("任务已恢复");
          } catch (error) {
            toast(error.message);
          }
        },
      }));
    }
    root.append(h("div", { class: "card" },
      h("div", { class: "row-between" },
        h("div", {},
          h("strong", { text: task.goal }),
          h("div", { class: "meta", text: `${task.id} · ${task.status}` }),
        ),
        actions,
      ),
      task.summary ? h("pre", { class: "output", text: task.summary }) : null,
      task.error ? h("p", { class: "error", text: task.error }) : null,
    ));
  }
}

/* ------------------------------------------------------------------ models */
async function loadModels() {
  const data = await api("/api/models");
  $("models-summary").textContent =
    `后端：${data.provider} · 当前模型：${data.active || "未选择"} · ${data.offline ? "离线" : "在线"}`;
  $("model-error").textContent = data.error || "";
  $("model-diagnostic").textContent = data.diagnostic || "";
  $("model-diagnostic").className = data.available ? "muted" : "error";
  $("model-start-engine").disabled =
    data.provider !== "ollama" || data.available;
  const select = clear($("model-select"));
  for (const model of data.installed) {
    select.append(h("option", {
      value: model.name,
      text: model.name,
      selected: model.name === data.active,
    }));
  }
  if (!data.installed.length) {
    select.append(h("option", { value: "", text: "未发现可用模型" }));
  }
  $("model-pull").disabled = !data.can_download || data.offline;
  const catalog = clear($("catalog-list"));
  for (const model of data.catalog) {
    let action;
    if (model.installed) {
      action = h("button", {
        text: "使用",
        disabled: model.name === data.active,
        onclick: async () => {
          $("model-select").value = model.name;
          await selectModel();
        },
      });
    } else if (data.can_download && !data.offline) {
      action = h("button", {
        class: "primary",
        text: "下载",
        onclick: () => pullModel(model.name),
      });
    } else {
      action = h("span", {
        class: "badge",
        text: data.offline ? "需切换在线" : "不可下载",
      });
    }
    catalog.append(h("div", { class: "item" },
      h("div", {},
        h("strong", { text: model.name }),
        h("div", {
          class: "meta",
          text: `${model.size_gb} GB · 至少 ${model.min_ram_gb} GB 内存 · ${model.strengths}`,
        }),
      ),
      action,
    ));
  }
  if (!data.catalog.length) {
    catalog.append(h("div", {
      class: "muted",
      text: data.provider === "openai"
        ? "当前使用 OpenAI-compatible 端点，请在系统设置中配置端点和模型名。"
        : "当前后端不支持在界面内下载模型。",
    }));
  }
}

async function startLocalEngine() {
  $("model-start-engine").disabled = true;
  $("model-diagnostic").textContent = "正在启动本地 Ollama…";
  try {
    const result = await api("/api/models/start-engine", {
      method: "POST",
      body: {},
    });
    $("model-diagnostic").textContent =
      `${result.detail || result.name || "启动请求已发送"}${result.diagnostic ? `\n${result.diagnostic}` : ""}`;
    window.setTimeout(() => loadModels().catch(() => {}), 1200);
  } catch (error) {
    $("model-diagnostic").textContent = error.message;
  } finally {
    $("model-start-engine").disabled = false;
  }
}

async function selectModel() {
  const name = $("model-select").value;
  if (!name) return;
  try {
    await api("/api/models/select", { method: "POST", body: { name } });
    toast(`已切换到 ${name}`);
    await loadModels();
    await refreshHeader();
  } catch (error) {
    toast(error.message);
  }
}

async function pullModel(nameOverride = null) {
  const name = typeof nameOverride === "string"
    ? nameOverride
    : $("model-pull-name").value.trim();
  if (!name) return toast("请输入模型名称");
  $("model-pull").disabled = true;
  $("model-pull-result").textContent = `正在下载 ${name}…`;
  try {
    await api("/api/models/pull", { method: "POST", body: { name } });
    $("model-pull-result").textContent = `${name} 下载完成`;
    await loadModels();
  } catch (error) {
    $("model-pull-result").textContent = error.message;
  } finally {
    $("model-pull").disabled = false;
  }
}

/* ------------------------------------------------------------------- tools */
async function loadTools() {
  const data = await api("/api/tools");
  const list = clear($("tools-list"));
  const select = clear($("tool-select"));
  for (const tool of data.tools) {
    list.append(h("div", { class: "item" },
      h("div", {},
        h("strong", { text: tool.name }),
        h("div", { class: "meta", text: tool.description }),
      ),
      h("div", { class: "row" },
        h("span", { class: "badge", text: tool.scope }),
        h("span", {
          class: `badge ${tool.allowed ? "ok" : "bad"}`,
          text: tool.allowed ? "可调用" : "未授权",
        }),
        tool.dangerous ? h("span", { class: "badge warn", text: "需确认" }) : null,
      ),
    ));
    if (!tool.dangerous && tool.allowed) {
      select.append(h("option", { value: tool.name, text: tool.name }));
    }
  }
}

async function runTool() {
  const tool = $("tool-select").value;
  if (!tool) return toast("没有可运行的非危险工具");
  let args;
  try {
    args = JSON.parse($("tool-args").value || "{}");
  } catch (error) {
    return toast("参数不是有效 JSON");
  }
  $("tool-output").textContent = "运行中…";
  try {
    const result = await api("/api/tools/run", {
      method: "POST",
      body: { tool, arguments: args },
    });
    $("tool-output").textContent = formatJSON(result);
  } catch (error) {
    $("tool-output").textContent = error.message;
  }
}

/* ------------------------------------------------------------------- files */
async function loadFiles(path) {
  $("file-path").value = path || ".";
  const data = await api(`/api/files?path=${encodeURIComponent(path || ".")}`);
  const root = clear($("file-entries"));
  if (!data.entries.length) {
    root.append(h("div", { class: "muted", text: "目录为空" }));
    return;
  }
  for (const entry of data.entries) {
    const actions = h("div", { class: "row" });
    if (entry.type === "file" && entry.download_url) {
      actions.append(h("a", {
        class: "button",
        href: entry.download_url,
        text: "下载",
      }));
    }
    actions.append(h("span", {
      class: "meta",
      text: `${entry.type} · ${entry.size} bytes`,
    }));
    root.append(h("div", { class: "file-row" },
      h("button", {
        text: `${entry.type === "dir" ? "📁" : "📄"} ${entry.name}`,
        onclick: () => entry.type === "dir"
          ? loadFiles(entry.relpath)
          : openLocalFile(entry.relpath),
      }),
      actions,
    ));
  }
}

async function openLocalFile(path) {
  try {
    const data = await api(`/api/files/read?path=${encodeURIComponent(path)}`);
    $("editor-path").value = data.path;
    $("editor-content").value = data.content;
    state.localDownloadPath = data.path;
    state.localDownloadUrl = data.download_url || "";
    $("file-message").textContent = `已读取 ${data.path}`;
  } catch (error) {
    $("file-message").textContent = error.message;
  }
}

async function saveLocalFile() {
  const path = $("editor-path").value.trim();
  if (!path) return toast("请输入文件路径");
  try {
    const result = await api("/api/files/write", {
      method: "POST",
      body: { path, content: $("editor-content").value },
    });
    state.localDownloadPath = result.path || path;
    state.localDownloadUrl = result.download_url || "";
    $("file-message").textContent = `已保存 ${result.path}（${result.bytes} bytes）`;
    await loadFiles($("file-path").value);
  } catch (error) {
    $("file-message").textContent = error.message;
  }
}

async function makeLocalDir() {
  const path = window.prompt("请输入新目录路径");
  if (!path) return;
  try {
    await api("/api/files/mkdir", { method: "POST", body: { path } });
    await loadFiles($("file-path").value);
  } catch (error) {
    toast(error.message);
  }
}

async function uploadLocalFile(event) {
  const file = event.target.files && event.target.files[0];
  event.target.value = "";
  if (!file) return;
  if (file.size > 5_000_000) return toast("浏览器上传上限为 5 MB");
  const base = $("file-path").value === "." ? "" : `${$("file-path").value.replace(/\/$/, "")}/`;
  try {
    await api("/api/files/write", {
      method: "POST",
      body: {
        path: `${base}${file.name}`,
        content: base64FromArrayBuffer(await file.arrayBuffer()),
        encoding: "base64",
      },
    });
    toast(`已上传 ${file.name}`);
    await loadFiles($("file-path").value);
  } catch (error) {
    toast(error.message);
  }
}

async function downloadLocalFile() {
  const path = $("editor-path").value.trim();
  if (!path) return toast("请输入文件路径");
  try {
    if (state.localDownloadPath !== path || !state.localDownloadUrl) {
      const data = await api(`/api/files/read?path=${encodeURIComponent(path)}`);
      state.localDownloadPath = data.path;
      state.localDownloadUrl = data.download_url || "";
    }
    if (!state.localDownloadUrl) throw new Error("服务器没有返回下载地址");
    window.location.href = state.localDownloadUrl;
  } catch (error) {
    toast(error.message);
  }
}

async function deleteLocalFile() {
  const path = $("editor-path").value.trim();
  if (!path) return toast("请输入文件路径");
  const typed = window.prompt(`删除不可撤销。请输入完整路径确认：${path}`);
  if (typed !== path) return toast("路径不一致，已取消");
  try {
    await api(`/api/files?path=${encodeURIComponent(path)}`, {
      method: "DELETE",
      body: { confirm: path },
    });
    $("file-message").textContent = `已删除 ${path}`;
    await loadFiles($("file-path").value);
  } catch (error) {
    $("file-message").textContent = error.message;
  }
}

/* -------------------------------------------------------------------- ssh */
let sshState = { available: false, servers: [] };

async function loadSSH() {
  sshState = await api("/api/ssh/status");
  const unavailable = $("ssh-unavailable");
  if (!sshState.available) {
    unavailable.textContent = sshState.reason || "SSH 后端不可用";
    unavailable.classList.remove("hidden");
  } else {
    unavailable.classList.add("hidden");
  }
  $("ssh-summary").textContent = sshState.available
    ? `SSH 后端就绪 · ${sshState.servers.length} 台服务器`
    : "SSH 后端未安装或依赖缺失";
  renderSSHServers();
}

function renderSSHServers() {
  const list = clear($("ssh-servers"));
  const select = clear($("ssh-terminal-server"));
  for (const server of sshState.servers) {
    select.append(h("option", {
      value: server.id,
      text: `${server.username}@${server.host}:${server.port}${server.connected ? "（已连接）" : ""}`,
    }));
    const buttons = h("div", { class: "row" },
      h("button", {
        text: "编辑",
        onclick: () => editSSHServer(server),
      }),
      h("button", {
        text: "选择",
        onclick: () => { $("ssh-terminal-server").value = server.id; },
      }),
      h("button", {
        class: "danger",
        text: "删除",
        onclick: () => deleteSSHServer(server.id),
      }),
    );
    list.append(h("div", { class: "item" },
      h("div", {},
        h("strong", { text: server.name }),
        h("div", {
          class: "meta",
          text: `${server.username}@${server.host}:${server.port}`,
        }),
        h("div", { class: "meta" },
          h("span", {
            class: `badge ${server.host_key_trusted ? "ok" : "warn"}`,
            text: server.host_key_trusted ? "Host Key 已验证" : "Host Key 待验证",
          }),
          " ",
          h("span", {
            class: `badge ${server.agent_enabled ? "ok" : "warn"}`,
            text: server.agent_enabled ? "Agent 可用" : "连接后启用 Agent",
          }),
        ),
      ),
      buttons,
    ));
  }
  if (!sshState.servers.length) {
    list.append(h("div", { class: "muted", text: "尚未配置服务器" }));
  }
}

function setSSHSecretVisible(visible) {
  const field = $("ssh-secret").closest(".secret-field");
  const button = $("ssh-secret-toggle");
  field.classList.toggle("masked", !visible);
  button.textContent = visible ? "隐藏" : "显示";
  button.setAttribute("aria-pressed", visible ? "false" : "true");
}

function updateSSHAuthField() {
  const isKey = $("ssh-auth").value === "key";
  $("ssh-secret").placeholder = isKey
    ? "粘贴 SSH 私钥内容；凭据不会回传到浏览器"
    : "输入 SSH 密码；保存后仅保留加密凭据";
  $("ssh-passphrase").placeholder = isKey
    ? "私钥口令（不需要可留空）"
    : "密码认证不需要填写此项";
}

async function saveSSHServer(event) {
  event.preventDefault();
  const body = {
    id: $("ssh-server-id").value || undefined,
    host: $("ssh-host").value.trim(),
    port: Number($("ssh-port").value || 22),
    username: $("ssh-user").value.trim(),
    auth_type: $("ssh-auth").value,
    secret: $("ssh-secret").value,
    passphrase: $("ssh-passphrase").value,
    remote_root: $("ssh-remote-root").value.trim() || "/",
    agent_enabled: $("ssh-agent").checked,
    allowed_commands: $("ssh-allowed").value
      .split(",").map((value) => value.trim()).filter(Boolean),
  };
  let saved;
  try {
    const response = await api("/api/ssh/servers", { method: "POST", body });
    saved = response.server;
  } catch (error) {
    $("ssh-form-message").textContent = error.message;
    return;
  }
  $("ssh-form-message").textContent =
    "服务器已安全保存，正在连接并验证真实状态…";
  resetSSHForm();
  await loadSSH();
  $("ssh-terminal-server").value = saved.id;
  try {
    await connectSSHServer(saved.id, Boolean(body.agent_enabled));
    $("ssh-form-message").textContent = body.agent_enabled
      ? "服务器已连接，Agent 可以读取真实系统状态。"
      : "服务器已连接；Agent 授权未开启。";
  } catch (error) {
    $("ssh-form-message").textContent =
      `服务器已保存，但连接失败：${error.message}`;
  }
}

function resetSSHForm() {
  $("ssh-server-id").value = "";
  $("ssh-host").value = "";
  $("ssh-port").value = "22";
  $("ssh-user").value = "";
  $("ssh-auth").value = "password";
  $("ssh-secret").value = "";
  $("ssh-passphrase").value = "";
  $("ssh-remote-root").value = "/";
  $("ssh-allowed").value = "";
  $("ssh-agent").checked = true;
  setSSHSecretVisible(true);
  updateSSHAuthField();
}

function editSSHServer(server) {
  $("ssh-server-id").value = server.id;
  $("ssh-host").value = server.host;
  $("ssh-port").value = server.port;
  $("ssh-user").value = server.username;
  $("ssh-auth").value = server.auth_type;
  $("ssh-secret").value = "";
  $("ssh-secret").placeholder = "留空表示保留现有加密凭据";
  $("ssh-passphrase").value = "";
  $("ssh-remote-root").value = server.remote_root;
  $("ssh-allowed").value = (server.allowed_commands || []).join(",");
  $("ssh-agent").checked = Boolean(server.agent_enabled);
  setSSHSecretVisible(true);
  $("ssh-form-message").textContent = "正在编辑服务器；凭据留空将保持不变。";
  $("ssh-host").focus();
}

async function ensureSSHOnline() {
  if (!state.offline) return;
  const accepted = window.confirm(
    "SSH 需要访问远程网络，当前离线隔离模式会阻止连接。\n\n" +
    "是否暂时切换到在线模式并继续连接？",
  );
  if (!accepted) throw new Error("已取消切换在线模式");
  try {
    renderHeader(await api("/api/mode", {
      method: "POST",
      body: { offline: false },
    }));
    toast("已暂时切换到在线模式");
  } catch (modeError) {
    throw new Error(modeError.message);
  }
}

async function connectSSHServer(id, enableAgent = true) {
  await ensureSSHOnline();
  const connectBody = { enable_agent: Boolean(enableAgent) };
  try {
    await api(`/api/ssh/servers/${encodeURIComponent(id)}/connect`, {
      method: "POST",
      body: connectBody,
    });
  } catch (error) {
    if (error.payload && error.payload.trust_required) {
      const fingerprint = error.payload.host_key_fingerprint;
      const accepted = window.confirm(
        `首次连接 ${id}。\n\n服务器 Host Key 指纹：\n${fingerprint}\n\n请核对后再信任。`,
      );
      if (!accepted) throw new Error("已取消信任 Host Key");
      await api(`/api/ssh/servers/${encodeURIComponent(id)}/connect`, {
        method: "POST",
        body: { ...connectBody, trust_fingerprint: fingerprint },
      });
    } else {
      throw error;
    }
  }
  await loadSSH();
  $("ssh-terminal-server").value = id;
  if (!enableAgent) {
    $("ssh-terminal-output").textContent = "已连接。Agent 授权未开启。";
    return;
  }
  try {
    const status = await api(
      `/api/ssh/servers/${encodeURIComponent(id)}/status`,
      { method: "POST", body: {} },
    );
    $("ssh-terminal-output").textContent = status.summary;
  } catch (error) {
    $("ssh-terminal-output").textContent =
      `SSH 已连接，但实时状态查询失败：${error.message}`;
  }
}

async function connectSSH() {
  const id = $("ssh-terminal-server").value;
  if (!id) return toast("请先选择服务器");
  try {
    await connectSSHServer(id, true);
  } catch (error) {
    toast(error.message);
  }
}

async function disconnectSSH() {
  const id = $("ssh-terminal-server").value;
  if (!id) return;
  try {
    await api(`/api/ssh/servers/${encodeURIComponent(id)}/disconnect`, {
      method: "POST",
      body: {},
    });
    $("ssh-terminal-output").textContent = "已断开。";
    await loadSSH();
  } catch (error) {
    toast(error.message);
  }
}

async function runSSHCommand() {
  const id = $("ssh-terminal-server").value;
  const command = $("ssh-command").value.trim();
  if (!id || !command) return toast("请选择服务器并输入命令");
  try {
    const result = await api(
      `/api/ssh/servers/${encodeURIComponent(id)}/exec`,
      { method: "POST", body: { command } },
    );
    appendSSHOutput(result);
    $("ssh-command").value = "";
  } catch (error) {
    if (error.payload && error.payload.confirmation_required) {
      if (!window.confirm(`该命令风险较高，确认执行吗？\n\n${command}`)) return;
      try {
        const result = await api(
          `/api/ssh/servers/${encodeURIComponent(id)}/exec`,
          { method: "POST", body: { command, confirmed: true } },
        );
        appendSSHOutput(result);
        $("ssh-command").value = "";
        return;
      } catch (retryError) {
        return toast(retryError.message);
      }
    }
    toast(error.message);
  }
}

function appendSSHOutput(result) {
  const output = $("ssh-terminal-output");
  const block = [
    `$ ${result.command}`,
    result.stdout || "",
    result.stderr ? `[stderr]\n${result.stderr}` : "",
    `[exit=${result.exit_status}${result.truncated ? ", truncated" : ""}]`,
  ].filter(Boolean).join("\n");
  output.textContent = `${output.textContent === "未连接" ? "" : output.textContent}\n${block}\n`;
  output.scrollTop = output.scrollHeight;
}

async function loadSSHFiles() {
  const id = $("ssh-terminal-server").value;
  if (!id) return toast("请先连接服务器");
  try {
    const data = await api(
      `/api/ssh/servers/${encodeURIComponent(id)}/files?path=${encodeURIComponent($("ssh-file-path").value || ".")}`,
    );
    const root = clear($("ssh-files"));
    for (const entry of data.entries) {
      const download = entry.is_dir ? h("button", {
        text: "打开",
        onclick: () => {
          $("ssh-file-path").value = entry.path;
          loadSSHFiles();
        },
      }) : (entry.download_url
        ? h("a", {
          class: "button",
          href: entry.download_url,
          text: "下载",
        })
        : h("button", {
          text: "下载",
          onclick: () => downloadSSHFile(entry.path),
        }));
      root.append(h("div", { class: "file-row" },
        h("span", { text: `${entry.is_dir ? "📁" : "📄"} ${entry.name}` }),
        h("div", { class: "row" },
          h("span", { class: "meta", text: `${entry.size} bytes` }),
          download,
        ),
      ));
    }
    $("ssh-file-message").textContent = `已列出 ${data.path}`;
  } catch (error) {
    $("ssh-file-message").textContent = error.message;
  }
}

async function downloadSSHFile(path) {
  const id = $("ssh-terminal-server").value;
  try {
    const data = await api(
      `/api/ssh/servers/${encodeURIComponent(id)}/files-read?path=${encodeURIComponent(path)}`,
    );
    downloadBlob(bytesFromBase64(data.content_base64), path.split("/").pop());
  } catch (error) {
    toast(error.message);
  }
}

async function uploadSSHFile() {
  const id = $("ssh-terminal-server").value;
  const file = $("ssh-upload-file").files[0];
  const path = $("ssh-upload-path").value.trim();
  if (!id || !file || !path) return toast("请选择服务器、文件和远程路径");
  if (file.size > 5_000_000) return toast("远程上传上限为 5 MB");
  try {
    await api(
      `/api/ssh/servers/${encodeURIComponent(id)}/files-upload`,
      {
        method: "POST",
        body: {
          path,
          content_base64: base64FromArrayBuffer(await file.arrayBuffer()),
        },
      },
    );
    $("ssh-file-message").textContent = `已上传到 ${path}`;
    await loadSSHFiles();
  } catch (error) {
    $("ssh-file-message").textContent = error.message;
  }
}

async function deleteSSHServer(id) {
  if (!window.confirm("删除该服务器配置和加密凭据？此操作不可撤销。")) return;
  try {
    await api(`/api/ssh/servers/${encodeURIComponent(id)}`, {
      method: "DELETE",
    });
    await loadSSH();
  } catch (error) {
    toast(error.message);
  }
}

/* --------------------------------------------------------------- settings */
const SETTING_LABELS = {
  offline: "离线模式",
  "model.backend": "模型后端",
  "model.host": "Ollama 地址",
  "model.base_url": "OpenAI-compatible Base URL",
  "model.api_key_env": "API Key 环境变量名",
  "model.name": "当前模型",
  "model.temperature": "温度",
  "model.context_limit": "上下文字符上限",
  "model.timeout": "模型超时（秒）",
  "agent.max_steps": "任务最大步数",
  "agent.max_tool_calls": "最大工具调用数",
  "agent.max_retries": "模型重试次数",
  "agent.repeat_limit": "重复动作上限",
  "agent.max_replans": "重新规划次数",
  "agent.max_empty_retries": "空响应重试次数",
  "agent.max_lie_retries": "未完成声明纠正次数",
  "agent.plan_first": "复杂任务先规划",
  "agent.use_memory": "启用长期记忆",
  "agent.memory_limit": "记忆上下文条数",
  "tools.shell_enabled": "启用本机 Shell",
  "tools.confirm_dangerous": "危险工具需要确认",
  "security.write_scope": "写入权限范围",
  "ui.theme": "界面主题",
  "ui.language": "界面语言",
  "hardware.auto_select": "按硬件自动调整",
  "hardware.reserve_mb": "保留内存（MB）",
};

const SETTING_CHOICES = {
  "model.backend": ["ollama", "openai"],
  "security.write_scope": ["workspace", "read_only"],
  "ui.theme": ["dark", "light"],
  "ui.language": ["zh", "en"],
};

const SETTING_GROUPS = [
  ["模型与连接", (key) => key.startsWith("model.")],
  ["Agent 调度", (key) => key.startsWith("agent.")],
  ["权限与安全", (key) => key === "offline"
    || key.startsWith("tools.") || key.startsWith("security.")],
  ["界面与硬件", (key) => key.startsWith("ui.") || key.startsWith("hardware.")],
];

function buildSettingRow(key, value) {
  const row = h("div", { class: "setting" });
  row.append(
    h("label", { text: SETTING_LABELS[key] || key }),
    h("code", { text: key }),
  );
  let control;
  if (typeof value === "boolean") {
    control = h("input", { type: "checkbox" });
    control.checked = value;
  } else if (SETTING_CHOICES[key]) {
    control = h("select");
    for (const option of SETTING_CHOICES[key]) {
      control.append(h("option", {
        value: option,
        text: option,
        selected: option === value,
      }));
    }
  } else {
    control = h("input", {
      type: typeof value === "number" ? "number" : "text",
      step: typeof value === "number" && !Number.isInteger(value) ? "0.1" : "1",
    });
    control.value = value ?? "";
  }
  row.append(control, h("button", {
    type: "button",
    text: "保存",
    onclick: () => saveSetting(key, control, typeof value),
  }));
  return row;
}

async function loadSettings() {
  const data = await api("/api/settings");
  const root = clear($("settings-form"));
  const values = data.values;
  if (values["ui.theme"] === "light") document.body.classList.add("theme-light");
  else document.body.classList.remove("theme-light");
  for (const [title, matches] of SETTING_GROUPS) {
    const entries = Object.entries(values).filter(([key]) => matches(key));
    if (!entries.length) continue;
    const grid = h("div", { class: "setting-grid" });
    for (const [key, value] of entries) {
      grid.append(buildSettingRow(key, value));
    }
    root.append(h("section", { class: "setting-group" },
      h("h3", { text: title }),
      grid,
    ));
  }
}

async function saveSetting(key, control, originalType) {
  let value;
  if (typeof originalType === "boolean") value = control.checked;
  else if (originalType === "number") value = Number(control.value);
  else value = control.value;
  try {
    await api("/api/settings", { method: "POST", body: { key, value } });
    toast(`已保存 ${key}`);
    await loadSettings();
    await refreshHeader();
  } catch (error) {
    toast(error.message);
  }
}

/* --------------------------------------------------------------- logs/state */
async function loadLogs() {
  const [status, logs] = await Promise.all([
    api("/api/state"),
    api("/api/logs?limit=200"),
  ]);
  const cards = clear($("status-cards"));
  const entries = [
    ["版本", status.server_version],
    ["后端", status.provider || "未配置"],
    ["模型", status.model || "未选择"],
    ["模式", status.offline ? "离线" : "在线"],
    ["模型状态", status.model_available ? "就绪" : "未就绪"],
    ["工具数", status.tool_count],
    ["任务数", status.task_count],
    ["审计事件", status.audit_count],
  ];
  for (const [label, value] of entries) {
    cards.append(h("div", { class: "stat" }, h("span", { class: "muted", text: label }),
      h("strong", { text: value })));
  }
  const audit = clear($("audit-log"));
  if (!logs.items.length) {
    audit.append(h("div", { class: "muted", text: "暂无审计事件" }));
  } else {
    for (const item of logs.items.slice().reverse()) {
      const { ts, event, ...detail } = item;
      const when = ts
        ? new Date(ts * 1000).toLocaleTimeString([], { hour12: false })
        : "--:--:--";
      audit.append(h("div", { class: "log-row" },
        h("span", { text: when }),
        h("span", { class: "event", text: event || "event" }),
        h("span", { class: "detail", text: formatJSON(detail) }),
      ));
    }
  }
}

/* ---------------------------------------------------------------- bindings */
function wireEvents() {
  for (const button of document.querySelectorAll(".nav button")) {
    button.addEventListener("click", () => setView(button.dataset.view));
  }
  $("token-form").addEventListener("submit", (event) => {
    event.preventDefault();
    state.token = $("token-input").value.trim();
    if (!state.token) return;
    sessionStorage.setItem("nexus.token", state.token);
    $("token-gate").classList.add("hidden");
    $("app").classList.remove("hidden");
    boot();
  });
  $("mode-button").addEventListener("click", async () => {
    try {
      const current = await api("/api/state");
      renderHeader(await api("/api/mode", {
        method: "POST",
        body: { offline: !current.offline },
      }));
      toast(current.offline ? "已切换到在线模式" : "已切换到离线模式");
    } catch (error) {
      toast(error.message);
    }
  });
  $("refresh-button").addEventListener("click", () => setView(state.currentView));
  $("run-task").addEventListener("click", startTask);
  $("goal").addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      startTask();
    }
  });
  $("cancel-task").addEventListener("click", cancelCurrentTask);
  $("refresh-tasks").addEventListener("click", () => loadTasks().catch((e) => toast(e.message)));
  $("model-use").addEventListener("click", selectModel);
  $("model-start-engine").addEventListener("click", startLocalEngine);
  $("model-pull").addEventListener("click", pullModel);
  $("tool-run").addEventListener("click", runTool);
  $("file-list-button").addEventListener("click", () => loadFiles($("file-path").value));
  $("file-mkdir").addEventListener("click", makeLocalDir);
  $("file-upload").addEventListener("change", uploadLocalFile);
  $("file-read").addEventListener("click", () => openLocalFile($("editor-path").value.trim()));
  $("file-save").addEventListener("click", saveLocalFile);
  $("file-download").addEventListener("click", downloadLocalFile);
  $("file-delete").addEventListener("click", deleteLocalFile);
  $("ssh-form").addEventListener("submit", saveSSHServer);
  $("ssh-reset").addEventListener("click", resetSSHForm);
  $("ssh-secret-toggle").addEventListener("click", () => {
    setSSHSecretVisible(
      $("ssh-secret").closest(".secret-field").classList.contains("masked"),
    );
  });
  $("ssh-auth").addEventListener("change", updateSSHAuthField);
  $("ssh-connect").addEventListener("click", connectSSH);
  $("ssh-disconnect").addEventListener("click", disconnectSSH);
  $("ssh-run").addEventListener("click", runSSHCommand);
  $("ssh-file-list").addEventListener("click", loadSSHFiles);
  $("ssh-upload").addEventListener("click", uploadSSHFile);
  $("refresh-logs").addEventListener("click", () => loadLogs().catch((e) => toast(e.message)));
}

window.addEventListener("DOMContentLoaded", async () => {
  wireEvents();
  const fragment = new URLSearchParams(window.location.hash.slice(1));
  const fromUrl = fragment.get("token");
  state.token = fromUrl || sessionStorage.getItem("nexus.token") || "";
  if (fromUrl) {
    sessionStorage.setItem("nexus.token", fromUrl);
    history.replaceState(null, "", window.location.pathname + window.location.search);
  }
  if (!state.token) {
    showTokenGate();
    return;
  }
  $("app").classList.remove("hidden");
  await boot();
});
