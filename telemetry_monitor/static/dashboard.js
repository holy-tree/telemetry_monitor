import {createPortal} from "./portal.js";

const $ = (id) => document.getElementById(id);
const project = document.body.dataset.project;
const scoped = (path) => project && path.startsWith("/api/") ? `/projects/${project}${path}` : path;
const chart = new TelemetryChart($("chart"), $("point-tooltip"));
let devices = {}, plots = [chart], selected = "gyroscope", stream = null;
let reconnectTimer = null;
const deviceOptions = new Map(), workspaces = new Map(), hiddenChannels = new Map();
const deviceStatuses = new Map();
let evaluationsEnabled = false, evaluationRefresh = 0;
let agent = {enabled: false, active: false, episode: null}, agentRefresh = 0;
const agentPhases = {preparing: "准备检测器", sending: "采样运行中", finishing: "检测收尾",
  scoring: "ESA 评分中", completed: "评估完成", failed: "运行失败", interrupted: "运行中断"};
let activeTab, evaluationId, evaluationModule;
const settingIds = ["rate", "window", "auto", "interval", "gap", "mode"];
const batteryKeys = ["battery_initial_soc_pct", "battery_capacity_ah", "battery_load_w", "battery_solar_w", "battery_speed"];
const statusText = {idle: "等待启动", running: "运行中", paused: "已暂停", stopped: "已停止"};
const SLIDER_MAX = 1000;
const MIN_SPAN = 1, MAX_SPAN = 300;
const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
const clockTime = (value) => new Date(value * 1000).toLocaleTimeString("zh-CN", {hour12: false});
let state = null, runId = null, samples = [], live = true, viewEnd = 0, zoomSpan = null;
let pendingDraw = false, busy = false, playbackPage = null, playbackTimer = null, playbackRequest = null;
const yViews = new Map();
let pointer = null, drag = null;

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

async function refreshFiles() {
  const sensor = selected;
  const result = await request(devicePath("/api/recordings", sensor));
  if (sensor !== selected) return;
  $("files").replaceChildren(...(result.files.length ? result.files : [null]).map((name) => {
    const li = document.createElement("li");
    if (name) {
      const a = document.createElement("a");
      a.href = scoped(`/api/recordings/${encodeURIComponent(name)}`);
      a.textContent = name;
      a.download = name;
      li.append(a);
    } else li.textContent = "暂无已完成的录制";
    return li;
  }));
}

function devicePath(path, sensor = selected) {
  return `${path}${path.includes("?") ? "&" : "?"}sensor=${encodeURIComponent(sensor)}`;
}

function configVisibility() {
  const mode = $("auto").value, rule = state?.device.faults[$("kind").value];
  $("interval-row").hidden = $("interval").disabled = mode !== "interval";
  $("gap-row").hidden = $("gap").disabled = mode !== "max_gap";
  $("duration-row").hidden = $("duration").disabled = !rule?.duration;
  $("amplitude-row").hidden = $("amplitude").disabled = rule?.strength == null;
  $("battery-settings").hidden = selected !== "battery";
  for (const key of batteryKeys) $(key).disabled = $("battery-settings").hidden;
}

function options(select, entries) {
  select.replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
}

function channelLabel(device, key) {
  if (key === "attitude") return "姿态四元数";
  return device?.groups.flatMap((group) => group.channels).find((c) => c.id === key)?.label ?? key;
}

function setFaultFields() {
  const device = state.device, rule = device.faults[$("kind").value];
  const previous = $("axis").value;
  options($("axis"), rule.targets.map((key) => [key, channelLabel(device, key)]));
  if (rule.targets.includes(previous)) $("axis").value = previous;
  if (rule.strength != null) {
    $("amplitude").value = rule.strength;
    $("amplitude").max = rule.maximum;
    $("amplitude-label").textContent = `幅值（${rule.unit}）`;
  }
  configVisibility();
}

