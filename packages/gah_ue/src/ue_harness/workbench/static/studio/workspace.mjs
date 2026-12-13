// Presentation and navigation only. Both layouts share the original controls,
// command handlers, draft session, proposal state and engine adapter.
const paths = {
  objects: "M3 4h5v5H3zM12 6.5h9M5.5 9v9h5M5.5 13h5M13 12h8v2h-8zM13 17h8v2h-8z",
  eye: "M2 12Q12 -3 22 12Q12 27 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
  hidden: "M3 3l18 18M9 5.5Q16 3 22 12l-3 3M6 7l-4 5q6 9 14 6",
  ghost: "M12 3a9 9 0 1 0 0 18V3ZM15 3.5l2 1M19 6l1.5 2M21 11v2M20.5 16 19 18M17 19.5l-2 1",
  isolate: "M3 9V4h5M16 4h5v5M21 15v5h-5M8 20H3v-5M12 8l4 2v4l-4 2-4-2v-4z",
  unlock: "M5 10h14v11H5ZM8 10V7a4 4 0 0 1 8 0m-4 7v3",
  edit: "m4 16 12-12 4 4L8 20l-5 1zM14 6l4 4",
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

const SVG_NS =
  document.getElementById("orbit-axis")?.namespaceURI ||
  document.querySelector?.("svg")?.namespaceURI ||
  ("ht" + "tp://www.w3.org/2000/svg");

export function icon(name) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("line-icon");
  const path = document.createElementNS(SVG_NS, "path");
  if (Object.hasOwn(paths, name)) path.setAttribute("d", paths[name]);
  svg.append(path);
  return svg;
}

