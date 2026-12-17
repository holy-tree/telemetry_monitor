import {createPortal} from "./portal.js";
import {startSimulation} from "./apps/simulation/index.js";

const devices = {};
let busy = false;
const $ = (id) => document.getElementById(id);
const project = document.body.dataset.project;
const scoped = (path) => project && path.startsWith("/api/") ? `/projects/${project}${path}` : path;
let evaluationsEnabled = false, evaluationRefresh = 0;
let activeTab, evaluationId, evaluationModule;

function say(text, error = false) {
  $("notice").textContent = text;
  $("notice").classList.toggle("error", error);
}

async function request(path, body) {
  const response = await fetch(scoped(path), body === undefined ? {cache: "no-store"} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(typeof payload.detail === "string" ? payload.detail : `请求失败 (${response.status})`);
  }
  return response.json();
}

function controls() {
  simulation.controls();
  $("evaluation-management").hidden = !evaluationsEnabled;
  $("open-evaluation-cleanup").disabled = busy || !evaluationsEnabled;
  $("confirm-evaluation-cleanup").disabled = $("cancel-evaluation-cleanup").disabled = busy;
}

async function act(operation) {
  if (busy) return;
  busy = true; controls(); say("");
  try { await operation(); } catch (e) { say(e.message, true); }
  finally { busy = false; controls(); }
}

function workspaceLink(tab, id) {
  const query = new URLSearchParams({tab});
  if (id) query.set("evaluation_id", id);
  return `${location.pathname}?${query}`;
}

const display = createPortal({
  project, scoped, navigate: showTab,
  selectEvaluation(id) {
    evaluationId = id;
    history.replaceState(null, "", workspaceLink(activeTab, id));
  },
});

function showTab(tab, id = null, updateUrl = true) {
  if (id || !updateUrl) evaluationId = id;
  const contextId = evaluationId ?? (updateUrl ? evaluationPage?.current?.id : null);
  activeTab = display(tab, contextId);
  if (updateUrl) {
    const target = workspaceLink(activeTab, activeTab === "simulation" ? null : contextId);
    if (location.pathname + location.search !== target) history.pushState(null, "", target);
  }
  if (activeTab === "evaluator") refreshEvaluations().catch((e) => say(e.message, true));
  else {
    closeEvaluationPicker();
    if (activeTab === "simulation") simulation.scheduleDraw();
  }
}

function restoreTab() {
  const query = new URLSearchParams(location.search);
  showTab(query.get("tab"), query.get("evaluation_id"), false);
}

$("toggle-sidebar").onclick = () => {
  const collapsed = $("project-shell").classList.toggle("collapsed");
  const label = collapsed ? "展开侧栏" : "收起侧栏";
  $("toggle-sidebar").querySelector("span").textContent = label;
  $("toggle-sidebar").title = label;
  $("toggle-sidebar").setAttribute("aria-label", label);
  $("toggle-sidebar").setAttribute("aria-expanded", String(!collapsed));
};
window.addEventListener("popstate", restoreTab);

function showEvaluation(entry) {
  const frame = $("evaluation-detail");
  frame.hidden = !entry?.url;
  $("evaluation-empty").hidden = !frame.hidden;
  if (!entry?.url) {
    if (frame.hasAttribute("src")) frame.removeAttribute("src");
    delete frame.dataset.recordUrl;
    frame.style.removeProperty("height");
    return;
  }
  const url = new URL(entry.url, location.href);
  url.searchParams.set("embed", "1");
  // Polling the same record should not reload the iframe after its tab changes.
  if (frame.dataset.recordUrl === url.href) return;
  frame.dataset.recordUrl = url.href;
  if (evaluationModule) {
    url.searchParams.set("module", evaluationModule);
    url.hash = evaluationModule;
  }
  frame.style.removeProperty("height");
  frame.src = url.href;
}