function configurePlots(device) {
  const container = $("plots");
  resizeObserver.disconnect();
  container.classList.toggle("stacked", device.groups.length > 1);
  container.classList.toggle("wide-grid", device.groups.length > 2);
  for (const panel of Array.from(container.children).slice(1)) panel.remove();
  plots = [chart];
  for (let i = 1; i < device.groups.length; i++) {
    const panel = container.firstElementChild.cloneNode(true);
    const canvas = panel.querySelector("canvas"), tooltip = panel.querySelector(".point-tooltip");
    canvas.removeAttribute("id"); tooltip.removeAttribute("id"); tooltip.hidden = true;
    container.append(panel);
    const extra = new TelemetryChart(canvas, tooltip);
    bindChart(extra);
    plots.push(extra);
  }
  const legend = $("legend");
  legend.replaceChildren();
  plots.forEach((plot, i) => {
    const group = device.groups[i], title = plot.canvas.closest(".plot-stage").querySelector(".group-label");
    title.textContent = group.label;
    title.hidden = plots.length < 2;
    plot.canvas.setAttribute("aria-label", `${group.label}的遥测曲线、故障真值与预测区间`);
    resizeObserver.observe(plot.canvas);
    for (const [j, channel] of group.channels.entries()) {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "legend-channel";
      item.textContent = channel.label;
      item.style.color = plot.seriesColor(channel.id, j);
      const hidden = hiddenChannels.get(selected) ?? new Set();
      hiddenChannels.set(selected, hidden);
      const sync = () => {
        const visible = !hidden.has(channel.id);
        item.setAttribute("aria-pressed", String(visible));
        item.title = visible ? `隐藏${channel.label}` : `显示${channel.label}`;
      };
      item.onclick = () => {
        if (hidden.has(channel.id)) hidden.delete(channel.id);
        else hidden.add(channel.id);
        pointer = null;
        sync(); scheduleDraw();
      };
      sync();
      legend.append(item);
    }
  });
  const warning = document.createElement("span");
  warning.className = "fault"; warning.textContent = "故障真值";
  const prediction = document.createElement("span");
  prediction.id = "prediction-legend";
  prediction.className = "prediction"; prediction.textContent = "检测预测"; prediction.hidden = true;
  legend.append(warning, prediction);
  $("plot-title").textContent = device.title;
}

function controls() {
  const status = state?.status;
  const running = status === "running", paused = status === "paused";
  const statuses = [...deviceStatuses.values()];
  const anyRunning = statuses.includes("running"), anyPaused = statuses.includes("paused");
  const resumeAll = !anyRunning && anyPaused;
  const agentOwnsDevice = agent.active && agent.episode?.sensors.includes(selected);
  const chosen = selectedAgentDevices();
  $("agent-start").disabled = !agent.enabled || busy || agent.active || !chosen.length || chosen.some((sensor) => {
    const value = sensor === selected && state ? state.status : deviceStatuses.get(sensor);
    return value == null || ["running", "paused"].includes(value);
  });
  $("agent-duration").disabled = $("agent-devices").disabled = busy || agent.active;
  $("agent-stop").disabled = busy || !agent.active || agent.episode?.phase !== "sending";
  $("agent-start").hidden = agent.active;
  $("agent-stop").hidden = !agent.active;
  $("start-all").disabled = busy || !deviceOptions.size || agent.active;
  $("pause-all").textContent = resumeAll ? "全部继续" : "全部暂停";
  $("pause-all").dataset.action = resumeAll ? "resume" : "pause";
  $("pause-all").disabled = $("stop-all").disabled = busy || !(anyRunning || anyPaused);
  $("device-picker").disabled = busy || !deviceOptions.size;
  $("evaluation-management").hidden = !evaluationsEnabled;
  $("open-evaluation-cleanup").disabled = busy || !evaluationsEnabled;
  $("confirm-evaluation-cleanup").disabled = $("cancel-evaluation-cleanup").disabled = busy;
  $("start").disabled = busy || !state || running || agentOwnsDevice;
  $("start").textContent = paused ? "继续" : "开始";
  $("pause").disabled = busy || !running || agentOwnsDevice;
  $("stop").disabled = busy || !(running || paused);
  $("stop").textContent = agentOwnsDevice ? "停止并评分" : "停止";
  $("trigger").disabled = busy || !running;
  $("record").disabled = busy || state?.settings.record_mode !== "selective" || !(running || (paused && state.recording));
  $("record").textContent = state?.recording ? "结束录制" : "开始录制";
  $("record-status").textContent = state?.recording ? `正在录制：${state.recording}` :
    ({full: "全程模式：随新运行开始，停止后可下载。", selective: "选择性模式：点击开始 / 结束录制。"}[state?.settings.record_mode] ?? "未录制");
}

function updateDeviceOption(name, next) {
  deviceStatuses.set(name, next.status);
  const option = deviceOptions.get(name);
  if (option) option.textContent = `${devices[name].label} · ${next.recording ? "录制中" : statusText[next.status]}`;
}

