"use strict";

export class TelemetryChart {
  constructor(canvas, tooltip) {
    this.canvas = canvas;
    this.tooltip = tooltip;
    this.ctx = canvas.getContext("2d");
    const css = getComputedStyle(canvas);
    const color = (name) => css.getPropertyValue(`--${name}`).trim();
    this.colors = {x: color("axis-x"), y: color("axis-y"), z: color("axis-z"),
      ink: color("muted"), grid: color("grid"), edge: color("line"),
      fault: color("fault"), faultDash: color("fault-dash"), faultFill: color("fault-fill"),
      faultHatch: color("fault-hatch"), predictionFill: color("prediction-fill"),
      predictionHatch: color("prediction-hatch"), paper: color("surface")};
    this.palette = [this.colors.x, this.colors.y, this.colors.z, "#7651a0", "#266f9c", "#63732a", "#8b547d", "#506279"];
    this.frame = null;
  }

  seriesColor(axis, index) { return this.colors[axis] || this.palette[index % this.palette.length]; }

  static affects(fault, axis) { return fault.channels?.includes(axis) ?? (fault.axis === axis); }

  static bounds(points, axes, left, right) {
    let lo = Infinity, hi = -Infinity;
    for (const row of points) if (row.t_s >= left && row.t_s <= right) {
      for (const axis of axes) {
        const value = row.values[axis];
        if (!Number.isFinite(value)) continue;
        lo = Math.min(lo, value);
        hi = Math.max(hi, value);
      }
    }
    if (!Number.isFinite(lo)) return {lo: -0.001, hi: 0.001};
    const pad = Math.max((hi - lo) * 0.12, Math.max(Math.abs(lo), Math.abs(hi)) * 0.0001, 0.000001);
    return {lo: lo - pad, hi: hi + pad};
  }

  static ticks(lo, hi, pixels, spacing) {
    const ideal = (hi - lo) / Math.max(2, pixels / spacing);
    const power = 10 ** Math.floor(Math.log10(ideal));
    const step = [1, 2, 5, 10].find((n) => n * power >= ideal) * power;
    const digits = Math.max(0, -Math.floor(Math.log10(step) + 1e-8));
    const ticks = [];
    for (let i = Math.ceil(lo / step - 1e-8); i <= Math.floor(hi / step + 1e-8); i++) {
      ticks.push({value: i * step, text: (i * step).toFixed(digits)});
    }
    return ticks;
  }