window.addEventListener("message", (event) => {
  const frame = $("evaluation-detail");
  if (frame.hidden || !frame.hasAttribute("src") || event.source !== frame.contentWindow) return;
  const url = new URL(frame.src);
  const {type, evaluationId: id, height, module} = event.data ?? {};
  if (event.origin !== url.origin || id !== url.searchParams.get("evaluation_id")) return;
  if (type === "esa:embedded-module" && (module === "curves" || module === "results")) {
    evaluationModule = module;
  } else if (type === "esa:embedded-height" && Number.isFinite(height) && height >= 1) {
    frame.style.height = `${Math.ceil(height)}px`;
  }
});

const evaluationPageSize = 20;
const evaluationStatuses = {waiting: "等待数据", scoring: "评分中", completed: "已评分", incomplete: "数据不完整", failed: "评分失败"};
const evaluationPicker = $("evaluation-picker");
const evaluationPickerWrap = $("evaluation-picker-wrap");
const evaluationPickerPanel = $("evaluation-picker-panel");
const evaluationRecordList = $("evaluation-record-list");
const evaluationListStatus = $("evaluation-list-status");
const evaluationLoadMore = $("evaluation-load-more");
let evaluationPage = null;
let evaluationListSignature = null, evaluationCursor = null, evaluationHasMore = false, evaluationListRequest = null;

function evaluationLabel(entry) {
  const timestamp = new Date(entry.start_s * 1000).toLocaleString("zh-CN");
  const sensors = entry.sensors ?? [entry.sensor];
  const device = sensors.length > 1 ? `${sensors.length} 台设备` : devices[sensors[0]]?.label ?? sensors[0];
  return [timestamp, device, entry.detector_version, entry.status !== "completed" && evaluationStatuses[entry.status]].filter(Boolean).join(" · ");
}

async function refreshEvaluations() {
  if (activeTab !== "evaluator") return;
  const serial = ++evaluationRefresh;
  const query = new URLSearchParams({limit: evaluationPageSize, navigation: "true"});
  if (evaluationId) query.set("current_id", evaluationId);
  const result = await request(`/api/evaluations?${query}`);
  if (activeTab !== "evaluator" || serial !== evaluationRefresh) return;
  const current = result.current;
  const changed = current?.id !== evaluationPage?.current?.id;
  evaluationPage = result;
  if (evaluationId && current?.id !== evaluationId) {
    evaluationId = current?.id ?? null;
    history.replaceState(null, "", workspaceLink(activeTab, evaluationId));
  }
  evaluationsEnabled = result.enabled;
  controls();
  $("evaluation-nav").hidden = !result.neighbors.previous && !result.neighbors.next;
  $("evaluation-prev").disabled = !result.neighbors.previous;
  $("evaluation-next").disabled = !result.neighbors.next;
  showEvaluation(current);
  if (!current?.url) {
    $("evaluation-status").textContent = current ? evaluationStatuses[current.status] ?? "等待评估" :
      result.enabled ? "暂无评估记录" : "自动评估未启用";
    $("evaluation-message").textContent = current ? current.error || "评估完成后，曲线和评分会显示在这里。" :
      result.enabled ? "在仿真智能体完成一次仿真，即可在这里查看结果。" : "请从实验控制台进入已配置评估的实验。";
    const retry = $("evaluation-retry");
    retry.hidden = !["failed", "incomplete"].includes(current?.status);
    retry.onclick = retry.hidden ? null : () => act(async () => {
      await request(`/api/evaluations/${encodeURIComponent(current.id)}/retry`, {});
      await refreshEvaluations();
    });
  }
  $("evaluation-picker-value").textContent = current ? evaluationLabel(current) : "暂无记录";
  evaluationPicker.disabled = !current;
  $("evaluation-picker-hint").hidden = !current;
  if (!current) closeEvaluationPicker();
  if (changed) for (const option of evaluationRecordList.children) {
    option.setAttribute("aria-current", String(option.dataset.evaluationId === current?.id));
  }
}

