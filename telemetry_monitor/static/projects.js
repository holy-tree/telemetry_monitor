"use strict";

const $ = (id) => document.getElementById(id);
const dialog = $("project-editor"), form = $("project-form");
let agentAvailable = false, editing = null;

async function api(path = "", method = "GET", body) {
  const response = await fetch(`/api/projects${path}`, {method, cache: "no-store", ...(body && {
    body: JSON.stringify(body), headers: {"Content-Type": "application/json"},
  })});
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(typeof data.detail === "string" ? data.detail : `操作失败 (${response.status})`);
  }
  return response.status === 204 ? null : response.json();
}

function action(label, handler, style = "") {
  const button = document.createElement("button");
  button.type = "button";
  button.className = style;
  button.textContent = label;
  button.onclick = handler;
  return button;
}

function syncEditor() {
  $("project-algorithm-row").hidden = $("project-algorithm").disabled = $("project-detector").value !== "agent";
}

function edit(project = null) {
  editing = project;
  $("editor-title").textContent = project ? "编辑实验" : "新建实验";
  $("project-name").value = project?.name ?? "";
  $("project-detector").querySelector('option[value="agent"]').disabled = !agentAvailable;
  $("project-detector").value = project?.detector.adapter ?? (agentAvailable ? "agent" : "local");
  $("project-algorithm").value = project?.detector.adapter === "agent" ? project.detector.algorithm : "smed";
  $("project-error").hidden = true;
  syncEditor();
  dialog.showModal();
}

function notice(text, error = false) {
  $("projects-status").textContent = text;
  $("projects-status").classList.toggle("error", error);
}

async function load() {
  const data = await api();
  agentAvailable = data.agent_available;
  $("new-project").disabled = false;
  $("project-list").replaceChildren(...data.projects.map((project) => {
    const card = document.createElement("article"), title = document.createElement("h2"), info = document.createElement("p");
    const link = document.createElement("a"), group = document.createElement("div"), details = document.createElement("p");
    card.className = "card project-card";
    group.className = "actions";
    title.textContent = project.name;
    const state = {completed: "已完成", failed: "运行失败", interrupted: "运行中断", scoring: "评估处理中"};
    info.textContent = `${project.detector.algorithm} · ${project.active ? "运行中" : state[project.last_phase] ?? "未运行"}`;
    details.textContent = project.last_evaluation_s ?
      `最近评估：${new Date(project.last_evaluation_s * 1000).toLocaleString()}` : "暂无评估";
    link.href = `/projects/${project.id}/`;
    link.textContent = "打开实验";
    link.className = "project-open";
    group.append(link, action("编辑", () => edit(project)));
    if (project.deletable) group.append(action("删除", async () => {
      if (!confirm(`删除「${project.name}」及其遥测、录制、检测和评估数据？此操作无法撤销。`)) return;
      try { await api(`/${project.id}`, "DELETE"); await load(); }
      catch (e) { notice(e.message, true); }
    }, "danger"));
    card.append(title, info, details, group);
    return card;
  }));
  notice("");
}

$("new-project").onclick = () => edit();
$("cancel-editor").onclick = () => dialog.close();
$("project-detector").onchange = syncEditor;
form.onsubmit = async (event) => {
  event.preventDefault();
  const button = form.querySelector('[type="submit"]');
  if (button.disabled) return;
  button.disabled = true;
  const adapter = $("project-detector").value;
  const detector = {adapter, algorithm: adapter === "agent" ? $("project-algorithm").value.trim() : "startup-mad"};
  try {
    const saved = await api(editing ? `/${editing.id}` : "", editing ? "PUT" : "POST",
      {name: $("project-name").value.trim(), detector});
    if (!editing) { location.assign(`/projects/${saved.id}/`); return; }
    dialog.close();
    await load();
  } catch (e) {
    $("project-error").textContent = e.message;
    $("project-error").hidden = false;
  } finally { button.disabled = false; }
};

load().catch((e) => notice(e.message, true));
