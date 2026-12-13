// The panel, overlap menu and keyboard all use the same selection/visibility state.
import { groupOf, keyOf, records } from "./visibility.mjs";
import { icon } from "./workspace.mjs";

export function createObjectTools({
  studio, $, el, visibility: v, names, proposal, notify, select, selected,
  pushUndoSnapshot, markSketchChanged, invalidateViewportRequests, renderSelectionBar,
  renderCanvas, scheduleRenderCanvas, closeStudioPopovers, getSortedFloors,
}) {
  const panel = $("object-panel"), tree = $("object-tree"), strip = $("visibility-strip");
  const menu = $("overlap-menu"), search = $("object-search"), form = $("object-form");
  const tabs = [...$("object-tabs").querySelectorAll("button")];
  const slider = $("section-slider"), level = $("section-cm"), enable = $("section-enable");
  const checked = new Set(), folded = new Set();
  let filter = "all", lastClick, editing, lastSignature, lastSketch, lastRow;
  const editor = () => !document.body.classList.contains("dev-mode");
  const kind = p => names[p.kind || groupOf(p)] || p.kind || "物体";
  const name = p => p.editor_name || p.name || p.tag || p.text || p.label || kind(p);
  const detail = p => p.floor_id + " · Z " + Math.round(v.base(p)) + " cm";
  const title = p => name(p) + " · " + detail(p) + " · " + p.id;
  const fill = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  function button(label, action, glyph, cls = "") {
    const b = el("button", cls);
    b.type = "button";
    b.title = label;
    b.setAttribute("aria-label", label);
    if (glyph) b.append(icon(glyph));
    else b.textContent = label;
    b.addEventListener("click", action);
    return b;
  }
  function swatch(p) {
    const dot = el("span", "object-dot");
    if (/^#[0-9a-f]{6}$/i.test(p.color_hex)) dot.style.background = p.color_hex;
    else dot.dataset.kind = p.kind || groupOf(p);
    return dot;
  }
  function peek(p) {
    if (v.peek === p) return;
    v.peek = p;
    scheduleRenderCanvas();
  }
  function preview(node, p) {
    const clear = () => { if (v.peek === p) peek(null); };
    node.addEventListener("pointerenter", () => peek(p));
    node.addEventListener("pointerleave", clear);
    node.addEventListener("focus", () => peek(p));
    node.addEventListener("blur", clear);
  }
  function canChange() {
    if (studio.interaction || studio.liveVp.orbitDrag) return false;
    if (proposal.hasActiveProposal()) {
      notify("请先处理当前 AI 提案。", "info");
      return false;
    }
    return true;
  }
  function closeMenu() {
    if (menu.hidden) return;
    menu.hidden = true;
    menu.replaceChildren();
    peek(null);
  }
  function showMenu(items, ev) {
    closeMenu();
    menu.hidden = false;
    menu.append(el("strong", "", "此处有 " + items.length + " 个物体"));
    for (const p of items) {
      const row = button(title(p), () => {
        closeMenu();
        if (canChange()) select(p);
      });
      row.setAttribute("aria-pressed", String(selected() === p));
      const caption = el("span", "object-name", name(p));
      caption.append(el("small", "", p.id));
      row.replaceChildren(swatch(p), caption, el("small", "", detail(p)));
      preview(row, p);
      menu.append(row);
    }
    const gap = 8, w = menu.offsetWidth, h = menu.offsetHeight;
    menu.style.left = Math.max(gap, Math.min(ev.clientX + 10, window.innerWidth - w - gap)) + "px";
    menu.style.top = Math.max(gap, Math.min(ev.clientY + 8, window.innerHeight - h - gap)) + "px";
    menu.scrollTop = 0;
  }
  // Keep the stack stable when the inspector appears and changes the canvas size.
  function repeatAt(ev) {
    return lastClick && lastClick.canvas === (ev.canvas || ev.target) &&
      performance.now() - lastClick.time < 1800 &&
      Math.hypot(ev.clientX - lastClick.clientX, ev.clientY - lastClick.clientY) <= 6;
  }
  function choose(items, ev) {
    if (!editor()) return select(items[0] || null);
    const again = repeatAt(ev);
    if (again) items = lastClick.items;
    if (ev.altKey && items.length > 1) {
      lastClick = null;
      showMenu(items, ev);
      return;
    }
    const i = again ? (lastClick.index + 1) % items.length : 0;
    const record = items[i] || null;
    const moved = selected() !== record;
    if (moved) select(record);
    lastClick = items.length > 1 ? { ...ev, time: performance.now(), index:i, items } : null;
    if (lastClick) fill($("mouse-guide"), "重叠 " + (i+1) + " / " + items.length + "　再点轮选　Alt + 单击展开");
  }
  function overlapGuide() {
    if (!lastClick || !lastClick.items || lastClick.items.length < 2) return "";
    if (performance.now() - lastClick.time >= 1800) {
      lastClick = null;
      return "";
    }
    return "重叠 " + (lastClick.index + 1) + " / " + lastClick.items.length + "　再点轮选　Alt + 单击展开";
  }
  function isMenuOpen() {
    return Boolean(menu && !menu.hidden);
  }
  function apply(action, items, value) {
    if (!canChange()) return;
    closeMenu();
    peek(null);
    lastClick = null;
    v.apply(action, items, value);
    if (action === "reset") filter = "all";
    checked.clear();
    editing = null;
    form.hidden = true;
    invalidateViewportRequests();
    if (selected() && v.mode(selected())) studio.selectedItem = null;
    renderSelectionBar();
    renderCanvas();
  }
  function shortcut(key, shiftKey) {
    if (!editor() || !["h","i"].includes(key)) return false;
    if (key === "h" && shiftKey) apply("reset");
    else if (key === "i" && v.only.size) apply("isolate");
    else if (selected()) apply(key === "i" ? "isolate" : "ghost", [selected()]);
    else notify("请先选中物体。", "info");
    return true;
  }
  function selectionButtons(p) {
    const group = el("span", "quick-visibility editor-only");
    const focus = button(v.only.size ? "退出隔离 (I)" : "隔离选中 (I)", () => shortcut("i"), "isolate", "icon-btn");
    focus.setAttribute("aria-pressed", String(!!v.only.size));
    group.append(button("虚化选中 (H)", () => shortcut("h"), "ghost", "icon-btn"), focus);
    return group;
  }
  function reset() {
    lastClick = null;
    checked.clear();
    folded.clear();
    filter = "all";
    search.value = "";
    editing = null;
    form.hidden = true;
    closeMenu();
    v.peek = null;
    v.reset();
    slider.value = slider.max;
  }
  function open(show, tab = "all") {
    closeMenu();
    peek(null);
    closeStudioPopovers();
    panel.hidden = !show;
    document.body.classList.toggle("objects-open", show);
    $("objects-toggle").setAttribute("aria-expanded", String(show));
    form.hidden = true;
    editing = null;
    if (show) {
      filter = tab;
      search.value = "";
      refresh(true);
    } else checked.clear();
  }
  function escape() {
    if (!menu.hidden) closeMenu();
    else if (!form.hidden) { form.hidden = true; editing = null; }
    else if (v.only.size) apply("isolate");
    else if (!panel.hidden) open(false);
    else return false;
    return true;
  }
  function setSection(value) {
    const cm = Math.max(+slider.min,Math.min(+slider.max, Math.round(value)));
    slider.value = String(cm);
    level.value = String(cm);
    if (enable.checked) apply("cut", [], cm);
  }
  enable.addEventListener("change", () => {
    if (!enable.checked) apply("cut", [], null);
    else setSection(+slider.value < +slider.max && +slider.value > +slider.min ? +slider.value :
      +slider.min + (+slider.max - +slider.min) / 2);
    refresh(true);
  });
  slider.addEventListener("input", () => setSection(+slider.value));
  level.addEventListener("change", () => setSection(Number.isFinite(level.valueAsNumber) ? level.valueAsNumber : +slider.value));
  level.addEventListener("keydown", e => { if (e.key === "Enter") level.blur(); });

  // Names are display aliases. Semantic tags, mesh identity and transformations do not change.
  function changeRecords(items, field, value) {
    if (!canChange()) return;
    const existing = new Set(records(studio.sketch));
    const targets = items.filter(p => existing.has(p) && !v.mode(p) &&
      (field === "lock" || p.lock !== "locked") && (p[field] || "") !== value);
    if (!targets.length) return;
    pushUndoSnapshot();
    for (const p of targets) {
      if (value) p[field] = value;
      else delete p[field];
    }
    checked.clear();
    markSketchChanged(false);
    renderSelectionBar();
  }
  function ask(items, field) {
    if (!canChange()) return;
    editing = { items, field };
    form.hidden = false;
    const group = field === "editor_group";
    fill($("object-prompt"), group ? "分组名称 · 留空可移出分组" : "显示名称 · 留空恢复默认名称");
    const input = $("object-value");
    input.value = items[0][field] || "";
    input.placeholder = group ? "输入新分组或已有分组" : name(items[0]);
    input.focus();
    input.select();
  }
  $("object-cancel").addEventListener("click", () => { form.hidden = true; editing = null; });
  form.addEventListener("submit", e => {
    e.preventDefault();
    if (!editing) return;
    const { items, field } = editing;
    editing = null;
    form.hidden = true;
    changeRecords(items, field, $("object-value").value.trim().slice(0,48));
  });
  function updateStrip() {
    const parts = [];
    if (v.ghost.size) parts.push(button("已虚化 " + v.ghost.size, () => open(true,"ghost")));
    if (v.hidden.size) parts.push(button("已隐藏 " + v.hidden.size, () => open(true,"hide")));
    if (v.only.size) parts.push(button("隔离中 " + v.only.size + "　×", () => apply("isolate")));
    if (v.cut != null) parts.push(button("剖切 " + v.cut + " cm　×", () => apply("cut",[],null)));
    strip.hidden = !parts.length;
    if (parts.length) parts.push(button("全部恢复", () => apply("reset")));
    strip.replaceChildren(...parts);
  }
  function drawBatch(all) {
    const batch = $("object-batch");
    const items = all.filter(p => checked.has(keyOf(p)));
    batch.hidden = !items.length;
    if (!items.length) return batch.replaceChildren();
    const free = items.filter(p => !v.mode(p)), editable = free.filter(p => p.lock !== "locked");
    const actions = [button("已选 " + items.length + " ×", () => { checked.clear(); refresh(true); })];
    if (free.length) {
      actions.push(button("隔离", () => apply("isolate", free)));
      actions.push(button("虚化", () => apply("ghost", free)));
      actions.push(button("隐藏", () => apply("hide", free)));
    }
    if (editable.length) actions.push(button("分组", () => ask(editable,"editor_group")));
    if (items.some(p => v.hidden.has(keyOf(p)) || v.ghost.has(keyOf(p)))) {
      actions.push(button("恢复", () => apply("restore", items)));
    }
    batch.replaceChildren(...actions);
  }
  function checkbox(items, label) {
    const box = el("input");
    box.type = "checkbox";
    box.setAttribute("aria-label", "勾选" + label);
    const count = items.filter(p => checked.has(keyOf(p))).length;
    box.checked = count === items.length;
    box.indeterminate = count > 0 && !box.checked;
    box.addEventListener("change", () => {
      for (const p of items) {
        if (box.checked) checked.add(keyOf(p));
        else checked.delete(keyOf(p));
      }
      refresh(true);
    });
    return box;
  }
  function row(p, current) {
    const line = el("div", "object-row");
    const key = keyOf(p);
    const ghost = v.ghost.has(key), hidden = v.hidden.has(key);
    const locked = p.lock === "locked", state = v.mode(p);
    line.dataset.objectKey = key;
    line.classList.toggle("is-current", current === p);
    const pick = button(title(p), () => {
      if (state || !canChange()) return;
      if (!locked && lastRow?.record === p && performance.now() - lastRow.time < 450) {
        lastRow = null;
        ask([p], "editor_name");
        return;
      }
      lastRow = { record:p, time:performance.now() };
      peek(null);
      select(p);
      if (window.matchMedia("(max-width: 940px)").matches) open(false);
    }, null, "object-pick");
    pick.setAttribute("aria-disabled", String(!!state));
    const caption = el("span", "object-name", name(p));
    const hint = hidden ? "已隐藏" : ghost ? "已虚化" : state === "hidden" ? "剖面上方" : state ? "隔离外" : "";
    caption.append(el("small", "", (hint || p.id) + " · Z " + Math.round(v.base(p))));
    pick.replaceChildren(swatch(p), caption);
    if (!hidden) preview(line, p);
    line.append(checkbox([p], name(p)), pick);
    if (hidden || ghost) {
      line.append(button("恢复", () => apply("restore", [p]), null, "restore-object"));
    } else if (!state) {
      if (!locked) line.append(button("重命名", () => ask([p], "editor_name"), "edit"));
      line.append(button(locked ? "解锁" : "锁定", () => changeRecords([p], "lock", locked ? "editable" : "locked"), locked ? "lock" : "unlock"),
        button("虚化", () => apply("ghost", [p]), "ghost"), button("隐藏", () => apply("hide", [p]), "eye"));
    }
    return line;
  }
  function branch(parent, key, label, items, build) {
    const container = el("div", "object-branch");
    const header = el("div", "branch-head");
    const collapsed = folded.has(key) && !search.value;
    const toggle = button(label, () => {
      if (collapsed) folded.delete(key);
      else folded.add(key);
      refresh(true);
    }, "down");
    toggle.setAttribute("aria-expanded", String(!collapsed));
    toggle.append(el("span","",label), el("small","",items.length));
    header.append(checkbox(items, label), toggle);
    container.append(header);
    if (!collapsed) build(container);
    parent.append(container);
  }
  function refresh(force = false) {
    const sk = studio.sketch, current = selected();
    const signature = [studio.sketchRevision, v.revision, sk.active_floor_id, current && keyOf(current), proposal.hasActiveProposal()].join("|");
    if (!force && lastSketch === sk && lastSignature === signature) return;
    if (lastSketch !== sk || lastSignature !== signature) {
      closeMenu();
      peek(null);
      updateStrip();
      if (editing && !editing.items.every(p => (sk[groupOf(p)+"s"] || []).includes(p))) {
        editing = null;
        form.hidden = true;
      }
    }
    lastSketch = sk;
    lastSignature = signature;
    if (panel.hidden) return;
    const scroll = tree.scrollTop;
    peek(null);
    const all = records(sk);
    const [low,high] = v.range();
    enable.checked = v.cut != null;
    enable.disabled = sk.mode === "elevation_xz" || proposal.hasActiveProposal();
    $("section-controls").hidden = sk.mode === "elevation_xz";
    slider.min = level.min = String(Math.min(low, v.cut ?? low));
    slider.max = level.max = String(Math.max(high, v.cut ?? high));
    slider.hidden = $("section-level").hidden = $("section-note").hidden = !enable.checked;
    if (enable.checked) slider.value = level.value = String(v.cut);
    else slider.value = String(high);
    const query = search.value.trim().toLowerCase();
    const matches = all.filter(p => (filter === "all" || (filter === "ghost" ? v.ghost : v.hidden).has(keyOf(p))) &&
      [title(p), kind(p), p.editor_group, p.tag].join(" ").toLowerCase().includes(query));
    const counts = { all:all.length, ghost:v.ghost.size, hide:v.hidden.size };
    for (const tab of tabs) {
      const key = tab.dataset.filter;
      tab.setAttribute("aria-pressed", String(filter === key));
      fill(tab, ({all:"全部", ghost:"虚化", hide:"隐藏"})[key] + " " + counts[key]);
    }
    drawBatch(all);
    tree.replaceChildren();
    for (const floor of getSortedFloors(sk)) {
      const items = matches.filter(p => p.floor_id === floor.id);
      if (!items.length) continue;
      const floorLabel = floor.name && floor.name !== floor.id ? floor.id + " · " + floor.name : floor.id;
      branch(tree, floor.id, floorLabel, items, folder => {
        const groups = new Map();
        for (const p of items) {
          const key = p.editor_group || "";
          if (!groups.has(key)) groups.set(key, []);
          groups.get(key).push(p);
        }
        const rows = (parent,list) => list.forEach(p => parent.append(row(p,current)));
        for (const [label, list] of groups) if (label) {
          branch(folder, floor.id+"/"+label, label, list, group => rows(group,list));
        }
        rows(folder, groups.get("") || []);
      });
    }
    if (!matches.length) tree.append(el("p","object-empty",query ? "没有匹配的物体" :
      filter === "all" ? "当前场景还没有物体" : filter === "ghost" ? "没有虚化的物体" : "没有隐藏的物体"));
    tree.scrollTop = scroll;
    if (!force && current && !editing) {
      tree.querySelector(".is-current")?.scrollIntoView({ block:"nearest" });
    }
  }
  $("objects-toggle").addEventListener("click", () => open(panel.hidden));
  $("objects-close").addEventListener("click", () => {
    const hadFocus = panel.contains(document.activeElement);
    open(false);
    if (hadFocus) $("objects-toggle")?.focus?.();
  });
  $("objects-chat").addEventListener("click", () => { open(false); $("toggle-assistant").click(); });
  $("toggle-assistant").addEventListener("click", () => { if (!panel.hidden) open(false); });
  $("btn-dev-mode-toggle").addEventListener("click", () => {
    if (!editor()) { open(false); reset(); renderSelectionBar(); renderCanvas(); }
  });
  new MutationObserver(() => {
    if (!$("chat-approval-card").classList.contains("hidden") && !panel.hidden) open(false);
  }).observe($("chat-approval-card"), { attributes:true, attributeFilter:["class"] });
  search.addEventListener("input", () => { checked.clear(); refresh(true); });
  for (const tab of tabs) tab.addEventListener("click", () => {
    filter = tab.dataset.filter;
    checked.clear();
    refresh(true);
  });
  document.addEventListener("pointerdown", e => {
    if (!menu.contains(e.target)) closeMenu();
    if (!e.target.closest("canvas, #ue-live-vp-stage")) lastClick = null;
  }, true);
  window.addEventListener("resize", closeMenu);
  return { choose, repeatAt, refresh, reset, selectionButtons, escape, shortcut, closeMenu, overlapGuide, isMenuOpen,
    invalidate() { lastClick = null; closeMenu(); v.peek = null; v.reconcile(); },
    previous() { return lastClick?.items || []; } };
}