export function createWorkspace({
  studio, $, notify, proposal, kitEditor, visibility, objectTools, bridge,
  setDocked3dVisible, setActiveTool, switchSketchMode,
  getActiveFloor, getActiveParams, getFloorEntityCounts, closeStudioPopovers,
  executeRecipeToUe, invalidateCanvasRectCache, scheduleRenderCanvas, canvasExecutionScope,
  renderSelectionBar,
}) {
  const body = document.body;
  const isEditor = () => !body.classList.contains("dev-mode");
  const isPreview = () => isEditor() && body.dataset.view === "orbit";
  const listen = (id, fn) => $(id)?.addEventListener("click", fn);
  const put = (id, value) => {
    const node = $(id);
    if (node && node.textContent !== value) node.textContent = value;
  };
  const dialog = $("editor-dialog");
  let pendingOrbitReset = false;

  function confirm(title, lines, ok, action) {
    if (!dialog || dialog.open) return false;
    options(false);
    closeStudioPopovers();
    put("dialog-title", title);
    put("dialog-confirm", ok);
    const cancelBtn = $("dialog-cancel");
    if (cancelBtn) cancelBtn.hidden = !action;
    $("dialog-body")?.replaceChildren(...lines.map(line => {
      const p = document.createElement("p");
      p.textContent = line;
      return p;
    }));
    dialog.returnValue = "";
    dialog.onclose = () => {
      const confirmed = dialog.returnValue === "confirm";
      dialog.onclose = null;
      if (confirmed) action?.();
    };
    dialog.showModal();
    if (!action) $("dialog-confirm")?.focus?.();
    return true;
  }
  dialog?.addEventListener("keydown", e => e.stopPropagation());
  listen("rail-help", () => confirm("操作与快捷键", [
    "选择左边的绘图工具会切到平面编辑。再次点击工具可切换同组类型。",
    "V 选择　W 墙/梁　R 语义块　P 画笔　M 点光源　T 语义分区　E 橡皮擦",
    "在 3D 中单击物块编辑属性，点击空白处取消选择。左键拖动旋转，右键平移，滚轮缩放。",
    "重叠物体可连续点击轮选，或按 Alt 单击打开列表。按住 Alt 拖动仍可单独移动融合块。",
    "H 虚化　Shift + H 全部恢复　I 隔离　Esc 退出隔离。视图右上角的物体管理器支持分组与高度剖切。",
    "Ctrl + S 保存　Ctrl + Z 撤销　Ctrl + Y 重做",
    "右上角的代码图标可进入开发者模式，查看配方、编译和日志。"
  ], "知道了"));
  listen("rail-export", () => $("btn-studio-download-png")?.click());
  listen("clear-scene", () => {
    options(false);
    if (visibility?.active?.()) return notify("请先恢复全部物体，再清空画板。", "info");
    const sk = studio.sketch || {};
    const floor = sk.mode === "topdown_xy" && (sk.floors?.length || 0) > 1;
    const activeFl = getActiveFloor(sk);
    const count = floor
      ? getFloorEntityCounts(sk, activeFl.id).total
      : (sk.primitives?.length || 0) + (sk.strokes?.length || 0) + (sk.zones?.length || 0) + (sk.labels?.length || 0);
    if (count === 0) return notify(floor ? "当前楼层已为空。" : "画布当前已为空。", "info");
    confirm(floor ? "清空当前楼层？" : "清空画板？", ["只修改本地画板，可以撤销。"], "清空", () => $("btn-studio-clear-all")?.click());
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
    split?.classList.toggle("is-3d-expanded", studio.liveVp.expanded);
    studio.viewport.needsFit = true;
    setDocked3dVisible(mode !== "plan");
    if (mode !== "plan" && pendingOrbitReset) {
      pendingOrbitReset = false;
      $("btn-ue-vp-reset")?.click();
    }
    update();
  }
  document.querySelectorAll("[data-view-mode]").forEach(b => b.addEventListener("click", () => view(b.dataset.viewMode)));
  listen("fit-scene", () => {
    if (!isPreview()) $("btn-studio-fit")?.click();
    if (studio.liveVp.open) $("btn-ue-vp-reset")?.click();
  });
  function options(open) {
    const pop = $("view-options");
    if (!pop) return;
    if (open) {
      closeStudioPopovers();
      bridge?.()?.closeGlobalPopovers?.();
    }
    pop.hidden = !open;
    $("scene-options")?.setAttribute("aria-expanded", String(open));
  }
  listen("scene-options", () => options($("view-options")?.hidden !== false));
  document.addEventListener("pointerdown", e => {
    const pop = $("view-options");
    if (!pop || pop.hidden) return;
    const target = e.target;
    if (!target?.closest?.("#view-options, #scene-options")) {
      options(false);
      // 防止点击画板或 3D 视口关闭选项菜单时穿透触发绘制、拾取或拖转
      if (target?.id === "studio-canvas" || $("ue-live-vp-stage")?.contains?.(target)) {
        e.preventDefault();
        e.stopPropagation();
      }
    }
  }, true);
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && isEditor() && !dialog?.open && $("view-options")?.hidden === false) {
      e.preventDefault();
      e.stopImmediatePropagation();
      options(false);
      $("scene-options")?.focus();
    }
  }, true);

  // Move shared controls, including their original handlers, back to their exact
  // DOM positions in developer mode. No duplicate IDs or parallel histories.
  const mounts = [];
  function host(target, node, name, setLabel = true) {
    const hostEl = $(target);
    if (!hostEl || !node) return;
    const anchor = document.createComment("developer control");
    node.before(anchor);
    if (name) {
      node.prepend(icon(name));
      if (setLabel && node.title) node.setAttribute("aria-label", node.title);
    }
    mounts.push({ target: hostEl, node, anchor });
  }
  host("rail-tools", $("studio-dock-toolbar"));
  host("floor-control", $("btn-studio-floor-fab"), "layers", false);
  host("floor-control", $("studio-floor-bar"));
  host("history-actions", $("btn-studio-undo"), "undo");
  host("history-actions", $("btn-studio-redo"), "redo");
  host("mode-options", $("studio-mode-switch"));
  host("grid-options", $("studio-snap-toggle")?.parentElement);
  host("grid-options", $("studio-grid-select"));
  host("preview-options", $("studio-3d-floor-filter"));
  host("preview-options", $("studio-3d-semantic-toggle")?.parentElement);
  host("engine-options", $("btn-ue-vp-focus"));
  host("engine-options", $("btn-ue-vp-sync"));
  $("engine-options")?.addEventListener("click", e => {
    if (e.target?.closest?.("button")) options(false);
  });
  $("mode-options")?.addEventListener("click", e => {
    if (e.target?.closest?.("button")) options(false);
  });
  for (const b of document.querySelectorAll("[data-dock-group]")) {
    b.prepend(icon(b.dataset.dockGroup));
  }
  // Place the editor-only icons in both the live and repeatable welcome states.
  const welcomeContent = $("assistant-welcome")?.content;
  for (const root of welcomeContent ? [document, welcomeContent] : [document]) {
    root.querySelectorAll("[data-icon]").forEach(b => b.prepend(icon(b.dataset.icon)));
    root.querySelectorAll("[data-suggest]").forEach(b => b.append(icon("arrow")));
  }
  const devButton = $("btn-dev-mode-toggle");
  // Keep the same field nodes and change handlers in plan, 3D and split views.
  let expandedRecordId = null;
  function organizeProperties(bar, record, clear) {
    const badge = bar.firstElementChild;
    const details = document.createElement("div");
    details.className = "selection-details";
    const primary = [];
    // Use UE axis order first, then dimensions, rotation and object-specific controls.
    const order = ["y", "x", "z_cm", "width_cm", "depth_cm", "radius_cm", "thickness_cm", "height_cm", "angle_deg", "yaw_deg"];
    const locked = record.lock === "locked";
    const lock = bar.querySelector("#btn-sel-lock");
    const sculptBtn = bar.querySelector("#btn-sel-sculpt");
    const partsBtn = bar.querySelector("#btn-sel-parts");
    const versionsBtn = bar.querySelector("#btn-sel-versions");
    if (locked) {
      for (const input of bar.querySelectorAll("input, select, button")) {
        if (input !== lock && input.id !== "btn-sel-versions") input.disabled = true;
      }
    }
    const controls = Array.from(bar.children).slice(1);
    for (let i = 0; i < controls.length; i++) {
      let node = controls[i];
      if (node.classList.contains("muted-note") && controls[i+1]?.matches("input, select, button")) {
        const input = controls[++i];
        const label = document.createElement("label");
        label.className = "selection-field";
        node.textContent = node.textContent.replace(/:$/, "");
        if (input.type === "number") {
          input.addEventListener("keydown", e => {
            if (e.key === "Enter" && !e.isComposing) input.blur();
          });
          label.title = input.title || node.textContent + (input.name.endsWith("_cm") ? "（cm）" : input.name.endsWith("_deg") ? "（°）" : "");
          const rank = order.indexOf(input.name);
          label.dataset.rank = rank === -1 ? order.length : rank;
        }
        label.append(node, input);
        node = label;
      }
      if (node.matches('input[type="color"]') || node.querySelector('input[type="number"]')) primary.push(node);
      else details.append(node);
    }
    primary.sort((a, b) => Number(a.dataset.rank ?? 999) - Number(b.dataset.rank ?? 999));
    // 提升核心 v0.6 能力（圈选精修 / 版本历史）到一级属性条，避免深藏在“更多”抽屉中
    if (locked && lock) primary.push(lock);
    const primaryActions = [];
    if (partsBtn && !locked) {
      partsBtn.classList.add("sel-primary-action");
      primaryActions.push(partsBtn);
    }
    if (sculptBtn && !locked) {
      sculptBtn.classList.add("sel-primary-action");
      primaryActions.push(sculptBtn);
    }
    if (versionsBtn) {
      versionsBtn.classList.add("sel-primary-action");
      primaryActions.push(versionsBtn);
    }
    const more = document.createElement("button");
    more.type = "button";
    more.className = "btn editor-only selection-more";
    more.append("更多", icon("down"));
    more.title = "标签、楼层、锁定与对象操作";
    const recId = record?.id || null;
    const expand = open => {
      expandedRecordId = open ? recId : null;
      more.setAttribute("aria-expanded", String(open));
      details.classList.toggle("is-open", open);
    };
    expand(Boolean(recId && expandedRecordId === recId));
    more.addEventListener("click", () => expand(expandedRecordId !== recId));
    const close = document.createElement("button");
    close.type = "button";
    close.className = "icon-btn editor-only selection-close";
    close.textContent = "×";
    close.title = "取消选择 (Esc)";
    close.setAttribute("aria-label", "取消选择");
    close.addEventListener("click", () => {
      expandedRecordId = null;
      clear();
    });
    const tail = document.createElement("span");
    tail.className = "selection-tail editor-only";
    tail.append(...primaryActions, more, close);
    bar.replaceChildren(badge, ...primary, tail, details);
  }

  function layout() {
    const edit = isEditor();
    for (const { target, node, anchor } of mounts) {
      if (edit) target.append(node);
      else anchor.after(node);
    }
    if (edit) {
      if (devButton) {
        devButton.replaceChildren(icon("dev"), "开发者");
        devButton.setAttribute("aria-label", "开发者模式");
        devButton.title = "开发者模式 · 配方、编译与日志";
      }
      const targetView = studio.sketch?.mode === "elevation_xz" && preferredView === "orbit" ? "plan" : preferredView;
      view(targetView);
      if (studio.selectedItem) renderSelectionBar?.();
    } else {
      closeStudioPopovers();
      options(false);
      if (dialog?.open) dialog.close("cancel");
      if (devButton) {
        devButton.setAttribute("aria-label", "退出开发者模式");
        devButton.title = "返回场景编辑";
        if (!devButton.textContent.trim()) devButton.textContent = "退出开发者";
      }
      studio.liveVp.expanded = false;
      split?.classList.remove("is-3d-expanded");
      const expandBtn = $("btn-ue-vp-expand");
      if (expandBtn) {
        expandBtn.textContent = "放大";
        expandBtn.setAttribute("aria-pressed", "false");
      }
    }
    syncMode();
    backend();
    studio.viewport.needsFit = true;
    invalidateCanvasRectCache();
    scheduleRenderCanvas();
  }
  const narrowMedia = window.matchMedia("(max-width: 940px)");
  let userClosedAssistant = false;
  if (narrowMedia.matches) chat(false, false);
  narrowMedia.addEventListener("change", e => {
    if (!isEditor()) return;
    if (e.matches) chat(false, false);
    else if (!userClosedAssistant && !body.classList.contains("objects-open")) chat(true, false);
  });
  devButton?.addEventListener("click", layout);
  function chat(show, focus = true) {
    body.classList.toggle("assistant-closed", !show);
    const expanded = show && !body.classList.contains("objects-open");
    $("toggle-assistant")?.setAttribute("aria-expanded", String(expanded));
    if (show && focus && !dialog?.open && !document.querySelector?.(".modal:not(.hidden)")) {
      $("chat-input")?.focus();
    }
  }
  listen("assistant-hide", () => {
    userClosedAssistant = true;
    chat(false, false);
    $("toggle-assistant")?.focus?.();
  });
  listen("toggle-assistant", () => {
    userClosedAssistant = false;
    chat(true);
  });
  listen("model-button", () => $("btn-open-settings")?.click());
  listen("assistant-clear", () => confirm("清空会话？", ["将移除当前对话记录，画板和草稿会保留。"], "清空", () => $("btn-chat-clear")?.click()));
  $("chat-messages")?.addEventListener("click", e => {
    const button = e.target?.closest?.("[data-suggest]");
    const input = $("chat-input");
    if (!button || !input || input.disabled) return;
    input.value = button.dataset.suggest;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
  });
  const mode = $("assistant-mode");
  const allow = $("chat-collab-toggle"), preview = $("chat-proposal-mode-toggle");
  let syncingMode = false;
  function updateWelcomeHint() {
    const hint = $("welcome-hint");
    if (!hint || !mode) return;
    hint.textContent = {
      preview: "输入指令后先看预览，确认后再应用到画板。",
      apply: "改动会直接应用到画板，可以用 Ctrl + Z 撤销。",
      chat: "助手可以参考画板内容，不会回写画板。",
    }[mode.value] || "输入指令后先看预览，确认后再应用到画板。";
  }
  function syncMode() {
    if (!mode || !allow || !preview) return;
    mode.value = allow.checked ? (preview.checked ? "preview" : "apply") : "chat";
    updateWelcomeHint();
  }
  mode?.addEventListener("change", () => {
    if (!allow || !preview) return;
    syncingMode = true;
    const nextAllow = mode.value !== "chat";
    // 切到“不改画板”时不破坏性清空 preview.checked，避免切回开发者模式意外跳过预览
    const nextPreview = mode.value === "chat" ? preview.checked : mode.value === "preview";
    if (allow.checked !== nextAllow) {
      allow.checked = nextAllow;
      allow.dispatchEvent(new Event("change", { bubbles: true }));
    }
    if (preview.checked !== nextPreview) {
      preview.checked = nextPreview;
      preview.dispatchEvent(new Event("change", { bubbles: true }));
    }
    syncingMode = false;
    updateWelcomeHint();
  });
  allow?.addEventListener("change", () => { if (!syncingMode) syncMode(); });
  preview?.addEventListener("change", () => { if (!syncingMode) syncMode(); });
  if ($("chat-messages")) {
    new MutationObserver(updateWelcomeHint).observe($("chat-messages"), { childList: true });
  }
  if ($("chat-approval-card")) {
    new MutationObserver(() => {
      if (isEditor() && !$("chat-approval-card").classList.contains("hidden")) chat(true, false);
    }).observe($("chat-approval-card"), { attributes: true, attributeFilter: ["class"] });
  }

  function update() {
    if (!isEditor()) return;
    const sk = studio.sketch, fl = getActiveFloor(sk);
    const sample = studio.sampleSketches.find(s => s.id === sk.sample_id);
    const preset = studio.presets.find(p => p.id === studio.activePresetId);
    const title = preset?.name || sample?.title?.split("（")[0] || "我的场景";
    const displayTitle = sample?.id === "empty" && !preset ? "未命名场景" : title;
    put("scene-title", displayTitle);
    $("top-sample-quick")?.setAttribute("aria-label", "场景：" + displayTitle + "（新建或切换）");
    const isElev = sk.mode === "elevation_xz";
    const floorCtrl = $("floor-control");
    if (floorCtrl) floorCtrl.classList.toggle("is-elevation", isElev);
    const local = getFloorEntityCounts(sk, fl.id).primitives;
    put("scene-count", isElev
      ? "立面 XZ · 全图 " + sk.primitives.length + " 项"
      : fl.id + " 本层 " + local + "  ·  全图 " + sk.primitives.length + " 项");
    put("assistant-context", (studio.selectedItem ? "已选中 1 项" : "当前画板") + (isElev ? " · 立面 XZ" : " · " + fl.id));
    const overlapHint = objectTools?.()?.overlapGuide?.();
    put("mouse-guide", overlapHint || (studio.selectedItem ? "Alt + 单击穿透选择　H 虚化　I 隔离" :
      isPreview() ? "单击选择　拖动旋转　右键平移　滚轮缩放" :
      body.dataset.view === "split" && studio.activeTool === "select" ? "两侧均可选择　拖动 3D 旋转视角" :
      studio.activeTool === "wall" ? "拖动绘制墙体　V 返回选择" : "右键平移　滚轮缩放　V 选择"));
    setSource();
  }
  function setSource() {
    const viewSourceEl = $("view-source");
    if (!viewSourceEl) return;
    const badgeText = $("ue-live-vp-mode-badge")?.textContent || "";
    const isPlan = body.dataset.view === "plan";
    const source = isPlan ? (studio.sketch.mode === "elevation_xz" ? "立面 XZ" : "平面 XY") :
      (badgeText.includes("UE5") ? badgeText : "本地 3D");
    put("view-source", source);
    viewSourceEl.title = isPlan
      ? (studio.sketch.mode === "elevation_xz" ? "立面 XZ 正交画板" : "俯视 XY 平面画板")
      : ($("ue-live-vp-status")?.textContent || "本地 3D 实时预览");
  }
  if ($("ue-live-vp-status")) {
    new MutationObserver(setSource).observe($("ue-live-vp-status"), { childList: true });
  }
  if ($("ue-live-vp-mode-badge")) {
    new MutationObserver(setSource).observe($("ue-live-vp-mode-badge"), { childList: true });
  }
  const resize = new ResizeObserver(entries => {
    if (isEditor() && proposal.hasActiveProposal() && !studio.interaction &&
        entries.some(e => e.target.id === "studio-canvas")) studio.viewport.needsFit = true;
    invalidateCanvasRectCache();
    scheduleRenderCanvas();
  });
  if ($("studio-canvas")) resize.observe($("studio-canvas"));
  if ($("ue-live-vp-stage")) resize.observe($("ue-live-vp-stage"));
  function backend() {
    const live = studio.backendMode === "ue5_live";
    const online = live && studio.rcOnline;
    body.classList.toggle("engine-ready", online);
    const button = $("btn-top-sync-ue");
    if (button && !studio.executing) {
      if (isEditor()) {
        put("btn-top-sync-ue-label", online ? "同步到 UE5" : live ? "连接 UE5" : "仿真生成");
        button.title = online ? "检查范围并同步到 UE5" : live ? "查看引擎连接" : "在本地仿真运行，不写入 UE5";
      } else {
        put("btn-top-sync-ue-label", "⚡ 生成到 UE5");
        button.title = "执行当前创作配方（生成到 UE5 或 Sim 仿真）";
      }
    }
    setSource();
  }
  function isBusySync() {
    return Boolean(studio.executing || studio.syncApplying || studio.syncLoading || studio.interaction);
  }
  function reviewSync(title, lines, run) {
    const scope = canvasExecutionScope();
    const opened = confirm(title, lines, "确认同步", () => {
      if (!isEditor() || !studio.rcOnline || scope !== canvasExecutionScope() ||
          proposal.hasActiveProposal() || isBusySync()) {
        return notify("场景或连接已变化，本次没有同步。", "info");
      }
      Promise.resolve(run()).catch(err => {
        notify("同步执行失败：" + (err?.message || String(err)), "error");
      });
    });
    if (!opened) notify("请先关闭当前确认窗口，再重新同步。", "info");
  }
  function generate() {
    if (kitEditor?.isDirty()) return notify("请先应用或还原部件修改，再同步画板。", "info");
    if (!isEditor()) return executeRecipeToUe();
    if (proposal.hasActiveProposal()) return notify("请先应用或放弃 AI 提案。", "info");
    if (isBusySync()) return notify("当前正在编辑或同步，请稍候。", "info");
    if (studio.incrementalPlan) {
      $("studio-incremental-panel")?.scrollIntoView?.({ block: "nearest" });
      return notify("请先处理下方待确认的增量冲突。", "info");
    }
    if (studio.backendMode !== "ue5_live") return executeRecipeToUe();
    if (!studio.rcOnline) {
      if ($("ue-conn-popover")?.classList.contains("hidden")) $("btn-ue-conn-pill")?.click();
      return;
    }
    const params = getActiveParams();
    const isBlockout = studio.recipeId === "sketch_blockout";
    reviewSync("同步到 UE5？", [
      $("studio-execute-sub")?.textContent || "即将同步当前场景。",
      isBlockout
        ? ("当前配方会在已连接的编辑器中执行，可能替换同一标签下的已有对象。" +
            (params.floor_scope === "active" ? "本次仅处理当前楼层。" : ""))
        : "当前配方将在已连接的 UE5 编辑器中执行。"
    ], executeRecipeToUe);
  }
  if ($("btn-top-sync-ue")) {
    new MutationObserver(backend).observe($("btn-top-sync-ue"), { attributes: true, attributeFilter: ["disabled"] });
  }
  layout();
  backend();
  return {
    isEditor, isPreview, update, backend, generate, organizeProperties,
    closePopovers: () => options(false),
    syncViewForSketch() {
      if (!isEditor()) return;
      const sk = studio.sketch || {};
      const empty = !(sk.primitives?.length || sk.strokes?.length || sk.zones?.length || sk.labels?.length);
      if (sk.mode === "elevation_xz" || (empty && body.dataset.view === "orbit")) {
        view("plan");
        pendingOrbitReset = true;
      } else if (studio.liveVp.open) {
        $("btn-ue-vp-reset")?.click();
      } else {
        pendingOrbitReset = true;
      }
      update();
    },
    syncEntity(options, submit) {
      if (!isEditor() || studio.backendMode !== "ue5_live") return submit(options);
      if (!studio.rcOnline) return notify("当前未连接 UE5，改动已保留在画板。", "info");
      if (proposal.hasActiveProposal()) return notify("请先应用或放弃 AI 提案。", "info");
      if (isBusySync()) return notify("当前正在编辑或同步，改动已保留在画板，请稍后手动同步。", "info");
      if (studio.incrementalPlan) {
        $("studio-incremental-panel")?.scrollIntoView?.({ block: "nearest" });
        return notify("请先处理下方待确认的增量冲突。", "info");
      }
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
      if (sample.id === "empty" || sample.mode === "elevation_xz") {
        pendingOrbitReset = true;
        view("plan");
      } else if (studio.liveVp.open) {
        $("btn-ue-vp-reset")?.click();
      } else {
        pendingOrbitReset = true;
      }
      studio.viewport.needsFit = true;
    },
  };
}