function setState(next, requestFiles = false) {
  if (next.sensor !== selected) return;
  updateDeviceOption(selected, next);
  const first = !state;
  const deviceChanged = first || state.sensor !== next.sensor;
  const changedRun = next.run_id !== runId;
  const refresh = requestFiles || first || next.recording !== state.recording || next.status !== state.status;
  if (changedRun) {
    runId = next.run_id;
    samples = []; live = true; viewEnd = 0; zoomSpan = null; playbackPage = null;
    yViews.clear(); pointer = null; finishDrag();
    clearTimeout(playbackTimer);
    playbackTimer = null;
    playbackRequest?.abort();
    playbackRequest = null;
    $("last-fault").textContent = "指令作用于下一条尚未推送的样本。";
  }
  state = next;
  if (first) {
    const s = next.next_settings ?? next.settings;
    $("rate").value = s.sample_rate_hz; $("window").value = s.window_s;
    $("auto").value = s.auto_mode; $("interval").value = s.interval_s;
    $("gap").value = s.max_gap_s; $("mode").value = s.record_mode;
    for (const key of batteryKeys) $(key).value = s[key];
    const saved = workspaces.get(selected);
    if (saved?.runId === runId) {
      for (const [id, value] of Object.entries(saved.inputs)) $(id).value = value;
      ({live, viewEnd, zoomSpan} = saved);
    }
    configVisibility();
  }
  if (deviceChanged) {
    configurePlots(next.device);
    options($("kind"), Object.entries(next.device.faults).map(([key, rule]) => [key, rule.label]));
    setFaultFields();
    const saved = workspaces.get(selected);
    if (saved?.runId === runId) {
      for (const [i, bounds] of saved.yBounds.entries()) if (bounds && plots[i]) yViews.set(plots[i], bounds);
    }
  }
  controls();
  if (next.error) say(next.error, true);
  if (refresh) refreshFiles().catch((e) => say(e.message, true));
  scheduleDraw();
}

function append(sample) {
  if (sample.run_id !== runId || sample.seq <= (samples.at(-1)?.seq ?? -1)) return;
  samples.push(sample);
  if (samples[0].t_s < sample.t_s - (state?.history_s ?? 300)) {
    const oldest = sample.t_s - (state?.history_s ?? 300);
    samples.splice(0, lowerBound(oldest - 1e-8));
  }
  scheduleDraw();
}

