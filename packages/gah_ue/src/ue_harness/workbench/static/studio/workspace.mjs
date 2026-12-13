// Presentation and navigation only. Both layouts share the original controls,
// command handlers, draft session, proposal state and engine adapter.
const paths = {
  file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z M14 2v6h6M8 13h8m-8 4h5",
  down: "m6 9 6 6 6-6",
  play: "m6 3 14 9-14 9z",
  plan: "M3 3h18v18H3zM3 12h6M13 12h8M14 3v9M9 16v5",
  split: "M3 4h18v16H3z M12 4v16",
  panel: "M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2M15 4v16",
  sliders: "M3 7h3m4 0h11M3 17h11m4 0h3M10 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M18 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
  fit: "M3 9V5q0-2 2-2h4m6 0h4q2 0 2 2v4M3 15v4q0 2 2 2h4m6 0h4q2 0 2-2v-4M9 9h6v6H9z",
  cube: "m12 2 9 5v10l-9 5-9-5V7ZM3 7l9 5 9-5m-9 5v10",
  undo: "M8 4 3 9l5 5M3 9h11a6 6 0 0 1 0 12h-4",
  redo: "m16 4 5 5-5 5m5-5H10a6 6 0 0 0 0 12h4",
  layers: "m12 2 10 5-10 5L2 7Zm-10 10 10 5 10-5M2 17l10 5 10-5",
  export: "M12 3v12m-5-5 5 5 5-5M4 15v4q0 2 2 2h12q2 0 2-2v-4",
  help: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 5 2l-2 2v1m0 3v.2",
  select: "M4 3 20 12l-7 2-3 7z",
  arch: "M4 5h16v14H4zM4 10h16M4 14h16M12 5v5m-4 0v4m8-4v4m-4 0v5",
  object: "M12 3v6m-3-3h6M6 3H3v3m15-3h3v3M3 18v3h3m15-3v3h-3M7 12l5-2.5 5 2.5v5l-5 2.5L7 17Zm0 0 5 2.5 5-2.5m-5 2.5v5",
  stroke: "m8 14 9-11a2.8 2.8 0 0 1 4 4L10 16M11 16c0 5-5 5-9 5 3-2 0-7 6-7z",
  marker: "M19 10c0 5-7 12-7 12S5 15 5 10a7 7 0 0 1 14 0ZM14.5 10a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0",
  annotate: "M4 8V4h16v4m-8-4v16m-4 0h8",
  columns: "M3 5h18M4 8v10m4-10v10m8-10v10m4-10v10M2 21h20",
  light: "M9 17v-2a7 7 0 1 1 6 0v2zm1 4h4",
  lock: "M5 10h14v11H5ZM8 10V7a4 4 0 0 1 8 0v3m-4 4v3",
  spark: "M10 4c1.4 6 2.5 7.5 8 9-5.5 1.5-6.6 3-8 9-1.4-6-2.5-7.5-8-9 5.5-1.5 6.6-3 8-9ZM19 2v6m-3-3h6",
  trash: "M3 6h18M9 6V3h6v3m4 0-1 15H6L5 6m5 4v7m4-7v7",
  model: "M9 4h6l6 8-6 8H9l-6-8zM9 12l3-4 3 4-3 4z",
  dev: "m7 6-6 6 6 6m10-12 6 6-6 6m-4-14-2 16",
  arrow: "M6 18 18 6M7 6h11v11",
};

