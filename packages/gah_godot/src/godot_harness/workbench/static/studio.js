/* Godot Agent Harness 创作工坊（Prompt & Sketch Studio · 2D & 3D 双模）
   纯离线零外链 · 离线 3D 投影预览 · 分层防误删锁 · 视觉 QA · 双向同步 Diff 审查 & Ctrl+Z 撤销栈 */
"use strict";

(function () {
  const MAX_HISTORY = 40;
  const LOCK_META = {
    editable: { label: "🟢 editable (可重建)", color: "#10b981", short: "E" },
    protected: { label: "🟡 protected (保留)", color: "#f59e0b", short: "P" },
    locked: { label: "🔴 locked (绝对锁定)", color: "#f43f5e", short: "L" },
  };

  const studio = {
    initialized: false,
    catalog: null,
    recipes: [],
    blocks: [],
    sampleSketches: [],
    presets: [],
    recipeId: "sketch_blockout",
    paramsByRecipe: {},
    enabledBlockIds: [],
    intentText: "",
    outputLang: "zh_godot",
    activePreviewTab: "prompt",
    activePresetId: "",
    backendMode: "sim",

    sketch: {
      id: "sketch_draft",
      title: "未命名草图",
      version: 2,
      mode: "topdown_xy",
      grid_cm: 100,
      world_width_cm: 2400,
      world_depth_cm: 1800,
      origin_cm: [0, 0, 0],
      origin_2d: [0, 0],
      active_floor_id: "F1",
      auto_stack_floors: true,
      floors: [{ id: "F1", name: "1F · 底层", elevation_cm: 0, height_cm: 360, visible: true, has_slab: true }],
      primitives: [],
      strokes: [],
      zones: [],
      labels: [],
    },
    undoStack: [],
    redoStack: [],

    activeTool: "select",
    snapEnabled: true,
    selectedId: null,
    view3dActive: false,
    view3d: { yawDeg: 38, pitchDeg: 28, zoom: 1.0, floorFilter: "all", wireframe: false },
    viewport: { cx: 0, cy: 0, scale: 0.32, width: 640, height: 420 },
    interaction: null,

    lastCompiled: null,
    compileTimer: null,
    lastCapture: null,
    lastOrbit: null,
    lastSync: null,
    syncSelected: {},
  };

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, txt) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (txt !== undefined && txt !== null) n.textContent = String(txt);
    return n;
  }
  function deepClone(obj) { return JSON.parse(JSON.stringify(obj)); }
  function uid(prefix) { return prefix + "_" + Math.random().toString(36).slice(2, 8); }
  function bridge() { return window.GodotWorkbenchBridge || null; }
  function fx() { return window.GodotWorkbenchFX || null; }
  function notify(msg, kind) {
    if (bridge() && bridge().showToast) bridge().showToast(msg, kind || "info");
  }

  async function apiJson(url, options) {
    const opts = Object.assign({ method: "GET" }, options || {});
    const headers = Object.assign({}, opts.headers || {});
    if (opts.body !== undefined && typeof opts.body !== "string") {
      opts.body = JSON.stringify(opts.body);
      headers["Content-Type"] = "application/json";
    }
    opts.headers = headers;
    const resp = await fetch(url, opts);
    let data = null;
    try { data = await resp.json(); } catch (_e) { data = { ok: false, error: "HTTP " + resp.status }; }
    return { status: resp.status, ok: resp.ok, data: data };
  }

  function is2DMode() {
    return studio.sketch.mode === "scene_2d";
  }

  function getActiveParams() {
    if (!studio.paramsByRecipe[studio.recipeId]) {
      const def = studio.recipes.find(function (r) { return r.id === studio.recipeId; });
      studio.paramsByRecipe[studio.recipeId] = def && def.defaults ? deepClone(def.defaults) : {};
    }
    return studio.paramsByRecipe[studio.recipeId];
  }

  function pushUndo() {
    studio.undoStack.push(deepClone(studio.sketch));
    if (studio.undoStack.length > MAX_HISTORY) studio.undoStack.shift();
    studio.redoStack = [];
    updateHistoryBtns();
  }

  function performUndo() {
    if (studio.undoStack.length === 0) return;
    studio.redoStack.push(deepClone(studio.sketch));
    studio.sketch = studio.undoStack.pop();
    studio.selectedId = null;
    syncModeControls();
    renderFloorBar();
    renderSelectionBar();
    updateHistoryBtns();
    renderCanvas();
    scheduleCompile();
    notify("已撤销 (Ctrl+Z)", "info");
  }

  function performRedo() {
    if (studio.redoStack.length === 0) return;
    studio.undoStack.push(deepClone(studio.sketch));
    studio.sketch = studio.redoStack.pop();
    studio.selectedId = null;
    syncModeControls();
    renderFloorBar();
    renderSelectionBar();
    updateHistoryBtns();
    renderCanvas();
    scheduleCompile();
    notify("已重做 (Ctrl+Y)", "info");
  }

  function updateHistoryBtns() {
    if ($("btn-studio-undo")) $("btn-studio-undo").disabled = studio.undoStack.length === 0;
    if ($("btn-studio-redo")) $("btn-studio-redo").disabled = studio.redoStack.length === 0;
  }

  // -------------------- Catalog & Selectors --------------------
  async function loadCatalog() {
    const res = await apiJson("/api/workbench/studio/catalog");
    if (!res.ok || !res.data || !res.data.ok) return;
    const d = res.data;
    studio.catalog = d;
    studio.recipes = d.recipes || [];
    studio.blocks = d.blocks || [];
    studio.sampleSketches = d.sample_sketches || [];
    studio.presets = d.presets || [];
    studio.recipes.forEach(function (r) {
      if (!studio.paramsByRecipe[r.id]) studio.paramsByRecipe[r.id] = deepClone(r.defaults || {});
    });
    if (studio.enabledBlockIds.length === 0) {
      studio.enabledBlockIds = studio.blocks.filter(function (b) { return b.default_enabled; }).map(function (b) { return b.id; });
    }
    if ((studio.sketch.primitives || []).length === 0 && studio.sampleSketches.length > 0) {
      loadSample(studio.sampleSketches[0].id, true);
    }
    renderSelectors();
    renderBlocks();
    renderSliders();
    renderFloorBar();
    syncModeControls();
    fitViewport();
    renderCanvas();
    await compileNow();
  }

  function renderSelectors() {
    const rSel = $("studio-recipe-select");
    if (rSel) {
      rSel.replaceChildren();
      studio.recipes.forEach(function (r) {
        const opt = el("option", "", r.title + " [" + String(r.dimension || "auto").toUpperCase() + "]");
        opt.value = r.id;
        rSel.appendChild(opt);
      });
      rSel.value = studio.recipeId;
    }
    const pSel = $("studio-preset-select");
    if (pSel) {
      pSel.replaceChildren();
      const empty = el("option", "", "-- 预设 (" + studio.presets.length + ") --");
      empty.value = "";
      pSel.appendChild(empty);
      studio.presets.forEach(function (p) {
        const opt = el("option", "", p.name + " [" + p.recipe_id + "]");
        opt.value = p.id;
        pSel.appendChild(opt);
      });
      pSel.value = studio.activePresetId || "";
    }
    const sSel = $("studio-sample-select");
    if (sSel) {
      sSel.replaceChildren();
      const ph = el("option", "", "载入示例草图...");
      ph.value = "";
      sSel.appendChild(ph);
      studio.sampleSketches.forEach(function (s) {
        const opt = el("option", "", s.title);
        opt.value = s.id;
        sSel.appendChild(opt);
      });
    }
  }

  function renderBlocks() {
    const box = $("studio-blocks-list");
    if (!box) return;
    box.replaceChildren();
    studio.blocks.forEach(function (b) {
      const row = el("label", "studio-block-item");
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.checked = studio.enabledBlockIds.indexOf(b.id) >= 0;
      chk.addEventListener("change", function () {
        if (chk.checked && studio.enabledBlockIds.indexOf(b.id) < 0) studio.enabledBlockIds.push(b.id);
        else if (!chk.checked) studio.enabledBlockIds = studio.enabledBlockIds.filter(function (x) { return x !== b.id; });
        scheduleCompile();
      });
      row.appendChild(chk);
      row.appendChild(el("span", "", b.title));
      box.appendChild(row);
    });
  }

  function renderSliders() {
    const panel = $("studio-sliders-panel");
    if (!panel) return;
    panel.replaceChildren();
    const def = studio.recipes.find(function (r) { return r.id === studio.recipeId; });
    if (!def) return;
    const params = getActiveParams();
    (def.sliders || []).forEach(function (sl) {
      const row = el("div", "slider-row");
      const head = el("div", "slider-row-head");
      head.appendChild(el("span", "", sl.label));
      if (sl.type === "boolean") {
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = Boolean(params[sl.key]);
        chk.addEventListener("change", function () { params[sl.key] = chk.checked; scheduleCompile(); });
        head.appendChild(chk);
        row.appendChild(head);
      } else if (sl.type === "select") {
        const sel = el("select", "select-input compact");
        (sl.options || []).forEach(function (o) {
          const opt = el("option", "", o.label);
          opt.value = o.value;
          sel.appendChild(opt);
        });
        sel.value = String(params[sl.key] !== undefined ? params[sl.key] : sl.default);
        sel.addEventListener("change", function () { params[sl.key] = sel.value; scheduleCompile(); });
        row.appendChild(head);
        row.appendChild(sel);
      } else if (sl.type === "color") {
        const inp = document.createElement("input");
        inp.type = "color";
        inp.value = String(params[sl.key] || sl.default || "#38bdf8");
        inp.addEventListener("input", function () { params[sl.key] = inp.value; scheduleCompile(); });
        head.appendChild(inp);
        row.appendChild(head);
      } else if (sl.type === "string") {
        const inp = el("input", "text-input");
        inp.value = String(params[sl.key] !== undefined ? params[sl.key] : (sl.default || ""));
        inp.addEventListener("input", function () { params[sl.key] = inp.value; updateExecuteSub(); scheduleCompile(); });
        row.appendChild(head);
        row.appendChild(inp);
      } else {
        const valSpan = el("span", "mono-num", String(params[sl.key] !== undefined ? params[sl.key] : sl.default) + (sl.unit ? " " + sl.unit : ""));
        head.appendChild(valSpan);
        const inp = document.createElement("input");
        inp.type = "range";
        inp.min = String(sl.min !== null && sl.min !== undefined ? sl.min : 0);
        inp.max = String(sl.max !== null && sl.max !== undefined ? sl.max : 100);
        inp.step = String(sl.step || 1);
        inp.value = String(params[sl.key] !== undefined ? params[sl.key] : sl.default);
        inp.addEventListener("input", function () {
          const nv = Number(inp.value);
          params[sl.key] = nv;
          valSpan.textContent = nv + (sl.unit ? " " + sl.unit : "");
          scheduleCompile();
        });
        row.appendChild(head);
        row.appendChild(inp);
      }
      panel.appendChild(row);
    });
    updateExecuteSub();
  }

  function updateExecuteSub() {
    const sub = $("studio-execute-sub");
    if (!sub) return;
    const params = getActiveParams();
    sub.textContent = (studio.backendMode === "live" ? "Godot 4.x 实机" : "Sim 仿真") + " · " + (params.prefix || "Arena") + " · " + (is2DMode() ? "2D" : "3D");
  }

  // -------------------- Mode & Floor Bar --------------------
  function syncModeControls() {
    const mode = studio.sketch.mode || "topdown_xy";
    const is3dPrev = Boolean(studio.view3dActive);
    const is2d = mode === "scene_2d";

    if ($("btn-studio-mode-xy")) $("btn-studio-mode-xy").classList.toggle("active", !is3dPrev && mode === "topdown_xy");
    if ($("btn-studio-mode-xz")) $("btn-studio-mode-xz").classList.toggle("active", !is3dPrev && mode === "elevation_xz");
    if ($("btn-studio-mode-3d")) $("btn-studio-mode-3d").classList.toggle("active", is3dPrev);
    if ($("btn-studio-mode-2d")) $("btn-studio-mode-2d").classList.toggle("active", !is3dPrev && mode === "scene_2d");

    if ($("studio-3d-hud")) $("studio-3d-hud").classList.toggle("hidden", !is3dPrev);
    if ($("studio-tools-3d")) $("studio-tools-3d").classList.toggle("hidden", is2d || is3dPrev);
    if ($("studio-tools-2d")) $("studio-tools-2d").classList.toggle("hidden", !is2d || is3dPrev);
    if ($("studio-floor-bar")) $("studio-floor-bar").classList.toggle("hidden", is2d);

    if (fx()) fx().syncSegmentedSlider($("studio-mode-switch"));
    updateExecuteSub();
  }

  function setCanvasMode(targetMode) {
    if (targetMode === "preview_3d") {
      if (is2DMode()) {
        notify("当前为 2D 像素画板，请先切换回 3D 模式或使用「截取视口 PNG」查看 2D 预览。", "info");
        return;
      }
      studio.view3dActive = true;
      syncModeControls();
      renderCanvas();
      return;
    }
    studio.view3dActive = false;
    if (studio.sketch.mode !== targetMode) {
      pushUndo();
      const prevWas2d = is2DMode();
      const nextIs2d = targetMode === "scene_2d";
      studio.sketch.mode = targetMode;
      if (prevWas2d !== nextIs2d) {
        studio.sketch.primitives = [];
        studio.sketch.strokes = [];
        studio.sketch.grid_cm = nextIs2d ? 32 : 100;
        studio.sketch.world_width_cm = nextIs2d ? 1600 : 2400;
        studio.sketch.world_depth_cm = nextIs2d ? 900 : 1800;
        studio.activeTool = "select";
        document.querySelectorAll(".studio-tool-btn").forEach(function (b) {
          b.classList.toggle("active", b.getAttribute("data-studio-tool") === "select");
        });
      }
      studio.selectedId = null;
    }
    syncModeControls();
    renderFloorBar();
    renderSelectionBar();
    fitViewport();
    renderCanvas();
    scheduleCompile();
  }

  function renderFloorBar() {
    const tabs = $("studio-floor-tabs");
    if (!tabs) return;
    const floors = studio.sketch.floors || [];
    tabs.replaceChildren();
    floors.forEach(function (fl) {
      const btn = el("button", "studio-floor-tab" + (fl.id === studio.sketch.active_floor_id ? " active" : ""), fl.id + " (" + Math.round(fl.elevation_cm || 0) + ")");
      btn.type = "button";
      btn.addEventListener("click", function () {
        studio.sketch.active_floor_id = fl.id;
        renderFloorBar();
        renderCanvas();
      });
      tabs.appendChild(btn);
    });
    const cur = floors.find(function (f) { return f.id === studio.sketch.active_floor_id; }) || floors[0];
    if (cur && $("studio-floor-height")) $("studio-floor-height").value = String(Math.round(cur.height_cm || 360));
  }

  function loadSample(sampleId, silent) {
    const s = studio.sampleSketches.find(function (x) { return x.id === sampleId; });
    if (!s) return;
    if (!silent) pushUndo();
    studio.sketch = deepClone(s);
    if (!Array.isArray(studio.sketch.floors) || studio.sketch.floors.length === 0) {
      studio.sketch.floors = [{ id: "F1", name: "1F · 底层", elevation_cm: 0, height_cm: 360, visible: true, has_slab: studio.sketch.mode !== "scene_2d" }];
    }
    if (!studio.sketch.active_floor_id) studio.sketch.active_floor_id = studio.sketch.floors[0].id;
    studio.view3dActive = false;
    studio.selectedId = null;
    studio.activeTool = "select";
    syncModeControls();
    renderFloorBar();
    renderSelectionBar();
    fitViewport();
    renderCanvas();
    if (!silent) {
      scheduleCompile();
      notify("已载入示例草图：" + s.title, "success");
    }
  }

  // -------------------- Selection & Hierarchical Lock --------------------
  function findSelectedPrim() {
    if (!studio.selectedId) return null;
    return (studio.sketch.primitives || []).find(function (p) { return p.id === studio.selectedId; }) || null;
  }

  function renderSelectionBar() {
    const bar = $("studio-selection-bar");
    if (!bar) return;
    const p = findSelectedPrim();
    if (!p) {
      bar.classList.add("hidden");
      bar.replaceChildren();
      return;
    }
    bar.classList.remove("hidden");
    bar.replaceChildren();
    const lock = p.lock || "editable";
    const meta = LOCK_META[lock] || LOCK_META.editable;
    bar.appendChild(el("strong", "mono-num", p.kind + " (" + p.id + ")"));
    bar.appendChild(el("span", "muted-note", "当前锁状态：" + meta.label));

    ["editable", "protected", "locked"].forEach(function (lk) {
      const btn = el("button", "btn btn-xs " + (lk === lock ? "btn-primary" : "btn-ghost"), LOCK_META[lk].label);
      btn.type = "button";
      btn.addEventListener("click", function () {
        pushUndo();
        p.lock = lk;
        renderSelectionBar();
        renderCanvas();
        scheduleCompile();
        notify("图元 " + p.id + " 锁定状态已设为 " + lk, "info");
      });
      bar.appendChild(btn);
    });

    const delBtn = el("button", "btn btn-xs btn-danger-confirm", "删除图元");
    delBtn.type = "button";
    delBtn.addEventListener("click", function () {
      if ((p.lock || "editable") === "locked") {
        notify("图元已锁定 (locked)，请先切换为 editable 再删除。", "error");
        return;
      }
      pushUndo();
      studio.sketch.primitives = studio.sketch.primitives.filter(function (x) { return x.id !== p.id; });
      studio.selectedId = null;
      renderSelectionBar();
      renderCanvas();
      scheduleCompile();
    });
    bar.appendChild(delBtn);
  }

  // -------------------- 2D/3D Canvas & Offline 3D Preview --------------------
  function fitViewport() {
    const canvas = $("studio-canvas");
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(320, rect.width || 640);
    const h = Math.max(240, rect.height || 420);
    studio.viewport.width = w;
    studio.viewport.height = h;
    if (is2DMode()) {
      const ww = Number(studio.sketch.world_width_cm || 1600);
      const wh = Number(studio.sketch.world_depth_cm || 900);
      studio.viewport.cx = ww * 0.5;
      studio.viewport.cy = wh * 0.5;
      studio.viewport.scale = Math.min(w * 0.88 / ww, h * 0.86 / wh);
    } else {
      const ww = Number(studio.sketch.world_width_cm || 2400);
      const wd = Number(studio.sketch.world_depth_cm || 1800);
      studio.viewport.cx = 0;
      studio.viewport.cy = studio.sketch.mode === "elevation_xz" ? 220 : 0;
      studio.viewport.scale = Math.min(w * 0.86 / ww, h * 0.82 / wd);
    }
  }

  function worldToScreen(wx, wy) {
    const vp = studio.viewport;
    if (studio.sketch.mode === "elevation_xz") {
      return [vp.width * 0.5 + (wx - vp.cx) * vp.scale, vp.height * 0.82 - wy * vp.scale];
    }
    return [vp.width * 0.5 + (wx - vp.cx) * vp.scale, vp.height * 0.5 + (wy - vp.cy) * vp.scale];
  }

  function screenToWorld(sx, sy) {
    const vp = studio.viewport;
    let wx = vp.cx + (sx - vp.width * 0.5) / vp.scale;
    let wy = studio.sketch.mode === "elevation_xz"
      ? (vp.height * 0.82 - sy) / vp.scale
      : vp.cy + (sy - vp.height * 0.5) / vp.scale;
    if (studio.snapEnabled) {
      const g = Number(studio.sketch.grid_cm || (is2DMode() ? 32 : 100));
      wx = Math.round(wx / g) * g;
      wy = Math.round(wy / g) * g;
    }
    return { x: wx, y: wy };
  }

  function drawOffline3DCanvas(ctx, w, h) {
    ctx.fillStyle = "#060b16";
    ctx.fillRect(0, 0, w, h);

    const yaw = (studio.view3d.yawDeg * Math.PI) / 180;
    const pitch = (studio.view3d.pitchDeg * Math.PI) / 180;
    const cy = Math.cos(yaw), sy = Math.sin(yaw);
    const cp = Math.cos(pitch), sp = Math.sin(pitch);
    const pxScale = (Math.min(w, h) / 26.0) * studio.view3d.zoom;

    function proj(xm, ym, zm) {
      const x1 = xm * cy - zm * sy;
      const z1 = xm * sy + zm * cy;
      const y2 = ym * cp - z1 * sp;
      const z2 = ym * sp + z1 * cp;
      return [w * 0.5 + x1 * pxScale, h * 0.56 - y2 * pxScale, z2];
    }

    // 地面网格
    ctx.strokeStyle = "rgba(56, 189, 248, 0.16)";
    ctx.lineWidth = 1;
    for (let g = -12; g <= 12; g += 2) {
      const a = proj(g, 0, -10), b = proj(g, 0, 10);
      ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
      const c = proj(-12, 0, g), d = proj(12, 0, g);
      ctx.beginPath(); ctx.moveTo(c[0], c[1]); ctx.lineTo(d[0], d[1]); ctx.stroke();
    }

    const boxes = [];
    const floors = studio.sketch.floors || [{ id: "F1", elevation_cm: 0, height_cm: 360 }];
    const elevMap = {};
    floors.forEach(function (fl) { elevMap[fl.id] = Number(fl.elevation_cm || 0) * 0.01; });

    (studio.sketch.primitives || []).forEach(function (p) {
      if (studio.view3d.floorFilter === "active" && p.floor_id && p.floor_id !== studio.sketch.active_floor_id) return;
      const ey = elevMap[p.floor_id] || 0;
      let cx = 0, cz = 0, syM = 1.2, sxM = 1.0, szM = 1.0, ym = ey + 0.6, rotY = 0;
      if (p.kind === "wall") {
        const x1 = Number(p.x1) * 0.01, z1 = Number(p.y1) * 0.01;
        const x2 = Number(p.x2) * 0.01, z2 = Number(p.y2) * 0.01;
        cx = (x1 + x2) * 0.5; cz = (z1 + z2) * 0.5;
        sxM = Math.max(0.2, Math.hypot(x2 - x1, z2 - z1));
        syM = Number(p.height_cm || 360) * 0.01;
        szM = Number(p.thickness_cm || 30) * 0.01;
        ym = ey + syM * 0.5;
        rotY = -Math.atan2(z2 - z1, x2 - x1);
      } else {
        cx = Number(p.x || 0) * 0.01;
        cz = Number(p.y || 0) * 0.01;
        sxM = Number(p.width_cm || (p.radius_cm ? p.radius_cm * 2 : 100)) * 0.01;
        szM = Number(p.depth_cm || (p.radius_cm ? p.radius_cm * 2 : 100)) * 0.01;
        syM = Number(p.height_cm || 160) * 0.01;
        ym = ey + Number(p.z_cm || 0) * 0.01 + syM * 0.5;
        rotY = -((Number(p.angle_deg || 0) * Math.PI) / 180);
      }
      boxes.push({ cx: cx, ym: ym, cz: cz, sx: sxM, sy: syM, sz: szM, rotY: rotY, lock: p.lock || "editable", kind: p.kind });
    });

    const faces = [];
    const faceIdx = [
      [[2, 3, 7, 6], 1.0],
      [[0, 2, 6, 4], 0.72],
      [[1, 3, 7, 5], 0.88],
      [[0, 2, 3, 1], 0.78],
      [[4, 6, 7, 5], 0.84],
    ];
    boxes.forEach(function (bx) {
      const hx = bx.sx * 0.5, hy = bx.sy * 0.5, hz = bx.sz * 0.5;
      const cr = Math.cos(bx.rotY), sr = Math.sin(bx.rotY);
      const pts = [];
      for (let dx = -1; dx <= 1; dx += 2) {
        for (let dy = -1; dy <= 1; dy += 2) {
          for (let dz = -1; dz <= 1; dz += 2) {
            const lx = dx * hx, ly = dy * hy, lz = dz * hz;
            pts.push(proj(bx.cx + lx * cr + lz * sr, bx.ym + ly, bx.cz - lx * sr + lz * cr));
          }
        }
      }
      const strokeCol = (LOCK_META[bx.lock] && bx.lock !== "editable") ? LOCK_META[bx.lock].color : "#7dd3fc";
      faceIdx.forEach(function (fd) {
        const idxs = fd[0];
        const avgD = (pts[idxs[0]][2] + pts[idxs[1]][2] + pts[idxs[2]][2] + pts[idxs[3]][2]) * 0.25;
        faces.push({ d: avgD, poly: idxs.map(function (i) { return [pts[i][0], pts[i][1]]; }), shade: fd[1], stroke: strokeCol, kind: bx.kind });
      });
    });

    faces.sort(function (a, b) { return a.d - b.d; });
    faces.forEach(function (f) {
      ctx.beginPath();
      f.poly.forEach(function (pt, idx) { if (idx === 0) ctx.moveTo(pt[0], pt[1]); else ctx.lineTo(pt[0], pt[1]); });
      ctx.closePath();
      if (!studio.view3d.wireframe) {
        const base = f.kind === "arch" ? [168, 139, 250] : f.kind === "stair" ? [52, 211, 153] : f.kind === "target" ? [244, 63, 94] : [56, 160, 220];
        ctx.fillStyle = "rgba(" + Math.round(base[0] * f.shade) + "," + Math.round(base[1] * f.shade) + "," + Math.round(base[2] * f.shade) + ",0.78)";
        ctx.fill();
      }
      ctx.strokeStyle = f.stroke;
      ctx.lineWidth = 1.1;
      ctx.stroke();
    });

    if ($("studio-3d-angle-badge")) {
      $("studio-3d-angle-badge").textContent =
        "离线 3D 实时投影 · 方位 " + Math.round(studio.view3d.yawDeg) + "° · 俯仰 " + Math.round(studio.view3d.pitchDeg) + "°";
    }
  }

  function renderCanvas() {
    const canvas = $("studio-canvas");
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(320, Math.floor(rect.width || 640));
    const h = Math.max(240, Math.floor(rect.height || 420));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    studio.viewport.width = w;
    studio.viewport.height = h;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    if (studio.view3dActive && !is2DMode()) {
      drawOffline3DCanvas(ctx, w, h);
      return;
    }

    ctx.fillStyle = "#060b16";
    ctx.fillRect(0, 0, w, h);

    // 网格
    const g = Number(studio.sketch.grid_cm || (is2DMode() ? 32 : 100));
    const stepPx = Math.max(12, g * studio.viewport.scale);
    ctx.strokeStyle = "rgba(148, 179, 219, 0.1)";
    ctx.lineWidth = 1;
    const ox = (w * 0.5 - studio.viewport.cx * studio.viewport.scale) % stepPx;
    const oy = (h * 0.5 - studio.viewport.cy * studio.viewport.scale) % stepPx;
    for (let x = ox; x < w; x += stepPx) {
      ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke();
    }
    for (let y = oy; y < h; y += stepPx) {
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
    }

    const activeFid = studio.sketch.active_floor_id;
    (studio.sketch.primitives || []).forEach(function (p) {
      if (!is2DMode() && p.floor_id && p.floor_id !== activeFid) return;
      const isSel = p.id === studio.selectedId;
      const lock = p.lock || "editable";
      const lockCol = (LOCK_META[lock] && LOCK_META[lock].color) || "#10b981";
      ctx.save();
      if (p.kind === "wall" || (p.kind === "wall_2d" && p.x1 !== undefined)) {
        const a = worldToScreen(p.x1, p.y1);
        const b = worldToScreen(p.x2, p.y2);
        ctx.strokeStyle = isSel ? "#ffffff" : lock !== "editable" ? lockCol : "#38bdf8";
        ctx.lineWidth = Math.max(4, (p.thickness_cm || p.thickness_px || 30) * studio.viewport.scale);
        ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
      } else if (p.kind === "stroke_2d" && Array.isArray(p.points)) {
        ctx.strokeStyle = isSel ? "#ffffff" : (p.color_hex || "#22d3ee");
        ctx.lineWidth = 3;
        ctx.beginPath();
        p.points.forEach(function (pt, idx) {
          const sp = worldToScreen(pt[0], pt[1]);
          if (idx === 0) ctx.moveTo(sp[0], sp[1]); else ctx.lineTo(sp[0], sp[1]);
        });
        ctx.stroke();
      } else {
        const sp = worldToScreen(p.x || 0, p.y || 0);
        const pw = Math.max(18, Number(p.width_px || p.width_cm || (p.radius_cm ? p.radius_cm * 2 : 60)) * studio.viewport.scale);
        const ph = Math.max(14, Number(p.height_px || p.depth_cm || (p.radius_cm ? p.radius_cm * 2 : 60)) * studio.viewport.scale);
        ctx.fillStyle = (p.color_hex || "#38bdf8") + "55";
        ctx.strokeStyle = isSel ? "#ffffff" : lock !== "editable" ? lockCol : (p.color_hex || "#38bdf8");
        ctx.lineWidth = isSel ? 2.5 : 1.5;
        ctx.fillRect(sp[0] - pw * 0.5, sp[1] - ph * 0.5, pw, ph);
        ctx.strokeRect(sp[0] - pw * 0.5, sp[1] - ph * 0.5, pw, ph);
        ctx.fillStyle = "#e2e8f0";
        ctx.font = "10px Consolas, monospace";
        ctx.fillText(p.kind + (lock !== "editable" ? " [" + LOCK_META[lock].short + "]" : ""), sp[0] - pw * 0.5 + 3, sp[1] + 3);
      }
      ctx.restore();
    });

    (studio.sketch.strokes || []).forEach(function (st) {
      if (!Array.isArray(st.points) || st.points.length < 2) return;
      ctx.strokeStyle = st.color_hex || "#22d3ee";
      ctx.lineWidth = 3;
      ctx.beginPath();
      st.points.forEach(function (pt, idx) {
        const sp = worldToScreen(pt[0], pt[1]);
        if (idx === 0) ctx.moveTo(sp[0], sp[1]); else ctx.lineTo(sp[0], sp[1]);
      });
      ctx.stroke();
    });

    if ($("studio-cursor-coords")) {
      $("studio-cursor-coords").textContent =
        "模式: " + studio.sketch.mode + " | 图元: " + (studio.sketch.primitives || []).length + " | 笔划: " + (studio.sketch.strokes || []).length;
    }
  }

  function hitTestPrim(wx, wy) {
    const prims = studio.sketch.primitives || [];
    const tol = 55 / Math.max(0.1, studio.viewport.scale);
    for (let i = prims.length - 1; i >= 0; i -= 1) {
      const p = prims[i];
      if (!is2DMode() && p.floor_id && p.floor_id !== studio.sketch.active_floor_id) continue;
      if (p.kind === "wall" || (p.kind === "wall_2d" && p.x1 !== undefined)) {
        const mx = (Number(p.x1) + Number(p.x2)) * 0.5;
        const my = (Number(p.y1) + Number(p.y2)) * 0.5;
        if (Math.hypot(wx - mx, wy - my) <= Math.max(tol, Math.hypot(p.x2 - p.x1, p.y2 - p.y1) * 0.5)) return p;
      } else if (p.x !== undefined && p.y !== undefined) {
        const hw = Math.max(40, Number(p.width_px || p.width_cm || 90) * 0.5);
        const hh = Math.max(40, Number(p.height_px || p.depth_cm || 90) * 0.5);
        if (Math.abs(wx - p.x) <= hw && Math.abs(wy - p.y) <= hh) return p;
      }
    }
    return null;
  }

  // -------------------- Compilation & Execution --------------------
  function scheduleCompile() {
    if (studio.compileTimer) clearTimeout(studio.compileTimer);
    studio.compileTimer = setTimeout(compileNow, 180);
  }

  async function compileNow() {
    const body = {
      recipe_id: studio.recipeId,
      params: getActiveParams(),
      sketch: studio.sketch,
      intent_text: studio.intentText,
      enabled_block_ids: studio.enabledBlockIds,
      output_lang: studio.outputLang,
    };
    const res = await apiJson("/api/workbench/studio/compile", { method: "POST", body: body });
    if (!res.ok || !res.data || !res.data.ok) {
      if ($("studio-warnings-box")) {
        $("studio-warnings-box").classList.remove("hidden");
        $("studio-warnings-box").textContent = "编译异常：" + ((res.data && res.data.error) || "参数校验失败");
      }
      return;
    }
    const c = res.data;
    studio.lastCompiled = c;
    if ($("studio-token-badge")) $("studio-token-badge").textContent = "估算 " + (c.estimated_tokens || 0) + " tokens";
    if ($("studio-node-badge")) $("studio-node-badge").textContent = "预计 " + ((c.nodes && c.nodes.length) || 0) + " 节点";
    if ($("studio-disk-badge")) $("studio-disk-badge").textContent = "零写盘 (" + (c.resources_written || 0) + ")";
    if ($("studio-preview-prompt")) $("studio-preview-prompt").textContent = c.prompt_preview || "";
    if ($("studio-preview-gdscript")) $("studio-preview-gdscript").textContent = c.gdscript_preview || "";
    if ($("studio-preview-summary")) {
      $("studio-preview-summary").textContent =
        "配方：" + c.recipe_id + " | 维度：" + String(c.dimension).toUpperCase() + " | 指令数：" + ((c.commands && c.commands.length) || 0) + " | CSG 布尔：" + ((c.csg_assemblies && c.csg_assemblies.length) || 0);
    }
    if ($("studio-warnings-box")) {
      const ws = c.warnings || [];
      $("studio-warnings-box").classList.toggle("hidden", ws.length === 0);
      $("studio-warnings-box").textContent = ws.join("；");
    }
  }

  async function executeToGodot() {
    const res = await apiJson("/api/workbench/studio/execute", {
      method: "POST",
      body: {
        recipe_id: studio.recipeId,
        params: getActiveParams(),
        sketch: studio.sketch,
        intent_text: studio.intentText,
        enabled_block_ids: studio.enabledBlockIds,
      },
    });
    const d = res.data || {};
    const exec = d.execution || {};
    const box = $("studio-exec-status");
    if (box) {
      box.classList.remove("hidden");
      box.textContent = d.ok
        ? "✓ 已直出 " + (exec.executed_commands || 0) + " 条指令（保留锁定节点 " + ((exec.preserved_locked_ids && exec.preserved_locked_ids.length) || 0) + " 个，零写盘）"
        : "✕ 直出失败：" + ((exec.errors && exec.errors.join("; ")) || d.error || "未知错误");
    }
    notify(d.ok ? "已直出白盒到 Godot 场景" : "直出失败", d.ok ? "success" : "error");
    if (bridge()) bridge().refreshState();
  }

  // -------------------- Visual QA Capture & 360 Orbit --------------------
  async function captureViewport() {
    const angle = $("studio-capture-angle") ? $("studio-capture-angle").value : "iso_overview";
    const res = await apiJson("/api/workbench/studio/capture", {
      method: "POST",
      body: {
        recipe_id: studio.recipeId,
        params: getActiveParams(),
        sketch: studio.sketch,
        dimension: is2DMode() ? "2d" : "3d",
        angle: angle,
        width: 960,
        height: 540,
      },
    });
    if (!res.ok || !res.data || !res.data.ok) {
      notify("视口截图失败：" + ((res.data && res.data.error) || "渲染不可用"), "error");
      return;
    }
    const d = res.data;
    studio.lastCapture = d;
    if ($("studio-viewport-preview-card")) $("studio-viewport-preview-card").classList.remove("hidden");
    if ($("studio-viewport-thumb")) $("studio-viewport-thumb").src = d.url + "?t=" + Date.now();
    if ($("studio-viewport-meta")) {
      $("studio-viewport-meta").textContent = d.width + "×" + d.height + " · 亮度均值 " + d.luma_mean + " · 方差 " + d.luma_std;
    }
    notify("视口 PNG 截图通过 QA 校验", "success");
  }

  async function captureOrbit() {
    if (is2DMode()) {
      notify("360° 环拍仅适用于 3D 场景，请使用「截取视口 PNG」进行 2D 巡检。", "info");
      return;
    }
    const spec = ($("studio-orbit-frames") ? $("studio-orbit-frames").value : "8:turntable_360").split(":");
    const frames = Number(spec[0]) || 8;
    const preset = spec[1] || "turntable_360";
    const res = await apiJson("/api/workbench/studio/orbit", {
      method: "POST",
      body: {
        recipe_id: studio.recipeId,
        params: getActiveParams(),
        sketch: studio.sketch,
        frames: frames,
        preset: preset,
      },
    });
    if (!res.ok || !res.data || !res.data.ok) {
      notify("360° 环拍失败：" + ((res.data && res.data.error) || "渲染不可用"), "error");
      return;
    }
    const d = res.data;
    studio.lastOrbit = d;
    if ($("studio-orbit-preview-card")) $("studio-orbit-preview-card").classList.remove("hidden");
    if ($("studio-orbit-thumb")) $("studio-orbit-thumb").src = d.gif_url + "?t=" + Date.now();
    if ($("studio-orbit-meta")) {
      $("studio-orbit-meta").textContent = "GIF89a " + d.captured_frames + " 帧 · 四视图 " + d.quad_size[0] + "×" + d.quad_size[1];
    }
    const dl = $("btn-studio-download-orbit-gif");
    if (dl && d.gif_url) {
      dl.href = d.gif_url + "?download=1";
      dl.classList.remove("hidden");
    }
    notify("360° 环拍 GIF89a 与 2×2 四视图巡检已完成", "success");
  }

  // -------------------- Bidirectional Sync Diff Drawer --------------------
  async function syncFromGodot() {
    const params = getActiveParams();
    const prefix = params.prefix || "Arena";
    const includeUntagged = Boolean($("studio-sync-untagged-toggle") && $("studio-sync-untagged-toggle").checked);
    const res = await apiJson("/api/workbench/studio/sync-from-godot", {
      method: "POST",
      body: {
        prefix: prefix,
        mode: studio.sketch.mode,
        current_sketch: studio.sketch,
        include_untagged: includeUntagged,
      },
    });
    if (!res.ok || !res.data || !res.data.ok) {
      notify("同步拦截 (" + ((res.data && res.data.code) || res.status) + ")：" + ((res.data && res.data.error) || "失败"), "error");
      return;
    }
    studio.lastSync = res.data;
    studio.syncSelected = {};
    ((res.data.diff && res.data.diff.items) || []).forEach(function (it) {
      if (it.change_type !== "unchanged" && !it.locked_blocked) studio.syncSelected[it.id] = true;
    });
    renderSyncDiffPanel();
    notify("已从 Godot 回读 " + res.data.matched_node_count + " 个节点并生成 Diff", "success");
  }

  function renderSyncDiffPanel() {
    const panel = $("studio-sync-diff-panel");
    if (!panel) return;
    if (!studio.lastSync) {
      panel.classList.add("hidden");
      panel.replaceChildren();
      return;
    }
    panel.classList.remove("hidden");
    panel.replaceChildren();
    const diff = studio.lastSync.diff || {};
    const sum = diff.summary || {};
    const hdr = el("div", "panel-header");
    hdr.appendChild(
      el("strong", "", "双向同步 Diff · +" + (sum.added || 0) + " 新增 / ~" + (sum.modified || 0) + " 修改 / -" + (sum.deleted || 0) + " 删除 / =" + (sum.unchanged || 0) + " 未变")
    );
    const acts = el("div", "studio-top-group");
    const mergeBtn = el("button", "btn btn-primary btn-xs", "增量合并 (Merge)");
    mergeBtn.type = "button";
    mergeBtn.addEventListener("click", function () { applySync("merge"); });
    const repBtn = el("button", "btn btn-secondary btn-xs", "全量替换 (Replace)");
    repBtn.type = "button";
    repBtn.addEventListener("click", function () { applySync("replace"); });
    const closeBtn = el("button", "btn btn-ghost btn-xs", "关闭");
    closeBtn.type = "button";
    closeBtn.addEventListener("click", function () { studio.lastSync = null; renderSyncDiffPanel(); });
    acts.appendChild(mergeBtn);
    acts.appendChild(repBtn);
    acts.appendChild(closeBtn);
    hdr.appendChild(acts);
    panel.appendChild(hdr);

    (diff.items || []).forEach(function (it) {
      const row = el("div", "diff-item-row");
      const left = el("label", "studio-floor-check");
      const chk = document.createElement("input");
      chk.type = "checkbox";
      chk.disabled = it.change_type === "unchanged" || Boolean(it.locked_blocked);
      chk.checked = Boolean(studio.syncSelected[it.id]);
      chk.addEventListener("change", function () { studio.syncSelected[it.id] = chk.checked; });
      left.appendChild(chk);
      left.appendChild(el("span", "diff-badge " + it.change_type, it.change_type.toUpperCase()));
      left.appendChild(el("span", "", it.summary_zh || it.id));
      row.appendChild(left);
      row.appendChild(el("span", "mono-num muted-note", it.lock || "editable"));
      panel.appendChild(row);
    });
  }

  async function applySync(mergeMode) {
    if (!studio.lastSync || !studio.lastSync.diff) return;
    const selectedIds = Object.keys(studio.syncSelected).filter(function (k) { return studio.syncSelected[k]; });
    const res = await apiJson("/api/workbench/studio/sync-apply", {
      method: "POST",
      body: {
        sketch: studio.sketch,
        diff_items: studio.lastSync.diff.items || [],
        selected_ids: selectedIds,
        merge_mode: mergeMode,
      },
    });
    if (!res.ok || !res.data || !res.data.ok) {
      notify("合入失败：" + ((res.data && res.data.error) || "错误"), "error");
      return;
    }
    pushUndo();
    studio.sketch = res.data.sketch;
    studio.lastSync = null;
    renderSyncDiffPanel();
    renderFloorBar();
    renderSelectionBar();
    renderCanvas();
    scheduleCompile();
    const blocked = (res.data.blocked_locked_ids || []).length;
    notify("已完成 " + mergeMode + " 合入（支持 Ctrl+Z 撤销" + (blocked > 0 ? "，已保护 " + blocked + " 个 locked 图元" : "") + "）", "success");
  }

  // -------------------- Event Bindings --------------------
  function bindCanvasEvents() {
    const canvas = $("studio-canvas");
    if (!canvas) return;
    canvas.addEventListener("pointerdown", function (ev) {
      const rect = canvas.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;

      if (studio.view3dActive && !is2DMode()) {
        studio.interaction = { kind: "orbit3d", lastX: ev.clientX, lastY: ev.clientY };
        return;
      }

      const wpt = screenToWorld(sx, sy);
      if (studio.activeTool === "select") {
        const hit = hitTestPrim(wpt.x, wpt.y);
        studio.selectedId = hit ? hit.id : null;
        renderSelectionBar();
        renderCanvas();
        if (hit) {
          if ((hit.lock || "editable") === "locked") {
            notify("图元 " + hit.id + " 已锁定 (locked)，禁止拖拽移动，请先切换为 editable。", "error");
          } else {
            studio.interaction = { kind: "drag", prim: hit, lastX: wpt.x, lastY: wpt.y, pushed: false };
          }
        }
        return;
      }
      if (studio.activeTool === "erase") {
        const hit = hitTestPrim(wpt.x, wpt.y);
        if (hit) {
          if ((hit.lock || "editable") === "locked") {
            notify("该图元已锁定 (locked)，禁止擦除。", "error");
            return;
          }
          pushUndo();
          studio.sketch.primitives = studio.sketch.primitives.filter(function (x) { return x.id !== hit.id; });
          renderCanvas();
          scheduleCompile();
        }
        return;
      }
      if (studio.activeTool === "wall" || studio.activeTool === "stroke" || studio.activeTool === "stroke_2d") {
        studio.interaction = { kind: "drawLine", tool: studio.activeTool, start: wpt, points: [[wpt.x, wpt.y]] };
        return;
      }

      // 单击放置图元
      pushUndo();
      const fid = studio.sketch.active_floor_id || "F1";
      const newPrim = { id: uid("p"), kind: studio.activeTool, floor_id: fid, lock: "editable", x: wpt.x, y: wpt.y };
      if (studio.activeTool === "door") Object.assign(newPrim, { width_cm: 220, height_cm: 260, style: "rect" });
      else if (studio.activeTool === "window") Object.assign(newPrim, { width_cm: 180, height_cm: 140, sill_height_cm: 100 });
      else if (studio.activeTool === "arch") Object.assign(newPrim, { width_cm: 420, height_cm: 360, depth_cm: 80 });
      else if (studio.activeTool === "pillar") Object.assign(newPrim, { radius_cm: 45, height_cm: 360, shape: "cylinder" });
      else if (studio.activeTool === "cover") Object.assign(newPrim, { width_cm: 180, depth_cm: 50, height_cm: 115 });
      else if (studio.activeTool === "stair") Object.assign(newPrim, { style: "straight", width_cm: 140, depth_cm: 280, height_cm: 360, steps: 10 });
      else if (studio.activeTool === "opening") Object.assign(newPrim, { width_cm: 220, depth_cm: 260, has_railing: true });
      else if (studio.activeTool === "light") Object.assign(newPrim, { z_cm: 320, intensity_cd: 320, color_hex: "#38bdf8" });
      else if (studio.activeTool === "player_start") Object.assign(newPrim, { z_cm: 100, yaw_deg: 0 });
      else if (studio.activeTool === "target") Object.assign(newPrim, { z_cm: 150, radius_cm: 45 });
      else if (studio.activeTool === "platform_2d") Object.assign(newPrim, { width_px: 240, height_px: 32, color_hex: "#38bdf8" });
      else if (studio.activeTool === "wall_2d") Object.assign(newPrim, { width_px: 32, height_px: 220, color_hex: "#64748b" });
      else if (studio.activeTool === "tile_region_2d") Object.assign(newPrim, { cols: 6, rows: 2, tile_size_px: 32, color_hex: "#0ea5e9" });
      else if (studio.activeTool === "hazard_2d") Object.assign(newPrim, { width_px: 140, height_px: 24, damage: 25, color_hex: "#f43f5e" });
      else if (studio.activeTool === "light_2d") Object.assign(newPrim, { energy: 1.3, texture_scale: 3.0, color_hex: "#fde047" });
      else if (studio.activeTool === "spawn_2d") Object.assign(newPrim, { facing_deg: 0 });
      else if (studio.activeTool === "target_2d") Object.assign(newPrim, { radius_px: 28, color_hex: "#10b981" });
      else if (studio.activeTool === "prop_2d") Object.assign(newPrim, { width_px: 48, height_px: 48, color_hex: "#a855f7" });

      studio.sketch.primitives.push(newPrim);
      studio.selectedId = newPrim.id;
      renderSelectionBar();
      renderCanvas();
      scheduleCompile();
    });

    canvas.addEventListener("pointermove", function (ev) {
      if (!studio.interaction) return;
      if (studio.interaction.kind === "orbit3d") {
        const dx = ev.clientX - studio.interaction.lastX;
        const dy = ev.clientY - studio.interaction.lastY;
        studio.interaction.lastX = ev.clientX;
        studio.interaction.lastY = ev.clientY;
        studio.view3d.yawDeg = (studio.view3d.yawDeg + dx * 0.6) % 360;
        studio.view3d.pitchDeg = Math.max(5, Math.min(88, studio.view3d.pitchDeg + dy * 0.45));
        renderCanvas();
        return;
      }
      const rect = canvas.getBoundingClientRect();
      const wpt = screenToWorld(ev.clientX - rect.left, ev.clientY - rect.top);
      if (studio.interaction.kind === "drag") {
        const p = studio.interaction.prim;
        if (!p || (p.lock || "editable") === "locked") {
          studio.interaction = null;
          return;
        }
        const dx = wpt.x - studio.interaction.lastX;
        const dy = wpt.y - studio.interaction.lastY;
        if (Math.abs(dx) > 0 || Math.abs(dy) > 0) {
          if (!studio.interaction.pushed) { pushUndo(); studio.interaction.pushed = true; }
          if (p.kind === "wall" && p.x1 !== undefined) {
            p.x1 += dx; p.y1 += dy; p.x2 += dx; p.y2 += dy;
          } else if (p.x !== undefined) {
            p.x += dx; p.y += dy;
          }
          studio.interaction.lastX = wpt.x;
          studio.interaction.lastY = wpt.y;
          renderCanvas();
        }
      } else if (studio.interaction.kind === "drawLine") {
        const pts = studio.interaction.points;
        const last = pts[pts.length - 1];
        if (Math.hypot(wpt.x - last[0], wpt.y - last[1]) >= 20) pts.push([wpt.x, wpt.y]);
      }
    });

    const endInter = function (ev) {
      if (!studio.interaction) return;
      const inter = studio.interaction;
      studio.interaction = null;
      if (inter.kind === "drag" && inter.pushed) scheduleCompile();
      if (inter.kind === "drawLine") {
        const rect = canvas.getBoundingClientRect();
        const endPt = screenToWorld(ev.clientX - rect.left, ev.clientY - rect.top);
        if (inter.tool === "wall") {
          if (Math.hypot(endPt.x - inter.start.x, endPt.y - inter.start.y) >= 20) {
            pushUndo();
            studio.sketch.primitives.push({
              id: uid("w"),
              kind: "wall",
              floor_id: studio.sketch.active_floor_id || "F1",
              lock: "editable",
              x1: inter.start.x,
              y1: inter.start.y,
              x2: endPt.x,
              y2: endPt.y,
              thickness_cm: 30,
              height_cm: 360,
            });
            renderCanvas();
            scheduleCompile();
          }
        } else if (inter.points.length >= 2) {
          pushUndo();
          if (inter.tool === "stroke_2d") {
            studio.sketch.primitives.push({ id: uid("s2"), kind: "stroke_2d", floor_id: "F1", lock: "editable", points: inter.points, width_px: 10, collision: true, color_hex: "#22d3ee" });
          } else {
            studio.sketch.strokes.push({ id: uid("s"), floor_id: studio.sketch.active_floor_id || "F1", lock: "editable", role: "silhouette", color_hex: "#22d3ee", width_px: 4, points: inter.points });
          }
          renderCanvas();
          scheduleCompile();
        }
      }
    };
    canvas.addEventListener("pointerup", endInter);
    canvas.addEventListener("wheel", function (ev) {
      ev.preventDefault();
      const factor = ev.deltaY < 0 ? 1.12 : 0.89;
      if (studio.view3dActive && !is2DMode()) studio.view3d.zoom = Math.max(0.4, Math.min(3.0, studio.view3d.zoom * factor));
      else studio.viewport.scale = Math.max(0.08, Math.min(3.0, studio.viewport.scale * factor));
      renderCanvas();
    }, { passive: false });
  }

  function bindUI() {
    bindCanvasEvents();
    if ($("studio-recipe-select")) $("studio-recipe-select").addEventListener("change", function () {
      studio.recipeId = $("studio-recipe-select").value;
      renderSliders();
      scheduleCompile();
    });
    if ($("studio-sample-select")) $("studio-sample-select").addEventListener("change", function () {
      if ($("studio-sample-select").value) {
        loadSample($("studio-sample-select").value, false);
        $("studio-sample-select").value = "";
      }
    });
    if ($("studio-preset-select")) $("studio-preset-select").addEventListener("change", function () {
      const pid = $("studio-preset-select").value;
      studio.activePresetId = pid;
      const p = studio.presets.find(function (x) { return x.id === pid; });
      if (p) {
        studio.recipeId = p.recipe_id || "sketch_blockout";
        if (p.params) studio.paramsByRecipe[studio.recipeId] = deepClone(p.params);
        if (p.sketch) { pushUndo(); studio.sketch = deepClone(p.sketch); }
        studio.intentText = p.intent_text || "";
        if ($("studio-intent-input")) $("studio-intent-input").value = studio.intentText;
        renderSelectors();
        renderSliders();
        syncModeControls();
        renderFloorBar();
        fitViewport();
        renderCanvas();
        scheduleCompile();
        notify("已加载预设：" + p.name, "success");
      }
    });

    if ($("btn-studio-preset-save")) $("btn-studio-preset-save").addEventListener("click", async function () {
      const bar = $("studio-preset-inline-form");
      if (!bar) return;
      bar.classList.remove("hidden");
      bar.replaceChildren();
      const inp = el("input", "text-input");
      inp.placeholder = "输入预设名称...";
      inp.style.maxWidth = "240px";
      const okBtn = el("button", "btn btn-primary btn-xs", "确认保存");
      okBtn.type = "button";
      okBtn.addEventListener("click", async function () {
        const name = inp.value.trim() || "自定义预设";
        const res = await apiJson("/api/workbench/studio/presets", {
          method: "POST",
          body: { name: name, recipe_id: studio.recipeId, params: getActiveParams(), intent_text: studio.intentText, enabled_block_ids: studio.enabledBlockIds, sketch: studio.sketch },
        });
        if (res.ok && res.data && res.data.ok) {
          studio.presets = res.data.presets || [];
          studio.activePresetId = res.data.preset.id;
          renderSelectors();
          bar.classList.add("hidden");
          notify("预设已保存", "success");
        }
      });
      const cancelBtn = el("button", "btn btn-ghost btn-xs", "取消");
      cancelBtn.type = "button";
      cancelBtn.addEventListener("click", function () { bar.classList.add("hidden"); });
      bar.appendChild(inp);
      bar.appendChild(okBtn);
      bar.appendChild(cancelBtn);
      inp.focus();
    });

    if ($("btn-studio-preset-delete")) $("btn-studio-preset-delete").addEventListener("click", async function () {
      if (!studio.activePresetId) return;
      const res = await apiJson("/api/workbench/studio/presets/" + encodeURIComponent(studio.activePresetId), { method: "DELETE" });
      if (res.ok && res.data && res.data.ok) {
        studio.presets = res.data.presets || [];
        studio.activePresetId = "";
        renderSelectors();
        notify("预设已删除", "info");
      }
    });

    document.querySelectorAll("#studio-mode-switch .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () { setCanvasMode(btn.getAttribute("data-studio-mode")); });
    });

    document.querySelectorAll(".studio-tool-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        studio.activeTool = btn.getAttribute("data-studio-tool") || "select";
        document.querySelectorAll(".studio-tool-btn").forEach(function (b) {
          b.classList.toggle("active", b.getAttribute("data-studio-tool") === studio.activeTool);
        });
      });
    });

    if ($("studio-snap-toggle")) $("studio-snap-toggle").addEventListener("change", function () { studio.snapEnabled = $("studio-snap-toggle").checked; });
    if ($("btn-studio-undo")) $("btn-studio-undo").addEventListener("click", performUndo);
    if ($("btn-studio-redo")) $("btn-studio-redo").addEventListener("click", performRedo);
    if ($("btn-studio-clear-all")) $("btn-studio-clear-all").addEventListener("click", function () {
      pushUndo();
      studio.sketch.primitives = [];
      studio.sketch.strokes = [];
      studio.selectedId = null;
      renderSelectionBar();
      renderCanvas();
      scheduleCompile();
    });
    if ($("btn-studio-fit")) $("btn-studio-fit").addEventListener("click", function () { fitViewport(); renderCanvas(); });
    if ($("btn-studio-floor-add")) $("btn-studio-floor-add").addEventListener("click", function () {
      const floors = studio.sketch.floors || [];
      if (floors.length >= 8) return;
      pushUndo();
      const top = floors[floors.length - 1] || { elevation_cm: 0, height_cm: 360 };
      const idx = floors.length + 1;
      const nf = { id: "F" + idx, name: idx + "F · " + idx + "层", elevation_cm: Number(top.elevation_cm) + Number(top.height_cm), height_cm: 320, visible: true, has_slab: true };
      floors.push(nf);
      studio.sketch.active_floor_id = nf.id;
      renderFloorBar();
      renderCanvas();
      scheduleCompile();
    });
    if ($("studio-floor-height")) $("studio-floor-height").addEventListener("change", function () {
      const fl = (studio.sketch.floors || []).find(function (f) { return f.id === studio.sketch.active_floor_id; });
      if (fl) { fl.height_cm = Math.max(100, Number($("studio-floor-height").value) || 360); scheduleCompile(); }
    });

    if ($("studio-3d-floor-filter")) $("studio-3d-floor-filter").addEventListener("change", function () { studio.view3d.floorFilter = $("studio-3d-floor-filter").value; renderCanvas(); });
    if ($("studio-3d-wireframe-toggle")) $("studio-3d-wireframe-toggle").addEventListener("change", function () { studio.view3d.wireframe = $("studio-3d-wireframe-toggle").checked; renderCanvas(); });
    if ($("btn-studio-3d-reset")) $("btn-studio-3d-reset").addEventListener("click", function () { studio.view3d.yawDeg = 38; studio.view3d.pitchDeg = 28; studio.view3d.zoom = 1.0; renderCanvas(); });

    if ($("studio-intent-input")) $("studio-intent-input").addEventListener("input", function () { studio.intentText = $("studio-intent-input").value; scheduleCompile(); });
    if ($("studio-lang-select")) $("studio-lang-select").addEventListener("change", function () { studio.outputLang = $("studio-lang-select").value; scheduleCompile(); });

    document.querySelectorAll("#studio-preview-tabs .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        studio.activePreviewTab = btn.getAttribute("data-studio-tab") || "prompt";
        document.querySelectorAll("#studio-preview-tabs .seg-btn").forEach(function (b) { b.classList.toggle("active", b === btn); });
        if (fx()) fx().syncSegmentedSlider($("studio-preview-tabs"));
        if ($("studio-preview-prompt")) $("studio-preview-prompt").classList.toggle("hidden", studio.activePreviewTab !== "prompt");
        if ($("studio-preview-gdscript")) $("studio-preview-gdscript").classList.toggle("hidden", studio.activePreviewTab !== "gdscript");
        if ($("studio-preview-summary")) $("studio-preview-summary").classList.toggle("hidden", studio.activePreviewTab !== "summary");
      });
    });

    if ($("btn-studio-execute")) $("btn-studio-execute").addEventListener("click", executeToGodot);
    if ($("btn-studio-capture-viewport")) $("btn-studio-capture-viewport").addEventListener("click", captureViewport);
    if ($("btn-studio-capture-orbit")) $("btn-studio-capture-orbit").addEventListener("click", captureOrbit);
    if ($("btn-studio-sync-godot")) $("btn-studio-sync-godot").addEventListener("click", syncFromGodot);

    if ($("studio-viewport-thumb")) $("studio-viewport-thumb").addEventListener("click", function () {
      if (studio.lastCapture && bridge()) bridge().openLightbox(studio.lastCapture.url, "视口 QA 截图");
    });
    if ($("studio-orbit-thumb")) $("studio-orbit-thumb").addEventListener("click", function () {
      if (studio.lastOrbit && bridge()) bridge().openLightbox(studio.lastOrbit.gif_url, "360° 环拍 GIF89a");
    });
    if ($("btn-studio-view-orbit-quad")) $("btn-studio-view-orbit-quad").addEventListener("click", function () {
      if (studio.lastOrbit && bridge()) bridge().openLightbox(studio.lastOrbit.quad_url, "2×2 四视图巡检 PNG");
    });
    if ($("btn-studio-copy-prompt")) $("btn-studio-copy-prompt").addEventListener("click", function () {
      const txt = $("studio-preview-prompt") ? $("studio-preview-prompt").textContent : "";
      if (navigator.clipboard) navigator.clipboard.writeText(txt).catch(function () {});
      notify("已复制编译提示词", "success");
    });
    if ($("btn-studio-send-chat")) $("btn-studio-send-chat").addEventListener("click", function () {
      const promptTxt = ($("studio-preview-prompt") ? $("studio-preview-prompt").textContent : "") || studio.intentText;
      const att = studio.lastCapture ? { filename: studio.lastCapture.filename, path: studio.lastCapture.path, label: "视口截图" } : null;
      if (bridge()) bridge().sendStudioToChat(promptTxt, att);
    });
    if ($("btn-studio-visual-review")) $("btn-studio-visual-review").addEventListener("click", function () {
      if (!studio.lastCapture) return;
      if (bridge()) bridge().sendStudioToChat("请对刚截取的视口截图执行多模态视觉 QA 评审：", { filename: studio.lastCapture.filename, path: studio.lastCapture.path, label: "视口 QA 帧" });
    });

    document.addEventListener("keydown", function (ev) {
      const studioPane = $("view-studio");
      if (!studioPane || !studioPane.classList.contains("active")) return;
      const tag = (ev.target && ev.target.tagName) || "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (ev.ctrlKey && !ev.shiftKey && ev.key.toLowerCase() === "z") { ev.preventDefault(); performUndo(); }
      if (ev.ctrlKey && (ev.key.toLowerCase() === "y" || (ev.shiftKey && ev.key.toLowerCase() === "z"))) { ev.preventDefault(); performRedo(); }
    });
  }

  window.GodotStudioController = {
    onActivated: function () {
      if (!studio.initialized) {
        studio.initialized = true;
        loadCatalog();
      } else {
        fitViewport();
        renderCanvas();
        if (fx()) {
          fx().syncSegmentedSlider($("studio-mode-switch"));
          fx().syncSegmentedSlider($("studio-preview-tabs"));
        }
      }
    },
    setBackendMode: function (m) {
      studio.backendMode = m || "sim";
      updateExecuteSub();
    },
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindUI);
  } else {
    bindUI();
  }
})();