function lowerBound(time, rows = samples) {
  let lo = 0, hi = rows.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (rows[mid].t_s < time) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function viewport() {
  const origin = state?.epoch ?? 0;
  const newest = samples.at(-1)?.t_s ?? 0;
  const span = zoomSpan ?? clamp($("window").valueAsNumber || state?.settings.window_s || 60, MIN_SPAN, MAX_SPAN);
  const earliestEnd = Math.min(origin + span, newest);
  const right = live ? newest : clamp(viewEnd, origin, newest);
  return {left: right - span, right, span, newest, earliestEnd};
}

function needsPlayback(left, right) {
  const origin = state?.epoch ?? 0;
  if (!runId || !samples.length || Math.max(origin, left) >= samples[0].t_s - 1e-8) return false;
  // Only the portion earlier than the SSE buffer must come from disk.
  return !playbackPage || playbackPage.start > Math.max(origin, left) + 1e-8 ||
    playbackPage.end < Math.min(right, samples[0].t_s) - 1e-8;
}

function loadPlayback() {
  if (playbackTimer !== null || playbackRequest) return;
  playbackTimer = setTimeout(async () => {
    playbackTimer = null;
    const {left, right, newest, span} = viewport();
    if (!needsPlayback(left, right)) return;
    const padding = clamp(span / 3, 2, 30);
    const start = Math.max(state?.epoch ?? 0, left - padding);
    const end = Math.min(newest, right + padding);
    const requestRun = runId, controller = new AbortController();
    playbackRequest = controller;
    let loaded = false;
    try {
      const params = new URLSearchParams({run_id: requestRun, start_s: start, end_s: end});
      const response = await fetch(scoped(devicePath(`/api/history?${params}`)), {signal: controller.signal});
      if (!response.ok) throw new Error(`历史数据加载失败 (${response.status})`);
      const page = await response.json();
      if (page.run_id === runId) {
        playbackPage = {start, end, rows: page.samples};
        loaded = true;
      }
    } catch (e) {
      if (e.name !== "AbortError" && requestRun === runId) say(e.message, true);
    } finally {
      if (playbackRequest === controller) playbackRequest = null;
      if (loaded) scheduleDraw();
    }
  }, 60);
}

function scheduleDraw() {
  if (pendingDraw) return;
  pendingDraw = true;
  requestAnimationFrame(() => { pendingDraw = false; draw(); });
}

function draw() {
  const latest = samples.at(-1);
  const {left, right, newest, earliestEnd, span} = viewport();
  const slider = $("history");
  slider.disabled = newest - earliestEnd < 0.001;
  slider.value = live || slider.disabled ? SLIDER_MAX : clamp(SLIDER_MAX * (right - earliestEnd) / (newest - earliestEnd), 0, SLIDER_MAX);
  slider.style.setProperty("--progress", `${slider.valueAsNumber / 10}%`);
  slider.setAttribute("aria-valuetext", live ? "实时" : `回看到 ${clockTime(right)}`);
  const device = state?.device;
  $("plot-meta").textContent = `${statusText[state?.status] ?? "等待连接"} · ${device?.label ?? "遥测"} · ${state?.settings.sample_rate_hz ?? 10} Hz${state?.backend ? ` · ${state.backend}` : ""}`;
  $("view-mode").textContent = live ? "实时跟随" : "自由视图";
  $("view-mode").classList.toggle("following", live);
  $("range-label").textContent = latest ? `${live ? "实时跟随" : "历史回看"} · ${clockTime(left)} – ${clockTime(right)} · 窗口 ${span.toFixed(1)} s · 最新 #${latest.seq}` : "实时跟随";
  const hits = latest?.detected_axes ?? [];
  const agentRun = runId && runId === agent.episode?.session_ids?.[selected];
  $("detector").textContent = agentRun ? `${agent.episode.detector?.algorithm ?? "检测器"}：${agentPhases[agent.episode.phase]}` : latest ?
    `示例检测器（最新帧）：${hits.length ? hits.map((key) => channelLabel(device, key)).join("、") + " 异常" : "无异常"}` : "示例检测器：等待数据";
  $("detector").classList.toggle("hit", !agentRun && hits.length > 0);
  const ctx = latest?.context;
  const contextText = ctx?.measurement_status ? ({valid: "姿态有效", blinded: "正常遮盲 · 读数缺测", dropout: "异常掉帧 · 读数缺测"}[ctx.measurement_status]) :
    ctx && "eclipse" in ctx ? `${ctx.eclipse ? "地影" : "日照"}` + ("model_time_s" in ctx ? ` · 电池模型时间 ${ctx.model_time_s.toFixed(1)} s · ${state.settings.battery_speed}×` : "") :
      ctx?.maneuver ? "正常机动" : "";
  $("device-status").hidden = !contextText;
  $("device-status").textContent = contextText;
  const loading = needsPlayback(left, right);
  if (loading) loadPlayback();
  const dt = 1 / (state?.settings.sample_rate_hz ?? 10);
  const predictions = agentRun ? (agent.episode.prediction_intervals?.[selected] ?? []).map((interval) => ({
    ...interval, open: interval.end_s == null, end_s: interval.end_s ?? (latest ? latest.t_s + dt : interval.start_s),
  })).filter(({start_s, end_s}) => start_s < right && end_s > left && start_s < end_s) : [];
  const visible = (rows) => rows.slice(lowerBound(left - dt - 1e-8, rows), lowerBound(right + dt + 1e-8, rows));
  const points = [...visible(playbackPage?.rows ?? []).filter((s) => s.seq < (samples[0]?.seq ?? Infinity)), ...visible(samples)];
  if (!device) return;
  $("prediction-legend").hidden = !agentRun;
  const kinds = Object.fromEntries(Object.entries(device.faults).map(([key, rule]) => [key, rule.label]));
  plots.forEach((plot, i) => {
    const group = device.groups[i];
    const axes = group.channels.map((c) => c.id).filter((key) => !hiddenChannels.get(selected)?.has(key));
    const metadata = Object.fromEntries(group.channels.map((c, index) => [c.id, {...c, index}]));
    const message = !axes.length ? "曲线已隐藏，点击图例恢复" : latest ?
      (loading && !points.length ? "正在读取历史数据…" : "") : "点击「开始」或「全部开始新运行」";
    plot.draw({left, right, points, axes, metadata, message, unit: group.channels[0].unit, samplePeriod: dt,
      predictions: predictions.filter(({channel}) => axes.includes(channel)),
      bounds: yViews.get(plot) ?? TelemetryChart.bounds(points, axes, left, right)});
    if (!drag && pointer?.plot === plot) plot.hover(pointer, kinds);
  });
}

async function act(operation) {
  if (busy) return;
  busy = true; controls(); say("");
  try { await operation(); } catch (e) { say(e.message, true); }
  finally { busy = false; controls(); }
}

function setAgent(next) {
  const prior = agent.episode;
  agent = next;
  $("agent-panel").hidden = !next.enabled;
  const episode = next.episode;
  $("agent-phase").textContent = agentPhases[episode?.phase] ?? "就绪";
  $("agent-phase").dataset.phase = episode?.phase ?? "idle";
  const endpoint = episode?.udp_endpoint;
  const sampleText = episode ? `已发送 ${episode.samples}/${episode.target_samples} 帧` : "";
  const caption = episode ? [episode.sensors.map((sensor) => devices[sensor]?.label ?? sensor).join("、"),
    episode.evaluated_seconds == null ? `计划 ${episode.duration} 秒` : `评估 ${Number(episode.evaluated_seconds.toFixed(2))} 秒`, sampleText,
    episode.live_error && "实时指标连接中断，正在重试"].filter(Boolean).join(" · ") : "";
  const message = episode?.error || caption || "选定设备后开始仿真，到时自动结束并评分。";
  if ($("agent-progress").textContent !== message) $("agent-progress").textContent = message;
  $("agent-progress").classList.toggle("error", Boolean(episode?.error));
  const bar = $("agent-progress-bar");
  bar.hidden = !next.active || episode?.phase !== "sending" || !episode.target_samples;
  if (!bar.hidden) { bar.max = episode.target_samples; bar.value = episode.samples; }
  $("active-algorithm").textContent = episode && next.active ? `本轮算法：${episode.detector?.algorithm ?? "—"}` :
    `当前算法：${next.detector?.algorithm ?? "—"}`;
  $("agent-devices").title = next.detector?.adapter === "agent" ? "只选择 Agent 已配置的设备" : "";
  $("agent-connection").hidden = !endpoint;
  if (endpoint) $("agent-endpoint").textContent = `UDP ${endpoint.host}:${endpoint.port}`;
  $("agent-result").hidden = !episode?.evaluation_url;
  if (episode?.evaluation_url) {
    $("agent-result").href = workspaceLink("evaluator", episode.evaluation_id);
    $("agent-result").onclick = (event) => { event.preventDefault(); showTab("evaluator", episode.evaluation_id); };
  }
  else $("agent-result").removeAttribute("href");
  const metric = episode?.metrics;
  const format = (value, digits = 1) => Number.isFinite(value) ? value.toFixed(digits) : "—";
  $("agent-metrics").hidden = !metric && (!next.enabled || (episode?.detector ?? next.detector)?.adapter !== "agent");
  $("performance-state").textContent = metric ? (next.active && !metric.final ? "随运行更新" : "最近一次读数") : "等待检测器上报";
  $("metric-cpu").textContent = format(metric?.cpu_percent);
  $("metric-memory").textContent = format(metric?.peak_rss_mib);
  $("metric-throughput").textContent = format(metric?.channel_points_per_second);
  $("metric-latency").textContent = format(metric?.point_processing_ms?.p95, 2);
  $("agent-alert").hidden = !episode || !["sending", "finishing", "scoring", "completed"].includes(episode.phase);
  if (episode) $("agent-alert").textContent = `检测告警：${episode.prediction_count ?? episode.alert_count ?? 0} 条` +
    (episode.latest_alert ? ` · 最近 ${episode.latest_alert.channel}（${episode.latest_alert.kind === "closed" ? "已关闭" : "打开"}）` : "");
  if (episode?.phase === "completed" && (prior?.phase !== "completed" || prior.evaluation_id !== episode.evaluation_id)) {
    refreshEvaluations().catch(() => {});
  }
  controls(); scheduleDraw();
}

function selectedAgentDevices() {
  return Array.from($("agent-device-list").querySelectorAll("input:checked"), (input) => input.value);
}

function runSettings() {
  const settings = state.next_settings ?? state.settings;
  return {...settings, sensor: selected,
    sample_rate_hz: $("rate").valueAsNumber, window_s: $("window").valueAsNumber,
    auto_mode: $("auto").value, interval_s: $("interval").valueAsNumber || settings.interval_s,
    max_gap_s: $("gap").valueAsNumber || settings.max_gap_s, record_mode: $("mode").value,
    ...Object.fromEntries(batteryKeys.map((key) => [key, $(key).disabled ? settings[key] : $(key).valueAsNumber]))};
}

async function refreshAgent() {
  if (busy) return;
  const serial = ++agentRefresh;
  const next = await request("/api/agent");
  if (serial === agentRefresh && !busy) setAgent(next);
}

$("agent-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (busy || $("agent-start").disabled) return;
  const sensors = selectedAgentDevices();
  let settings = null;
  if (sensors.includes(selected) && state) {
    if (!$("settings").reportValidity()) return;
    settings = runSettings();
  } else selectDevice(sensors[0]);
  act(async () => {
    agentRefresh++;
    setAgent(await request("/api/agent/run", {sensors, settings, duration: $("agent-duration").valueAsNumber}));
  });
});
$("agent-device-list").addEventListener("change", controls);
$("agent-stop").onclick = () => act(async () => {
  agentRefresh++;
  setAgent(await request(`/api/agent/stop?run_id=${encodeURIComponent(agent.episode.run_id)}`, {}));
});