function appendEvaluationChoices(records) {
  const current = evaluationPage.current?.id;
  evaluationRecordList.append(...records.map((entry) => {
    const option = document.createElement("button");
    option.type = "button";
    option.dataset.evaluationId = entry.id;
    option.setAttribute("aria-current", String(entry.id === current));
    option.textContent = evaluationLabel(entry);
    return option;
  }));
}

function closeEvaluationPicker(restoreFocus = false) {
  evaluationPickerPanel.hidden = true;
  evaluationPicker.setAttribute("aria-expanded", "false");
  if (restoreFocus) evaluationPicker.focus();
}

function openEvaluationPicker() {
  const {records, has_more: more} = evaluationPage;
  const signature = JSON.stringify([more, records.map((entry) => [entry.id, evaluationLabel(entry)])]);
  if (signature !== evaluationListSignature) {
    evaluationListSignature = signature;
    evaluationListRequest = null;
    evaluationCursor = records.at(-1)?.id;
    evaluationHasMore = more;
    evaluationRecordList.replaceChildren();
    appendEvaluationChoices(records);
    evaluationRecordList.scrollTop = 0;
    evaluationListStatus.textContent = "";
    evaluationLoadMore.hidden = !more;
    evaluationLoadMore.removeAttribute("aria-disabled");
  }
  evaluationPickerPanel.hidden = false;
  evaluationPicker.setAttribute("aria-expanded", "true");
  (evaluationRecordList.querySelector('[aria-current="true"]') ?? evaluationRecordList.firstElementChild)?.focus();
}

async function loadOlderEvaluations() {
  if (evaluationListRequest || !evaluationHasMore) return;
  const before = encodeURIComponent(evaluationCursor);
  const last = evaluationRecordList.lastElementChild;
  const pending = request(`/api/evaluations?limit=${evaluationPageSize}&before=${before}`);
  evaluationListRequest = pending;
  evaluationListStatus.textContent = "正在加载更早记录…";
  evaluationLoadMore.setAttribute("aria-disabled", "true");
  try {
    const result = await pending;
    if (evaluationListRequest !== pending) return;
    appendEvaluationChoices(result.records);
    evaluationCursor = result.records.at(-1)?.id ?? evaluationCursor;
    evaluationHasMore = result.has_more;
    evaluationListStatus.textContent = "";
    if (document.activeElement === evaluationLoadMore) last?.nextElementSibling?.focus();
  } catch (error) {
    if (evaluationListRequest !== pending) return;
    evaluationListSignature = null;
    evaluationListStatus.textContent = error.message;
  } finally {
    if (evaluationListRequest === pending) {
      evaluationListRequest = null;
      evaluationLoadMore.hidden = !evaluationHasMore;
      evaluationLoadMore.removeAttribute("aria-disabled");
    }
  }
}

evaluationPicker.onclick = () => evaluationPickerPanel.hidden ? openEvaluationPicker() : closeEvaluationPicker();
evaluationLoadMore.onclick = loadOlderEvaluations;
evaluationRecordList.addEventListener("scroll", () => {
  const remaining = evaluationRecordList.scrollHeight - evaluationRecordList.scrollTop - evaluationRecordList.clientHeight;
  if (!evaluationPickerPanel.hidden && remaining < 48) loadOlderEvaluations();
}, {passive: true});
evaluationRecordList.addEventListener("click", (event) => {
  const option = event.target.closest("[data-evaluation-id]");
  if (!option) return;
  closeEvaluationPicker(true);
  showTab("evaluator", option.dataset.evaluationId);
});
evaluationPickerWrap.addEventListener("keydown", (event) => {
  if (evaluationPickerPanel.hidden) return;
  if (event.key === "Escape") {
    event.preventDefault();
    closeEvaluationPicker(true);
  } else if (event.target.parentElement === evaluationRecordList && ["ArrowUp", "ArrowDown"].includes(event.key)) {
    event.preventDefault();
    const next = event.key === "ArrowUp" ? event.target.previousElementSibling : event.target.nextElementSibling;
    (next ?? (event.key === "ArrowDown" && !evaluationLoadMore.hidden ? evaluationLoadMore : null))?.focus();
  }
});
evaluationPickerWrap.addEventListener("focusout", (event) => {
  if (event.relatedTarget && !evaluationPickerWrap.contains(event.relatedTarget)) closeEvaluationPicker();
});
for (const [id, direction] of [["evaluation-prev", "previous"], ["evaluation-next", "next"]]) {
  $(id).onclick = () => {
    const target = evaluationPage?.neighbors[direction];
    if (target) {
      closeEvaluationPicker();
      showTab("evaluator", target);
    }
  };
}