  static timeLabel(value, span) {
    const date = new Date(value * 1000);
    const pad = (n, width = 2) => String(n).padStart(width, "0");
    const clock = `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
    return span < 120 ? `${clock}.${pad(date.getMilliseconds(), 3)}` : clock;
  }

  static ranges(intervals, frame) {
    const ordered = intervals.map(({start_s, end_s}) => [Math.max(frame.x0, frame.px(start_s)),
      Math.min(frame.x1, frame.px(end_s))]).filter(([a, b]) => b > a).sort((a, b) => a[0] - b[0]);
    const merged = [];
    for (const range of ordered) {
      const last = merged.at(-1);
      if (last && last[1] >= range[0]) last[1] = Math.max(last[1], range[1]);
      else merged.push(range);
    }
    return merged;
  }

  draw({left, right, bounds, points, axes, metadata = {}, message, unit, samplePeriod, predictions = []}) {
    const {canvas, ctx, colors} = this;
    const w = canvas.clientWidth, h = canvas.clientHeight, ratio = window.devicePixelRatio || 1;
    this.hideTooltip();
    if (!w || !h) { this.frame = null; return; }
    if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(h * ratio)) {
      canvas.width = Math.round(w * ratio); canvas.height = Math.round(h * ratio);
    }
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.font = "12px system-ui, sans-serif";
    const {lo, hi} = bounds;
    const yTicks = TelemetryChart.ticks(lo, hi, h - 54, 52);
    const x0 = w < 480 ? 71 : 80;
    const x1 = w - 18, y0 = 28, y1 = h - 31;
    if (x1 <= x0 || y1 <= y0) { this.frame = null; return; }
    const px = (t) => x0 + (t - left) * (x1 - x0) / (right - left);
    const py = (v) => y1 - (v - lo) * (y1 - y0) / (hi - lo);
    const frame = {left, right, lo, hi, x0, x1, y0, y1, px, py, points, axes, w, h, unit, metadata, predictions};
    this.frame = frame;

    ctx.fillStyle = colors.ink;
    ctx.strokeStyle = colors.grid;
    ctx.lineWidth = 1;
    ctx.textAlign = "right";
    for (const {value, text} of yTicks) {
      const y = py(value);
      ctx.beginPath(); ctx.moveTo(x0, y); ctx.lineTo(x1, y); ctx.stroke();
      ctx.fillText(text, x0 - 8, y + 4);
    }
    const xTicks = TelemetryChart.ticks(left, right, x1 - x0, w < 480 ? 86 : 72);
    ctx.textAlign = "center";
    for (const {value} of xTicks) if (value >= 0) {
      const x = px(value);
      ctx.beginPath(); ctx.moveTo(x, y0); ctx.lineTo(x, y1); ctx.stroke();
      const label = TelemetryChart.timeLabel(value, right - left);
      const half = ctx.measureText(label).width / 2;
      ctx.fillText(label, Math.max(half + 2, Math.min(w - half - 2, x)), y1 + 19);
    }
    ctx.strokeStyle = colors.edge;
    ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
    ctx.textAlign = "left";
    ctx.fillText(unit === "1" ? "无量纲" : unit, x0, y0 - 10);
    if (message) {
      ctx.textAlign = "center";
      ctx.fillText(message, (x0 + x1) / 2, (y0 + y1) / 2);
    }

    // Build intervals from frames where the fault actually affected the device.
    const observed = new Map();
    const faults = [];
    for (const row of points) for (const fault of row.faults) {
      if (fault.effective === false || !axes.some((a) => TelemetryChart.affects(fault, a))) continue;
      let range = observed.get(fault.id);
      if (!range || range.seq + 1 !== row.seq) {
        range = {...fault, start_s: Math.max(fault.start_s, row.t_s)};
        observed.set(fault.id, range);
        faults.push(range);
      }
      range.end_s = Math.min(fault.end_s, row.t_s + samplePeriod);
      range.seq = row.seq;
    }
    const areas = TelemetryChart.ranges(faults, frame);
    ctx.save(); ctx.beginPath(); ctx.rect(x0, y0, x1 - x0, y1 - y0); ctx.clip();
    this.shadeRanges(areas, colors.faultFill, colors.faultHatch);
    this.shadeRanges(TelemetryChart.ranges(predictions, frame), colors.predictionFill, colors.predictionHatch, true);
    const showPoints = (x1 - x0) / (right - left) * samplePeriod >= 11;
    for (const [index, axis] of axes.entries()) {
      const color = this.seriesColor(axis, metadata[axis]?.index ?? index);
      const runs = this.traces(points, axis);
      this.trace(runs, axis, color, 1.55);
      const active = faults.filter((fault) => TelemetryChart.affects(fault, axis));
      const highlights = TelemetryChart.ranges(active, frame);
      if (highlights.length) {
        this.clipRanges(highlights);
        this.trace(runs, axis, colors.fault, 2.65);
        ctx.restore();
      }
      if (showPoints || active.some((fault) => fault.kind === "spike")) {
        for (const row of points) {
          if (!Number.isFinite(row.values[axis])) continue;
          const flags = row.faults.filter((fault) => fault.effective !== false && TelemetryChart.affects(fault, axis));
          if (showPoints || flags.some((fault) => fault.kind === "spike")) {
            this.dot(px(row.t_s), py(row.values[axis]), flags.length ? 2.9 : 1.9,
              flags.length ? colors.fault : color);
          }
        }
      }
    }
    if (areas.length) {
      ctx.strokeStyle = colors.faultDash; ctx.lineWidth = 1.15; ctx.setLineDash([4, 4]);
      ctx.beginPath();
      for (const t of new Set(faults.flatMap(({start_s, end_s}) => [start_s, end_s]))) if (t >= left && t <= right) {
        ctx.moveTo(px(t), y0); ctx.lineTo(px(t), y1);
      }
      ctx.stroke(); ctx.setLineDash([]);
    }
    ctx.restore();
  }

  clipRanges(areas) {
    const {ctx, frame: {y0, y1}} = this;
    ctx.save(); ctx.beginPath();
    for (const [a, b] of areas) ctx.rect(a, y0, b - a, y1 - y0);
    ctx.clip();
  }

  shadeRanges(areas, fill, hatch, reverse = false) {
    if (!areas.length) return;
    const {ctx, frame: {x0, x1, y0, y1}} = this;
    const height = y1 - y0;
    this.clipRanges(areas);
    ctx.fillStyle = fill;
    ctx.fillRect(x0, y0, x1 - x0, height);
    ctx.strokeStyle = hatch; ctx.lineWidth = 0.85; ctx.beginPath();
    for (let x = x0 - height; x < x1; x += 8) {
      ctx.moveTo(x, reverse ? y0 : y1); ctx.lineTo(x + height, reverse ? y1 : y0);
    }
    ctx.stroke(); ctx.restore();
  }

  traces(points, axis) {
    // Wide views keep each pixel's first, last, minimum and maximum actual sample.
    // As the viewport narrows, buckets naturally split until every sample is drawn.
    const {px} = this.frame;
    const result = [];
    let bucket = [], pixel, previous, starts = true;
    const flush = () => {
      if (!bucket.length) return;
      let min = bucket[0], max = bucket[0];
      for (const row of bucket) {
        if (row.values[axis] < min.values[axis]) min = row;
        if (row.values[axis] > max.values[axis]) max = row;
      }
      for (const row of [...new Set([bucket[0], min, max, bucket.at(-1)])].sort((a, b) => a.seq - b.seq)) {
        result.push({row, starts});
        starts = false;
      }
      bucket = [];
    };
    for (const row of points) {
      if (!Number.isFinite(row.values[axis])) { flush(); starts = true; previous = undefined; continue; }
      const x = Math.floor(px(row.t_s));
      const gap = previous !== undefined && row.seq !== previous + 1;
      if (gap || x !== pixel) flush();
      if (gap) starts = true;
      bucket.push(row);
      pixel = x; previous = row.seq;
    }
    flush();
    return result;
  }

  trace(rows, axis, color, width) {
    const {ctx, frame: {px, py}} = this;
    ctx.strokeStyle = color; ctx.lineWidth = width; ctx.lineJoin = "round"; ctx.beginPath();
    for (const {row, starts} of rows) {
      const x = px(row.t_s), y = py(row.values[axis]);
      if (starts) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.stroke();
  }

  dot(x, y, radius, color, outline = false) {
    const {ctx} = this;
    ctx.beginPath(); ctx.arc(x, y, radius, 0, 2 * Math.PI);
    if (outline) { ctx.strokeStyle = this.colors.paper; ctx.lineWidth = 3; ctx.stroke(); }
    ctx.fillStyle = color; ctx.fill();
  }

  location(event) {
    const rect = this.canvas.getBoundingClientRect();
    return {x: event.clientX - rect.left, y: event.clientY - rect.top};
  }

  contains(p) {
    const f = this.frame;
    return f && p.x >= f.x0 && p.x <= f.x1 && p.y >= f.y0 && p.y <= f.y1;
  }

  hideTooltip() { this.tooltip.hidden = true; }

  hover(p, kinds) {
    if (!p || !this.contains(p)) return;
    const f = this.frame;
    let nearest, best = 13 ** 2;
    // Search genuine observations, including samples omitted by the overview renderer.
    let lo = 0, hi = f.points.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (f.px(f.points[mid].t_s) < p.x - 13) lo = mid + 1;
      else hi = mid;
    }
    for (let i = lo; i < f.points.length; i++) {
      const row = f.points[i], x = f.px(row.t_s);
      if (x > p.x + 13) break;
      if (x < f.x0 || x > f.x1) continue;
      for (const axis of f.axes) {
        if (!Number.isFinite(row.values[axis])) continue;
        const y = f.py(row.values[axis]);
        if (y < f.y0 || y > f.y1) continue;
        const distance = (x - p.x) ** 2 + (y - p.y) ** 2;
        if (distance < best) { best = distance; nearest = {row, axis, x, y}; }
      }
    }
    const time = f.left + (p.x - f.x0) * (f.right - f.left) / (f.x1 - f.x0);
    const inBand = ({start_s, end_s}, t) => start_s <= t && t < end_s;
    const predictions = f.predictions.filter((item) => inBand(item, time) ||
      (nearest && item.channel === nearest.axis && inBand(item, nearest.row.t_s)));
    if (!nearest && !predictions.length) return;
    const {x, y} = nearest ?? p;
    const label = (axis) => f.metadata[axis]?.label ?? axis;
    const clock = (t) => TelemetryChart.timeLabel(t, 0);
    const {row, axis} = nearest ?? {};
    const flags = row ? row.faults.filter((fault) => fault.effective !== false && TelemetryChart.affects(fault, axis)) : [];
    if (row) this.dot(x, y, 4.2, flags.length ? this.colors.fault : this.seriesColor(axis, f.metadata[axis]?.index ?? f.axes.indexOf(axis)), true);
    this.tooltip.querySelector("strong").textContent = row ? label(axis) : "检测预测区间";
    const output = this.tooltip.querySelector("output");
    output.hidden = !row;
    if (row) output.textContent = `${row.values[axis].toFixed(7)}${f.unit === "1" ? "" : ` ${f.unit}`}`;
    this.tooltip.querySelector("small").textContent = row ? `t = ${clock(row.t_s)} · #${row.seq}` +
      (row.context?.model_time_s == null ? "" : ` · 模型 ${row.context.model_time_s.toFixed(1)} s`) : `t = ${clock(time)}`;
    const fault = this.tooltip.querySelector(".fault-note");
    fault.textContent = [...new Set(flags.map((item) => kinds[item.kind] || item.kind))].join(" / ");
    fault.hidden = !flags.length;
    const prediction = this.tooltip.querySelector(".prediction-note");
    prediction.textContent = predictions.map(({channel, start_s, end_s, open}) =>
      `${label(channel)} · ${clock(start_s)} → ${open ? "进行中" : clock(end_s)}`).join("\n");
    prediction.hidden = !predictions.length;
    this.tooltip.hidden = false;
    const {offsetWidth: w, offsetHeight: h} = this.tooltip;
    this.tooltip.style.left = `${Math.max(4, x + w + 16 < f.w ? x + 13 : x - w - 13)}px`;
    this.tooltip.style.top = `${Math.max(4, y + h + 16 < f.h ? y + 12 : y - h - 12)}px`;
  }
}