$("settings").addEventListener("submit", (e) => {
  e.preventDefault();
  if (!state || state.status === "running" || (agent.active && agent.episode?.sensors.includes(selected))) return;
  if (state.status === "paused") {
    act(async () => setState(await request(devicePath("/api/run/resume"), {})));
    return;
  }
  act(async () => setState(await request(devicePath("/api/run"), runSettings())));
});
function applyRunBatch(batch, message) {
  for (const [name, next] of Object.entries(batch.devices)) updateDeviceOption(name, next);
  setState(batch.devices[selected], true);
  const errors = Object.entries(batch.errors).map(([name, message]) => `${devices[name].label}：${message}`);
  if (errors.length) say(errors.join("；"), true);
  else say(message);
}

$("start-all").onclick = () => act(async () => {
  const sessions = await request("/api/sessions");
  if (Object.values(sessions).some(({status}) => ["running", "paused"].includes(status)) &&
      !window.confirm("将结束当前设备会话并为所有设备开始新运行。是否继续？")) return;
  applyRunBatch(await request("/api/run/restart-all", {}), "所有设备已开始新运行。");
});
$("pause-all").onclick = () => act(async () => {
  const action = $("pause-all").dataset.action;
  const message = action === "resume" ? "已暂停的设备已全部继续运行。" : "运行中的设备已全部暂停。";
  applyRunBatch(await request(`/api/run/all/${action}`, {}), message);
});
$("stop-all").onclick = () => act(async () => {
  applyRunBatch(await request("/api/run/all/stop", {}), "运行中和已暂停的设备已全部停止。");
});
$("pause").onclick = () => act(async () => setState(await request(devicePath("/api/run/pause"), {})));
$("stop").onclick = () => act(async () => setState(await request(devicePath("/api/run/stop"), {})));
$("record").onclick = () => act(async () => setState(await request(devicePath("/api/recording"), {enabled: !state.recording})));
$("refresh").onclick = () => act(refreshFiles);
$("inject").addEventListener("submit", (e) => {
  e.preventDefault();
  act(async () => {
    const f = await request(devicePath("/api/faults"), {kind: $("kind").value, axis: $("axis").value,
      duration_s: $("duration").valueAsNumber || 2, amplitude: $("amplitude").disabled ? null : $("amplitude").valueAsNumber});
    $("last-fault").textContent = `已触发 ${channelLabel(state.device, f.axis)} · ${state.device.faults[f.kind].label} · ${clockTime(f.start_s)} – ${clockTime(f.end_s)}`;
  });
});
$("auto").onchange = configVisibility;
$("kind").onchange = setFaultFields;
$("window").oninput = () => { zoomSpan = null; yViews.clear(); scheduleDraw(); };
$("history").oninput = () => {
  const {earliestEnd, newest} = viewport();
  const progress = $("history").valueAsNumber / SLIDER_MAX;
  live = progress === 1;
  viewEnd = earliestEnd + progress * (newest - earliestEnd);
  scheduleDraw();
};
$("live").onclick = () => { live = true; yViews.clear(); scheduleDraw(); };
$("reset-view").onclick = () => { zoomSpan = null; yViews.clear(); scheduleDraw(); };

