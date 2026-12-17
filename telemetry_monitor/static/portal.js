// The existing generator and evaluator stay mounted so their streams and charts survive navigation.
const builtins = new Map([["generator", "生成器"], ["evaluator", "评估器"]]);
const apps = [
  ["simulation", "仿真智能体", "M5 4v16l14-8z"],
  ["feedback", "反馈智能体", "M4 10a8 8 0 1 1 2 8M4 4v6h6"],
  ["data", "数据接口", "M4 5h16v14H4zM4 10h16M9 10v9"],
];
const labels = new Map([...builtins, ...apps]);
const byId = id => document.getElementById(id);

export function createPortal({project, scoped, navigate, selectEvaluation, applyPlan}) {
  const nav = document.querySelector("#project-sidebar nav");
  const outlet = byId("app-view");
  for (const [key, title, icon] of apps) {
    const button = document.createElement("button");
    button.type = "button";
    button.id = "tab-" + key;
    button.title = title;
    button.setAttribute("aria-label", title);
    button.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path/></svg><span></span>';
    button.querySelector("path").setAttribute("d", icon);
    button.querySelector("span").textContent = title;
    nav.append(button);
  }
  for (const key of labels.keys()) byId("tab-" + key).onclick = () => navigate(key);

  let current, parcel, queue = Promise.resolve();
  async function activate(name, evaluationId, signal, container) {
    if (parcel) {
      const previous = parcel;
      parcel = null;
      await previous.unmount().catch(console.error);
    }
    if (signal.aborted || builtins.has(name)) return;
    const [{mountRootParcel}, app] = await Promise.all([
      import("./vendor/single-spa-6.0.3.js"),
      import("./apps/" + name + "/index.js"),
    ]);
    if (signal.aborted) return;
    const root = container.attachShadow({mode: "open"});
    const body = document.createElement("div");
    root.append(document.querySelector('link[rel="stylesheet"]').cloneNode(), body);
    async function read(path) {
      if (!/^\/api\/[\w/-]+(?:\?[^#]*)?$/.test(path)) throw Error("无效接口");
      const response = await fetch(scoped(path), {cache: "no-store", signal});
      if (!response.ok) throw Error("读取失败 (" + response.status + ")");
      return response.json();
    }
    const next = mountRootParcel({...app}, {
      domElement: body, projectId: project || null, evaluationId, read, signal,
      navigate: (...args) => { if (!signal.aborted) navigate(...args); },
      selectEvaluation: id => { if (!signal.aborted) selectEvaluation(id); },
      applyPlan: name === "simulation" ? plan => { if (!signal.aborted) applyPlan(plan); } : undefined,
    });
    await next.mountPromise;
    parcel = next;
  }

  return function display(tab, evaluationId) {
    const name = labels.has(tab) ? tab : "generator";
    byId("workspace-section").textContent = "实验工作台 / " + labels.get(name);
    for (const key of labels.keys()) {
      const button = byId("tab-" + key);
      if (key === name) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }
    for (const key of builtins.keys()) byId(key + "-view").hidden = key !== name;
    current?.abort();
    current = new AbortController();
    const {signal} = current;
    outlet.hidden = builtins.has(name);
    const container = document.createElement("div");
    container.textContent = "正在加载…";
    outlet.replaceChildren(container);
    queue = queue.then(() => activate(name, evaluationId, signal, container)).catch(error => {
      if (signal.aborted) return;
      console.error(error);
      outlet.textContent = "模块加载失败，请重新选择该页面。";
    });
    return name;
  };
}