function icon(name) {
  const svg = document.createElementNS(document.getElementById("orbit-axis").namespaceURI, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("line-icon");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", paths[name]);
  svg.append(path);
  return svg;
}

export function createWorkspace({
  studio, $, notify, proposal, setDocked3dVisible, setActiveTool, switchSketchMode,
  getActiveFloor, getActiveParams, getFloorEntityCounts, closeStudioPopovers,
  executeRecipeToUe, invalidateCanvasRectCache, scheduleRenderCanvas, canvasExecutionScope,
}) {
  const body = document.body;
  const isEditor = () => !body.classList.contains("dev-mode");
  const isPreview = () => isEditor() && body.dataset.view === "orbit";
  const listen = (id, fn) => $(id).addEventListener("click", fn);
  const put = (id, value) => {
    const node = $(id);
    if (node.textContent !== value) node.textContent = value;
  };
  const dialog = $("editor-dialog");
  function confirm(title, lines, ok, action) {
    if (dialog.open) return;
    closeStudioPopovers();
    put("dialog-title", title);
    put("dialog-confirm", ok);
    $("dialog-body").replaceChildren(...lines.map(line => {
      const p = document.createElement("p");
      p.textContent = line;
      return p;
    }));
    dialog.returnValue = "";
    dialog.onclose = () => { if (dialog.returnValue === "confirm") action?.(); };
    dialog.showModal();
  }
  dialog.addEventListener("keydown", e => e.stopPropagation());
  listen("rail-help", () => confirm("操作与快捷键", [
    "选择左边的绘图工具会切到平面编辑。再次点击工具可切换同组类型。",
    "V 选择　W 墙体　R 物体　P 画笔　M 点位　T 标注　E 橡皮",
    "平面图用滚轮缩放，右键拖动平移。3D 视图用左键旋转，右键平移。",
    "Ctrl + S 保存　Ctrl + Z 撤销　Ctrl + Y 重做",
    "右上角的代码图标可进入开发者模式，查看配方、编译和日志。"
  ], "知道了"));
  listen("rail-export", () => $("btn-studio-download-png").click());
  listen("clear-scene", () => {
    options(false);
    const floor = studio.sketch.mode === "topdown_xy" && studio.sketch.floors.length > 1;
    confirm(floor ? "清空当前楼层？" : "清空画板？", ["只修改本地画板，可以撤销。"], "清空", () => $("btn-studio-clear-all").click());
  });

  const split = $("studio-stage-split");
  let preferredView = "orbit";
  function view(mode) {
    if (!isEditor()) return;
    preferredView = mode;
    if (studio.view3dActive) switchSketchMode(studio.sketch.mode);
    if (mode === "orbit" && studio.activeTool !== "select") setActiveTool("select");
    body.dataset.view = mode;
    document.querySelectorAll("[data-view-mode]").forEach(b =>
      b.setAttribute("aria-pressed", String(b.dataset.viewMode === mode)));
    closeStudioPopovers();
    options(false);
    studio.liveVp.expanded = mode === "orbit";
    split.classList.toggle("is-3d-expanded", studio.liveVp.expanded);
    studio.viewport.needsFit = true;
    setDocked3dVisible(mode !== "plan");
    update();
  }
  document.querySelectorAll("[data-view-mode]").forEach(b => b.addEventListener("click", () => view(b.dataset.viewMode)));
  listen("fit-scene", () => {
    if (!isPreview()) $("btn-studio-fit").click();
    if (studio.liveVp.open) $("btn-ue-vp-reset").click();
  });
  function options(open) {
    $("view-options").hidden = !open;
    $("scene-options").setAttribute("aria-expanded", String(open));
    if (open) closeStudioPopovers();
  }
  listen("scene-options", () => options($("view-options").hidden));
  document.addEventListener("pointerdown", e => {
    if (!e.target.closest("#view-options, #scene-options")) options(false);
  }, true);
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !$("view-options").hidden) {
      e.preventDefault();
      e.stopImmediatePropagation();
      options(false);
      $("scene-options").focus();
    }
  }, true);

  // Move shared controls, including their original handlers, back to their exact
  // DOM positions in developer mode. No duplicate IDs or parallel histories.
  const mounts = [];
  function host(target, node, name) {
    const anchor = document.createComment("developer control");
    node.before(anchor);
    if (name) {
      node.prepend(icon(name));
      node.setAttribute("aria-label", node.title);
    }
    mounts.push({ target: $(target), node, anchor });
  }
  host("rail-tools", $("studio-dock-toolbar"));
  host("floor-control", $("btn-studio-floor-fab"), "layers");
  host("floor-control", $("studio-floor-bar"));
  host("history-actions", $("btn-studio-undo"), "undo");
  host("history-actions", $("btn-studio-redo"), "redo");
  host("grid-options", $("studio-snap-toggle").parentElement);
  host("grid-options", $("studio-grid-select"));
  host("preview-options", $("studio-3d-floor-filter"));
  host("preview-options", $("studio-3d-semantic-toggle").parentElement);
  host("engine-options", $("btn-ue-vp-focus"));
  host("engine-options", $("btn-ue-vp-sync"));
  for (const b of document.querySelectorAll("[data-dock-group]")) {
    b.prepend(icon(b.dataset.dockGroup));
  }
  // Place the editor-only icons in both the live and repeatable welcome states.
  for (const root of [document, $("assistant-welcome").content]) {
    root.querySelectorAll("[data-icon]").forEach(b => b.prepend(icon(b.dataset.icon)));
    root.querySelectorAll("[data-suggest]").forEach(b => b.append(icon("arrow")));
  }
  const devButton = $("btn-dev-mode-toggle");
  function layout() {
    const edit = isEditor();
    for (const { target, node, anchor } of mounts) {
      if (edit) target.append(node);
      else anchor.after(node);
    }
    if (edit) {
      devButton.replaceChildren(icon("dev"));
      devButton.setAttribute("aria-label", "开发者模式");
      devButton.title = "开发者模式 · 配方、编译与日志";
      view(preferredView);
    } else {
      devButton.setAttribute("aria-label", "退出开发者模式");
      devButton.title = "返回场景编辑";
      studio.liveVp.expanded = false;
      split.classList.remove("is-3d-expanded");
      $("btn-ue-vp-expand").textContent = "放大";
      if (preferredView === "orbit") setDocked3dVisible(true);
    }
    syncMode();
    studio.viewport.needsFit = true;
    invalidateCanvasRectCache();
    scheduleRenderCanvas();
  }
  if (window.matchMedia("(max-width: 940px)").matches) chat(false);
  window.matchMedia("(max-width: 940px)").addEventListener("change", e => chat(!e.matches, false));
  devButton.addEventListener("click", layout);
  function chat(show, focus = true) {
    body.classList.toggle("assistant-closed", !show);
    $("toggle-assistant").setAttribute("aria-expanded", String(show));
    if (show && focus) $("chat-input").focus();
  }
  listen("assistant-hide", () => chat(false));
  listen("toggle-assistant", () => chat(true));
  listen("model-button", () => $("btn-open-settings").click());
  listen("assistant-clear", () => confirm("清空会话？", ["将移除当前对话记录，画板和草稿会保留。"], "清空", () => $("btn-chat-clear").click()));
  $("chat-messages").addEventListener("click", e => {
    const button = e.target.closest("[data-suggest]");
    const input = $("chat-input");
    if (!button || input.disabled) return;
    input.value = button.dataset.suggest;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
  });
  const mode = $("assistant-mode");
  const allow = $("chat-collab-toggle"), preview = $("chat-proposal-mode-toggle");
  function syncMode() {
    mode.value = allow.checked ? (preview.checked ? "preview" : "apply") : "chat";
    const hint = $("welcome-hint");
    if (hint) hint.textContent = {
      preview: "输入指令后先看预览，确认后再应用到画板。",
      apply: "改动会直接应用到画板，可以用 Ctrl + Z 撤销。",
      chat: "助手可以参考画板内容，不会回写画板。",
    }[mode.value];
  }
  mode.addEventListener("change", () => {
    allow.checked = mode.value !== "chat";
    preview.checked = mode.value === "preview";
    syncMode();
  });
  new MutationObserver(syncMode).observe($("chat-messages"), { childList: true });
  new MutationObserver(() => {
    if (!$("chat-approval-card").classList.contains("hidden")) chat(true);
  }).observe($("chat-approval-card"), { attributes: true, attributeFilter: ["class"] });

  function update() {
    if (!isEditor()) return;
    const sk = studio.sketch, fl = getActiveFloor(sk);
    const sample = studio.sampleSketches.find(s => s.id === sk.sample_id);
    const preset = studio.presets.find(p => p.id === studio.activePresetId);
    const title = preset?.name || sample?.title?.split("（")[0] || "我的场景";
    put("scene-title", sample?.id === "empty" && !preset ? "未命名场景" : title);
    const local = getFloorEntityCounts(sk, fl.id).primitives;
    put("scene-count", fl.id + " 本层 " + local + "  ·  全图 " + sk.primitives.length + " 项");
    put("assistant-context", (studio.selectedItem ? "已选中 1 项" : "当前画板") + " · " + fl.id);
    put("mouse-guide", isPreview() ? "左键旋转　右键平移　滚轮缩放" :
      studio.activeTool === "wall" ? "拖动绘制墙体　V 返回选择" : "右键平移　滚轮缩放　V 选择");
    setSource();
  }
  function setSource() {
    const source = body.dataset.view === "plan" ? (studio.sketch.mode === "elevation_xz" ? "立面 XZ" : "平面 XY") :
      ($("ue-live-vp-mode-badge").textContent.includes("UE5") ? $("ue-live-vp-mode-badge").textContent : "本地 3D");
    put("view-source", source);
    $("view-source").title = $("ue-live-vp-status").textContent;
  }
  new MutationObserver(setSource).observe($("ue-live-vp-status"), { childList: true });
  const resize = new ResizeObserver(entries => {
    if (isEditor() && proposal.hasActiveProposal() && !studio.interaction &&
        entries.some(e => e.target.id === "studio-canvas")) studio.viewport.needsFit = true;
    invalidateCanvasRectCache();
    scheduleRenderCanvas();
  });
  resize.observe($("studio-canvas"));
  resize.observe($("ue-live-vp-stage"));
  function backend() {
    const live = studio.backendMode === "ue5_live";
    const online = live && studio.rcOnline;
    body.classList.toggle("engine-ready", online);
    const button = $("btn-top-sync-ue");
    if (!studio.executing) {
      put("btn-top-sync-ue-label", online ? "同步到 UE5" : live ? "连接 UE5" : "仿真生成");
      button.title = online ? "检查范围并同步到 UE5" : live ? "查看引擎连接" : "在本地仿真运行，不写入 UE5";
    }
    setSource();
  }
  function reviewSync(title, lines, run) {
    const scope = canvasExecutionScope();
    confirm(title, lines, "确认同步", () => {
      if (!studio.rcOnline || scope !== canvasExecutionScope() || proposal.hasActiveProposal()) {
        return notify("场景或连接已变化，本次没有同步。", "info");
      }
      run();
    });
  }
  function generate() {
    if (!isEditor()) return executeRecipeToUe();
    if (proposal.hasActiveProposal()) return notify("请先应用或放弃 AI 提案。", "info");
    if (studio.backendMode !== "ue5_live") return executeRecipeToUe();
    if (!studio.rcOnline) return $("btn-ue-conn-pill").click();
    const params = getActiveParams();
    reviewSync("同步到 UE5？", [
      $("studio-execute-sub").textContent,
      "当前配方会在已连接的编辑器中执行，可能替换同一标签下的已有对象。" +
        (params.floor_scope === "active" ? "本次仅处理当前楼层。" : "")
    ], executeRecipeToUe);
  }
  new MutationObserver(backend).observe($("btn-top-sync-ue"), { attributes: true, attributeFilter: ["disabled"] });
  layout();
  // The select command is also the direct way back from orbit to the plan.
  document.querySelector('[data-dock-group="select"]').addEventListener("click", () => {
    if (isPreview()) view("plan");
  });
  backend();
  return {
    isEditor, isPreview, update, backend, generate,
    syncEntity(options, submit) {
      if (!isEditor() || studio.backendMode !== "ue5_live") return submit(options);
      reviewSync("同步选中对象到 UE5？",
        ["改动已保留在画板。确认后将尝试只同步这个对象，取消会保留本地修改。"],
        () => submit(options));
    },
    onTool(tool) {
      if (!isEditor()) return;
      if (isPreview() && tool !== "select") view("plan");
      update();
    },
    onSample(sample) {
      if (!isEditor()) return;
      setActiveTool("select");
      if (sample.id === "empty" || sample.mode === "elevation_xz") view("plan");
      else if (studio.liveVp.open) $("btn-ue-vp-reset").click();
      studio.viewport.needsFit = true;
    },
  };
}