function finishDrag() {
  if (!drag) return;
  const {id, plot} = drag;
  drag = null;
  plot.canvas.classList.remove("dragging");
  if (plot.canvas.hasPointerCapture(id)) plot.canvas.releasePointerCapture(id);
  scheduleDraw();
}

function bindChart(plot) {
plot.canvas.addEventListener("pointerdown", (e) => {
  const p = plot.location(e);
  if (e.button !== 0 || drag || !samples.length || !plot.contains(p)) return;
  e.preventDefault();
  drag = {...p, id: e.pointerId, plot};
  plot.canvas.classList.add("dragging");
  plot.canvas.setPointerCapture(e.pointerId);
  plot.hideTooltip();
  scheduleDraw();
});
plot.canvas.addEventListener("pointermove", (e) => {
  const p = plot.location(e);
  pointer = {...p, plot};
  if (drag?.id === e.pointerId && drag.plot === plot) {
    const f = plot.frame;
    const {right, span, newest} = viewport();
    const dx = p.x - drag.x, dy = p.y - drag.y;
    if (f && (dx || dy)) {
      live = false;
      viewEnd = clamp(right - dx * span / (f.x1 - f.x0), 0, newest);
      const {lo, hi} = yViews.get(plot) ?? f;
      const shift = dy * (hi - lo) / (f.y1 - f.y0);
      yViews.set(plot, {lo: lo + shift, hi: hi + shift});
    }
    Object.assign(drag, p);
  }
  scheduleDraw();
});
plot.canvas.addEventListener("pointerleave", () => { pointer = null; plot.hideTooltip(); scheduleDraw(); });
for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) plot.canvas.addEventListener(name, (e) => {
  if (drag?.id !== e.pointerId || drag.plot !== plot) return;
  pointer = name === "pointerup" ? {...plot.location(e), plot} : null;
  finishDrag();
});

