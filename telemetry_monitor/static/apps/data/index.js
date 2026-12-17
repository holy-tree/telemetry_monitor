const endpoints = [
  ["/api/devices", "设备目录"],
  ["/api/agent", "仿真状态"],
  ["/api/trials", "最近 50 轮仿真"],
  ["/api/evaluations", "评估记录及指标"],
];

export async function mount({domElement: el, projectId, evaluationId, read, signal}) {
  el.innerHTML = `
    <section class="card">
      <h2>实验数据接口</h2>
      <p class="plot-hint">按当前实验查询，只读访问。返回格式为 JSON。</p>
      <div class="actions"><select aria-label="数据类型"></select><button class="primary">查询</button></div>
      <p style="overflow-wrap:anywhere;margin-top:.8rem"></p>
      <pre style="overflow:auto;max-height:55vh" aria-live="polite"></pre>
    </section>`;
  const select = el.querySelector("select");
  const output = el.querySelector("pre");
  const button = el.querySelector("button");
  for (const [path, label] of endpoints) select.add(new Option(label, path));
  if (evaluationId && /^[\w-]+$/.test(evaluationId)) {
    select.add(new Option("选中记录", "/api/evaluations/" + evaluationId));
    select.selectedIndex = select.length - 1;
  }
  select.onchange = () => {
    el.querySelector("p:last-of-type").textContent = "GET " + (projectId ? "/projects/" + projectId : "") + select.value;
    output.textContent = "";
  };
  select.onchange();
  button.onclick = async () => {
    button.disabled = select.disabled = true;
    try {
      const data = await read(select.value);
      if (!signal.aborted) output.textContent = JSON.stringify(data, null, 2);
    } catch (error) {
      if (!signal.aborted) output.textContent = error.message;
    } finally {
      button.disabled = select.disabled = false;
    }
  };
}

export async function unmount({domElement}) {
  domElement.replaceChildren();
}