function updateCleanupScope() {
  const range = $("evaluation-cleanup-scope").value === "range";
  const fields = $("evaluation-cleanup-range");
  fields.hidden = fields.disabled = !range;
  $("confirm-evaluation-cleanup").textContent = range ? "确认清理" : "确认清理全部";
}

const evaluationManagement = $("evaluation-management");
const evaluationManagementSummary = evaluationManagement.querySelector("summary");
evaluationManagement.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !evaluationManagement.open) return;
  evaluationManagement.open = false;
  evaluationManagementSummary.focus();
});
document.addEventListener("pointerdown", (event) => {
  if (evaluationManagement.open && !evaluationManagement.contains(event.target)) evaluationManagement.open = false;
  if (!evaluationPickerPanel.hidden && !evaluationPickerWrap.contains(event.target)) closeEvaluationPicker();
});
$("open-evaluation-cleanup").onclick = () => {
  evaluationManagement.open = false;
  evaluationManagementSummary.focus();
  $("evaluation-cleanup-form").reset();
  $("evaluation-cleanup-error").hidden = true;
  updateCleanupScope();
  $("evaluation-cleanup").showModal();
};
$("evaluation-cleanup-scope").onchange = updateCleanupScope;
$("cancel-evaluation-cleanup").onclick = () => $("evaluation-cleanup").close();
$("evaluation-cleanup").addEventListener("cancel", (event) => { if (busy) event.preventDefault(); });
$("evaluation-cleanup-form").onsubmit = (event) => {
  event.preventDefault();
  const body = {scope: $("evaluation-cleanup-scope").value};
  const error = $("evaluation-cleanup-error");
  error.hidden = true;
  if (body.scope === "range") {
    body.start_s = Date.parse($("evaluation-cleanup-start").value) / 1000;
    body.end_s = Date.parse($("evaluation-cleanup-end").value) / 1000;
    if (!Number.isFinite(body.start_s) || !Number.isFinite(body.end_s) || body.start_s >= body.end_s) {
      error.textContent = "请选择有效的起止时间，结束时间应晚于开始时间。";
      error.hidden = false;
      return;
    }
  }
  act(async () => {
    try {
      const {deleted, failed} = await request("/api/evaluations/clear", body);
      $("evaluation-cleanup").close();
      evaluationListSignature = null;
      const status = $("evaluation-cleanup-status");
      status.textContent = `已清理 ${deleted} 条记录。${failed ? `${failed} 条归档未能删除，记录已保留。` : ""}`;
      status.hidden = false;
      await refreshEvaluations();
    } catch (problem) {
      if (!$("evaluation-cleanup").open) throw problem;
      error.textContent = problem.message;
      error.hidden = false;
    }
  });
};


const simulation = startSimulation({
  devices, scoped, request, say, act, isBusy: () => busy, workspaceLink, showTab,
  onEvaluation: () => refreshEvaluations().catch(() => {}),
});
restoreTab();
setInterval(() => refreshEvaluations().catch(() => {}), 1500);

if (project) fetch(`/api/projects/${project}`, {cache: "no-store"}).then((response) => {
  if (!response.ok) throw new Error("无法加载实验信息");
  return response.json();
}).then(({name}) => { $("project-title").textContent = name; document.title = `${name} · 遥测实验`; })
  .catch((error) => say(error.message, true));