plot.canvas.addEventListener("wheel", (e) => {
  const p = plot.location(e), f = plot.frame;
  if (!samples.length || !e.deltaY || !plot.contains(p)) return;
  e.preventDefault();
  const {left, span} = viewport();
  const xFraction = (p.x - f.x0) / (f.x1 - f.x0);
  const yFraction = (f.y1 - p.y) / (f.y1 - f.y0);
  const delta = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 120 : 1);
  const nextSpan = clamp(span * Math.exp(clamp(delta, -300, 300) * 0.003), MIN_SPAN, MAX_SPAN);
  if (!live) viewEnd = left + xFraction * span + (1 - xFraction) * nextSpan;
  const {lo, hi} = yViews.get(plot) ?? f;
  const ySpan = clamp((hi - lo) * nextSpan / span, 0.000000001, 1e9);
  const yAnchor = lo + yFraction * (hi - lo);
  yViews.set(plot, {lo: yAnchor - yFraction * ySpan, hi: yAnchor + (1 - yFraction) * ySpan});
  zoomSpan = nextSpan;
  pointer = {...p, plot};
  scheduleDraw();
}, {passive: false});
}

const resizeObserver = new ResizeObserver(scheduleDraw);
resizeObserver.observe(chart.canvas);
bindChart(chart);
configVisibility(); controls();

function connect() {
  clearTimeout(reconnectTimer);
  reconnectTimer = null;
  stream?.close();
  const connection = new EventSource(scoped(devicePath("/api/stream?history=true")));
  stream = connection;
  const current = (fn) => (event) => { if (stream === connection) fn(event); };
  connection.onopen = current(() => { $("connection").textContent = "已连接"; $("connection").classList.add("online"); });
  connection.onerror = current(() => {
    $("connection").textContent = "正在重连";
    $("connection").classList.remove("online");
    if (connection.readyState === EventSource.CLOSED && reconnectTimer === null) {
      reconnectTimer = setTimeout(connect, 2000);
    }
  });
  const snapshot = current((e) => {
    const data = JSON.parse(e.data);
    setState(data.state);
    for (const sample of data.samples) append(sample);
  });
  connection.addEventListener("snapshot", snapshot);
  connection.addEventListener("reset", snapshot);
  connection.addEventListener("state", current((e) => setState(JSON.parse(e.data))));
  connection.addEventListener("sample", current((e) => append(JSON.parse(e.data))));
  connection.addEventListener("gap", current(() => {
    samples = []; say("连接中断超过缓存时长，已从仍保留的样本继续。", true); scheduleDraw();
  }));
  return connection;
}

