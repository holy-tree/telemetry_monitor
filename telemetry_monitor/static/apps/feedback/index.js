export async function mount({domElement: el, projectId, evaluationId, read, navigate, selectEvaluation, signal}) {
  el.innerHTML = `
    <section class="card">
      <div class="card-head"><h2>反馈分析</h2><button>刷新</button></div>
      <p class="plot-hint">选取当前实验的评估记录，核对检测表现并导出反馈数据。</p>
      <div class="actions"><label style="min-width:0">评估记录 <select style="max-width:100%" disabled></select></label></div>
      <p role="status" style="margin-block:.8rem"></p>
      <div hidden>
        <p></p><p></p>
        <div class="actions" style="margin-top:1rem">
          <button>查看评估</button><button class="primary">导出评估摘要</button>
        </div>
      </div>
    </section>`;
  const select = el.querySelector("select");
  const status = el.querySelector('[role=status]');
  const details = el.querySelector("[hidden]");
  const [refresh, review, download] = el.querySelectorAll("button");
  const [context, metrics] = details.querySelectorAll("p");
  select.onchange = () => { if (select.value) navigate("feedback", select.value); };
  refresh.onclick = () => navigate("feedback", select.value || evaluationId);
  status.textContent = "正在读取评估结果…";
  read("/api/evaluations?navigation=true" + (evaluationId ? "&current_id=" + encodeURIComponent(evaluationId) : ""))
    .then(({records, current}) => {
      if (signal.aborted) return;
      if (current && !records.some(row => row.id === current.id)) records.unshift(current);
      if (!current || (evaluationId && evaluationId !== current.id)) {
        status.textContent = evaluationId ? "该记录已删除或不属于当前实验，请重新选择。" : "暂无评估记录，请先完成仿真。";
        select.add(new Option("请选择记录", ""));
      }
      for (const row of records) {
        select.add(new Option(new Date(row.start_s * 1000).toLocaleString("zh-CN") + " · " +
          row.sensors.join("、") + " · " + row.id.slice(0, 8), row.id));
      }
      select.disabled = !records.length;
      if (!current || (evaluationId && evaluationId !== current.id)) return;
      select.value = current.id;
      if (!evaluationId) selectEvaluation(current.id);
      details.hidden = false;
      context.textContent = "检测器 " + (current.detector_version || "未记录") + " · 告警数 " + current.prediction_count;
      review.onclick = () => navigate("evaluator", current.id);
      const m = current.metrics;
      download.disabled = !m;
      if (!m) {
        status.textContent = current.error || "尚无评分，评估完成后请刷新。";
        return;
      }
      status.textContent = m.event_count === 0 ? "本轮没有标注异常，无法据此判断召回能力。" :
        "标注事件 " + (m.event_count ?? "—") + " · 漏检 " + (m.missed_count ?? "—");
      metrics.textContent = "误报 " + (m.false_positive_count ?? "—") + " · 召回率 " +
        (m.recall?.toFixed(3) ?? "—") + " · F0.5 " + (m.f0_5?.toFixed(3) ?? "—");
      download.onclick = () => {
        const payload = JSON.stringify({project_id: projectId, evaluation: current}, null, 2);
        const link = document.createElement("a");
        link.href = URL.createObjectURL(new Blob([payload], {type: "application/json"}));
        link.download = "evaluation-" + current.id + ".json";
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      };
    }).catch(error => { if (!signal.aborted) status.textContent = error.message; });
}

export async function unmount({domElement}) {
  domElement.replaceChildren();
}
