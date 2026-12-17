export async function mount({domElement: el, read, applyPlan, signal}) {
  el.innerHTML = `
    <form class="card">
      <h2>仿真方案</h2>
      <p class="plot-hint">将设备和时长填入生成器，确认后再开始仿真。</p>
      <fieldset id="agent-devices"><legend>仿真设备</legend><div class="actions" id="agent-device-list"></div></fieldset>
      <div class="actions" style="margin-top:1rem">
        <label>仿真时长（秒） <input type="number" min="1" max="3600" required value="1800"></label>
        <button class="primary" disabled>填入生成器</button>
      </div>
      <p class="notice" role="status"></p>
    </form>`;
  const status = el.querySelector('[role=status]');
  const form = el.querySelector("form");
  form.onsubmit = event => {
    event.preventDefault();
    const sensors = Array.from(form.querySelectorAll(":checked"), box => box.value);
    if (!sensors.length) {
      status.textContent = "请至少选择一个设备。";
      return;
    }
    try { applyPlan({sensors, duration: form.querySelector('[type=number]').valueAsNumber}); }
    catch (error) { status.textContent = error.message; }
  };
  Promise.all([read("/api/devices"), read("/api/agent")]).then(([devices, agent]) => {
    if (signal.aborted) return;
    for (const [name, device] of Object.entries(devices)) {
      const label = document.createElement("label");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.value = name;
      box.checked = name === "gyroscope";
      label.append(box, device.label);
      el.querySelector("#agent-device-list").append(label);
    }
    form.querySelector("button").disabled = !agent.enabled;
    if (!agent.enabled) status.textContent = "当前实验未启用整轮仿真。";
  }).catch(error => { if (!signal.aborted) status.textContent = error.message; });
}

export async function unmount({domElement}) {
  domElement.replaceChildren();
}