function selectDevice(sensor) {
  if (busy || (stream && sensor === selected)) return;
  if (state) workspaces.set(selected, {runId, live, viewEnd, zoomSpan,
    inputs: Object.fromEntries([...settingIds, ...batteryKeys].map((id) => [id, $(id).value])),
    yBounds: plots.map((plot) => yViews.get(plot)),
  });
  selected = sensor;
  $("device-picker").value = sensor;
  $("device-control-label").textContent = devices[sensor].label;
  state = null; runId = null; samples = []; live = true; viewEnd = 0; zoomSpan = null;
  pointer = null; finishDrag(); yViews.clear(); playbackPage = null;
  clearTimeout(playbackTimer); playbackTimer = null;
  playbackRequest?.abort(); playbackRequest = null;
  $("connection").textContent = "连接中";
  $("connection").classList.remove("online");
  $("files").textContent = "正在读取录制…";
  $("last-fault").textContent = "指令作用于下一条尚未推送的样本。";
  say("");
  configurePlots(devices[sensor]);
  configVisibility(); controls(); scheduleDraw();
  const connection = connect();
  request(devicePath("/api/state", sensor)).then((next) => {
    if (stream === connection && !state) setState(next);
  }).catch((error) => {
    if (stream === connection && !state) say(`读取设备状态失败：${error.message}`, true);
  });
}

async function refreshDeviceOptions() {
  if (busy) return;
  const states = await request("/api/sessions");
  if (busy) return;
  for (const [name, next] of Object.entries(states)) if (name !== selected || !state) updateDeviceOption(name, next);
  controls();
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
  applyPlan({sensors, duration}) {
    if (!agent.enabled || busy || agent.active) throw Error("当前无法修改仿真方案，请检查生成器状态。");
    if (!Number.isInteger(duration) || duration < 1 || duration > 3600 ||
        !sensors.length || !sensors.every(key => Object.hasOwn(devices, key))) throw Error("仿真参数无效");
    for (const box of $("agent-device-list").querySelectorAll("input")) box.checked = sensors.includes(box.value);
    $("agent-duration").value = duration;
    controls();
    showTab("generator");
  },
});

function showTab(tab, id = null, updateUrl = true) {
  if (id || !updateUrl) evaluationId = id;
  const contextId = evaluationId ?? (updateUrl ? evaluationPage?.current?.id : null);
  activeTab = display(tab, contextId);
  if (updateUrl) {
    const target = workspaceLink(activeTab, activeTab === "generator" ? null : contextId);
    if (location.pathname + location.search !== target) history.pushState(null, "", target);
  }
  if (activeTab === "evaluator") refreshEvaluations().catch((e) => say(e.message, true));
  else {
    closeEvaluationPicker();
    scheduleDraw();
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
      result.enabled ? "在生成器完成一次仿真，即可在这里查看结果。" : "请从实验控制台进入已配置评估的实验。";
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

$("device-picker").onchange = () => selectDevice($("device-picker").value);

restoreTab();
request("/api/devices").then((catalogue) => {
  devices = catalogue;
  const entries = Object.entries(devices);
  if (!entries.length) throw new Error("没有可用的设备。");
  for (const [sensor, device] of entries) {
    const label = document.createElement("label"), input = document.createElement("input");
    const text = document.createElement("span");
    input.type = "checkbox"; input.value = sensor; input.checked = sensor === "gyroscope";
    text.textContent = device.label;
    label.append(input, text);
    $("agent-device-list").append(label);
  }
  options($("device-picker"), entries.map(([name, device]) => [name, device.label]));
  for (const option of $("device-picker").options) deviceOptions.set(option.value, option);
  selectDevice(deviceOptions.has(selected) ? selected : entries[0][0]);
  if (activeTab === "evaluator") refreshEvaluations().catch((e) => say(e.message, true));
  refreshDeviceOptions().catch(() => {});
  refreshAgent().catch(() => {});
  setInterval(() => refreshAgent().catch(() => {}), 1000);
  setInterval(() => refreshDeviceOptions().catch(() => {}), 1500);
  setInterval(() => refreshEvaluations().catch(() => {}), 1500);
}).catch((e) => {
  $("device-picker").options[0].textContent = "设备加载失败";
  say(e.message, true);
});

if (project) fetch(`/api/projects/${project}`, {cache: "no-store"}).then((response) => {
  if (!response.ok) throw new Error("无法加载实验信息");
  return response.json();
}).then(({name}) => { $("project-title").textContent = name; document.title = `${name} · 遥测实验`; })
  .catch((error) => say(error.message, true));
