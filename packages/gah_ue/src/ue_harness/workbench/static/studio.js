/* UE5 Agent Harness 创作工坊（Prompt & Sketch Studio）前端逻辑
   纯离线零外链 · 严格安全 DOM 构造 · 兼容 QtWebEngineView（全内联表单交互） */
"use strict";

(function () {
  const MAX_HISTORY = 40;
  const EXPORT_WIDTH = 1200;
  const EXPORT_HEIGHT = 800;
  const PREFIX_RE = /^[A-Za-z0-9_]{1,24}$/;
  const FLOOR_ID_RE = /^[A-Za-z0-9_]{1,16}$/;
  const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;
  const RECENT_CUSTOM_STORAGE_KEY = "ue5_wb_studio_recent_custom";
  const SAVED_TAGS_STORAGE_KEY = "ue5_wb_studio_saved_tags";
  const MAX_RECENT_CUSTOM = 8;
  const MAX_SAVED_CUSTOM_TAGS = 64;
  // 预置标签默认留空，由用户按需自定义并保存至持久化标签库（保留符号以兼容前端契约）
  const DEFAULT_COVER_SUGGESTIONS = [];
  // 同层语义块手画容差（cm），与后端 semantic_fusion.py 严格保持一致
  const SEMANTIC_TOUCH_TOL_CM = 15.0;
  // 拖拽智能对齐磁吸屏幕像素阈值
  const SMART_SNAP_THRESHOLD_PX = 12;

  const STROKE_ROLE_LABELS = {
    silhouette: "轮廓",
    terrain: "地形",
    prop: "道具",
    path: "路径",
    accent: "点缀",
  };

  const PRIMITIVE_KIND_LABELS = {
    wall: "墙体 / 斜梁",
    door: "门洞",
    window: "窗洞",
    pillar: "柱子",
    cover: "掩体 / 体块",
    light: "点光源",
    spawn: "出生点",
    target: "靶标",
    stair: "可走楼梯",
    opening: "楼板开洞",
    custom: "自定义元素",
    zone: "语义分区",
    label: "场景标注",
    stroke: "自由笔划",
  };

  function createDefaultFloor(heightCm) {
    const h = Math.max(100, Math.min(5000, finiteNumberOr(heightCm, 360)));
    return {
      id: "F1",
      name: "1F · 底层",
      elevation_cm: 0,
      height_cm: h,
      visible: true,
      has_slab: true,
    };
  }

  function createEmptySketch(mode) {
    const m = mode === "elevation_xz" ? "elevation_xz" : "topdown_xy";
    return {
      version: 1,
      mode: m,
      grid_cm: 100,
      world_width_cm: m === "elevation_xz" ? 2000 : 2400,
      world_depth_cm: m === "elevation_xz" ? 1000 : 1800,
      origin_cm: [0, 0, 0],
      active_floor_id: "F1",
      auto_stack_floors: true,
      floors: [createDefaultFloor(360)],
      primitives: [],
      strokes: [],
      zones: [],
      labels: [],
    };
  }

  function loadRecentCustomNames() {
    try {
      if (typeof window !== "undefined" && window.localStorage) {
        const raw = window.localStorage.getItem(RECENT_CUSTOM_STORAGE_KEY);
        if (raw) {
          const parsed = JSON.parse(raw);
          if (Array.isArray(parsed)) {
            const clean = [];
            parsed.forEach(function (item) {
              const s = String(item || "").replace(/[\r\n]+/g, " ").trim().slice(0, 64);
              if (s && !clean.includes(s)) {
                clean.push(s);
              }
            });
            if (clean.length > 0) {
              return clean.slice(0, MAX_RECENT_CUSTOM);
            }
          }
        }
      }
    } catch (_err) {
      // 忽略本地存储不可用场景
    }
    return [];
  }

  function saveRecentCustomNames(names) {
    try {
      if (typeof window !== "undefined" && window.localStorage) {
        window.localStorage.setItem(RECENT_CUSTOM_STORAGE_KEY, JSON.stringify(names.slice(0, MAX_RECENT_CUSTOM)));
      }
    } catch (_err) {
      // 忽略本地存储写入失败
    }
  }

  function loadSavedTagsLocal() {
    try {
      if (typeof window !== "undefined" && window.localStorage) {
        const raw = window.localStorage.getItem(SAVED_TAGS_STORAGE_KEY);
        if (raw) {
          const parsed = JSON.parse(raw);
          if (Array.isArray(parsed)) {
            return parsed.filter(function (t) {
              return t && typeof t === "object" && String(t.name || "").trim();
            }).slice(0, MAX_SAVED_CUSTOM_TAGS);
          }
        }
      }
    } catch (_err) {
      // 忽略本地存储读取异常
    }
    return [];
  }

  function saveSavedTagsLocal(tags) {
    try {
      if (typeof window !== "undefined" && window.localStorage) {
        window.localStorage.setItem(
          SAVED_TAGS_STORAGE_KEY,
          JSON.stringify((Array.isArray(tags) ? tags : []).slice(0, MAX_SAVED_CUSTOM_TAGS))
        );
      }
    } catch (_err) {
      // 忽略本地存储写入异常
    }
  }

  const studio = {
    initialized: false,
    loadingCatalog: null,
    catalog: null,
    categories: [],
    blocks: [],
    recipes: [],
    sampleSketches: [],
    presets: [],
    limits: {},

    recipeId: "sketch_blockout",
    pendingRecipeId: null,
    paramsByRecipe: {},
    enabledBlockIds: [],
    blockOrder: [],
    intentText: "",
    outputLang: "zh_ue",
    activePreviewTab: "prompt",
    activePresetId: "",
    editingBlockId: "",
    deletingBlockId: "",
    presetFormMode: "",

    sketch: createEmptySketch("topdown_xy"),
    undoStack: [],
    redoStack: [],

    activeTool: "select",
    strokeRole: "silhouette",
    strokeColor: "#22d3ee",
    strokeLabel: "",
    strokeHeightCm: null,
    shapeDrawMode: "freehand",
    coverName: "战术掩体",
    coverColor: "#10b981",
    drawHeightCm: 115,
    drawThicknessCm: 50,
    snapEnabled: true,
    onionSkinEnabled: true,
    customName: "",
    customColor: "#f59e0b",
    customNote: "",
    customLinkVertical: false,
    recentCustomNames: [],
    savedCustomTags: [],
    activeSnapGuides: [],
    hoverGizmoHandle: null,
    pendingDeleteFloorId: "",
    selectedItem: null,
    aiHighlightIds: {},
    aiHighlightTimer: null,

    viewport: {
      cx: 0,
      cy: 0,
      pxPerCm: 0.34,
      width: 640,
      height: 460,
      needsFit: true,
    },
    interaction: null,
    spaceDown: false,
    cursorWorld: { x: 0, y: 0 },
    pendingLabelWorld: null,
    dragBlockId: null,
    dragBlockCategory: null,

    lastCompiled: null,
    compileTimer: null,
    compileSeq: 0,

    lastSavedSketch: null,
    lastSavedSketchPath: "",
    sketchDirtySinceSave: true,
    workspaceRoot: "",
    lastHandoff: null,
    includeHandoff: false,
    backendMode: "sim",
    executing: false,
    lastViewportCapture: null,
    lastViewportKey: "",
    lastVisualReviewPrompt: "",
    capturingViewport: false,
    capturePromise: null,
    pendingAutoCapture: false,
    sendingVisualReview: false,
    sketchRevision: 0,
    execSeq: 0,
    autoCaptureAfterExec: false,
    captureAngle: "iso_overview",
    lastOrbitResult: null,
    lastOrbitKey: "",
    capturingOrbit: false,
    orbitPromise: null,
    sendingOrbitReview: false,
    orbitSpec: "8:turntable_360",
    view3dActive: false,
    view3d: {
      yawDeg: 38,
      pitchDeg: 28,
      zoom: 1.0,
      panX: 0,
      panY: 0,
      floorFilter: "all",
      semanticColors: true,
    },
    syncIncludeUntagged: false,
    syncLoading: false,
    syncApplying: false,
    lastSyncPayload: null,
    syncSelectedIds: {},
    liveSyncEnabled: false,
    liveSyncTimer: null,
    liveSyncInFlight: false,
    liveSyncFingerprint: "",
    syncEpoch: 0,
    liveSyncStatus: "idle",
    liveSyncLastErrorAt: 0,
    cameraFollowEnabled: false,
    cameraFocusTimer: null,
    ueWindowBusy: false,
    ueFocusBusy: false,
    ueLiveCamera: null,
    ueSelectedPids: [],
    ueHighlightIds: {},
    ueHighlightTimer: null,
    liveVp: {
      open: true,
      expanded: false,
      mode: "preset",
      preset: "iso_overview",
      orbit: { target: [0, 0, 140], yaw_deg: 43, pitch_deg: -24, distance_cm: 1450 },
      forceLight: true,
      autoRefresh: true,
      inFlight: false,
      pendingQuality: null,
      pendingOpts: null,
      frameSeq: 0,
      initialFrameRequested: false,
      hdRefineTimer: null,
      dragThrottleAt: 0,
      lastElapsedMs: 0,
      lastSizeText: "",
      winDrag: null,
      winResize: null,
      orbitDrag: null,
      posLeft: null,
      posTop: null,
      ueFrameFresh: false,
      splitRatio: 56,
    },
    dockGroupSelection: {
      arch: "wall",
      object: "custom",
      marker: "light",
      annotate: "zone",
    },
    dockOpenGroup: "",
    ueDirty: false,
    vpFrameStale: false,
    rcOnline: true,
    pendingAutoExec: null,
    clearArmedTimer: null,
    autoExecAfterAiTimer: null,
    renderRafId: 0,
    cachedCanvasRect: null,
    cache3dKey: "",
    cache3dData: null,
    lastCursorText: "",
    fxBusyActive: false,
  };

  function setFxInteractiveBusy(active) {
    const want = Boolean(active);
    if (studio.fxBusyActive === want) return;
    studio.fxBusyActive = want;
    const eng = fx();
    if (eng && typeof eng.setBusy === "function") {
      eng.setBusy(want);
    }
  }

  function invalidateCanvasRectCache() {
    studio.cachedCanvasRect = null;
  }

  function getCachedCanvasRect(canvas, forceRefresh) {
    if (!canvas) return null;
    if (!forceRefresh && studio.cachedCanvasRect && studio.cachedCanvasRect.width >= 10 && studio.cachedCanvasRect.height >= 10) {
      return studio.cachedCanvasRect;
    }
    const rect = canvas.getBoundingClientRect();
    if (rect && rect.width >= 10 && rect.height >= 10) {
      studio.cachedCanvasRect = {
        left: rect.left,
        top: rect.top,
        width: rect.width,
        height: rect.height,
      };
      return studio.cachedCanvasRect;
    }
    return rect;
  }

  function invalidate3dCache() {
    studio.cache3dKey = "";
    studio.cache3dData = null;
  }

  function scheduleRenderCanvas() {
    if (studio.renderRafId) return;
    if (typeof window.requestAnimationFrame === "function") {
      studio.renderRafId = 1;
      const id = window.requestAnimationFrame(function () {
        studio.renderRafId = 0;
        renderCanvas();
      });
      if (studio.renderRafId && id) {
        studio.renderRafId = id;
      }
    } else {
      renderCanvas();
    }
  }

  function $(id) {
    return document.getElementById(id);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function deepClone(obj) {
    return JSON.parse(JSON.stringify(obj));
  }

  function finiteNumberOr(val, fallback) {
    if (val !== undefined && val !== null && val !== "" && typeof val !== "boolean") {
      const num = Number(val);
      if (Number.isFinite(num)) {
        return num;
      }
    }
    return fallback;
  }

  function bridge() {
    return window.UE5WorkbenchBridge || null;
  }

  function fx() {
    return window.UE5WorkbenchFX || null;
  }

  function notify(message, kind, action) {
    const br = bridge();
    if (br && typeof br.showToast === "function") {
      br.showToast(message, kind || "info", action || null);
    }
  }

  function cancelPendingAutoExec() {
    if (studio.autoExecAfterAiTimer) {
      window.clearTimeout(studio.autoExecAfterAiTimer);
      studio.autoExecAfterAiTimer = null;
    }
    studio.pendingAutoExec = null;
  }

  function canvasExecutionScope() {
    return JSON.stringify([studio.backendMode, studio.recipeId, studio.sketchRevision,
      studio.sketch.active_floor_id, getActiveParams()]);
  }

  function scheduleAiExec(scope, delay) {
    studio.autoExecAfterAiTimer = window.setTimeout(function () {
      studio.autoExecAfterAiTimer = null;
      if (studio.backendMode !== "ue5_live" || !studio.rcOnline || studio.interaction ||
          scope !== canvasExecutionScope()) return;
      if (studio.executing) studio.pendingAutoExec = scope;
      else executeRecipeToUe();
    }, delay);
  }

  function invalidateViewportRequests() {
    const vp = studio.liveVp;
    vp.frameSeq += 1;
    if (vp.ueFrameFresh) {
      vp.ueFrameFresh = false;
      const previous = $("ue-live-vp-img");
      if (previous) previous.classList.add("hidden");
      const empty = $("ue-live-vp-empty-level-banner");
      if (empty) empty.classList.add("hidden");
      updateLiveViewportStatusBar("本地 3D 预览", "connected");
    }
    vp.pendingQuality = null;
    vp.pendingOpts = null;
    if (vp.hdRefineTimer) window.clearTimeout(vp.hdRefineTimer);
    vp.hdRefineTimer = null;
  }

  function isViewportFrameStale() {
    // 仅当画板处于未同步状态且 3D 实景帧落后于最近一次本地编辑时，才屏蔽 UE5 实景帧并切回本地 3D 预览
    return Boolean(studio.ueDirty && studio.vpFrameStale);
  }

  function setUeDirty(dirty) {
    studio.ueDirty = Boolean(dirty);
    if (!studio.ueDirty) {
      studio.vpFrameStale = false;
    }
    const frameStale = isViewportFrameStale();
    const dirtyBanner = $("ue-live-vp-dirty-banner");
    const dirtyDot = $("top-sync-dirty-dot");
    const imgEl = $("ue-live-vp-img");
    if (dirtyBanner) {
      dirtyBanner.classList.toggle("hidden", !(studio.ueDirty && studio.backendMode === "ue5_live"));
      const bannerTxt = typeof dirtyBanner.querySelector === "function" ? dirtyBanner.querySelector("span") : null;
      if (bannerTxt) {
        bannerTxt.textContent = frameStale
          ? "草图已修改（60fps 本地实时预览）"
          : "UE5 已局部生成（未全量同步，自动回传已暂停）";
      }
    }
    if (dirtyDot) {
      dirtyDot.classList.toggle("hidden", !(studio.ueDirty && studio.backendMode === "ue5_live"));
    }
    if (frameStale && imgEl) {
      // 草图发生本地修改且尚未直出时立即隐藏旧 UE5 静态实景图，无延迟切回 60fps 本地实时 3D 预览，彻底杜绝松手“诈尸回滚”
      imgEl.classList.add("hidden");
    }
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
    try {
      data = await resp.json();
    } catch (_err) {
      data = { ok: false, error: "服务端返回了非 JSON 响应 (HTTP " + resp.status + ")" };
    }
    return { status: resp.status, ok: resp.ok, data: data };
  }

  async function copyTextSafe(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_err) {
        // 降级兼容 QtWebEngineView
      }
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (_err) {
      ok = false;
    }
    document.body.removeChild(ta);
    return ok;
  }

  function makeUid(prefix) {
    return prefix + "_" + Math.random().toString(36).slice(2, 8);
  }

  function getRecipeDef(recipeId) {
    const rid = recipeId || studio.recipeId;
    return (
      studio.recipes.find(function (r) {
        return r.id === rid;
      }) || null
    );
  }

  function getActiveParams() {
    if (!studio.paramsByRecipe[studio.recipeId]) {
      const def = getRecipeDef(studio.recipeId);
      const defs = def && def.defaults ? deepClone(def.defaults) : {};
      if (studio.recipeId === "sketch_blockout" && Object.keys(defs).length > 0) {
        defs.smart_custom_geometry = true;
        defs.use_geometry_script_walls = true;
        defs.use_geometry_script_slabs = true;
        defs.semantic_blockout_colors = true;
      }
      studio.paramsByRecipe[studio.recipeId] = defs;
    }
    return studio.paramsByRecipe[studio.recipeId];
  }

  function getMaxFloors() {
    return Math.max(1, Math.min(16, Number(studio.limits.max_floors || 8)));
  }

  function cleanSingleLine(raw, maxLen) {
    return String(raw || "")
      .replace(/[\r\n\t]+/g, " ")
      .trim()
      .slice(0, maxLen || 64);
  }

  function sanitizeHexColor(raw, fallback) {
    const s = String(raw || "").trim();
    return HEX_COLOR_RE.test(s) ? s : fallback || "#f59e0b";
  }

  function normalizeClientSketch(sk) {
    if (!sk || typeof sk !== "object") {
      return createEmptySketch("topdown_xy");
    }
    sk.version = 1;
    sk.mode = sk.mode === "elevation_xz" ? "elevation_xz" : "topdown_xy";
    sk.grid_cm = finiteNumberOr(sk.grid_cm, 100);
    sk.world_width_cm = finiteNumberOr(sk.world_width_cm, sk.mode === "elevation_xz" ? 2000 : 2400);
    sk.world_depth_cm = finiteNumberOr(sk.world_depth_cm, sk.mode === "elevation_xz" ? 1000 : 1800);
    sk.origin_cm = Array.isArray(sk.origin_cm) && sk.origin_cm.length >= 3 ? sk.origin_cm.slice(0, 3) : [0, 0, 0];
    sk.auto_stack_floors = sk.auto_stack_floors === undefined ? true : Boolean(sk.auto_stack_floors);
    sk.primitives = Array.isArray(sk.primitives) ? sk.primitives : [];
    sk.strokes = Array.isArray(sk.strokes) ? sk.strokes : [];
    sk.zones = Array.isArray(sk.zones) ? sk.zones : [];
    sk.labels = Array.isArray(sk.labels) ? sk.labels : [];

    const maxFloors = getMaxFloors();
    const rawFloors = Array.isArray(sk.floors) ? sk.floors : [];
    const seenIds = {};
    const normFloors = [];
    const defaultH = finiteNumberOr(
      studio.paramsByRecipe.sketch_blockout && studio.paramsByRecipe.sketch_blockout.default_wall_height_cm,
      360
    );

    rawFloors.forEach(function (fl, idx) {
      if (!fl || typeof fl !== "object" || normFloors.length >= maxFloors) return;
      let fid = String(fl.id || "").trim();
      if (!FLOOR_ID_RE.test(fid) || seenIds[fid]) {
        let seq = idx + 1;
        fid = "F" + seq;
        while (seenIds[fid]) {
          seq += 1;
          fid = "F" + seq;
        }
      }
      seenIds[fid] = true;
      const elev = Math.max(-20000, Math.min(20000, finiteNumberOr(fl.elevation_cm, idx * defaultH)));
      const h = Math.max(10, Math.min(5000, finiteNumberOr(fl.height_cm, defaultH)));
      const nm = cleanSingleLine(fl.name || fid, 32) || fid;
      normFloors.push({
        id: fid,
        name: nm,
        elevation_cm: Math.round(elev * 10) / 10,
        height_cm: Math.round(h * 10) / 10,
        visible: fl.visible === undefined ? true : Boolean(fl.visible),
        has_slab: fl.has_slab === undefined ? true : Boolean(fl.has_slab),
        _ord: idx,
      });
    });

    if (normFloors.length === 0) {
      normFloors.push(Object.assign(createDefaultFloor(defaultH), { _ord: 0 }));
    }
    normFloors.sort(function (a, b) {
      if (a.elevation_cm !== b.elevation_cm) return a.elevation_cm - b.elevation_cm;
      return a._ord - b._ord;
    });
    sk.floors = normFloors.map(function (fl) {
      return {
        id: fl.id,
        name: fl.name,
        elevation_cm: fl.elevation_cm,
        height_cm: fl.height_cm,
        visible: fl.visible,
        has_slab: fl.has_slab,
      };
    });

    const validIds = {};
    sk.floors.forEach(function (fl) {
      validIds[fl.id] = true;
    });
    const groundFloor =
      sk.floors.find(function (fl) {
        return Number(fl.elevation_cm || 0) >= 0;
      }) || sk.floors[0];
    const fallbackFid = groundFloor.id;
    if (!sk.active_floor_id || !validIds[sk.active_floor_id]) {
      sk.active_floor_id = fallbackFid;
    }

    const assignFloor = function (list) {
      list.forEach(function (item) {
        if (!item || typeof item !== "object") return;
        if (!item.floor_id || !validIds[item.floor_id]) {
          item.floor_id = fallbackFid;
        }
      });
    };
    assignFloor(sk.primitives);
    assignFloor(sk.strokes);
    assignFloor(sk.zones);
    assignFloor(sk.labels);
    return sk;
  }

  function getSortedFloors(sk) {
    const doc = sk || studio.sketch;
    if (!doc || !Array.isArray(doc.floors) || doc.floors.length === 0) {
      return [createDefaultFloor(360)];
    }
    return doc.floors.slice().sort(function (a, b) {
      return Number(a.elevation_cm || 0) - Number(b.elevation_cm || 0);
    });
  }

  function getFallbackFloorId(sk) {
    const floors = getSortedFloors(sk);
    const ground = floors.find(function (fl) {
      return Number(fl.elevation_cm || 0) >= 0;
    });
    return (ground || floors[0]).id;
  }

  function getActiveFloor(sk) {
    const doc = sk || studio.sketch;
    const floors = getSortedFloors(doc);
    return (
      floors.find(function (fl) {
        return fl.id === doc.active_floor_id;
      }) || floors[0]
    );
  }

  function getLowerAdjacentFloor(sk, floorId) {
    const floors = getSortedFloors(sk);
    const idx = floors.findIndex(function (fl) {
      return fl.id === floorId;
    });
    return idx > 0 ? floors[idx - 1] : null;
  }

  function belongsToFloor(item, floorId, fallbackId) {
    return String((item && item.floor_id) || fallbackId) === String(floorId);
  }

  function getFloorEntityCounts(sk, floorId) {
    const fb = getFallbackFloorId(sk);
    let primitives = 0;
    let custom = 0;
    (sk.primitives || []).forEach(function (p) {
      if (belongsToFloor(p, floorId, fb)) {
        primitives += 1;
        if (p.kind === "custom") custom += 1;
      }
    });
    const strokes = (sk.strokes || []).filter(function (s) {
      return belongsToFloor(s, floorId, fb);
    }).length;
    const zones = (sk.zones || []).filter(function (z) {
      return belongsToFloor(z, floorId, fb);
    }).length;
    const labels = (sk.labels || []).filter(function (lb) {
      return belongsToFloor(lb, floorId, fb);
    }).length;
    return {
      primitives: primitives,
      custom: custom,
      strokes: strokes,
      zones: zones,
      labels: labels,
      total: primitives + strokes + zones + labels,
    };
  }

  function filterSketchByFloor(sk, floorId) {
    const fb = getFallbackFloorId(sk);
    return {
      version: sk.version,
      mode: sk.mode,
      grid_cm: sk.grid_cm,
      world_width_cm: sk.world_width_cm,
      world_depth_cm: sk.world_depth_cm,
      origin_cm: sk.origin_cm,
      active_floor_id: floorId,
      auto_stack_floors: sk.auto_stack_floors,
      floors: sk.floors,
      primitives: (sk.primitives || []).filter(function (p) {
        return belongsToFloor(p, floorId, fb);
      }),
      strokes: (sk.strokes || []).filter(function (s) {
        return belongsToFloor(s, floorId, fb);
      }),
      zones: (sk.zones || []).filter(function (z) {
        return belongsToFloor(z, floorId, fb);
      }),
      labels: (sk.labels || []).filter(function (lb) {
        return belongsToFloor(lb, floorId, fb);
      }),
    };
  }

  function recomputeStackedElevations(sk, anchorFloorId) {
    if (!sk || !sk.auto_stack_floors || !Array.isArray(sk.floors) || sk.floors.length < 2) {
      return;
    }
    sk.floors.sort(function (a, b) {
      return Number(a.elevation_cm || 0) - Number(b.elevation_cm || 0);
    });
    const idx = sk.floors.findIndex(function (fl) {
      return fl.id === anchorFloorId;
    });
    const startIdx = idx >= 0 ? idx : 0;
    const anchor = sk.floors[startIdx];
    const isBasement = anchor && (String(anchor.id || "").toUpperCase().indexOf("B") === 0 || Number(anchor.elevation_cm || 0) < 0);
    if (isBasement) {
      // 修改地下室层高时严格以首层地面 Z=0 为锚点向下顺延负标高，绝不把 F1 推出 Z=0 地面基准
      const groundIdx = sk.floors.findIndex(function (fl) {
        return String(fl.id || "").toUpperCase().indexOf("B") !== 0 && Number(fl.elevation_cm || 0) >= 0;
      });
      const baseRefIdx = groundIdx >= 0 ? groundIdx : sk.floors.length;
      let ceilingZ = groundIdx >= 0 ? Number(sk.floors[groundIdx].elevation_cm || 0) : 0;
      for (let i = baseRefIdx - 1; i >= 0; i -= 1) {
        const nextElev = Math.max(-20000, Math.min(20000, ceilingZ - Number(sk.floors[i].height_cm || 320)));
        sk.floors[i].elevation_cm = Math.round(nextElev * 10) / 10;
        ceilingZ = sk.floors[i].elevation_cm;
      }
      return;
    }
    for (let i = startIdx + 1; i < sk.floors.length; i += 1) {
      const prev = sk.floors[i - 1];
      const nextElev = Math.max(-20000, Math.min(20000, Number(prev.elevation_cm) + Number(prev.height_cm)));
      sk.floors[i].elevation_cm = Math.round(nextElev * 10) / 10;
    }
  }

  function hideFloorDeleteConfirm() {
    studio.pendingDeleteFloorId = "";
    const bar = $("studio-floor-confirm-bar");
    if (bar) {
      bar.replaceChildren();
      bar.classList.add("hidden");
    }
  }

  function renderFloorBar() {
    const sk = studio.sketch;
    normalizeClientSketch(sk);
    const floors = getSortedFloors(sk);
    const active = getActiveFloor(sk);
    const lower = getLowerAdjacentFloor(sk, active.id);
    const isElev = sk.mode === "elevation_xz";
    const maxFloors = getMaxFloors();

    const tabs = $("studio-floor-tabs");
    if (tabs) {
      tabs.replaceChildren();
      floors.forEach(function (fl) {
        const cnt = getFloorEntityCounts(sk, fl.id);
        const btn = el("button", "studio-floor-tab" + (fl.id === active.id ? " active" : ""));
        btn.type = "button";
        btn.dataset.floorId = fl.id;
        btn.setAttribute("role", "tab");
        btn.setAttribute("aria-selected", String(fl.id === active.id));
        const zEnd = Math.round(fl.elevation_cm + fl.height_cm);
        btn.title =
          fl.name +
          " (" +
          fl.id +
          ") · UE_Z " +
          Math.round(fl.elevation_cm) +
          "–" +
          zEnd +
          " cm · 层高 " +
          Math.round(fl.height_cm) +
          " cm · 元素 " +
          cnt.total;

        btn.appendChild(el("span", "", fl.id));
        btn.appendChild(el("span", "studio-floor-tab-meta", "Z" + Math.round(fl.elevation_cm)));
        if (cnt.custom > 0) {
          const dot = el("span", "studio-floor-tab-dot");
          dot.title = "含 " + cnt.custom + " 个自定义语义元素";
          btn.appendChild(dot);
        }
        btn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          switchActiveFloor(fl.id);
        });
        tabs.appendChild(btn);
      });
    }

    const addBtn = $("btn-studio-floor-add");
    if (addBtn) addBtn.disabled = floors.length >= maxFloors;
    const addBBtn = $("btn-studio-floor-add-b");
    if (addBBtn) addBBtn.disabled = floors.length >= maxFloors;
    const delBtn = $("btn-studio-floor-del");
    if (delBtn) delBtn.disabled = floors.length <= 1;

    const hInp = $("studio-floor-height");
    if (hInp) hInp.value = String(Math.round(active.height_cm));
    const eInp = $("studio-floor-elev");
    if (eInp) eInp.value = String(Math.round(active.elevation_cm));
    const autoChk = $("studio-floor-autostack");
    if (autoChk) autoChk.checked = Boolean(sk.auto_stack_floors);
    const slabChk = $("studio-floor-slab");
    if (slabChk) slabChk.checked = Boolean(active.has_slab);
    const onionChk = $("studio-onion-toggle");
    if (onionChk) {
      onionChk.checked = Boolean(studio.onionSkinEnabled);
      onionChk.disabled = isElev || !lower;
    }
    const copyBtn = $("btn-studio-copy-lower");
    if (copyBtn) {
      copyBtn.disabled = isElev || !lower;
      copyBtn.textContent = lower ? "复制 " + lower.id + " 墙/柱" : "复制下层墙/柱";
    }
  }

  function switchActiveFloor(floorId) {
    cancelPendingPolyClick();
    const sk = studio.sketch;
    normalizeClientSketch(sk);
    const found = sk.floors.find(function (fl) {
      return fl.id === floorId;
    });
    if (!found || sk.active_floor_id === found.id) {
      return;
    }
    hideFloorDeleteConfirm();
    sk.active_floor_id = found.id;
    studio.selectedItem = null;
    renderFloorBar();
    renderSelectionBar();
    updateExecuteMeta();
    updateCursorStatus();
    renderCanvas();
    scheduleCompile();
  }

  function addFloor(isBasement) {
    const sk = studio.sketch;
    normalizeClientSketch(sk);
    const maxFloors = getMaxFloors();
    if (sk.floors.length >= maxFloors) {
      notify("楼层数量已达上限（最多 " + maxFloors + " 层）。", "info");
      return;
    }
    const used = {};
    sk.floors.forEach(function (fl) {
      used[fl.id] = true;
    });
    const sorted = getSortedFloors(sk);
    let newFloor = null;
    if (isBasement) {
      let n = 1;
      while (used["B" + n]) n += 1;
      const lowest = sorted[0];
      const bh = 320;
      const elev = Math.max(-20000, Math.round((Number(lowest.elevation_cm) - bh) * 10) / 10);
      newFloor = {
        id: "B" + n,
        name: "B" + n + " · 地下" + n + "层",
        elevation_cm: elev,
        height_cm: bh,
        visible: true,
        has_slab: true,
      };
    } else {
      let n = 2;
      while (used["F" + n]) n += 1;
      const top = sorted[sorted.length - 1];
      const nh = Math.max(100, Math.min(5000, Number(top.height_cm || 340)));
      const elev = Math.min(20000, Math.round((Number(top.elevation_cm) + Number(top.height_cm || 360)) * 10) / 10);
      newFloor = {
        id: "F" + n,
        name: n + "F · " + n + "层",
        elevation_cm: elev,
        height_cm: nh,
        visible: true,
        has_slab: true,
      };
    }
    hideFloorDeleteConfirm();
    pushUndoSnapshot();
    sk.floors.push(newFloor);
    sk.active_floor_id = newFloor.id;
    normalizeClientSketch(sk);
    studio.selectedItem = null;
    renderFloorBar();
    renderSelectionBar();
    updateExecuteMeta();
    if (sk.mode === "elevation_xz") {
      fitViewportToSketch();
    }
    markSketchChanged(false);
    notify(
      "已新增楼层「" + newFloor.name + "」（Z=" + newFloor.elevation_cm + " cm，层高 " + newFloor.height_cm + " cm）。",
      "success"
    );
  }

  function executeDeleteFloor(floorId) {
    const sk = studio.sketch;
    normalizeClientSketch(sk);
    if (sk.floors.length <= 1) {
      notify("至少需要保留 1 个楼层。", "info");
      return;
    }
    const target = sk.floors.find(function (fl) {
      return fl.id === floorId;
    });
    if (!target) return;

    pushUndoSnapshot();
    const sorted = getSortedFloors(sk);
    const oldIdx = sorted.findIndex(function (fl) {
      return fl.id === floorId;
    });
    const fb = getFallbackFloorId(sk);
    sk.primitives = sk.primitives.filter(function (p) {
      return !belongsToFloor(p, floorId, fb);
    });
    sk.strokes = sk.strokes.filter(function (s) {
      return !belongsToFloor(s, floorId, fb);
    });
    sk.zones = sk.zones.filter(function (z) {
      return !belongsToFloor(z, floorId, fb);
    });
    sk.labels = sk.labels.filter(function (lb) {
      return !belongsToFloor(lb, floorId, fb);
    });
    sk.floors = sk.floors.filter(function (fl) {
      return fl.id !== floorId;
    });
    if (sk.auto_stack_floors && sk.floors.length >= 2) {
      const groundIdx = sk.floors.findIndex(function (fl) {
        return Number(fl.elevation_cm || 0) >= 0;
      });
      if (groundIdx >= 0) {
        recomputeStackedElevations(sk, sk.floors[groundIdx].id);
      } else {
        recomputeStackedElevations(sk, sk.floors[0].id);
      }
    }
    const nextIdx = Math.max(0, Math.min(sk.floors.length - 1, oldIdx - 1));
    sk.active_floor_id = sk.floors[nextIdx].id;
    normalizeClientSketch(sk);
    studio.selectedItem = null;
    hideFloorDeleteConfirm();
    renderFloorBar();
    renderSelectionBar();
    updateExecuteMeta();
    markSketchChanged(false);
    notify("已删除楼层「" + target.name + "」（可用 Ctrl+Z 撤销）。", "info");
  }

  function requestDeleteActiveFloor() {
    const sk = studio.sketch;
    normalizeClientSketch(sk);
    if (sk.floors.length <= 1) {
      notify("至少需要保留 1 个楼层。", "info");
      return;
    }
    const active = getActiveFloor(sk);
    const cnt = getFloorEntityCounts(sk, active.id);
    if (cnt.total === 0) {
      executeDeleteFloor(active.id);
      return;
    }
    const bar = $("studio-floor-confirm-bar");
    if (!bar) {
      executeDeleteFloor(active.id);
      return;
    }
    studio.pendingDeleteFloorId = active.id;
    bar.replaceChildren();
    bar.classList.remove("hidden");
    bar.appendChild(
      el("span", "studio-inline-title", "确认删除楼层「" + active.name + "」及其 " + cnt.total + " 个画板元素？")
    );
    const yesBtn = el("button", "btn btn-danger-confirm btn-xs", "确认删除");
    yesBtn.type = "button";
    yesBtn.addEventListener("click", function () {
      executeDeleteFloor(active.id);
    });
    const noBtn = el("button", "btn btn-ghost btn-xs", "取消");
    noBtn.type = "button";
    noBtn.addEventListener("click", hideFloorDeleteConfirm);
    bar.appendChild(yesBtn);
    bar.appendChild(noBtn);
  }

  function copyLowerFloorStructure() {
    const sk = studio.sketch;
    normalizeClientSketch(sk);
    if (sk.mode === "elevation_xz") {
      notify("立面 XZ 模式下无需跨层复制平面墙/柱。", "info");
      return;
    }
    const active = getActiveFloor(sk);
    const lower = getLowerAdjacentFloor(sk, active.id);
    if (!lower) {
      notify("当前已是最低楼层，没有相邻下层可复制。", "info");
      return;
    }
    const fb = getFallbackFloorId(sk);
    const candidates = (sk.primitives || []).filter(function (p) {
      return belongsToFloor(p, lower.id, fb) && (p.kind === "wall" || p.kind === "pillar");
    });
    if (candidates.length === 0) {
      notify("相邻下层「" + lower.name + "」暂无墙体或柱子可复制。", "info");
      return;
    }
    // 已复制的来源即使在目标层移动过也保留手改。旧草稿按几何位置防重。
    const near = (x, y, u, v) => Math.hypot(x - u, y - v) <= 0.1; // 单位 cm
    function sameFootprint(a, b) {
      if (a.kind !== b.kind) return false;
      if (a.kind === "pillar") return near(a.x, a.y, b.x, b.y);
      return (near(a.x1, a.y1, b.x1, b.y1) && near(a.x2, a.y2, b.x2, b.y2)) ||
        (near(a.x1, a.y1, b.x2, b.y2) && near(a.x2, a.y2, b.x1, b.y1));
    }
    const known = new Set();
    const occupied = sk.primitives.filter(function (p) {
      if (!belongsToFloor(p, active.id, fb) || !["wall", "pillar"].includes(p.kind)) return false;
      if (p.copied_from) known.add(p.copied_from);
      return true;
    });
    const sourceItems = candidates.filter(function (p) {
      if (known.has(p.id) || occupied.some(other => sameFootprint(p, other))) return false;
      occupied.push(p);
      return true;
    });
    const skipped = candidates.length - sourceItems.length;
    if (!sourceItems.length) {
      notify("本层已有这些墙柱，已跳过 " + skipped + " 项。", "info");
      return;
    }
    const maxPrims = Number(studio.limits.max_primitives || 160);
    if (sk.primitives.length + sourceItems.length > maxPrims) {
      notify(
        "复制后图元总数将超过上限 " + maxPrims + "（当前 " + sk.primitives.length + " + " + sourceItems.length + "）。",
        "error"
      );
      return;
    }
    pushUndoSnapshot();
    sourceItems.forEach(function (src) {
      const copy = deepClone(src);
      copy.id = makeUid(src.kind === "wall" ? "w" : "pi");
      copy.floor_id = active.id;
      copy.copied_from = src.id;
      copy.height_cm = Number(active.height_cm || copy.height_cm || 360);
      sk.primitives.push(copy);
    });
    renderFloorBar();
    markSketchChanged(false);
    notify(
      "已从 " + lower.id + " 复制 " + sourceItems.length + " 个墙体/柱子到 " + active.id + "，跳过重复 " + skipped + " 项。",
      "success"
    );
  }

  function rememberCustomName(name) {
    const clean = cleanSingleLine(name, 64);
    if (!clean) return;
    const next = [clean].concat(
      studio.recentCustomNames.filter(function (x) {
        return x !== clean;
      })
    );
    studio.recentCustomNames = next.slice(0, MAX_RECENT_CUSTOM);
    saveRecentCustomNames(studio.recentCustomNames);
    renderCustomBar();
  }

  function simplifyPoints2D(points, tolCm, maxPts) {
    if (!Array.isArray(points) || points.length <= 2) {
      return Array.isArray(points) ? points.map(function (p) { return [Math.round(p[0] * 10) / 10, Math.round(p[1] * 10) / 10]; }) : [];
    }
    const eps = Math.max(4, Number(tolCm || 12));
    const rdpIdx = function (pts, start, end, e) {
      if (end - start <= 1) return [start, end];
      const p1 = pts[start];
      const p2 = pts[end];
      const dx = p2[0] - p1[0];
      const dy = p2[1] - p1[1];
      const seg = Math.hypot(dx, dy);
      let bestD = -1;
      let bestI = start;
      for (let i = start + 1; i < end; i += 1) {
        const p = pts[i];
        const d = seg < 1e-6 ? Math.hypot(p[0] - p1[0], p[1] - p1[1]) : Math.abs((p[0] - p1[0]) * -dy + (p[1] - p1[1]) * dx) / seg;
        if (d > bestD) {
          bestD = d;
          bestI = i;
        }
      }
      if (bestD > e) {
        const left = rdpIdx(pts, start, bestI, e);
        const right = rdpIdx(pts, bestI, end, e);
        return left.slice(0, -1).concat(right);
      }
      return [start, end];
    };
    let idxs = rdpIdx(points, 0, points.length - 1, eps);
    let out = idxs.map(function (i) { return [Math.round(points[i][0] * 10) / 10, Math.round(points[i][1] * 10) / 10]; });
    const limit = Math.max(4, Number(maxPts || 48));
    if (out.length > limit) {
      const step = (out.length - 1) / (limit - 1);
      const sampled = [];
      for (let k = 0; k < limit - 1; k += 1) {
        sampled.push(out[Math.round(k * step)]);
      }
      sampled.push(out[out.length - 1]);
      out = sampled;
    }
    return out;
  }

  function pointInPolygon2D(wx, wy, pts) {
    if (!Array.isArray(pts) || pts.length < 3) return false;
    let inside = false;
    for (let i = 0, j = pts.length - 1; i < pts.length; j = i, i += 1) {
      const xi = pts[i][0], yi = pts[i][1];
      const xj = pts[j][0], yj = pts[j][1];
      const intersect = ((yi > wy) !== (yj > wy)) && (wx < ((xj - xi) * (wy - yi)) / ((yj - yi) || 1e-9) + xi);
      if (intersect) inside = !inside;
    }
    return inside;
  }

  function computePointsBounds(pts) {
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (let i = 0; i < pts.length; i += 1) {
      const x = Number(pts[i][0]), y = Number(pts[i][1]);
      if (x < minX) minX = x;
      if (x > maxX) maxX = x;
      if (y < minY) minY = y;
      if (y > maxY) maxY = y;
    }
    if (!Number.isFinite(minX)) {
      return { minX: 0, maxX: 0, minY: 0, maxY: 0, cx: 0, cy: 0, widthCm: 120, depthCm: 60 };
    }
    return {
      minX: minX,
      maxX: maxX,
      minY: minY,
      maxY: maxY,
      cx: Math.round(((minX + maxX) * 0.5) * 10) / 10,
      cy: Math.round(((minY + maxY) * 0.5) * 10) / 10,
      widthCm: Math.max(20, Math.round((maxX - minX) * 10) / 10),
      depthCm: Math.max(20, Math.round((maxY - minY) * 10) / 10),
    };
  }

  function cancelPendingPolyClick() {
    if (studio.interaction && studio.interaction.type === "draw_poly_click") {
      studio.interaction = null;
      setFxInteractiveBusy(false);
      scheduleRenderCanvas();
    }
  }

  /**
   * 将当前语义标签（或选中图元的语义属性）持久化保存到后端自定义标签库。
   * 后端接口不可用时自动降级到本地 localStorage，确保画图体验不断流。
   */
  async function saveCurrentCustomTag(overrideSpec) {
    const isCover = studio.activeTool === "cover";
    const inp = $("studio-custom-name-input");
    const rawName = overrideSpec && overrideSpec.name !== undefined
      ? overrideSpec.name
      : (inp ? inp.value : (isCover ? studio.coverName : studio.customName));
    const cleanName = cleanSingleLine(rawName, 64);
    if (!cleanName) {
      notify("请先输入语义标签名称再点击保存。", "info");
      if (inp) inp.focus();
      return;
    }
    const payload = {
      name: cleanName,
      color_hex: sanitizeHexColor(
        overrideSpec && overrideSpec.color_hex ? overrideSpec.color_hex : (isCover ? studio.coverColor : studio.customColor),
        isCover ? "#10b981" : "#f59e0b"
      ),
      default_height_cm: Math.max(
        10,
        Math.min(5000, finiteNumberOr(overrideSpec && overrideSpec.default_height_cm, studio.drawHeightCm || (isCover ? 115 : 120)))
      ),
      default_note: cleanSingleLine(
        overrideSpec && overrideSpec.default_note !== undefined ? overrideSpec.default_note : studio.customNote,
        240
      ),
      default_link_vertical: Boolean(
        overrideSpec && overrideSpec.default_link_vertical !== undefined
          ? overrideSpec.default_link_vertical
          : studio.customLinkVertical
      ),
      default_shape_mode: (overrideSpec && overrideSpec.default_shape_mode) ||
        (studio.shapeDrawMode === "circle" ? "circle" : "rect"),
    };
    const res = await apiJson("/api/workbench/studio/tags", {
      method: "POST",
      body: payload,
    });
    if (res.ok && res.data && res.data.ok && Array.isArray(res.data.custom_tags)) {
      studio.savedCustomTags = res.data.custom_tags;
      saveSavedTagsLocal(studio.savedCustomTags);
      renderCustomBar();
      notify("已保存自定义标签「" + cleanName + "」到标签库，随时一键复用。", "success");
      return;
    }
    // 兜底：接口异常时降级写入本地缓存，避免丢失用户标签
    const fallbackId = "tag_local_" + Math.random().toString(36).slice(2, 10);
    const nextList = studio.savedCustomTags.filter(function (t) {
      return String(t.name || "").trim().toLowerCase() !== cleanName.toLowerCase();
    });
    nextList.unshift(Object.assign({ id: fallbackId }, payload));
    studio.savedCustomTags = nextList.slice(0, MAX_SAVED_CUSTOM_TAGS);
    saveSavedTagsLocal(studio.savedCustomTags);
    renderCustomBar();
    notify("已在本地缓存保存标签「" + cleanName + "」。", "info");
  }

  /**
   * 从自定义标签库中删除指定标签（同步通知后端并更新本地缓存）。
   */
  async function deleteSavedCustomTag(tagId, tagName) {
    if (!tagId) return;
    if (!String(tagId).startsWith("tag_local_")) {
      const res = await apiJson(`/api/workbench/studio/tags/${encodeURIComponent(tagId)}`, {
        method: "DELETE",
      });
      if (res.ok && res.data && res.data.ok && Array.isArray(res.data.custom_tags)) {
        studio.savedCustomTags = res.data.custom_tags;
        saveSavedTagsLocal(studio.savedCustomTags);
        renderCustomBar();
        notify("已删除自定义标签「" + (tagName || tagId) + "」。", "info");
        return;
      }
    }
    studio.savedCustomTags = studio.savedCustomTags.filter(function (t) {
      return t.id !== tagId;
    });
    saveSavedTagsLocal(studio.savedCustomTags);
    renderCustomBar();
    notify("已移除标签「" + (tagName || tagId) + "」。", "info");
  }

  function renderCustomBar() {
    const bar = $("studio-custom-bar");
    if (!bar) return;
    const isCover = studio.activeTool === "cover";
    const isCustom = studio.activeTool === "custom";
    const show = isCover || isCustom;
    bar.classList.toggle("hidden", !show);
    if (!show) return;

    const badge = $("studio-custom-bar-badge");
    if (badge) {
      badge.textContent = isCover ? "自由绘制掩体" : "★ 语义自由体块";
    }
    document.querySelectorAll("[data-shape-draw]").forEach(function (btn) {
      btn.classList.toggle("active", btn.dataset.shapeDraw === studio.shapeDrawMode);
    });

    const inp = $("studio-custom-name-input");
    const activeName = isCover ? studio.coverName : studio.customName;
    if (inp) {
      inp.placeholder = isCover
        ? "输入掩体语义标签（同名相连自动融合）..."
        : "输入语义标签（如：重型炮台、楼梯），同名相连块自动融合...";
      if (inp.value !== activeName) {
        inp.value = activeName;
      }
    }
    const hInp = $("studio-shape-height-input");
    if (hInp && Number(hInp.value) !== Number(studio.drawHeightCm)) {
      hInp.value = String(studio.drawHeightCm);
    }
    const tInp = $("studio-shape-thick-input");
    if (tInp && Number(tInp.value) !== Number(studio.drawThicknessCm)) {
      tInp.value = String(studio.drawThicknessCm);
    }
    const col = $("studio-custom-color-input");
    if (col) {
      col.value = sanitizeHexColor(isCover ? studio.coverColor : studio.customColor, isCover ? "#10b981" : "#f59e0b");
    }

    const chips = $("studio-custom-recent-chips");
    if (!chips) return;
    chips.replaceChildren();
    const savedList = Array.isArray(studio.savedCustomTags) ? studio.savedCustomTags : [];
    if (savedList.length === 0) {
      chips.appendChild(el("span", "studio-tag-empty-hint", "自定义标签库为空：输入名称后点「+ 保存标签」即可沉淀复用"));
      return;
    }
    savedList.forEach(function (tagObj) {
      const nm = String(tagObj.name || "").trim();
      if (!nm) return;
      const isAct = activeName === nm;
      const chipWrap = el("span", "studio-saved-tag-chip" + (isAct ? " active" : ""));

      const pickBtn = el("button", "studio-saved-tag-pick");
      pickBtn.type = "button";
      pickBtn.title = "点击一键启用标签「" + nm + "」（默认高 " + Math.round(Number(tagObj.default_height_cm || 120)) + " cm）";
      const dot = el("span", "studio-tag-dot");
      dot.style.background = sanitizeHexColor(tagObj.color_hex, "#f59e0b");
      pickBtn.appendChild(dot);
      pickBtn.appendChild(el("span", "", nm));
      const metaText = "H" + Math.round(Number(tagObj.default_height_cm || 120)) + (tagObj.default_link_vertical ? " ⇅" : "");
      pickBtn.appendChild(el("span", "studio-tag-meta", metaText));
      pickBtn.addEventListener("click", function () {
        const tagCol = sanitizeHexColor(tagObj.color_hex, isCover ? "#10b981" : "#f59e0b");
        if (isCover) {
          studio.coverName = nm;
          studio.coverColor = tagCol;
        } else {
          studio.customName = nm;
          studio.customColor = tagCol;
        }
        studio.customNote = String(tagObj.default_note || "");
        studio.customLinkVertical = Boolean(tagObj.default_link_vertical);
        if (Number.isFinite(Number(tagObj.default_height_cm)) && Number(tagObj.default_height_cm) >= 10) {
          studio.drawHeightCm = Number(tagObj.default_height_cm);
        }
        if (tagObj.default_shape_mode === "circle") {
          studio.shapeDrawMode = "circle";
        }
        if (inp) inp.value = nm;
        renderCustomBar();
      });
      chipWrap.appendChild(pickBtn);

      const delBtn = el("button", "studio-tag-del", "×");
      delBtn.type = "button";
      delBtn.title = "从标签库删除「" + nm + "」";
      delBtn.setAttribute("aria-label", "删除自定义标签 " + nm);
      delBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        deleteSavedCustomTag(tagObj.id, nm);
      });
      chipWrap.appendChild(delBtn);

      chips.appendChild(chipWrap);
    });
  }

  /* =========================================================
     0.8 同层语义自动融合引擎 + 开源 2D 绘图手感算法库
     （算法口径与后端 semantic_fusion.py 100% 同步）
  ========================================================= */

  /**
   * 算法 1：Shift 角度步进约束（参考 Excalidraw / LibreCAD 正交锁）。
   * 按住 Shift 绘制墙体或折线时，将向量方向自动对齐到最近的 15° / 45° / 90° 倍数。
   */
  function constrainAngleShift(x1, y1, x2, y2, stepDeg) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const len = Math.hypot(dx, dy);
    if (len < 1e-3) return { x: x2, y: y2, angleDeg: 0 };
    const step = Number(stepDeg || 15);
    const rawDeg = (Math.atan2(dy, dx) * 180) / Math.PI;
    const snappedDeg = Math.round(rawDeg / step) * step;
    const rad = (snappedDeg * Math.PI) / 180;
    return {
      x: Math.round((x1 + Math.cos(rad) * len) * 10) / 10,
      y: Math.round((y1 + Math.sin(rad) * len) * 10) / 10,
      angleDeg: snappedDeg,
    };
  }

  /**
   * 算法 2：Shift 正方形 / 正圆等比约束。
   * 拖拽矩形或圆形时按住 Shift，以较大拖动边长同步宽高并保持象限方向不变。
   */
  function constrainSquareShift(x1, y1, x2, y2) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const side = Math.max(Math.abs(dx), Math.abs(dy));
    return {
      x: x1 + (dx >= 0 ? side : -side),
      y: y1 + (dy >= 0 ? side : -side),
    };
  }

  /**
   * 算法 3：二次贝塞尔中点光滑路径渲染（参考 Excalidraw / tldraw 手绘顺滑算法）。
   * 将相邻采样点的中点作为贝塞尔端点、原始采样点作为控制点，消除折线生硬棱角。
   */
  function traceSmoothPath2D(ctx, screenPts, closed) {
    if (!Array.isArray(screenPts) || screenPts.length === 0) return;
    ctx.beginPath();
    if (screenPts.length <= 2) {
      ctx.moveTo(screenPts[0].sx, screenPts[0].sy);
      for (let i = 1; i < screenPts.length; i += 1) {
        ctx.lineTo(screenPts[i].sx, screenPts[i].sy);
      }
      if (closed && screenPts.length >= 3) ctx.closePath();
      return;
    }
    if (closed) {
      const startMx = (screenPts[screenPts.length - 1].sx + screenPts[0].sx) * 0.5;
      const startMy = (screenPts[screenPts.length - 1].sy + screenPts[0].sy) * 0.5;
      ctx.moveTo(startMx, startMy);
      for (let i = 0; i < screenPts.length; i += 1) {
        const curr = screenPts[i];
        const next = screenPts[(i + 1) % screenPts.length];
        const mx = (curr.sx + next.sx) * 0.5;
        const my = (curr.sy + next.sy) * 0.5;
        ctx.quadraticCurveTo(curr.sx, curr.sy, mx, my);
      }
      ctx.closePath();
      return;
    }
    ctx.moveTo(screenPts[0].sx, screenPts[0].sy);
    for (let i = 1; i < screenPts.length - 1; i += 1) {
      const curr = screenPts[i];
      const next = screenPts[i + 1];
      const mx = (curr.sx + next.sx) * 0.5;
      const my = (curr.sy + next.sy) * 0.5;
      ctx.quadraticCurveTo(curr.sx, curr.sy, mx, my);
    }
    const tail = screenPts[screenPts.length - 1];
    ctx.lineTo(tail.sx, tail.sy);
  }

  /**
   * 实时光标尺寸/角度 HUD 胶囊（绘制、缩放、旋转时贴随指针反馈精确数值）。
   */
  function drawLiveDimensionHud(ctx, sx, sy, text, pal) {
    if (!text) return;
    ctx.save();
    ctx.font = "bold 10.5px Consolas, 'Microsoft YaHei UI', monospace";
    const tw = ctx.measureText(text).width;
    const pw = tw + 14;
    const ph = 20;
    const bx = Math.max(8, Math.min((studio.viewport.width || 640) - pw - 8, sx + 14));
    const by = Math.max(8, sy - ph - 10);
    ctx.fillStyle = pal.isLight ? "rgba(15, 23, 42, 0.9)" : "rgba(6, 12, 26, 0.92)";
    ctx.strokeStyle = "#22d3ee";
    ctx.lineWidth = 1.1;
    roundRectPath(ctx, bx, by, pw, ph, 5);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = "#e0f2fe";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(text, bx + 7, by + ph * 0.5);
    ctx.restore();
  }

  function newEntityUid() {
    if (window.crypto && window.crypto.randomUUID) return window.crypto.randomUUID();
    const bytes = new Uint8Array(16);
    if (window.crypto && window.crypto.getRandomValues) window.crypto.getRandomValues(bytes);
    else for (let i = 0; i < 16; i += 1) bytes[i] = Math.floor(Math.random() * 256);
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    return Array.from(bytes, (b, i) =>
      ([4, 6, 8, 10].includes(i) ? "-" : "") + b.toString(16).padStart(2, "0")).join("");
  }

  // 仅提交编辑时变更身份。展示名可重排，拆分时主块保留原 UID。
  function reconcileEntityUids(sk) {
    const byId = new Map(sk.primitives.map(p => [p.id, p]));
    const reserved = new Set(sk.primitives.filter(p => p.entity_primary).map(p => p.entity_uid));
    const used = new Set();
    const valid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
    computeClientSemanticClusters(sk, null, true).clusters.forEach(function (group) {
      const members = group.memberIds.map(id => byId.get(id));
      const eligible = p => valid.test(p.entity_uid) && !used.has(p.entity_uid) &&
        (p.entity_primary || !reserved.has(p.entity_uid));
      const prior = members.find(p => p.entity_primary && eligible(p)) || members.find(eligible);
      const uid = prior ? prior.entity_uid : newEntityUid();
      used.add(uid);
      members.forEach(function (p) {
        p.entity_uid = uid;
        p.entity_primary = p === (prior || members[0]);
      });
    });
  }

  // 语义融合使用与后端一致的圆、旋转矩形、多边形与折线足迹。
  function getClientSemanticFootprint(prim) {
    const sm = String(prim.shape_mode || "rect").toLowerCase();
    if ((sm === "polygon" || sm === "polyline") && Array.isArray(prim.points) && prim.points.length >= 2) {
      const b = computePointsBounds(prim.points);
      const pad = sm === "polyline" ? Math.max(15, Number(prim.thickness_cm || 50)) * 0.5 : 0;
      return {
        minX: b.minX - pad,
        maxX: b.maxX + pad,
        minY: b.minY - pad,
        maxY: b.maxY + pad,
        cx: b.cx,
        cy: b.cy,
        shapeKind: sm,
        points: prim.points,
        halfThick: pad,
      };
    }
    const cx = Number(prim.x || 0);
    const cy = Number(prim.y || 0);
    const circle = sm === "circle";
    const hw = circle ? Math.max(15, Number(prim.width_cm || (prim.radius_cm || 90) * 2) / 2)
      : Math.max(10, Number(prim.width_cm || 160) / 2);
    const hd = circle ? Math.max(15, Number(prim.depth_cm || hw * 2) / 2)
      : Math.max(10, Number(prim.depth_cm || 100) / 2);
    const rad = (Number(prim.angle_deg || 0) * Math.PI) / 180;
    const c = Math.cos(rad);
    const s = Math.sin(rad);
    const local = circle ? Array.from({length: 16}, (_, i) =>
      [hw * Math.cos(i * Math.PI / 8), hd * Math.sin(i * Math.PI / 8)])
      : [[-hw, -hd], [hw, -hd], [hw, hd], [-hw, hd]];
    const corners = local.map(([x, y]) => [cx + x * c - y * s, cy + x * s + y * c]);
    const b = computePointsBounds(corners);
    return {
      minX: b.minX,
      maxX: b.maxX,
      minY: b.minY,
      maxY: b.maxY,
      cx: cx,
      cy: cy,
      rx: hw,
      ry: hd,
      shapeKind: sm === "circle" ? "circle" : "rect",
      points: corners,
      halfThick: 0,
    };
  }

  /**
   * 客户端并查集（Union-Find）同层语义融合算法：
   * - 同楼层 + 同语义名称 + 未勾选 no_merge + Z 区间接触 + 2D 足迹距离 <= 15 cm 自动归为一簇；
   * - 同步检测玩家主动开启 link_vertical 开关的上下相邻楼层同名重叠实体。
   */
  function computeClientSemanticClusters(sk, targetFloorId, forIdentity) {
    const emptyRes = { clusters: [], primToCluster: {} };
    if (!sk || !Array.isArray(sk.primitives) || (!forIdentity && sk.mode === "elevation_xz")) {
      return emptyRes;
    }
    const fbFid = getFallbackFloorId(sk);
    const sortedFloors = getSortedFloors(sk);
    const floorRank = {};
    sortedFloors.forEach(function (fl, idx) {
      floorRank[fl.id] = idx;
    });

    const buckets = {};
    sk.primitives.forEach(function (p) {
      if (!p || (p.kind !== "custom" && p.kind !== "cover")) return;
      const nm = cleanSingleLine(p.name || p.label || "", 64).replace(/\s+/g, " ") ||
        (forIdentity ? (p.kind === "cover" ? "战术掩体" : "自定义白模") : "");
      if (!nm) return;
      const fid = String(p.floor_id || fbFid);
      const key = fid + "\u0001" + nm;
      if (!buckets[key]) buckets[key] = [];
      buckets[key].push({ prim: p, fp: getClientSemanticFootprint(p), fid: fid, name: nm });
    });

    const zTouch = function (a, b) {
      const a0 = Number(a.z_cm || 0);
      const a1 = a0 + Math.max(10, Number(a.height_cm || 120));
      const b0 = Number(b.z_cm || 0);
      const b1 = b0 + Math.max(10, Number(b.height_cm || 120));
      return !(a1 + 2 < b0 || b1 + 2 < a0);
    };

    const fpConnected = function (fa, fb) {
      const tol = SEMANTIC_TOUCH_TOL_CM + (fa.halfThick || 0) + (fb.halfThick || 0);
      if (
        fa.maxX + SEMANTIC_TOUCH_TOL_CM < fb.minX ||
        fb.maxX + SEMANTIC_TOUCH_TOL_CM < fa.minX ||
        fa.maxY + SEMANTIC_TOUCH_TOL_CM < fb.minY ||
        fb.maxY + SEMANTIC_TOUCH_TOL_CM < fa.minY
      ) {
        return false;
      }
      // 精确点-边 / 顶点包含检测，防止旋转细长炮管外接盒误判
      const pa = fa.points || [];
      const pb = fb.points || [];
      if (fa.shapeKind !== "polyline" && pa.length >= 3 && pb.some(function (pt) { return pointInPolygon2D(pt[0], pt[1], pa); })) {
        return true;
      }
      if (fb.shapeKind !== "polyline" && pb.length >= 3 && pa.some(function (pt) { return pointInPolygon2D(pt[0], pt[1], pb); })) {
        return true;
      }
      let bestDist = Infinity;
      for (let i = 0; i < pa.length; i += 1) {
        for (let j = 0; j < pb.length; j += 1) {
          const d = Math.hypot(pa[i][0] - pb[j][0], pa[i][1] - pb[j][1]);
          if (d < bestDist) bestDist = d;
        }
      }
      if (bestDist <= tol) return true;
      const cross = (a, b, p) => (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]);
      const nA = fa.shapeKind === "polyline" ? pa.length - 1 : pa.length;
      const nB = fb.shapeKind === "polyline" ? pb.length - 1 : pb.length;
      for (let i = 0; i < nA; i += 1) {
        const a1 = pa[i];
        const a2 = pa[(i + 1) % pa.length];
        for (let j = 0; j < pb.length; j += 1) {
          if (j < nB) {
            const b1 = pb[j], b2 = pb[(j + 1) % pb.length];
            if (cross(a1, a2, b1) * cross(a1, a2, b2) < 0 && cross(b1, b2, a1) * cross(b1, b2, a2) < 0) return true;
          }
          const d1 = distPointToSegment(pb[j][0], pb[j][1], a1[0], a1[1], a2[0], a2[1]).dist;
          if (d1 <= tol) return true;
        }
      }
      for (let j = 0; j < nB; j += 1) {
        const b1 = pb[j];
        const b2 = pb[(j + 1) % pb.length];
        for (let i = 0; i < pa.length; i += 1) {
          const d2 = distPointToSegment(pa[i][0], pa[i][1], b1[0], b1[1], b2[0], b2[1]).dist;
          if (d2 <= tol) return true;
        }
      }
      return false;
    };

    const allClusters = [];
    Object.keys(buckets).forEach(function (bKey) {
      const items = buckets[bKey];
      const n = items.length;
      const parent = [];
      for (let i = 0; i < n; i += 1) parent.push(i);
      const find = function (x) {
        while (parent[x] !== x) {
          parent[x] = parent[parent[x]];
          x = parent[x];
        }
        return x;
      };
      const union = function (a, b) {
        const ra = find(a);
        const rb = find(b);
        if (ra !== rb) parent[rb] = ra;
      };
      for (let i = 0; i < n; i += 1) {
        if (items[i].prim.no_merge) continue;
        for (let j = i + 1; j < n; j += 1) {
          if (items[j].prim.no_merge) continue;
          if (zTouch(items[i].prim, items[j].prim) && fpConnected(items[i].fp, items[j].fp)) {
            union(i, j);
          }
        }
      }
      const groups = {};
      for (let i = 0; i < n; i += 1) {
        const r = find(i);
        if (!groups[r]) groups[r] = [];
        groups[r].push(items[i]);
      }
      Object.keys(groups).forEach(function (gk) {
        const gItems = groups[gk];
        let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
        let maxTop = 0;
        let linkVertical = false;
        const memberIds = [];
        gItems.forEach(function (entry) {
          memberIds.push(entry.prim.id);
          minX = Math.min(minX, entry.fp.minX);
          maxX = Math.max(maxX, entry.fp.maxX);
          minY = Math.min(minY, entry.fp.minY);
          maxY = Math.max(maxY, entry.fp.maxY);
          maxTop = Math.max(maxTop, Number(entry.prim.z_cm || 0) + Number(entry.prim.height_cm || 120));
          if (entry.prim.link_vertical) linkVertical = true;
        });
        allClusters.push({
          fid: gItems[0].fid,
          name: gItems[0].name,
          memberIds: memberIds,
          count: memberIds.length,
          minX: minX,
          maxX: maxX,
          minY: minY,
          maxY: maxY,
          cx: (minX + maxX) * 0.5,
          cy: (minY + maxY) * 0.5,
          maxHeightCm: Math.round(maxTop),
          colorHex: sanitizeHexColor(gItems[0].prim.color_hex, "#f59e0b"),
          linkVertical: linkVertical,
          hasVerticalLink: false,
        });
      });
    });

    // 玩家可控跨层连通匹配（仅当一侧勾选 link_vertical 且相邻楼层同名 XY 重叠时亮起跨层标识）
    for (let i = 0; i < allClusters.length; i += 1) {
      for (let j = i + 1; j < allClusters.length; j += 1) {
        const ca = allClusters[i];
        const cb = allClusters[j];
        if (ca.name !== cb.name) continue;
        if (Math.abs((floorRank[ca.fid] || 0) - (floorRank[cb.fid] || 0)) !== 1) continue;
        if (!ca.linkVertical && !cb.linkVertical) continue;
        const overlap = !(
          ca.maxX + SEMANTIC_TOUCH_TOL_CM < cb.minX ||
          cb.maxX + SEMANTIC_TOUCH_TOL_CM < ca.minX ||
          ca.maxY + SEMANTIC_TOUCH_TOL_CM < cb.minY ||
          cb.maxY + SEMANTIC_TOUCH_TOL_CM < ca.minY
        );
        if (overlap) {
          ca.hasVerticalLink = true;
          cb.hasVerticalLink = true;
        }
      }
    }

    const activeClusters = targetFloorId
      ? allClusters.filter(function (c) { return c.fid === targetFloorId; })
      : allClusters;
    const primToCluster = {};
    activeClusters.forEach(function (c) {
      c.memberIds.forEach(function (mid) {
        primToCluster[mid] = c;
      });
    });
    return { clusters: activeClusters, primToCluster: primToCluster };
  }

  /**
   * 判断某图元是否支持 8 控制点缩放 + 顶部旋转 Transform Gizmo（俯视 XY 下的矩形/圆形类图元）。
   */
  function supportsTransformGizmo(prim) {
    if (!prim || studio.sketch.mode === "elevation_xz" || prim.lock === "locked") return false;
    if (prim.shape_mode === "polygon" || prim.shape_mode === "polyline") return false;
    return (
      prim.kind === "custom" ||
      prim.kind === "cover" ||
      prim.kind === "door" ||
      prim.kind === "window" ||
      prim.kind === "stair" ||
      prim.kind === "opening"
    );
  }

  /**
   * 计算当前选中图元的 Transform Gizmo 屏幕坐标（8 个缩放控制点 + 1 个顶部旋转柄）。
   */
  function getTransformGizmoHandles(prim, vp) {
    if (!supportsTransformGizmo(prim)) return null;
    const cPt = worldToScreen(Number(prim.x || 0), Number(prim.y || 0), vp);
    const pw = Math.max(24, Number(prim.width_cm || 140) * vp.pxPerCm);
    const pd = Math.max(20, Number(prim.depth_cm || (prim.kind === "cover" ? 50 : 120)) * vp.pxPerCm);
    const rad = (Number(prim.angle_deg || 0) * Math.PI) / 180;
    const cosA = Math.cos(rad);
    const sinA = Math.sin(rad);
    const toScr = function (lx, ly) {
      return {
        sx: cPt.sx + lx * cosA - ly * sinA,
        sy: cPt.sy + lx * sinA + ly * cosA,
      };
    };
    const hw = pw * 0.5;
    const hd = pd * 0.5;
    const rotGap = 24;
    const defs = [
      { id: "nw", lx: -hw, ly: -hd, nx: -1, ny: -1, cursor: "nwse-resize" },
      { id: "n", lx: 0, ly: -hd, nx: 0, ny: -1, cursor: "ns-resize" },
      { id: "ne", lx: hw, ly: -hd, nx: 1, ny: -1, cursor: "nesw-resize" },
      { id: "e", lx: hw, ly: 0, nx: 1, ny: 0, cursor: "ew-resize" },
      { id: "se", lx: hw, ly: hd, nx: 1, ny: 1, cursor: "nwse-resize" },
      { id: "s", lx: 0, ly: hd, nx: 0, ny: 1, cursor: "ns-resize" },
      { id: "sw", lx: -hw, ly: hd, nx: -1, ny: 1, cursor: "nesw-resize" },
      { id: "w", lx: -hw, ly: 0, nx: -1, ny: 0, cursor: "ew-resize" },
    ].map(function (d) {
      const p = toScr(d.lx, d.ly);
      return Object.assign(d, p);
    });
    const rotTop = toScr(0, -hd);
    const rotHandle = Object.assign({ id: "rotate", cursor: "grab" }, toScr(0, -hd - rotGap));
    return {
      center: cPt,
      handles: defs,
      rotTop: rotTop,
      rotHandle: rotHandle,
    };
  }

  function hitTestGizmoHandle(sx, sy, vp) {
    if (studio.activeTool !== "select" || !studio.selectedItem || studio.selectedItem.group !== "primitive") {
      return null;
    }
    const rec = findSelectedRecord();
    const gizmo = getTransformGizmoHandles(rec, vp);
    if (!gizmo) return null;
    if (Math.hypot(sx - gizmo.rotHandle.sx, sy - gizmo.rotHandle.sy) <= 10) {
      return { handle: gizmo.rotHandle, prim: rec };
    }
    for (let i = 0; i < gizmo.handles.length; i += 1) {
      const h = gizmo.handles[i];
      if (Math.hypot(sx - h.sx, sy - h.sy) <= 9) {
        return { handle: h, prim: rec };
      }
    }
    return null;
  }

  function drawTransformGizmo(ctx, vp, pal) {
    if (studio.activeTool !== "select" || !studio.selectedItem || studio.selectedItem.group !== "primitive") {
      return;
    }
    const rec = findSelectedRecord();
    const gizmo = getTransformGizmoHandles(rec, vp);
    if (!gizmo) return;
    ctx.save();
    // 连接旋转柄的引导杆
    ctx.strokeStyle = pal.selection;
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(gizmo.rotTop.sx, gizmo.rotTop.sy);
    ctx.lineTo(gizmo.rotHandle.sx, gizmo.rotHandle.sy);
    ctx.stroke();

    // 旋转手柄圆球
    const rotHover = studio.hoverGizmoHandle === "rotate";
    ctx.fillStyle = rotHover ? pal.selection : "#ffffff";
    ctx.strokeStyle = pal.selection;
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    ctx.arc(gizmo.rotHandle.sx, gizmo.rotHandle.sy, rotHover ? 6 : 5, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    // 8 个缩放控制点方格
    gizmo.handles.forEach(function (h) {
      const isHov = studio.hoverGizmoHandle === h.id;
      const sz = isHov ? 8.5 : 7;
      ctx.fillStyle = isHov ? pal.selection : "#ffffff";
      ctx.strokeStyle = pal.selection;
      ctx.lineWidth = 1.5;
      ctx.fillRect(h.sx - sz * 0.5, h.sy - sz * 0.5, sz, sz);
      ctx.strokeRect(h.sx - sz * 0.5, h.sy - sz * 0.5, sz, sz);
    });
    ctx.restore();
  }

  /**
   * 算法 4：拖拽智能对齐参考线（Smart Snap Guides，阈值 12px）。
   * 扫描同层其余图元的中心线与外边界线，将正在拖动的图元/融合簇轻轻磁吸对齐并返回青色辅助线。
   */
  function computeSmartSnapGuides(movingIds, targetCx, targetCy, targetHalfW, targetHalfH, vp) {
    const tolCm = SMART_SNAP_THRESHOLD_PX / Math.max(0.05, vp.pxPerCm);
    const activeFlId = getActiveFloor(studio.sketch).id;
    const fbFlId = getFallbackFloorId(studio.sketch);
    const movingSet = {};
    movingIds.forEach(function (id) { movingSet[id] = true; });

    let bestDx = null;
    let bestAbsX = tolCm;
    let guideX = null;
    let bestDy = null;
    let bestAbsY = tolCm;
    let guideY = null;

    const srcXs = [targetCx, targetCx - targetHalfW, targetCx + targetHalfW];
    const srcYs = [targetCy, targetCy - targetHalfH, targetCy + targetHalfH];

    (studio.sketch.primitives || []).forEach(function (p) {
      if (!p || movingSet[p.id] || !belongsToFloor(p, activeFlId, fbFlId)) return;
      const candXs = [];
      const candYs = [];
      if (p.kind === "wall") {
        candXs.push(Number(p.x1 || 0), Number(p.x2 || 0), (Number(p.x1 || 0) + Number(p.x2 || 0)) * 0.5);
        candYs.push(Number(p.y1 || 0), Number(p.y2 || 0), (Number(p.y1 || 0) + Number(p.y2 || 0)) * 0.5);
      } else {
        const px = Number(p.x || 0);
        const py = Number(p.y || 0);
        const hw = Number(p.width_cm || (p.radius_cm ? p.radius_cm * 2 : 0)) * 0.5;
        const hd = Number(p.depth_cm || (p.radius_cm ? p.radius_cm * 2 : 0)) * 0.5;
        candXs.push(px);
        candYs.push(py);
        if (hw > 1) candXs.push(px - hw, px + hw);
        if (hd > 1) candYs.push(py - hd, py + hd);
      }
      srcXs.forEach(function (sxVal) {
        candXs.forEach(function (cxVal) {
          const d = cxVal - sxVal;
          if (Math.abs(d) < bestAbsX) {
            bestAbsX = Math.abs(d);
            bestDx = d;
            guideX = cxVal;
          }
        });
      });
      srcYs.forEach(function (syVal) {
        candYs.forEach(function (cyVal) {
          const d = cyVal - syVal;
          if (Math.abs(d) < bestAbsY) {
            bestAbsY = Math.abs(d);
            bestDy = d;
            guideY = cyVal;
          }
        });
      });
    });

    const guides = [];
    if (guideX !== null) guides.push({ axis: "x", value: guideX });
    if (guideY !== null) guides.push({ axis: "y", value: guideY });
    return {
      dx: bestDx !== null ? bestDx : 0,
      dy: bestDy !== null ? bestDy : 0,
      snappedX: bestDx !== null,
      snappedY: bestDy !== null,
      guides: guides,
    };
  }

  function syncScopeControls() {
    const row = $("studio-floor-scope-row");
    const isSketch = studio.recipeId === "sketch_blockout";
    if (row) {
      row.classList.toggle("hidden", !isSketch);
    }
    if (!isSketch) return;
    const params = getActiveParams();
    const scopeVal = params.floor_scope === "active" ? "active" : "all";
    const phVal = params.spawn_custom_placeholders === undefined ? true : Boolean(params.spawn_custom_placeholders);
    const smartVal = Boolean(params.smart_custom_geometry);
    const sel = $("studio-floor-scope-select");
    if (sel) sel.value = scopeVal;
    const chk = $("studio-custom-placeholder-toggle");
    if (chk) chk.checked = phVal;
    const smChk = $("studio-smart-custom-toggle");
    if (smChk) smChk.checked = smartVal;
    const gsChk = $("studio-gs-slab-toggle");
    if (gsChk) gsChk.checked = Boolean(params.use_geometry_script_slabs);
    const gsWallChk = $("studio-gs-wall-toggle");
    if (gsWallChk) gsWallChk.checked = Boolean(params.use_geometry_script_walls);
    const curvedChk = $("studio-curved-wall-toggle");
    if (curvedChk) curvedChk.checked = Boolean(params.extrude_curved_walls);
    const semChk = $("studio-semantic-color-toggle");
    if (semChk) semChk.checked = Boolean(params.semantic_blockout_colors);
  }

  function hasSketchContent() {
    const sk = studio.sketch;
    return Boolean(
      sk &&
        ((sk.primitives && sk.primitives.length > 0) ||
          (sk.strokes && sk.strokes.length > 0) ||
          (sk.zones && sk.zones.length > 0) ||
          (sk.labels && sk.labels.length > 0))
    );
  }

  function markSketchChanged(skipHistory, opts) {
    const options = opts || {};
    reconcileEntityUids(studio.sketch);
    studio.sketchDirtySinceSave = true;
    studio.sketchRevision = (studio.sketchRevision || 0) + 1;
    cancelPendingAutoExec();
    invalidateViewportRequests();
    studio.lastSavedSketchPath = "";
    if (!options.keepUeFresh) {
      studio.vpFrameStale = true;
      setUeDirty(true);
    } else {
      studio.vpFrameStale = false;
    }
    renderFloorBar();
    updateCursorStatus();
    if (!skipHistory) {
      renderCanvas();
    }
    scheduleCompile();
  }

  function pushUndoSnapshot(snapshot) {
    studio.undoStack.push(snapshot || { sketch: deepClone(studio.sketch) });
    if (studio.undoStack.length > MAX_HISTORY) {
      studio.undoStack.shift();
    }
    studio.redoStack = [];
    updateHistoryButtons();
  }

  function updateHistoryButtons() {
    const undoBtn = $("btn-studio-undo");
    const dockUndoBtn = $("btn-dock-undo");
    const redoBtn = $("btn-studio-redo");
    if (undoBtn) {
      undoBtn.disabled = studio.undoStack.length === 0;
    }
    if (dockUndoBtn) {
      dockUndoBtn.disabled = studio.undoStack.length === 0;
    }
    if (redoBtn) {
      redoBtn.disabled = studio.redoStack.length === 0;
    }
  }

  function syncSingleFloorHeightSlider() {
    if (
      studio.recipeId === "sketch_blockout" &&
      studio.sketch.floors &&
      studio.sketch.floors.length === 1
    ) {
      const h = Math.max(100, Math.min(1200, finiteNumberOr(studio.sketch.floors[0].height_cm, 360)));
      getActiveParams().default_wall_height_cm = h;
      renderSlidersPanel();
    }
  }

  function preserveSelectionIfExists(prevSel) {
    if (!prevSel || !prevSel.id) return null;
    const sk = studio.sketch;
    const pool =
      prevSel.group === "primitive"
        ? sk.primitives || []
        : prevSel.group === "stroke"
          ? sk.strokes || []
          : prevSel.group === "zone"
            ? sk.zones || []
            : prevSel.group === "label"
              ? sk.labels || []
              : [];
    const stillThere = pool.some(function (it) {
      return it && it.id === prevSel.id;
    });
    return stillThere ? prevSel : null;
  }

  function restoreHistory(source, destination) {
    if (!source.length) return;
    cancelPendingAutoExec();
    closeInlineLabelEditor();
    const prevSel = studio.selectedItem ? deepClone(studio.selectedItem) : null;
    const entry = source.pop();
    if (entry.workspace) {
      destination.push(workspaceUndoEntry());
      loadWorkspaceEntry(entry.workspace, entry.presetId);
      updateHistoryButtons();
      return;
    }
    const inverse = { sketch: deepClone(studio.sketch) };
    // 意图文本可独立编辑。只撤销这笔事务写入的值，保留之后手动输入的文字。
    if (entry.intent && studio.intentText === entry.intent.from) {
      inverse.intent = { from: entry.intent.to, to: entry.intent.from };
      studio.intentText = entry.intent.to;
      const input = $("studio-intent-input");
      if (input) input.value = studio.intentText;
    }
    destination.push(inverse);
    studio.sketch = normalizeClientSketch(entry.sketch);
    studio.selectedItem = preserveSelectionIfExists(prevSel);
    hideFloorDeleteConfirm();
    syncModeControls();
    syncSingleFloorHeightSlider();
    renderFloorBar();
    renderSelectionBar();
    updateExecuteMeta();
    updateHistoryButtons();
    updateCollabSummaryPill();
    markSketchChanged(false);
  }

  function performUndo() {
    restoreHistory(studio.undoStack, studio.redoStack);
  }

  function performRedo() {
    restoreHistory(studio.redoStack, studio.undoStack);
  }

  // 聊天卡片与短时通知只能撤回它们自己的事务，不可跨编辑或重载撤销。
  function bindUndoToken() {
    const entry = studio.undoStack[studio.undoStack.length - 1];
    if (!entry) return null;
    entry.token = { revision: studio.sketchRevision };
    return entry.token;
  }

  function undoIfCurrent(token) {
    const entry = studio.undoStack[studio.undoStack.length - 1];
    if (!entry || !token || token !== entry.token || token.revision !== studio.sketchRevision || studio.interaction) {
      notify("画板已变化或正在编辑，未撤销。可用 Ctrl+Z 按顺序撤销。", "info");
      return false;
    }
    performUndo();
    return true;
  }

  /* =========================================================
     1. 目录加载、配方切换与顶部控制条
  ========================================================= */
  async function loadCatalog(forceReload) {
    if (studio.loadingCatalog && !forceReload) {
      return studio.loadingCatalog;
    }
    studio.loadingCatalog = (async function () {
      try {
        const res = await apiJson("/api/workbench/studio/catalog");
        if (!res.ok || !res.data || !res.data.ok) {
          notify("加载创作工坊目录失败：" + ((res.data && res.data.error) || "未知错误"), "error");
          return;
        }
        const cat = res.data;
        studio.catalog = cat;
        studio.categories = Array.isArray(cat.categories) ? cat.categories : [];
        studio.blocks = Array.isArray(cat.blocks) ? cat.blocks : [];
        studio.recipes = Array.isArray(cat.recipes) ? cat.recipes : [];
        studio.sampleSketches = Array.isArray(cat.sample_sketches) ? cat.sample_sketches : [];
        studio.presets = Array.isArray(cat.presets) ? cat.presets : [];
        if (Array.isArray(cat.custom_tags)) {
          studio.savedCustomTags = cat.custom_tags;
          saveSavedTagsLocal(studio.savedCustomTags);
        }
        studio.limits = cat.limits || {};

        studio.recipes.forEach(function (r) {
          const existing = studio.paramsByRecipe[r.id];
          if (!existing || Object.keys(existing).length === 0) {
            const defs = deepClone(r.defaults || {});
            // 前端交互模式默认打开最佳直出观感（智能几何 + 布尔门窗/楼板 + 低饱和语义着色）
            if (r.id === "sketch_blockout") {
              defs.smart_custom_geometry = true;
              defs.use_geometry_script_walls = true;
              defs.use_geometry_script_slabs = true;
              defs.semantic_blockout_colors = true;
            }
            studio.paramsByRecipe[r.id] = defs;
          }
        });

        if (studio.blockOrder.length === 0) {
          studio.blockOrder = studio.blocks.map(function (b) {
            return b.id;
          });
        }
        if (studio.enabledBlockIds.length === 0) {
          studio.enabledBlockIds = studio.blocks
            .filter(function (b) {
              return Boolean(b.default_enabled);
            })
            .map(function (b) {
              return b.id;
            });
        }

        if (studio.pendingRecipeId) {
          const wanted = studio.pendingRecipeId;
          studio.pendingRecipeId = null;
          if (getRecipeDef(wanted)) {
            studio.recipeId = wanted;
          }
        }

        if (!hasSketchContent() && !studio.activePresetId && studio.undoStack.length === 0) {
          const defaultSample =
            studio.sampleSketches.find(function (s) {
              return s.id === "neon_shooting_bay";
            }) || studio.sampleSketches[0];
          if (defaultSample) {
            loadSampleSketch(defaultSample.id, { silent: true });
          }
        }

        renderTopSelectors();
        renderBlocksList();
        renderSlidersPanel();
        renderFloorBar();
        renderCustomBar();
        syncScopeControls();
        updateRecipeHint();
        updateExecuteMeta();
        updateHandoffBanner();
        syncModeControls();
        updateHistoryButtons();
        fitViewportToSketch();
        renderCanvas();
        updateCursorStatus();
        if (!draftSession && window.UE5Drafts && cat.draft_workspace) {
          draftSession = window.UE5Drafts.create({
            workspace: cat.draft_workspace, api: apiJson, snapshot: snapshotWorkspace,
            restore: restoreWorkspace, notify: notify, presets: () => studio.presets,
            onOffline: () => bridge()?.markDisconnected?.(),
            onOpen: () => {
              closeDockSubpop();
              closeFloorPopover();
              bridge()?.closeGlobalPopovers?.();
            },
            position: menu => bridge()?.fitTopbarPopover?.(menu),
            saveAs: name => persistPreset(name, ""),
          });
        }
        await compileNow();
      } catch (err) {
        notify("初始化创作工坊异常：" + err.message, "error");
      } finally {
        studio.loadingCatalog = null;
      }
    })();
    return studio.loadingCatalog;
  }

  function renderTopSelectors() {
    const recipeSel = $("studio-recipe-select");
    if (recipeSel) {
      recipeSel.replaceChildren();
      studio.recipes.forEach(function (r) {
        const opt = el("option", "", r.title + " (" + r.id + ")");
        opt.value = r.id;
        recipeSel.appendChild(opt);
      });
      recipeSel.value = studio.recipeId;
    }

    const presetSel = $("studio-preset-select");
    if (presetSel) {
      presetSel.replaceChildren();
      const emptyOpt = el("option", "", "-- 未选预设 (" + studio.presets.length + ") --");
      emptyOpt.value = "";
      presetSel.appendChild(emptyOpt);
      studio.presets.forEach(function (p) {
        const opt = el("option", "", p.name + " [" + p.recipe_id + "]");
        opt.value = p.id;
        presetSel.appendChild(opt);
      });
      presetSel.value = studio.activePresetId || "";
    }

    const sampleSel = $("studio-sample-select");
    const topSampleSel = $("top-sample-quick");
    [sampleSel, topSampleSel].forEach(function (sel) {
      if (!sel) return;
      sel.replaceChildren();
      const ph = el("option", "", sel === topSampleSel ? "切换示例场景..." : "载入示例草图...");
      ph.value = "";
      sel.appendChild(ph);
      studio.sampleSketches.forEach(function (s) {
        const opt = el("option", "", s.title);
        opt.value = s.id;
        sel.appendChild(opt);
      });
      sel.value = "";
    });
  }

  function updateRecipeHint() {
    const hint = $("studio-recipe-hint");
    if (!hint) return;
    const def = getRecipeDef(studio.recipeId);
    if (!def) {
      hint.textContent = "实时联动编译";
      return;
    }
    hint.textContent = def.supports_sketch
      ? "画板结构图元将编译为 UE5 白盒"
      : "纯参数脚本（画板草图保留并附带到提示词）";
  }

  function selectRecipe(recipeId) {
    if (!recipeId) {
      return;
    }
    if (!studio.catalog) {
      studio.pendingRecipeId = recipeId;
      return;
    }
    const def = getRecipeDef(recipeId);
    if (!def) {
      return;
    }
    // 切换配方时严格保留当前画板草图，不清空用户几何与笔划
    studio.recipeId = recipeId;
    const recipeSel = $("studio-recipe-select");
    if (recipeSel) {
      recipeSel.value = recipeId;
    }
    updateRecipeHint();
    renderSlidersPanel();
    syncScopeControls();
    updateExecuteMeta();
    scheduleCompile();
  }

  function syncModeControls() {
    const mode = studio.sketch.mode === "elevation_xz" ? "elevation_xz" : "topdown_xy";
    const is3d = Boolean(studio.view3dActive);
    const xyBtn = $("btn-studio-mode-xy");
    const xzBtn = $("btn-studio-mode-xz");
    const d3Btn = $("btn-studio-mode-3d");
    if (xyBtn) xyBtn.classList.toggle("active", !is3d && mode === "topdown_xy");
    if (xzBtn) xzBtn.classList.toggle("active", !is3d && mode === "elevation_xz");
    if (d3Btn) d3Btn.classList.toggle("active", is3d);
    const hud3d = $("studio-3d-hud");
    if (hud3d) {
      hud3d.classList.toggle("hidden", !is3d);
    }
    const gridSel = $("studio-grid-select");
    if (gridSel) {
      gridSel.value = String(studio.sketch.grid_cm || 100);
    }
    const eng = fx();
    if (eng) {
      eng.syncSegmentedSlider($("studio-mode-switch"));
    }
  }

  function switchSketchMode(nextMode) {
    cancelPendingPolyClick();
    if (nextMode === "preview_3d") {
      studio.view3dActive = true;
      syncModeControls();
      renderCanvas();
      updateCursorStatus();
      return;
    }
    const was3d = Boolean(studio.view3dActive);
    studio.view3dActive = false;
    const target = nextMode === "elevation_xz" ? "elevation_xz" : "topdown_xy";
    if (studio.sketch.mode === target) {
      if (was3d) {
        syncModeControls();
        renderCanvas();
        updateCursorStatus();
      }
      return;
    }
    pushUndoSnapshot();
    studio.sketch.mode = target;
    if (target === "elevation_xz") {
      studio.sketch.world_width_cm = studio.sketch.world_width_cm || 2000;
      studio.sketch.world_depth_cm = Math.min(studio.sketch.world_depth_cm || 1000, 1200);
    } else {
      studio.sketch.world_width_cm = studio.sketch.world_width_cm || 2400;
      studio.sketch.world_depth_cm = Math.max(studio.sketch.world_depth_cm || 1800, 1400);
    }
    syncModeControls();
    renderFloorBar();
    fitViewportToSketch();
    markSketchChanged(false);
  }

  function loadSampleSketch(sampleId, options) {
    cancelPendingPolyClick();
    const opts = options || {};
    const sample = studio.sampleSketches.find(function (s) {
      return s.id === sampleId;
    });
    if (!sample) {
      return false;
    }
    if (!opts.silent) {
      if (draftSession && !draftSession.beforeReplace()) return false;
      pushUndoSnapshot();
    }
    const nextSketch = {
      version: 1,
      mode: sample.mode || "topdown_xy",
      grid_cm: finiteNumberOr(sample.grid_cm, 100),
      world_width_cm: finiteNumberOr(sample.world_width_cm, 2400),
      world_depth_cm: finiteNumberOr(sample.world_depth_cm, 1800),
      origin_cm: Array.isArray(sample.origin_cm) ? sample.origin_cm.slice(0, 3) : [0, 0, 0],
      active_floor_id: sample.active_floor_id || undefined,
      auto_stack_floors: sample.auto_stack_floors === undefined ? true : Boolean(sample.auto_stack_floors),
      floors: Array.isArray(sample.floors) ? deepClone(sample.floors) : undefined,
      primitives: deepClone(sample.primitives || []),
      strokes: deepClone(sample.strokes || []),
      zones: deepClone(sample.zones || []),
      labels: deepClone(sample.labels || []),
    };
    studio.sketch = normalizeClientSketch(nextSketch);
    if (opts.silent) reconcileEntityUids(studio.sketch);
    studio.selectedItem = null;
    studio.sketchDirtySinceSave = true;
    studio.lastSavedSketchPath = "";
    hideFloorDeleteConfirm();
    syncModeControls();
    renderFloorBar();
    renderSelectionBar();
    updateExecuteMeta();
    fitViewportToSketch();
    if (!opts.silent) {
      cancelPendingAutoExec();
      markSketchChanged(false);
      const token = bindUndoToken();
      notify("已载入示例草图：" + sample.title, "info", {
        label: "立即撤销 Ctrl+Z",
        onClick: function () {
          undoIfCurrent(token);
        },
      });
    }
    return true;
  }

  /* =========================================================
     2. 预设 CRUD（内联表单交互，兼容桌面 WebView）
  ========================================================= */
  function hidePresetInlineBar() {
    studio.presetFormMode = "";
    const bar = $("studio-preset-inline-form");
    if (bar) {
      bar.replaceChildren();
      bar.classList.add("hidden");
    }
  }

  function openPresetNameInlineForm(defaultName, updateId) {
    const bar = $("studio-preset-inline-form");
    if (!bar) return;
    studio.presetFormMode = "save";
    bar.replaceChildren();
    bar.classList.remove("hidden");

    bar.appendChild(el("span", "studio-inline-title", updateId ? "更新预设名称：" : "新建预设名称："));
    const input = document.createElement("input");
    input.type = "text";
    input.className = "text-input";
    input.style.maxWidth = "240px";
    input.value = defaultName || "";
    input.placeholder = "例如：霓虹靶场_v1";
    bar.appendChild(input);

    const okBtn = el("button", "btn btn-primary btn-xs", "确定保存");
    okBtn.type = "button";
    const cancelBtn = el("button", "btn btn-ghost btn-xs", "取消");
    cancelBtn.type = "button";

    const doSave = async function () {
      const name = (input.value || "").trim();
      if (!name) {
        notify("预设名称不能为空。", "error");
        return;
      }
      await persistPreset(name, updateId || "");
      hidePresetInlineBar();
    };
    okBtn.addEventListener("click", doSave);
    cancelBtn.addEventListener("click", hidePresetInlineBar);
    input.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") {
        ev.preventDefault();
        doSave();
      } else if (ev.key === "Escape") {
        hidePresetInlineBar();
      }
    });

    bar.appendChild(okBtn);
    bar.appendChild(cancelBtn);
    setTimeout(function () {
      input.focus();
    }, 20);
  }

  function openPresetDeleteInlineBar(presetObj) {
    const bar = $("studio-preset-inline-form");
    if (!bar || !presetObj) return;
    studio.presetFormMode = "delete";
    bar.replaceChildren();
    bar.classList.remove("hidden");

    bar.appendChild(el("span", "studio-inline-title", "确认删除预设「" + presetObj.name + "」？"));
    const yesBtn = el("button", "btn btn-danger-confirm btn-xs", "确认删除");
    yesBtn.type = "button";
    const noBtn = el("button", "btn btn-ghost btn-xs", "取消");
    noBtn.type = "button";

    yesBtn.addEventListener("click", async function () {
      const targetUrl = `/api/workbench/studio/presets/${encodeURIComponent(presetObj.id)}`;
      const res = await apiJson(targetUrl, { method: "DELETE" });
      if (!res.ok || !res.data || !res.data.ok) {
        notify("删除预设失败：" + ((res.data && res.data.error) || "未知错误"), "error");
        return;
      }
      studio.presets = Array.isArray(res.data.presets) ? res.data.presets : [];
      if (studio.activePresetId === presetObj.id) {
        studio.activePresetId = "";
      }
      renderTopSelectors();
      hidePresetInlineBar();
      notify("已删除预设「" + presetObj.name + "」。", "info");
    });
    noBtn.addEventListener("click", hidePresetInlineBar);
    bar.appendChild(yesBtn);
    bar.appendChild(noBtn);
  }

  let draftSession = null;

  function snapshotWorkspace() {
    return {
      recipe_id: studio.recipeId,
      params: deepClone(getActiveParams()),
      sketch: deepClone(studio.sketch),
      enabled_block_ids: studio.enabledBlockIds.slice(),
      block_order: studio.blockOrder.slice(),
      intent_text: studio.intentText,
    };
  }

  function workspaceUndoEntry() {
    return { workspace: snapshotWorkspace(), presetId: studio.activePresetId };
  }

  async function persistPreset(name, existingId) {
    const payload = Object.assign({ name: name }, snapshotWorkspace());
    if (existingId) {
      payload.id = existingId;
    }
    const res = await apiJson("/api/workbench/studio/presets", {
      method: "POST",
      body: payload,
    });
    if (!res.ok || !res.data || !res.data.ok) {
      notify("保存预设失败：" + ((res.data && res.data.error) || "校验未通过"), "error");
      return;
    }
    studio.presets = Array.isArray(res.data.presets) ? res.data.presets : [];
    studio.activePresetId = res.data.preset ? res.data.preset.id : "";
    renderTopSelectors();
    notify("预设「" + name + "」已保存。", "success");
    return true;
  }

  function applyPresetById(presetId) {
    cancelPendingPolyClick();
    if (!presetId) {
      studio.activePresetId = "";
      return;
    }
    const p = studio.presets.find(function (item) {
      return item.id === presetId;
    });
    if (!p) {
      return;
    }
    restoreWorkspace(p, true);
  }

  function restoreWorkspace(p, named) {
    if (studio.interaction || studio.executing || studio.syncApplying) {
      notify("请完成当前操作后再载入。", "info");
      return false;
    }
    if (!p || (!named && (!p.sketch || !Array.isArray(p.sketch.primitives))) || !getRecipeDef(p.recipe_id)) {
      notify("该版本的数据或配方不可用，已保留当前画板。", "error");
      return false;
    }
    if (draftSession && !draftSession.beforeReplace()) return false;
    pushUndoSnapshot(workspaceUndoEntry());
    loadWorkspaceEntry(p, named ? p.id : "");
    notify(named ? "已载入预设「" + p.name + "」。" : "已恢复草稿，按 Ctrl+Z 可撤销。", "info");
    return true;
  }

  function loadWorkspaceEntry(p, presetId) {
    cancelPendingPolyClick();
    cancelPendingAutoExec();
    resetSyncScope();
    closeInlineLabelEditor();
    studio.activePresetId = presetId || "";
    if (p.recipe_id && getRecipeDef(p.recipe_id)) {
      studio.recipeId = p.recipe_id;
    }
    if (p.params && typeof p.params === "object") {
      studio.paramsByRecipe[studio.recipeId] = deepClone(p.params);
    }
    if (p.sketch && typeof p.sketch === "object") {
      studio.sketch = normalizeClientSketch(deepClone(p.sketch));
      studio.selectedItem = null;
      hideFloorDeleteConfirm();
      renderSelectionBar();
    }
    if (Array.isArray(p.enabled_block_ids)) {
      studio.enabledBlockIds = p.enabled_block_ids.slice();
    }
    if (Array.isArray(p.block_order)) {
      studio.blockOrder = p.block_order.slice();
    }
    if (typeof p.intent_text === "string") {
      studio.intentText = p.intent_text;
      const inp = $("studio-intent-input");
      if (inp) inp.value = studio.intentText;
    }
    renderTopSelectors();
    renderBlocksList();
    renderSlidersPanel();
    renderFloorBar();
    syncScopeControls();
    updateRecipeHint();
    syncModeControls();
    updateExecuteMeta();
    fitViewportToSketch();
    markSketchChanged(false);
    updateCollabSummaryPill();
    syncSingleFloorHeightSlider();
  }

  /* =========================================================
     3. 稳定提示词积木（5 分组、启用、排序、拖拽、编辑与新建）
  ========================================================= */
  function syncOrderWithBlocks() {
    const existingIds = studio.blocks.map(function (b) {
      return b.id;
    });
    const kept = studio.blockOrder.filter(function (id) {
      return existingIds.includes(id);
    });
    existingIds.forEach(function (id) {
      if (!kept.includes(id)) {
        kept.push(id);
      }
    });
    studio.blockOrder = kept;
  }

  function moveBlockInCategory(blockId, directionOrTargetId, isSwapTarget) {
    syncOrderWithBlocks();
    const blk = studio.blocks.find(function (b) {
      return b.id === blockId;
    });
    if (!blk) return;

    if (isSwapTarget) {
      const targetId = directionOrTargetId;
      const targetBlk = studio.blocks.find(function (b) {
        return b.id === targetId;
      });
      if (!targetBlk || targetBlk.category !== blk.category) return;
      const fromIdx = studio.blockOrder.indexOf(blockId);
      const toIdx = studio.blockOrder.indexOf(targetId);
      if (fromIdx < 0 || toIdx < 0 || fromIdx === toIdx) return;
      studio.blockOrder.splice(fromIdx, 1);
      studio.blockOrder.splice(toIdx, 0, blockId);
    } else {
      const catBlocks = studio.blockOrder.filter(function (id) {
        const found = studio.blocks.find(function (item) {
          return item.id === id;
        });
        return found && found.category === blk.category;
      });
      const pos = catBlocks.indexOf(blockId);
      const nextPos = pos + directionOrTargetId;
      if (pos < 0 || nextPos < 0 || nextPos >= catBlocks.length) {
        return;
      }
      const neighborId = catBlocks[nextPos];
      const idxA = studio.blockOrder.indexOf(blockId);
      const idxB = studio.blockOrder.indexOf(neighborId);
      if (idxA >= 0 && idxB >= 0) {
        studio.blockOrder[idxA] = neighborId;
        studio.blockOrder[idxB] = blockId;
      }
    }
    renderBlocksList();
    scheduleCompile();
  }

  function renderBlocksList() {
    const container = $("studio-blocks-list");
    if (!container) return;
    syncOrderWithBlocks();
    container.replaceChildren();

    const blockMap = {};
    studio.blocks.forEach(function (b) {
      blockMap[b.id] = b;
    });

    studio.categories.forEach(function (cat) {
      const catIds = studio.blockOrder.filter(function (id) {
        return blockMap[id] && blockMap[id].category === cat.id;
      });
      if (catIds.length === 0) {
        return;
      }

      const group = el("div", "studio-block-group");
      const head = el("div", "studio-cat-header");
      head.appendChild(el("span", "", cat.title || cat.label || cat.id));
      head.appendChild(el("span", "mono-badge", catIds.length + " 块"));
      group.appendChild(head);

      catIds.forEach(function (bid, localIdx) {
        const blk = blockMap[bid];
        const enabled = studio.enabledBlockIds.includes(blk.id);
        const card = el("div", "studio-block-card" + (enabled ? " is-enabled" : ""));
        card.draggable = true;
        card.dataset.blockId = blk.id;
        card.dataset.category = blk.category;

        card.addEventListener("dragstart", function (ev) {
          studio.dragBlockId = blk.id;
          studio.dragBlockCategory = blk.category;
          card.classList.add("is-dragging");
          if (ev.dataTransfer) {
            ev.dataTransfer.effectAllowed = "move";
            ev.dataTransfer.setData("text/plain", blk.id);
          }
        });
        card.addEventListener("dragend", function () {
          studio.dragBlockId = null;
          studio.dragBlockCategory = null;
          card.classList.remove("is-dragging");
          container.querySelectorAll(".drag-over").forEach(function (n) {
            n.classList.remove("drag-over");
          });
        });
        card.addEventListener("dragover", function (ev) {
          if (
            !studio.dragBlockId ||
            studio.dragBlockId === blk.id ||
            studio.dragBlockCategory !== blk.category
          ) {
            return;
          }
          ev.preventDefault();
          card.classList.add("drag-over");
        });
        card.addEventListener("dragleave", function () {
          card.classList.remove("drag-over");
        });
        card.addEventListener("drop", function (ev) {
          card.classList.remove("drag-over");
          if (
            !studio.dragBlockId ||
            studio.dragBlockId === blk.id ||
            studio.dragBlockCategory !== blk.category
          ) {
            return;
          }
          ev.preventDefault();
          moveBlockInCategory(studio.dragBlockId, blk.id, true);
        });

        const top = el("div", "studio-block-top");
        const checkWrap = el("label", "studio-block-check");
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = enabled;
        chk.addEventListener("change", function () {
          if (chk.checked) {
            if (!studio.enabledBlockIds.includes(blk.id)) {
              studio.enabledBlockIds.push(blk.id);
            }
          } else {
            studio.enabledBlockIds = studio.enabledBlockIds.filter(function (id) {
              return id !== blk.id;
            });
          }
          card.classList.toggle("is-enabled", chk.checked);
          scheduleCompile();
        });
        checkWrap.appendChild(chk);
        checkWrap.appendChild(el("span", "studio-block-title", blk.title));
        top.appendChild(checkWrap);

        const btns = el("div", "studio-block-btns");
        const upBtn = el("button", "studio-icon-btn", "↑");
        upBtn.type = "button";
        upBtn.title = "上移优先级";
        upBtn.disabled = localIdx === 0;
        upBtn.addEventListener("click", function () {
          moveBlockInCategory(blk.id, -1, false);
        });
        btns.appendChild(upBtn);

        const downBtn = el("button", "studio-icon-btn", "↓");
        downBtn.type = "button";
        downBtn.title = "下移优先级";
        downBtn.disabled = localIdx === catIds.length - 1;
        downBtn.addEventListener("click", function () {
          moveBlockInCategory(blk.id, 1, false);
        });
        btns.appendChild(downBtn);

        const editBtn = el("button", "studio-icon-btn", studio.editingBlockId === blk.id ? "收起" : "编辑");
        editBtn.type = "button";
        editBtn.addEventListener("click", function () {
          studio.editingBlockId = studio.editingBlockId === blk.id ? "" : blk.id;
          studio.deletingBlockId = "";
          renderBlocksList();
        });
        btns.appendChild(editBtn);

        if (!blk.builtin) {
          const delBtn = el("button", "studio-icon-btn danger", "删");
          delBtn.type = "button";
          delBtn.title = "删除自定义文本块";
          delBtn.addEventListener("click", function () {
            studio.deletingBlockId = studio.deletingBlockId === blk.id ? "" : blk.id;
            studio.editingBlockId = "";
            renderBlocksList();
          });
          btns.appendChild(delBtn);
        }

        top.appendChild(btns);
        card.appendChild(top);

        if (blk.summary) {
          card.appendChild(el("div", "studio-block-summary", blk.summary));
        }

        const tagRow = el("div", "studio-block-tags");
        tagRow.appendChild(el("span", "studio-mini-tag", blk.builtin ? "内置" : "自定义"));
        (blk.tags || []).slice(0, 4).forEach(function (tg) {
          tagRow.appendChild(el("span", "studio-mini-tag", tg));
        });
        card.appendChild(tagRow);

        if (studio.deletingBlockId === blk.id && !blk.builtin) {
          const delBar = el("div", "studio-inline-row");
          delBar.appendChild(el("span", "muted-note", "确认删除此自定义块？"));
          const yesDel = el("button", "btn btn-danger-confirm btn-xs", "删除");
          yesDel.type = "button";
          yesDel.addEventListener("click", async function () {
            const delUrl = `/api/workbench/studio/blocks/${encodeURIComponent(blk.id)}`;
            const res = await apiJson(delUrl, { method: "DELETE" });
            if (!res.ok || !res.data || !res.data.ok) {
              notify("删除积木失败：" + ((res.data && res.data.error) || "未知错误"), "error");
              return;
            }
            studio.blocks = Array.isArray(res.data.blocks) ? res.data.blocks : [];
            studio.enabledBlockIds = studio.enabledBlockIds.filter(function (x) {
              return x !== blk.id;
            });
            studio.deletingBlockId = "";
            renderBlocksList();
            scheduleCompile();
            notify("已删除自定义积木。", "info");
          });
          const noDel = el("button", "btn btn-ghost btn-xs", "取消");
          noDel.type = "button";
          noDel.addEventListener("click", function () {
            studio.deletingBlockId = "";
            renderBlocksList();
          });
          delBar.appendChild(yesDel);
          delBar.appendChild(noDel);
          card.appendChild(delBar);
        }

        if (studio.editingBlockId === blk.id) {
          const ed = el("div", "studio-block-editor");
          const sumInp = document.createElement("input");
          sumInp.type = "text";
          sumInp.className = "text-input";
          sumInp.value = blk.summary || "";
          sumInp.placeholder = "简要说明";
          ed.appendChild(sumInp);

          const tplTa = document.createElement("textarea");
          tplTa.className = "code-textarea";
          tplTa.rows = 3;
          tplTa.value = blk.template || "";
          ed.appendChild(tplTa);

          const edActs = el("div", "studio-inline-row");
          const saveBtn = el("button", "btn btn-primary btn-xs", "保存到本地");
          saveBtn.type = "button";
          saveBtn.addEventListener("click", async function () {
            const newTpl = tplTa.value || "";
            if (!newTpl.trim()) {
              notify("积木正文不能为空。", "error");
              return;
            }
            const res = await apiJson("/api/workbench/studio/blocks", {
              method: "POST",
              body: {
                id: blk.id,
                title: blk.title,
                summary: (sumInp.value || "").trim(),
                template: newTpl,
              },
            });
            if (!res.ok || !res.data || !res.data.ok) {
              notify("保存积木失败：" + ((res.data && res.data.error) || "校验未通过"), "error");
              return;
            }
            studio.blocks = Array.isArray(res.data.blocks) ? res.data.blocks : [];
            studio.editingBlockId = "";
            renderBlocksList();
            scheduleCompile();
            notify("积木正文已更新保存。", "success");
          });
          const cancelBtn = el("button", "btn btn-ghost btn-xs", "取消");
          cancelBtn.type = "button";
          cancelBtn.addEventListener("click", function () {
            studio.editingBlockId = "";
            renderBlocksList();
          });
          edActs.appendChild(saveBtn);
          edActs.appendChild(cancelBtn);
          ed.appendChild(edActs);
          card.appendChild(ed);
        }

        group.appendChild(card);
      });

      container.appendChild(group);
    });
  }

  function toggleAddBlockForm() {
    const box = $("studio-block-add-form");
    if (!box) return;
    if (!box.classList.contains("hidden")) {
      box.replaceChildren();
      box.classList.add("hidden");
      return;
    }
    box.replaceChildren();
    box.classList.remove("hidden");
    box.appendChild(el("div", "studio-inline-title", "新建自定义稳定积木"));

    const titleInp = document.createElement("input");
    titleInp.type = "text";
    titleInp.className = "text-input";
    titleInp.placeholder = "标题（如：保持走廊净宽 240cm）";
    box.appendChild(titleInp);

    const catSel = document.createElement("select");
    catSel.className = "select-input";
    studio.categories.forEach(function (c) {
      const opt = el("option", "", c.title || c.id);
      opt.value = c.id;
      catSel.appendChild(opt);
    });
    box.appendChild(catSel);

    const tplTa = document.createElement("textarea");
    tplTa.className = "code-textarea";
    tplTa.rows = 3;
    tplTa.placeholder = "提示词约束正文（支持 {prefix} 等占位符）...";
    box.appendChild(tplTa);

    const row = el("div", "studio-inline-row");
    const submitBtn = el("button", "btn btn-primary btn-xs", "创建并启用");
    submitBtn.type = "button";
    submitBtn.addEventListener("click", async function () {
      const title = (titleInp.value || "").trim();
      const tpl = tplTa.value || "";
      if (!title || !tpl.trim()) {
        notify("请填写积木标题与正文。", "error");
        return;
      }
      const res = await apiJson("/api/workbench/studio/blocks", {
        method: "POST",
        body: {
          title: title,
          category: catSel.value,
          summary: title,
          template: tpl,
          default_enabled: true,
        },
      });
      if (!res.ok || !res.data || !res.data.ok) {
        notify("创建积木失败：" + ((res.data && res.data.error) || "校验未通过"), "error");
        return;
      }
      studio.blocks = Array.isArray(res.data.blocks) ? res.data.blocks : [];
      if (res.data.block && res.data.block.id && !studio.enabledBlockIds.includes(res.data.block.id)) {
        studio.enabledBlockIds.push(res.data.block.id);
      }
      box.replaceChildren();
      box.classList.add("hidden");
      renderBlocksList();
      scheduleCompile();
      notify("已新建自定义积木「" + title + "」。", "success");
    });

    const cancelBtn = el("button", "btn btn-ghost btn-xs", "取消");
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", function () {
      box.replaceChildren();
      box.classList.add("hidden");
    });
    row.appendChild(submitBtn);
    row.appendChild(cancelBtn);
    box.appendChild(row);
    setTimeout(function () {
      titleInp.focus();
    }, 20);
  }

  function toggleResetBlocksConfirm() {
    const bar = $("studio-block-reset-confirm");
    if (!bar) return;
    if (!bar.classList.contains("hidden")) {
      bar.replaceChildren();
      bar.classList.add("hidden");
      return;
    }
    bar.replaceChildren();
    bar.classList.remove("hidden");
    bar.appendChild(el("span", "studio-inline-title", "恢复 12 个内置积木默认正文？（保留自定义块）"));
    const yesBtn = el("button", "btn btn-danger-confirm btn-xs", "确认重置");
    yesBtn.type = "button";
    yesBtn.addEventListener("click", async function () {
      const res = await apiJson("/api/workbench/studio/blocks/reset", {
        method: "POST",
        body: { keep_custom: true },
      });
      if (!res.ok || !res.data || !res.data.ok) {
        notify("重置积木失败：" + ((res.data && res.data.error) || "未知错误"), "error");
        return;
      }
      studio.blocks = Array.isArray(res.data.blocks) ? res.data.blocks : [];
      studio.editingBlockId = "";
      bar.replaceChildren();
      bar.classList.add("hidden");
      renderBlocksList();
      scheduleCompile();
      notify("已恢复内置积木默认正文。", "success");
    });
    const noBtn = el("button", "btn btn-ghost btn-xs", "取消");
    noBtn.type = "button";
    noBtn.addEventListener("click", function () {
      bar.replaceChildren();
      bar.classList.add("hidden");
    });
    bar.appendChild(yesBtn);
    bar.appendChild(noBtn);
  }

  /* =========================================================
     4. 配方参数滑块面板
  ========================================================= */
  function updateRangeFillStyle(rangeInput, minVal, maxVal, curVal) {
    const span = Math.max(1e-6, maxVal - minVal);
    const pct = Math.max(0, Math.min(100, ((curVal - minVal) / span) * 100));
    rangeInput.style.setProperty("--pct", pct.toFixed(1) + "%");
  }

  function sanitizeNumericValue(raw, spec, fallback) {
    const parsed = spec.type === "integer" ? parseInt(raw, 10) : parseFloat(raw);
    if (!Number.isFinite(parsed)) {
      return fallback;
    }
    let val = parsed;
    if (spec.min !== null && spec.min !== undefined) {
      val = Math.max(Number(spec.min), val);
    }
    if (spec.max !== null && spec.max !== undefined) {
      val = Math.min(Number(spec.max), val);
    }
    if (spec.type === "integer") {
      val = Math.round(val);
    }
    return val;
  }

  function renderSlidersPanel() {
    const panel = $("studio-sliders-panel");
    if (!panel) return;
    panel.replaceChildren();

    const recipe = getRecipeDef(studio.recipeId);
    if (!recipe) return;
    const params = getActiveParams();
    const groups = [];
    const byGroup = {};

    (recipe.sliders || []).forEach(function (s) {
      const gName = s.group || "基本参数";
      if (!byGroup[gName]) {
        byGroup[gName] = [];
        groups.push(gName);
      }
      byGroup[gName].push(s);
    });

    groups.forEach(function (gName) {
      const gBox = el("div", "studio-slider-group");
      gBox.appendChild(el("div", "studio-slider-group-title", gName));

      byGroup[gName].forEach(function (spec) {
        const row = el("div", "studio-param-row");
        const val = params[spec.key] !== undefined ? params[spec.key] : spec.default;

        if (spec.type === "boolean") {
          const bRow = el("div", "studio-bool-row");
          bRow.appendChild(el("span", "studio-param-label", spec.label));
          const lbl = el("label", "toggle-switch");
          const chk = document.createElement("input");
          chk.type = "checkbox";
          chk.checked = Boolean(val);
          chk.addEventListener("change", function () {
            params[spec.key] = Boolean(chk.checked);
            if (spec.key === "floor_enabled") {
              renderCanvas();
            } else if (
              spec.key === "spawn_custom_placeholders" ||
              spec.key === "smart_custom_geometry" ||
              spec.key === "use_geometry_script_slabs" ||
              spec.key === "use_geometry_script_walls" ||
              spec.key === "extrude_curved_walls" ||
              spec.key === "semantic_blockout_colors"
            ) {
              syncScopeControls();
              if (
                spec.key === "use_geometry_script_walls" ||
                spec.key === "extrude_curved_walls" ||
                spec.key === "semantic_blockout_colors"
              ) {
                renderCanvas();
              }
            }
            scheduleCompile();
          });
          lbl.appendChild(chk);
          lbl.appendChild(el("span", "toggle-track"));
          bRow.appendChild(lbl);
          row.appendChild(bRow);

          if (studio.recipeId === "neon_material_pack" && spec.key === "save_assets") {
            row.appendChild(
              el(
                "div",
                "studio-pie-tip",
                "PIE 安全门禁：在 Play-In-Editor 运行期间开启存盘会被 L2A RiskGate 自动拦截（PIE_PERSISTENCE_BLOCKED）。"
              )
            );
          }
        } else if (spec.type === "select") {
          const head = el("div", "studio-param-head");
          head.appendChild(el("span", "studio-param-label", spec.label));
          row.appendChild(head);
          const sel = document.createElement("select");
          sel.className = "select-input";
          (spec.options || []).forEach(function (optSpec) {
            const opt = el("option", "", optSpec.label);
            opt.value = optSpec.value;
            sel.appendChild(opt);
          });
          sel.value = String(val);
          sel.addEventListener("change", function () {
            params[spec.key] = sel.value;
            if (spec.key === "floor_scope") {
              syncScopeControls();
              updateExecuteMeta();
            }
            scheduleCompile();
          });
          row.appendChild(sel);
        } else if (spec.type === "color") {
          const head = el("div", "studio-param-head");
          head.appendChild(el("span", "studio-param-label", spec.label));
          const hexBadge = el("span", "studio-param-unit", String(val || "#22d3ee"));
          head.appendChild(hexBadge);
          row.appendChild(head);

          const cRow = el("div", "studio-color-row");
          const picker = document.createElement("input");
          picker.type = "color";
          picker.className = "studio-color-picker";
          picker.value = /^#[0-9a-fA-F]{6}$/.test(String(val || "")) ? String(val) : "#22d3ee";
          picker.addEventListener("input", function () {
            params[spec.key] = picker.value;
            hexBadge.textContent = picker.value;
            scheduleCompile();
          });
          cRow.appendChild(picker);
          cRow.appendChild(el("span", "muted-note", "十六进制色彩参数"));
          row.appendChild(cRow);
        } else if (spec.type === "string") {
          const head = el("div", "studio-param-head");
          head.appendChild(el("span", "studio-param-label", spec.label));
          row.appendChild(head);
          const inp = document.createElement("input");
          inp.type = "text";
          inp.className = "text-input";
          inp.value = String(val !== undefined && val !== null ? val : "");
          inp.addEventListener("input", function () {
            params[spec.key] = inp.value;
            if (spec.key === "prefix") {
              updateExecuteMeta();
            }
            scheduleCompile();
          });
          row.appendChild(inp);
        } else {
          // number / integer 滑块 + 精确输入框
          const minV = spec.min !== null && spec.min !== undefined ? Number(spec.min) : 0;
          const maxV = spec.max !== null && spec.max !== undefined ? Number(spec.max) : 1000;
          const stepV = spec.step !== null && spec.step !== undefined ? Number(spec.step) : 1;
          const numVal = sanitizeNumericValue(val, spec, finiteNumberOr(spec.default, minV));

          const head = el("div", "studio-param-head");
          head.appendChild(el("span", "studio-param-label", spec.label));
          head.appendChild(el("span", "studio-param-unit", spec.unit ? spec.unit : ""));
          row.appendChild(head);

          const ctrl = el("div", "studio-slider-controls");
          const range = document.createElement("input");
          range.type = "range";
          range.className = "studio-range-input";
          range.min = String(minV);
          range.max = String(maxV);
          range.step = String(stepV);
          range.value = String(numVal);
          updateRangeFillStyle(range, minV, maxV, numVal);

          const numInp = document.createElement("input");
          numInp.type = "number";
          numInp.className = "text-input studio-num-input";
          numInp.min = String(minV);
          numInp.max = String(maxV);
          numInp.step = String(stepV);
          numInp.value = String(numVal);

          range.addEventListener("input", function () {
            const clean = sanitizeNumericValue(range.value, spec, finiteNumberOr(params[spec.key], numVal));
            params[spec.key] = clean;
            numInp.value = String(clean);
            updateRangeFillStyle(range, minV, maxV, clean);
            if (
              studio.recipeId === "sketch_blockout" &&
              spec.key === "default_wall_height_cm" &&
              studio.sketch.floors &&
              studio.sketch.floors.length === 1
            ) {
              studio.sketch.floors[0].height_cm = clean;
              renderFloorBar();
            }
            scheduleCompile();
          });

          numInp.addEventListener("change", function () {
            const clean = sanitizeNumericValue(numInp.value, spec, finiteNumberOr(params[spec.key], numVal));
            params[spec.key] = clean;
            numInp.value = String(clean);
            range.value = String(clean);
            updateRangeFillStyle(range, minV, maxV, clean);
            if (
              studio.recipeId === "sketch_blockout" &&
              spec.key === "default_wall_height_cm" &&
              studio.sketch.floors &&
              studio.sketch.floors.length === 1
            ) {
              studio.sketch.floors[0].height_cm = clean;
              renderFloorBar();
            }
            scheduleCompile();
          });

          ctrl.appendChild(range);
          ctrl.appendChild(numInp);
          row.appendChild(ctrl);
        }

        gBox.appendChild(row);
      });

      panel.appendChild(gBox);
    });
  }

  /* =========================================================
     5. 双轨交互画板几何、坐标映射与渲染引擎
  ========================================================= */
  function worldToScreen(wx, wy, vp) {
    return {
      sx: vp.width / 2 + (wx - vp.cx) * vp.pxPerCm,
      sy: vp.height / 2 - (wy - vp.cy) * vp.pxPerCm,
    };
  }

  function screenToWorld(sx, sy, vp) {
    return {
      wx: vp.cx + (sx - vp.width / 2) / vp.pxPerCm,
      wy: vp.cy - (sy - vp.height / 2) / vp.pxPerCm,
    };
  }

  function snapCoord(val) {
    const grid = Number(studio.sketch.grid_cm || 100);
    if (!studio.snapEnabled || !grid) {
      return Math.round(val * 10) / 10;
    }
    return Math.round(val / grid) * grid;
  }

  function computeSketchBounds2D(sk) {
    const xs = [];
    const ys = [];
    (sk.primitives || []).forEach(function (p) {
      if (p.kind === "wall") {
        xs.push(p.x1, p.x2);
        ys.push(p.y1, p.y2);
      } else {
        xs.push(p.x);
        ys.push(p.y);
      }
    });
    (sk.strokes || []).forEach(function (st) {
      (st.points || []).forEach(function (pt) {
        xs.push(pt[0]);
        ys.push(pt[1]);
      });
    });
    (sk.zones || []).forEach(function (z) {
      xs.push(z.x, z.x + z.w);
      ys.push(z.y, z.y + z.h);
    });
    (sk.labels || []).forEach(function (lb) {
      xs.push(lb.x);
      ys.push(lb.y);
    });
    const halfW = Number(sk.world_width_cm || 2400) / 2;
    const depth = Number(sk.world_depth_cm || 1800);
    let minX = -halfW;
    let maxX = halfW;
    let minY = sk.mode === "elevation_xz" ? -120 : -depth / 2;
    let maxY = sk.mode === "elevation_xz" ? depth : depth / 2;
    if (sk.mode === "elevation_xz" && Array.isArray(sk.floors) && sk.floors.length >= 2) {
      sk.floors.forEach(function (fl) {
        const z0 = finiteNumberOr(fl.elevation_cm, 0);
        const z1 = z0 + finiteNumberOr(fl.height_cm, 360);
        minY = Math.min(minY, z0 - 120);
        maxY = Math.max(maxY, z1 + 120);
      });
    }
    if (xs.length > 0 && ys.length > 0) {
      minX = Math.min(minX, Math.min.apply(null, xs) - 120);
      maxX = Math.max(maxX, Math.max.apply(null, xs) + 120);
      minY = Math.min(minY, Math.min.apply(null, ys) - 120);
      maxY = Math.max(maxY, Math.max.apply(null, ys) + 120);
    }
    return { minX: minX, maxX: maxX, minY: minY, maxY: maxY };
  }

  function fitViewportToSketch() {
    const canvas = $("studio-canvas");
    const rect = canvas ? canvas.getBoundingClientRect() : null;
    const w = rect && rect.width > 40 ? rect.width : studio.viewport.width || 640;
    const h = rect && rect.height > 40 ? rect.height : studio.viewport.height || 460;
    studio.viewport.width = w;
    studio.viewport.height = h;

    // 扣减左上角楼层胶囊/指南针安全区 (48px) 与底部悬浮胶囊工具栏安全区 (60px)，防止居中后南墙被底栏遮挡
    const padX = Math.min(40, w * 0.08);
    const padTop = Math.min(52, h * 0.14);
    const padBottom = Math.min(64, h * 0.18);
    const availW = Math.max(80, w - padX * 2);
    const availH = Math.max(80, h - padTop - padBottom);

    const bounds = computeSketchBounds2D(studio.sketch);
    const spanX = Math.max(400, bounds.maxX - bounds.minX);
    const spanY = Math.max(400, bounds.maxY - bounds.minY);
    const scaleX = (availW * 0.92) / spanX;
    const scaleY = (availH * 0.90) / spanY;
    studio.viewport.pxPerCm = Math.max(0.06, Math.min(2.2, Math.min(scaleX, scaleY)));
    studio.viewport.cx = (bounds.minX + bounds.maxX) / 2;
    // 将画布中心略微向上偏移 (padBottom - padTop)/2 像素，让实体视觉重心正好落在安全可视区内
    const verticalOffsetCm = ((padBottom - padTop) * 0.5) / studio.viewport.pxPerCm;
    studio.viewport.cy = (bounds.minY + bounds.maxY) / 2 - verticalOffsetCm;
    studio.viewport.needsFit = false;
  }

  function getCanvasPalette(forceDarkExport) {
    const theme = document.documentElement.getAttribute("data-theme") || "obsidian";
    if (!forceDarkExport && theme === "arctic-slate") {
      return {
        isLight: true,
        bgTop: "#f8fbff",
        bgBottom: "#eef4fb",
        gridMinor: "rgba(15, 23, 42, 0.08)",
        gridMajor: "rgba(2, 132, 199, 0.22)",
        axis: "rgba(2, 132, 199, 0.45)",
        groundLine: "#059669",
        wallFill: "#1e293b",
        wallStroke: "#0284c7",
        doorColor: "#d97706",
        pillarFill: "#4f46e5",
        coverFill: "#0284c7",
        lightColor: "#d97706",
        spawnColor: "#059669",
        targetColor: "#e11d48",
        labelBg: "rgba(255, 255, 255, 0.94)",
        labelBorder: "#0284c7",
        labelText: "#0f172a",
        hudBg: "rgba(255, 255, 255, 0.88)",
        hudText: "#0f172a",
        hudMuted: "#475569",
        selection: "#e11d48",
      };
    }
    return {
      isLight: false,
      bgTop: "#070d1a",
      bgBottom: "#040710",
      gridMinor: "rgba(148, 179, 219, 0.09)",
      gridMajor: "rgba(56, 189, 248, 0.22)",
      axis: "rgba(56, 189, 248, 0.42)",
      groundLine: "#10b981",
      wallFill: "#cbd5e1",
      wallStroke: "#38bdf8",
      doorColor: "#fbbf24",
      pillarFill: "#818cf8",
      coverFill: "#38bdf8",
      lightColor: "#fde047",
      spawnColor: "#34d399",
      targetColor: "#fb7185",
      labelBg: "rgba(11, 17, 30, 0.9)",
      labelBorder: "#38bdf8",
      labelText: "#f8fafc",
      hudBg: "rgba(8, 13, 24, 0.84)",
      hudText: "#f1f5f9",
      hudMuted: "#94a3b8",
      selection: "#f43f5e",
    };
  }

  function distPointToSegment(px, py, x1, y1, x2, y2) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const len2 = dx * dx + dy * dy;
    if (len2 < 1e-6) {
      return { dist: Math.hypot(px - x1, py - y1), projX: x1, projY: y1, t: 0 };
    }
    const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / len2));
    const projX = x1 + t * dx;
    const projY = y1 + t * dy;
    return { dist: Math.hypot(px - projX, py - projY), projX: projX, projY: projY, t: t };
  }

  function findNearestWallAlignment(wx, wy) {
    const activeFloor = getActiveFloor(studio.sketch);
    const fb = getFallbackFloorId(studio.sketch);
    const walls = (studio.sketch.primitives || []).filter(function (p) {
      return p.kind === "wall" && belongsToFloor(p, activeFloor.id, fb);
    });
    let best = null;
    walls.forEach(function (w) {
      const info = distPointToSegment(wx, wy, w.x1, w.y1, w.x2, w.y2);
      const threshold = Math.max(Number(w.thickness_cm || 30), 65);
      if (info.dist <= threshold && (!best || info.dist < best.dist)) {
        const dx = w.x2 - w.x1;
        const dy = w.y2 - w.y1;
        let deg = (Math.atan2(-dy, dx) * 180) / Math.PI;
        deg = ((deg % 180) + 180) % 180;
        best = {
          wall: w,
          x: Math.round(info.projX * 10) / 10,
          y: Math.round(info.projY * 10) / 10,
          angle_deg: Math.round(deg * 10) / 10,
          dist: info.dist,
        };
      }
    });
    return best;
  }

  function drawSketchScene(ctx, vp, sk, options) {
    const opts = options || {};
    const showSelection = !opts.skipSelection;
    const pal = getCanvasPalette(Boolean(opts.forceDarkExport));
    const w = vp.width;
    const h = vp.height;
    const isElev = sk.mode === "elevation_xz";

    // 1. 背景
    const bgGrad = ctx.createLinearGradient(0, 0, 0, h);
    bgGrad.addColorStop(0, pal.bgTop);
    bgGrad.addColorStop(1, pal.bgBottom);
    ctx.fillStyle = bgGrad;
    ctx.fillRect(0, 0, w, h);

    // 2. 网格与坐标轴（按缩放自适应抽稀 + 分层合批为 3 次 stroke，杜绝缩放卡顿）
    const baseGridCm = Math.max(10, Number(sk.grid_cm || 100));
    let visGridCm = baseGridCm;
    while (visGridCm * Math.max(0.01, vp.pxPerCm) < 14 && visGridCm < 4000) {
      visGridCm *= 2;
    }
    const majorCm = visGridCm * 5;
    const topLeftW = screenToWorld(0, 0, vp);
    const botRightW = screenToWorld(w, h, vp);
    const minWX = Math.floor(Math.min(topLeftW.wx, botRightW.wx) / visGridCm) * visGridCm;
    const maxWX = Math.ceil(Math.max(topLeftW.wx, botRightW.wx) / visGridCm) * visGridCm;
    const minWY = Math.floor(Math.min(topLeftW.wy, botRightW.wy) / visGridCm) * visGridCm;
    const maxWY = Math.ceil(Math.max(topLeftW.wy, botRightW.wy) / visGridCm) * visGridCm;

    ctx.save();
    // 次网格线（合批 1 次 stroke）
    ctx.strokeStyle = pal.gridMinor;
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = minWX; x <= maxWX; x += visGridCm) {
      if (x === 0 || Math.abs(x % majorCm) < 1e-3) continue;
      const sx = worldToScreen(x, 0, vp).sx;
      ctx.moveTo(sx, 0);
      ctx.lineTo(sx, h);
    }
    for (let y = minWY; y <= maxWY; y += visGridCm) {
      if (y === 0 || Math.abs(y % majorCm) < 1e-3) continue;
      const sy = worldToScreen(0, y, vp).sy;
      ctx.moveTo(0, sy);
      ctx.lineTo(w, sy);
    }
    ctx.stroke();

    // 主网格线（合批 1 次 stroke）
    ctx.strokeStyle = pal.gridMajor;
    ctx.beginPath();
    for (let x = minWX; x <= maxWX; x += visGridCm) {
      if (x === 0 || Math.abs(x % majorCm) >= 1e-3) continue;
      const sx = worldToScreen(x, 0, vp).sx;
      ctx.moveTo(sx, 0);
      ctx.lineTo(sx, h);
    }
    for (let y = minWY; y <= maxWY; y += visGridCm) {
      if (y === 0 || Math.abs(y % majorCm) >= 1e-3) continue;
      const sy = worldToScreen(0, y, vp).sy;
      ctx.moveTo(0, sy);
      ctx.lineTo(w, sy);
    }
    ctx.stroke();

    // 坐标原点轴（合批 1 次 stroke）
    ctx.strokeStyle = pal.axis;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    if (minWX <= 0 && maxWX >= 0) {
      const sx0 = worldToScreen(0, 0, vp).sx;
      ctx.moveTo(sx0, 0);
      ctx.lineTo(sx0, h);
    }
    if (minWY <= 0 && maxWY >= 0) {
      const sy0 = worldToScreen(0, 0, vp).sy;
      ctx.moveTo(0, sy0);
      ctx.lineTo(w, sy0);
    }
    ctx.stroke();

    // 立面模式高亮 Z=0 地面线与多楼层水平标高虚线
    const sortedFloors = getSortedFloors(sk);
    const activeFl = getActiveFloor(sk);
    if (isElev) {
      const gPt = worldToScreen(0, 0, vp);
      if (gPt.sy >= -20 && gPt.sy <= h + 20) {
        ctx.fillStyle = pal.isLight ? "rgba(16, 185, 129, 0.08)" : "rgba(16, 185, 129, 0.07)";
        ctx.fillRect(0, gPt.sy, w, h - gPt.sy);
        ctx.strokeStyle = pal.groundLine;
        ctx.lineWidth = 2.2;
        ctx.beginPath();
        ctx.moveTo(0, gPt.sy);
        ctx.lineTo(w, gPt.sy);
        ctx.stroke();
        ctx.fillStyle = pal.groundLine;
        ctx.font = "bold 11px Consolas, monospace";
        ctx.fillText("Z = 0 cm 地面基准线", 14, Math.max(18, gPt.sy - 7));
      }

      // 绘制各楼层标高水平虚线（含地下室负标高与顶层屋面参考线）
      if (sortedFloors.length >= 2) {
        sortedFloors.forEach(function (fl) {
          const isActFl = fl.id === activeFl.id;
          const elevPt = worldToScreen(0, fl.elevation_cm, vp);
          if (elevPt.sy >= -20 && elevPt.sy <= h + 20) {
            ctx.save();
            ctx.strokeStyle = isActFl
              ? pal.wallStroke
              : pal.isLight
              ? "rgba(2, 132, 199, 0.45)"
              : "rgba(148, 163, 184, 0.52)";
            ctx.lineWidth = isActFl ? 1.8 : 1.15;
            ctx.setLineDash(isActFl ? [8, 4] : [5, 5]);
            ctx.beginPath();
            ctx.moveTo(0, elevPt.sy);
            ctx.lineTo(w, elevPt.sy);
            ctx.stroke();
            ctx.setLineDash([]);

            const badgeTxt =
              fl.id +
              " · Z=" +
              Math.round(fl.elevation_cm) +
              " cm (H=" +
              Math.round(fl.height_cm) +
              ")";
            ctx.font = "bold 10px Consolas, 'Microsoft YaHei UI', monospace";
            const bw = ctx.measureText(badgeTxt).width + 12;
            const bx = 12;
            const by = fl.elevation_cm === 0 ? elevPt.sy + 4 : elevPt.sy - 19;
            ctx.fillStyle = pal.hudBg;
            ctx.strokeStyle = isActFl ? pal.wallStroke : pal.gridMajor;
            ctx.lineWidth = 1;
            roundRectPath(ctx, bx, by, bw, 16, 4);
            ctx.fill();
            ctx.stroke();
            ctx.fillStyle = isActFl ? pal.wallStroke : pal.hudText;
            ctx.fillText(badgeTxt, bx + 6, by + 11.5);
            ctx.restore();
          }
        });
        const topFl = sortedFloors[sortedFloors.length - 1];
        const roofZ = Number(topFl.elevation_cm) + Number(topFl.height_cm);
        const roofPt = worldToScreen(0, roofZ, vp);
        if (roofPt.sy >= -20 && roofPt.sy <= h + 20) {
          ctx.save();
          ctx.strokeStyle = pal.isLight ? "rgba(100, 116, 139, 0.4)" : "rgba(148, 163, 184, 0.36)";
          ctx.lineWidth = 1;
          ctx.setLineDash([3, 5]);
          ctx.beginPath();
          ctx.moveTo(0, roofPt.sy);
          ctx.lineTo(w, roofPt.sy);
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = pal.hudMuted;
          ctx.font = "10px Consolas, monospace";
          ctx.fillText("屋顶参考 Z=" + Math.round(roofZ) + " cm", 14, Math.max(14, roofPt.sy - 5));
          ctx.restore();
        }
      }
    } else {
      const originS = worldToScreen(0, 0, vp);
      ctx.strokeStyle = pal.axis;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.arc(originS.sx, originS.sy, 6, 0, Math.PI * 2);
      ctx.stroke();
    }
    ctx.restore();

    const targetFloorId = !isElev ? opts.renderFloorId || activeFl.id : null;
    const renderSlice = !isElev ? filterSketchByFloor(sk, targetFloorId) : sk;
    const lowerFloor =
      !isElev && !opts.skipOnionSkin && !opts.renderFloorId && studio.onionSkinEnabled
        ? getLowerAdjacentFloor(sk, targetFloorId)
        : null;

    // 2.5 洋葱皮透视层（俯视 XY 下淡显相邻下层结构，虚线不可选中）
    let drewOnion = false;
    if (lowerFloor) {
      const lowerSlice = filterSketchByFloor(sk, lowerFloor.id);
      if (
        lowerSlice.primitives.length > 0 ||
        lowerSlice.strokes.length > 0 ||
        lowerSlice.zones.length > 0
      ) {
        drewOnion = true;
        ctx.save();
        ctx.globalAlpha = pal.isLight ? 0.24 : 0.22;
        drawSketchEntitiesPass(ctx, vp, lowerSlice, isElev, pal, false, true);
        ctx.restore();
      }
    }

    // 3-6. 当前楼层（或立面全量）实体绘制
    drawSketchEntitiesPass(ctx, vp, renderSlice, isElev, pal, showSelection, false, sk, targetFloorId);

    // 6.5 智能对齐参考线（拖拽对齐时绘制青色虚线辅助）
    if (!opts.skipInteraction && Array.isArray(studio.activeSnapGuides) && studio.activeSnapGuides.length > 0) {
      ctx.save();
      ctx.strokeStyle = "#22d3ee";
      ctx.lineWidth = 1.25;
      ctx.setLineDash([5, 4]);
      studio.activeSnapGuides.forEach(function (g) {
        ctx.beginPath();
        if (g.axis === "x") {
          const sx = worldToScreen(g.value, 0, vp).sx;
          ctx.moveTo(sx, 0);
          ctx.lineTo(sx, h);
        } else {
          const sy = worldToScreen(0, g.value, vp).sy;
          ctx.moveTo(0, sy);
          ctx.lineTo(w, sy);
        }
        ctx.stroke();
      });
      ctx.restore();
    }

    // 6.8 选中图元 8 控制点缩放 + 旋转 Transform Gizmo
    if (showSelection && !opts.skipInteraction) {
      drawTransformGizmo(ctx, vp, pal);
    }

    // 7. 实时绘图预览 ghost
    if (!opts.skipInteraction && studio.interaction) {
      drawInteractionPreview(ctx, vp, pal);
    }

    // 8. 空画板 / 空楼层引导提示（上移避开原点 UE5 镜头图标，极简模式文案匹配底部悬浮工具栏）
    const isMinimalUi =
      typeof document !== "undefined" &&
      Boolean(document.body && document.body.classList) &&
      !document.body.classList.contains("dev-mode");
    if (
      !opts.skipEmptyHint &&
      (renderSlice.primitives || []).length === 0 &&
      (renderSlice.strokes || []).length === 0 &&
      (renderSlice.zones || []).length === 0 &&
      (renderSlice.labels || []).length === 0
    ) {
      ctx.save();
      ctx.fillStyle = pal.hudMuted;
      ctx.font = "600 13px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
      ctx.textAlign = "center";
      const hintY = Math.max(96, h / 2 - 44);
      if (!isElev && sortedFloors.length >= 2) {
        const hasLower = Boolean(getLowerAdjacentFloor(sk, activeFl.id));
        ctx.fillText(
          hasLower
            ? "当前楼层 " + activeFl.id + " 为空白：可直接绘制，或点左上角楼层胶囊「复制下层墙/柱」"
            : "当前楼层 " + activeFl.id + " 为空白：点击底部「墙/门 W · 语义块 R · 画笔 P」开始绘制",
          w / 2,
          hintY
        );
      } else {
        ctx.fillText(
          isMinimalUi
            ? "点击底部「墙/门 W · 语义块 R · 画笔 P」自由绘制，或顶栏切换示例场景"
            : "点击上方「墙/梁 · 门洞 · 柱子 · 掩体 · ★自定义 · 画笔」绘制，或右上角载入示例草图",
          w / 2,
          hintY
        );
      }
      ctx.font = "11px Consolas, monospace";
      ctx.fillText("滚轮缩放 · 右键或空格拖拽平移 · Ctrl+Z 撤销 · 坐标数学向上为正 (cm)", w / 2, hintY + 22);
      ctx.restore();
    }

    // 8.5 左上角当前楼层与洋葱皮状态角标（极简模式左上角已有 DOM 楼层胶囊，避免双重文字重叠；洋葱皮角标上移至底栏上方）
    if (!isElev && sortedFloors.length >= 2 && !opts.hideFloorBadge) {
      const curFlObj =
        sortedFloors.find(function (fl) {
          return fl.id === targetFloorId;
        }) || activeFl;
      ctx.save();
      if (!isMinimalUi) {
        const topY = opts.topHudOffset || 14;
        const flLabel =
          curFlObj.id +
          "  |  UE_Z " +
          Math.round(curFlObj.elevation_cm) +
          "–" +
          Math.round(curFlObj.elevation_cm + curFlObj.height_cm) +
          " cm  (H=" +
          Math.round(curFlObj.height_cm) +
          ")";
        ctx.font = "bold 11px Consolas, 'Microsoft YaHei UI', sans-serif";
        const tw = ctx.measureText(flLabel).width;
        const bw = tw + 18;
        ctx.fillStyle = pal.hudBg;
        ctx.strokeStyle = pal.wallStroke;
        ctx.lineWidth = 1.1;
        roundRectPath(ctx, 14, topY, bw, 25, 6);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = pal.hudText;
        ctx.fillText(flLabel, 23, topY + 16.5);
      }
      if (drewOnion && lowerFloor) {
        const onionTxt = "洋葱皮参考：" + lowerFloor.id + "（虚影不可选中）";
        const onionY = isMinimalUi ? Math.max(48, h - 76) : h - 30;
        ctx.font = "10px 'Microsoft YaHei UI', sans-serif";
        const ow = ctx.measureText(onionTxt).width + 14;
        ctx.fillStyle = pal.hudBg;
        ctx.strokeStyle = pal.gridMajor;
        ctx.lineWidth = 1;
        roundRectPath(ctx, 14, onionY, ow, 20, 5);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = pal.hudMuted;
        ctx.fillText(onionTxt, 21, onionY + 13.5);
      }
      ctx.restore();
    }

    // 9. 右上角精致指南针 / 轴向指示器
    drawCompassHud(ctx, w, isElev, pal, opts.topHudOffset || 14, Boolean(opts.compactCompass));
  }

  function drawSketchEntitiesPass(ctx, vp, sk, isElev, pal, showSelection, ghostMode, fullSketch, targetFloorId) {
    // 3. 语义分区 zones（左下角最小点 x, y）
    (sk.zones || []).forEach(function (z) {
      const tl = worldToScreen(z.x, z.y + z.h, vp);
      const rw = z.w * vp.pxPerCm;
      const rh = z.h * vp.pxPerCm;
      const color = ghostMode ? "#94a3b8" : z.color_hex || "#6366f1";
      ctx.save();
      ctx.fillStyle = color;
      if (!ghostMode) {
        ctx.globalAlpha = pal.isLight ? 0.12 : 0.14;
        ctx.fillRect(tl.sx, tl.sy, rw, rh);
        ctx.globalAlpha = 0.85;
      }
      ctx.strokeStyle = color;
      ctx.lineWidth = ghostMode ? 1.1 : 1.6;
      ctx.setLineDash([6, 4]);
      ctx.strokeRect(tl.sx, tl.sy, rw, rh);
      ctx.setLineDash([]);
      if (!ghostMode) {
        ctx.fillStyle = pal.isLight ? "#0f172a" : "#f8fafc";
        ctx.font = "600 11px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
        ctx.fillText(z.label || z.id, tl.sx + 7, tl.sy + 16);
      }
      if (showSelection && !ghostMode && isSelected("zone", z.id)) {
        drawSelectionOutlineRect(ctx, tl.sx - 3, tl.sy - 3, rw + 6, rh + 6, pal.selection);
      }
      ctx.restore();
    });

    // 4. 自由造型笔划 strokes
    (sk.strokes || []).forEach(function (st) {
      drawSingleStroke(ctx, vp, st, pal, showSelection && !ghostMode && isSelected("stroke", st.id), ghostMode);
    });

    // 4.8 客户端同层语义聚类：多块同名相连图元自动融合，压制重叠杂乱子标签并在外围渲染唯一聚合标签
    const semInfo =
      !isElev && !ghostMode && fullSketch
        ? computeClientSemanticClusters(fullSketch, targetFloorId)
        : { clusters: [], primToCluster: {} };

    // 5. 结构图元 primitives
    (sk.primitives || []).forEach(function (prim) {
      const cl = semInfo.primToCluster[prim.id];
      const suppressLabel = Boolean(cl && cl.count >= 2);
      drawSinglePrimitive(
        ctx,
        vp,
        prim,
        isElev,
        pal,
        showSelection && !ghostMode && isSelected("primitive", prim.id),
        ghostMode,
        suppressLabel,
        cl
      );
    });

    // 5.5 语义融合体整体包络虚线框与唯一聚合标签胶囊
    if (!ghostMode && semInfo.clusters.length > 0) {
      semInfo.clusters.forEach(function (cl) {
        if (cl.count < 2) return;
        const tl = worldToScreen(cl.minX, cl.maxY, vp);
        const br = worldToScreen(cl.maxX, cl.minY, vp);
        const rw = Math.max(20, br.sx - tl.sx);
        const rh = Math.max(20, br.sy - tl.sy);
        const cSc = worldToScreen(cl.cx, cl.cy, vp);
        ctx.save();
        ctx.strokeStyle = cl.colorHex;
        ctx.globalAlpha = 0.72;
        ctx.lineWidth = 1.6;
        ctx.setLineDash([7, 4]);
        roundRectPath(ctx, tl.sx - 5, tl.sy - 5, rw + 10, rh + 10, 8);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.globalAlpha = 1;
        const vTag = cl.hasVerticalLink ? " ⇅跨层" : cl.linkVertical ? " ⇅" : "";
        const pillText = cl.name + " · " + cl.count + "块融合 · H" + cl.maxHeightCm + vTag;
        drawCustomLabelPill(ctx, cSc.sx, tl.sy - 14, pillText, cl.colorHex, pal, false);
        ctx.restore();
      });
    }

    // 6. 文字标注 labels（洋葱皮模式省略标注以防视觉干扰）
    if (ghostMode) return;
    (sk.labels || []).forEach(function (lb) {
      const p = worldToScreen(lb.x, lb.y, vp);
      ctx.save();
      ctx.font = "600 11.5px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
      const txt = lb.text || "标注";
      const tw = ctx.measureText(txt).width;
      const pw = tw + 14;
      const ph = 22;
      const bx = p.sx + 8;
      const by = p.sy - 24;

      ctx.fillStyle = pal.wallStroke;
      ctx.beginPath();
      ctx.arc(p.sx, p.sy, 4, 0, Math.PI * 2);
      ctx.fill();

      ctx.strokeStyle = pal.labelBorder;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(p.sx, p.sy);
      ctx.lineTo(bx, by + ph / 2);
      ctx.stroke();

      const labelSelected = showSelection && isSelected("label", lb.id);
      ctx.fillStyle = pal.labelBg;
      ctx.strokeStyle = labelSelected ? pal.selection : pal.labelBorder;
      ctx.lineWidth = labelSelected ? 2 : 1.1;
      roundRectPath(ctx, bx, by, pw, ph, 6);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = pal.labelText;
      ctx.fillText(txt, bx + 7, by + 15);
      ctx.restore();
    });
  }

  function isSelected(kindGroup, id) {
    return Boolean(studio.selectedItem && studio.selectedItem.group === kindGroup && studio.selectedItem.id === id);
  }

  function roundRectPath(ctx, x, y, w, h, r) {
    const rad = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.arcTo(x + w, y, x + w, y + h, rad);
    ctx.arcTo(x + w, y + h, x, y + h, rad);
    ctx.arcTo(x, y + h, x, y, rad);
    ctx.arcTo(x, y, x + w, y, rad);
    ctx.closePath();
  }

  function drawSelectionOutlineRect(ctx, x, y, w, h, color) {
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.8;
    ctx.setLineDash([4, 3]);
    ctx.strokeRect(x, y, w, h);
    ctx.restore();
  }

  function drawSingleStroke(ctx, vp, st, pal, selected, ghostMode) {
    const pts = st.points || [];
    if (pts.length === 0) return;
    ctx.save();
    const color = ghostMode ? "#94a3b8" : st.color_hex || "#22d3ee";
    ctx.strokeStyle = selected ? pal.selection : color;
    ctx.lineWidth = ghostMode ? 2 : Math.max(2, Number(st.width_px || 4));
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    if (ghostMode) {
      ctx.setLineDash([6, 5]);
    } else if (st.role === "path") {
      ctx.setLineDash([9, 6]);
    } else if (st.role === "accent") {
      ctx.shadowColor = color;
      ctx.shadowBlur = 8;
    }

    const scrPts = pts.map(function (pt) {
      return worldToScreen(pt[0], pt[1], vp);
    });
    traceSmoothPath2D(ctx, scrPts, Boolean(st.closed && pts.length >= 3));
    if (st.closed && pts.length >= 3) {
      if (!ghostMode) {
        ctx.save();
        ctx.fillStyle = color;
        ctx.globalAlpha = 0.16;
        ctx.fill();
        ctx.restore();
      }
    }
    ctx.stroke();

    if (st.role === "path" && !st.closed && pts.length >= 2) {
      const tail = worldToScreen(pts[pts.length - 1][0], pts[pts.length - 1][1], vp);
      const prev = worldToScreen(pts[pts.length - 2][0], pts[pts.length - 2][1], vp);
      const ang = Math.atan2(tail.sy - prev.sy, tail.sx - prev.sx);
      ctx.setLineDash([]);
      ctx.fillStyle = selected ? pal.selection : color;
      ctx.beginPath();
      ctx.moveTo(tail.sx, tail.sy);
      ctx.lineTo(tail.sx - 10 * Math.cos(ang - 0.45), tail.sy - 10 * Math.sin(ang - 0.45));
      ctx.lineTo(tail.sx - 10 * Math.cos(ang + 0.45), tail.sy - 10 * Math.sin(ang + 0.45));
      ctx.closePath();
      ctx.fill();
    }
    if (!ghostMode && st.label) {
      const sb = computePointsBounds(pts);
      const midPt = st.closed ? worldToScreen(sb.cx, sb.cy, vp) : worldToScreen(pts[Math.floor(pts.length / 2)][0], pts[Math.floor(pts.length / 2)][1], vp);
      drawCustomLabelPill(ctx, midPt.sx, midPt.sy, st.label, selected ? pal.selection : color, pal, false);
    }
    ctx.restore();
  }

  function drawCustomLabelPill(ctx, cx, cy, rawName, borderColor, pal, ghostMode) {
    const fullName = String(rawName || "自定义");
    const shortName = fullName.length > 26 ? fullName.slice(0, 25) + "…" : fullName;
    ctx.save();
    ctx.font = ghostMode
      ? "600 9.5px 'Segoe UI', 'Microsoft YaHei UI', sans-serif"
      : "bold 10.5px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
    const tw = ctx.measureText(shortName).width;
    const pw = tw + 12;
    const ph = ghostMode ? 16 : 18;
    const bx = cx - pw / 2;
    const by = cy - ph / 2;
    if (!ghostMode) {
      ctx.fillStyle = pal.labelBg;
      ctx.strokeStyle = borderColor;
      ctx.lineWidth = 1.1;
      roundRectPath(ctx, bx, by, pw, ph, 5);
      ctx.fill();
      ctx.stroke();
    }
    ctx.fillStyle = ghostMode ? (pal.isLight ? "#334155" : "#cbd5e1") : pal.labelText;
    ctx.textAlign = "center";
    ctx.fillText(shortName, cx, by + (ghostMode ? 11.5 : 13));
    ctx.restore();
  }

  function drawSinglePrimitive(ctx, vp, prim, isElev, pal, selected, ghostMode, suppressLabel, semCluster) {
    const kind = prim.kind;
    ctx.save();

    if (kind === "wall") {
      const s1 = worldToScreen(prim.x1, prim.y1, vp);
      const s2 = worldToScreen(prim.x2, prim.y2, vp);
      const thickPx = Math.max(5, Number(prim.thickness_cm || 30) * vp.pxPerCm);
      if (ghostMode) {
        ctx.lineCap = "square";
        ctx.strokeStyle = pal.isLight ? "#475569" : "#94a3b8";
        ctx.lineWidth = Math.max(3, thickPx * 0.78);
        ctx.setLineDash([8, 5]);
        ctx.beginPath();
        ctx.moveTo(s1.sx, s1.sy);
        ctx.lineTo(s2.sx, s2.sy);
        ctx.stroke();
        ctx.restore();
        return;
      }
      ctx.lineCap = "square";
      ctx.strokeStyle = selected ? pal.selection : pal.wallStroke;
      ctx.lineWidth = thickPx + (selected ? 4 : 2);
      ctx.beginPath();
      ctx.moveTo(s1.sx, s1.sy);
      ctx.lineTo(s2.sx, s2.sy);
      ctx.stroke();

      ctx.strokeStyle = pal.wallFill;
      ctx.lineWidth = Math.max(3, thickPx - 1.5);
      ctx.beginPath();
      ctx.moveTo(s1.sx, s1.sy);
      ctx.lineTo(s2.sx, s2.sy);
      ctx.stroke();

      if (selected) {
        [s1, s2].forEach(function (ep) {
          ctx.fillStyle = pal.selection;
          ctx.beginPath();
          ctx.arc(ep.sx, ep.sy, 5, 0, Math.PI * 2);
          ctx.fill();
        });
      }
      ctx.restore();
      return;
    }

    if (kind === "custom") {
      const color = ghostMode ? "#94a3b8" : sanitizeHexColor(prim.color_hex, "#f59e0b");
      const border = selected ? pal.selection : color;
      if (!isElev && prim.shape_mode === "polygon" && Array.isArray(prim.points) && prim.points.length >= 3) {
        const pts = prim.points;
        ctx.beginPath();
        const s0 = worldToScreen(pts[0][0], pts[0][1], vp);
        ctx.moveTo(s0.sx, s0.sy);
        for (let i = 1; i < pts.length; i += 1) {
          const si = worldToScreen(pts[i][0], pts[i][1], vp);
          ctx.lineTo(si.sx, si.sy);
        }
        ctx.closePath();
        if (!ghostMode) {
          ctx.fillStyle = color;
          ctx.globalAlpha = pal.isLight ? 0.2 : 0.24;
          ctx.fill();
          ctx.globalAlpha = 1;
        }
        ctx.strokeStyle = border;
        ctx.lineWidth = selected ? 2.6 : 1.9;
        ctx.setLineDash([6, 3]);
        ctx.stroke();
        ctx.setLineDash([]);
        const b = computePointsBounds(pts);
        const cSc = worldToScreen(b.cx, b.cy, vp);
        if (!suppressLabel) {
          const lbl = prim.name + (semCluster && semCluster.hasVerticalLink ? " ⇅跨层" : prim.link_vertical ? " ⇅" : "");
          drawCustomLabelPill(ctx, cSc.sx, cSc.sy, lbl, border, pal, ghostMode);
        }
        ctx.restore();
        return;
      }
      if (!isElev && prim.shape_mode === "polyline" && Array.isArray(prim.points) && prim.points.length >= 2) {
        const pts = prim.points;
        const thickPx = Math.max(8, Number(prim.thickness_cm || 50) * vp.pxPerCm);
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        const scrPts = pts.map(function (pt) {
          return worldToScreen(pt[0], pt[1], vp);
        });
        traceSmoothPath2D(ctx, scrPts, false);
        ctx.strokeStyle = border;
        ctx.lineWidth = thickPx + (selected ? 4 : 2);
        ctx.stroke();
        if (!ghostMode) {
          ctx.strokeStyle = color;
          ctx.globalAlpha = 0.42;
          ctx.lineWidth = Math.max(4, thickPx - 2);
          ctx.stroke();
          ctx.globalAlpha = 1;
        }
        const midPt = pts[Math.floor(pts.length / 2)];
        const mSc = worldToScreen(midPt[0], midPt[1], vp);
        if (!suppressLabel) {
          const lbl = prim.name + (semCluster && semCluster.hasVerticalLink ? " ⇅跨层" : prim.link_vertical ? " ⇅" : "");
          drawCustomLabelPill(ctx, mSc.sx, mSc.sy, lbl, border, pal, ghostMode);
        }
        ctx.restore();
        return;
      }
      if (isElev) {
        const yBase = Math.max(0, Number(prim.y || 0));
        const cw = Number(prim.width_cm || 120);
        const ch = Number(prim.height_cm || 120);
        const tl = worldToScreen(prim.x - cw / 2, yBase + ch, vp);
        const pw = Math.max(24, cw * vp.pxPerCm);
        const ph = Math.max(22, ch * vp.pxPerCm);
        const drawX = cw * vp.pxPerCm < 24 ? worldToScreen(prim.x, yBase + ch / 2, vp).sx - pw / 2 : tl.sx;
        const drawY = ch * vp.pxPerCm < 22 ? worldToScreen(prim.x, yBase + ch / 2, vp).sy - ph / 2 : tl.sy;
        const midX = drawX + pw / 2;
        const midY = drawY + ph / 2;
        ctx.save();
        ctx.translate(midX, midY);
        ctx.rotate((-Number(prim.angle_deg || 0) * Math.PI) / 180);
        if (!ghostMode) {
          ctx.fillStyle = color;
          ctx.globalAlpha = pal.isLight ? 0.16 : 0.19;
          roundRectPath(ctx, -pw / 2, -ph / 2, pw, ph, 6);
          ctx.fill();
          ctx.globalAlpha = 1;
        }
        ctx.strokeStyle = border;
        ctx.lineWidth = selected ? 2.5 : 1.7;
        ctx.setLineDash([5, 3]);
        roundRectPath(ctx, -pw / 2, -ph / 2, pw, ph, 6);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.restore();
        drawCustomLabelPill(ctx, midX, midY, prim.name, border, pal, ghostMode);
        ctx.restore();
        return;
      }

      const cPt = worldToScreen(prim.x, prim.y, vp);
      const pw = Math.max(26, Number(prim.width_cm || 120) * vp.pxPerCm);
      const pd = Math.max(24, Number(prim.depth_cm || 120) * vp.pxPerCm);
      const isCircle = prim.shape_mode === "circle";
      ctx.save();
      ctx.translate(cPt.sx, cPt.sy);
      ctx.rotate((Number(prim.angle_deg || 0) * Math.PI) / 180);
      if (!ghostMode) {
        ctx.fillStyle = color;
        ctx.globalAlpha = pal.isLight ? 0.16 : 0.22;
        if (isCircle) {
          ctx.beginPath();
          ctx.ellipse(0, 0, pw / 2, pd / 2, 0, 0, Math.PI * 2);
          ctx.fill();
        } else {
          roundRectPath(ctx, -pw / 2, -pd / 2, pw, pd, 6);
          ctx.fill();
        }
        ctx.globalAlpha = 1;
      }
      ctx.strokeStyle = border;
      ctx.lineWidth = selected ? 2.6 : 1.8;
      if (!isCircle) ctx.setLineDash([5, 3]);
      if (isCircle) {
        ctx.beginPath();
        ctx.ellipse(0, 0, pw / 2, pd / 2, 0, 0, Math.PI * 2);
        ctx.stroke();
      } else {
        roundRectPath(ctx, -pw / 2, -pd / 2, pw, pd, 6);
        ctx.stroke();
      }
      ctx.setLineDash([]);
      // 菱形语义徽记
      const dr = Math.max(4.5, Math.min(8, Math.min(pw, pd) * 0.18));
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.moveTo(0, -pd / 2 + dr + 3);
      ctx.lineTo(dr * 0.72, -pd / 2 + dr * 1.7 + 3);
      ctx.lineTo(0, -pd / 2 + dr * 2.4 + 3);
      ctx.lineTo(-dr * 0.72, -pd / 2 + dr * 1.7 + 3);
      ctx.closePath();
      ctx.fill();
      ctx.restore();

      if (!suppressLabel) {
        const labelY = pd >= 42 ? cPt.sy + 4 : cPt.sy - pd / 2 - 11;
        const lbl = prim.name + (semCluster && semCluster.hasVerticalLink ? " ⇅跨层" : prim.link_vertical ? " ⇅" : "");
        drawCustomLabelPill(ctx, cPt.sx, labelY, lbl, border, pal, ghostMode);
      }
      ctx.restore();
      return;
    }

    if (kind === "stair") {
      const style = prim.style === "spiral" ? "spiral" : "straight";
      const sCol = ghostMode ? "#94a3b8" : pal.isLight ? "#059669" : "#34d399";
      const border = selected ? pal.selection : sCol;
      if (isElev) {
        const yBase = Math.max(0, Number(prim.y || 0));
        const sd = Number(prim.depth_cm || 260);
        const sh = Number(prim.height_cm || 360);
        const steps = Math.max(3, Math.min(16, Number(prim.steps || 8)));
        const runI = sd / steps;
        const riseI = sh / steps;
        ctx.save();
        ctx.fillStyle = sCol;
        ctx.strokeStyle = border;
        ctx.lineWidth = selected ? 2.2 : 1.3;
        for (let i = 0; i < steps; i += 1) {
          const tl = worldToScreen(prim.x - sd / 2 + i * runI, yBase + (i + 1) * riseI, vp);
          const sw = Math.max(4, runI * vp.pxPerCm);
          const sph = Math.max(3, riseI * vp.pxPerCm);
          if (!ghostMode) {
            ctx.globalAlpha = 0.42;
            ctx.fillRect(tl.sx, tl.sy, sw, sph);
            ctx.globalAlpha = 1;
          }
          ctx.strokeRect(tl.sx, tl.sy, sw, sph);
        }
        ctx.restore();
        ctx.restore();
        return;
      }

      const cPt = worldToScreen(prim.x, prim.y, vp);
      const pw = Math.max(24, Number(prim.width_cm || 140) * vp.pxPerCm);
      const pd = Math.max(28, Number(prim.depth_cm || 260) * vp.pxPerCm);
      const steps = Math.max(3, Math.min(16, Number(prim.steps || 8)));
      ctx.save();
      ctx.translate(cPt.sx, cPt.sy);
      ctx.rotate((Number(prim.angle_deg || 0) * Math.PI) / 180);
      if (style === "spiral") {
        const radPx = Math.max(16, Math.min(pw, pd) / 2);
        if (!ghostMode) {
          ctx.fillStyle = sCol;
          ctx.globalAlpha = pal.isLight ? 0.14 : 0.16;
          ctx.beginPath();
          ctx.arc(0, 0, radPx, 0, Math.PI * 2);
          ctx.fill();
          ctx.globalAlpha = 1;
        }
        ctx.strokeStyle = border;
        ctx.lineWidth = selected ? 2.4 : 1.7;
        ctx.beginPath();
        ctx.arc(0, 0, radPx, 0, Math.PI * 2);
        ctx.stroke();
        const dir = prim.clockwise === false ? -1 : 1;
        ctx.lineWidth = 1.1;
        for (let i = 0; i < steps; i += 1) {
          const a = (dir * (300 * i) / steps) * (Math.PI / 180);
          ctx.beginPath();
          ctx.moveTo(0, 0);
          ctx.lineTo(Math.cos(a) * radPx, Math.sin(a) * radPx);
          ctx.stroke();
        }
        ctx.fillStyle = sCol;
        ctx.beginPath();
        ctx.arc(0, 0, Math.max(3.5, radPx * 0.22), 0, Math.PI * 2);
        ctx.fill();
        if (!ghostMode) {
          ctx.fillStyle = pal.labelText;
          ctx.font = "bold 9.5px Consolas, sans-serif";
          ctx.textAlign = "center";
          ctx.fillText(dir > 0 ? "↻" + steps : "↺" + steps, 0, radPx + 11);
        }
      } else {
        if (!ghostMode) {
          ctx.fillStyle = sCol;
          ctx.globalAlpha = pal.isLight ? 0.14 : 0.16;
          ctx.fillRect(-pw / 2, -pd / 2, pw, pd);
          ctx.globalAlpha = 1;
        }
        ctx.strokeStyle = border;
        ctx.lineWidth = selected ? 2.4 : 1.7;
        ctx.strokeRect(-pw / 2, -pd / 2, pw, pd);
        ctx.lineWidth = 1;
        for (let i = 1; i < steps; i += 1) {
          const yy = pd / 2 - (pd * i) / steps;
          ctx.beginPath();
          ctx.moveTo(-pw / 2, yy);
          ctx.lineTo(pw / 2, yy);
          ctx.stroke();
        }
        // 上行方向箭头（指向画布 +Y 即屏幕 -Y）
        ctx.strokeStyle = sCol;
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        ctx.moveTo(0, pd * 0.34);
        ctx.lineTo(0, -pd * 0.34);
        ctx.lineTo(-5, -pd * 0.22);
        ctx.moveTo(0, -pd * 0.34);
        ctx.lineTo(5, -pd * 0.22);
        ctx.stroke();
      }
      ctx.restore();
      ctx.restore();
      return;
    }

    if (kind === "opening") {
      if (isElev) {
        ctx.restore();
        return;
      }
      const oCol = ghostMode ? "#94a3b8" : pal.isLight ? "#0f766e" : "#2dd4bf";
      const border = selected ? pal.selection : oCol;
      const cPt = worldToScreen(prim.x, prim.y, vp);
      const pw = Math.max(22, Number(prim.width_cm || 220) * vp.pxPerCm);
      const pd = Math.max(22, Number(prim.depth_cm || 260) * vp.pxPerCm);
      ctx.save();
      ctx.translate(cPt.sx, cPt.sy);
      ctx.rotate((Number(prim.angle_deg || 0) * Math.PI) / 180);
      if (!ghostMode) {
        ctx.fillStyle = pal.isLight ? "rgba(15, 118, 110, 0.08)" : "rgba(2, 6, 23, 0.65)";
        ctx.fillRect(-pw / 2, -pd / 2, pw, pd);
      }
      ctx.strokeStyle = border;
      ctx.lineWidth = selected ? 2.4 : 1.5;
      ctx.setLineDash([5, 4]);
      ctx.strokeRect(-pw / 2, -pd / 2, pw, pd);
      // 对角交叉虚线表示开洞空井
      ctx.globalAlpha = ghostMode ? 0.35 : 0.62;
      ctx.beginPath();
      ctx.moveTo(-pw / 2, -pd / 2);
      ctx.lineTo(pw / 2, pd / 2);
      ctx.moveTo(pw / 2, -pd / 2);
      ctx.lineTo(-pw / 2, pd / 2);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.globalAlpha = 1;

      // 绘制护栏实线边（留空 open_side 方向）
      if (prim.has_railing !== false && !ghostMode) {
        const openSide = String(prim.open_side || "none").toLowerCase();
        ctx.strokeStyle = selected ? pal.selection : "#fbbf24";
        ctx.lineWidth = 2.6;
        const drawBar = function (x1, y1, x2, y2) {
          ctx.beginPath();
          ctx.moveTo(x1, y1);
          ctx.lineTo(x2, y2);
          ctx.stroke();
        };
        if (openSide !== "north") drawBar(-pw / 2, -pd / 2, pw / 2, -pd / 2);
        if (openSide !== "south") drawBar(-pw / 2, pd / 2, pw / 2, pd / 2);
        if (openSide !== "east") drawBar(pw / 2, -pd / 2, pw / 2, pd / 2);
        if (openSide !== "west") drawBar(-pw / 2, -pd / 2, -pw / 2, pd / 2);
      }
      ctx.restore();
      if (!ghostMode) {
        drawCustomLabelPill(ctx, cPt.sx, cPt.sy, "开洞", border, pal, false);
      }
      ctx.restore();
      return;
    }

    if (isElev) {
      const yBase = Math.max(0, Number(prim.y || 0));
      if (kind === "pillar") {
        const diam = 2 * Number(prim.radius_cm || 45);
        const hCm = Number(prim.height_cm || 360);
        const tl = worldToScreen(prim.x - diam / 2, yBase + hCm, vp);
        const pw = Math.max(6, diam * vp.pxPerCm);
        const ph = Math.max(6, hCm * vp.pxPerCm);
        ctx.fillStyle = pal.pillarFill;
        ctx.globalAlpha = 0.72;
        ctx.fillRect(tl.sx, tl.sy, pw, ph);
        ctx.globalAlpha = 1;
        ctx.strokeStyle = selected ? pal.selection : pal.pillarFill;
        ctx.lineWidth = selected ? 2.2 : 1.4;
        ctx.strokeRect(tl.sx, tl.sy, pw, ph);
      } else if (kind === "door") {
        const dw = Number(prim.width_cm || 220);
        const dh = Number(prim.height_cm || 260);
        const tl = worldToScreen(prim.x - dw / 2, yBase + dh, vp);
        const pw = Math.max(10, dw * vp.pxPerCm);
        const ph = Math.max(12, dh * vp.pxPerCm);
        ctx.strokeStyle = selected ? pal.selection : pal.doorColor;
        ctx.lineWidth = 2.4;
        if (prim.style === "arch" && ph > pw * 0.5) {
          const rArch = pw * 0.5;
          ctx.beginPath();
          ctx.moveTo(tl.sx, tl.sy + ph);
          ctx.lineTo(tl.sx, tl.sy + rArch);
          ctx.arc(tl.sx + rArch, tl.sy + rArch, rArch, Math.PI, 0, false);
          ctx.lineTo(tl.sx + pw, tl.sy + ph);
          ctx.closePath();
          ctx.stroke();
        } else {
          ctx.strokeRect(tl.sx, tl.sy, pw, ph);
        }
      } else if (kind === "window") {
        const ww = Number(prim.width_cm || 180);
        const wh = Number(prim.height_cm || 140);
        const tl = worldToScreen(prim.x - ww / 2, yBase + wh, vp);
        const pw = Math.max(10, ww * vp.pxPerCm);
        const ph = Math.max(10, wh * vp.pxPerCm);
        ctx.fillStyle = "rgba(56, 189, 248, 0.22)";
        ctx.fillRect(tl.sx, tl.sy, pw, ph);
        ctx.strokeStyle = selected ? pal.selection : "#38bdf8";
        ctx.lineWidth = 2.2;
        ctx.strokeRect(tl.sx, tl.sy, pw, ph);
        ctx.beginPath();
        ctx.moveTo(tl.sx + pw / 2, tl.sy);
        ctx.lineTo(tl.sx + pw / 2, tl.sy + ph);
        ctx.moveTo(tl.sx, tl.sy + ph / 2);
        ctx.lineTo(tl.sx + pw, tl.sy + ph / 2);
        ctx.stroke();
      } else if (kind === "cover") {
        const cPt = worldToScreen(prim.x, yBase, vp);
        const pw = Math.max(8, Number(prim.width_cm || 180) * vp.pxPerCm);
        const ph = Math.max(6, Number(prim.height_cm || 115) * vp.pxPerCm);
        ctx.translate(cPt.sx, cPt.sy);
        ctx.rotate((-Number(prim.angle_deg || 0) * Math.PI) / 180);
        ctx.fillStyle = pal.coverFill;
        ctx.globalAlpha = 0.65;
        ctx.fillRect(-pw / 2, -ph / 2, pw, ph);
        ctx.globalAlpha = 1;
        ctx.strokeStyle = selected ? pal.selection : pal.coverFill;
        ctx.lineWidth = selected ? 2.2 : 1.4;
        ctx.strokeRect(-pw / 2, -ph / 2, pw, ph);
      } else {
        drawPointMarker(ctx, worldToScreen(prim.x, yBase, vp), prim, vp, pal, selected, false);
      }
      ctx.restore();
      return;
    }

    // topdown_xy
    const center = worldToScreen(prim.x, prim.y, vp);
    if (kind === "door") {
      const dw = Math.max(14, Number(prim.width_cm || 220) * vp.pxPerCm);
      const dd = Math.max(8, Number(prim.depth_cm || 35) * vp.pxPerCm);
      ctx.translate(center.sx, center.sy);
      ctx.rotate((Number(prim.angle_deg || 0) * Math.PI) / 180);
      ctx.fillStyle = pal.isLight ? "rgba(255,255,255,0.85)" : "rgba(7,13,26,0.85)";
      ctx.fillRect(-dw / 2, -dd / 2, dw, dd);
      ctx.strokeStyle = selected ? pal.selection : pal.doorColor;
      ctx.lineWidth = selected ? 2.4 : 1.8;
      ctx.strokeRect(-dw / 2, -dd / 2, dw, dd);
      ctx.beginPath();
      if (prim.style === "arch") {
        ctx.arc(0, 0, Math.min(dw * 0.42, 22), Math.PI, 0, false);
      } else {
        ctx.moveTo(-dw / 2, 0);
        ctx.arc(-dw / 2, 0, Math.min(dw * 0.5, 28), 0, Math.PI / 2);
      }
      ctx.stroke();
    } else if (kind === "window") {
      const ww = Math.max(14, Number(prim.width_cm || 180) * vp.pxPerCm);
      const wd = Math.max(8, Number(prim.depth_cm || 32) * vp.pxPerCm);
      ctx.translate(center.sx, center.sy);
      ctx.rotate((Number(prim.angle_deg || 0) * Math.PI) / 180);
      ctx.fillStyle = pal.isLight ? "rgba(224,242,254,0.92)" : "rgba(14,48,74,0.9)";
      ctx.fillRect(-ww / 2, -wd / 2, ww, wd);
      ctx.strokeStyle = selected ? pal.selection : "#38bdf8";
      ctx.lineWidth = selected ? 2.4 : 1.8;
      ctx.strokeRect(-ww / 2, -wd / 2, ww, wd);
      ctx.beginPath();
      ctx.moveTo(-ww / 2 + 2, -wd * 0.16);
      ctx.lineTo(ww / 2 - 2, -wd * 0.16);
      ctx.moveTo(-ww / 2 + 2, wd * 0.16);
      ctx.lineTo(ww / 2 - 2, wd * 0.16);
      ctx.stroke();
    } else if (kind === "pillar") {
      const rPx = Math.max(5, Number(prim.radius_cm || 45) * vp.pxPerCm);
      ctx.fillStyle = pal.pillarFill;
      ctx.strokeStyle = selected ? pal.selection : "#e0e7ff";
      ctx.lineWidth = selected ? 2.4 : 1.3;
      if (prim.shape === "cube") {
        ctx.fillRect(center.sx - rPx, center.sy - rPx, rPx * 2, rPx * 2);
        ctx.strokeRect(center.sx - rPx, center.sy - rPx, rPx * 2, rPx * 2);
      } else {
        ctx.beginPath();
        ctx.arc(center.sx, center.sy, rPx, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }
    } else if (kind === "cover") {
      const cColor = ghostMode ? "#94a3b8" : sanitizeHexColor(prim.color_hex, pal.coverFill);
      const cBorder = selected ? pal.selection : cColor;
      const cLabel = String(prim.name || prim.tag || "");
      if (prim.shape_mode === "polygon" && Array.isArray(prim.points) && prim.points.length >= 3) {
        const pts = prim.points;
        ctx.beginPath();
        const s0 = worldToScreen(pts[0][0], pts[0][1], vp);
        ctx.moveTo(s0.sx, s0.sy);
        for (let i = 1; i < pts.length; i += 1) {
          const si = worldToScreen(pts[i][0], pts[i][1], vp);
          ctx.lineTo(si.sx, si.sy);
        }
        ctx.closePath();
        if (!ghostMode) {
          ctx.fillStyle = cColor;
          ctx.globalAlpha = 0.42;
          ctx.fill();
          ctx.globalAlpha = 1;
        }
        ctx.strokeStyle = cBorder;
        ctx.lineWidth = selected ? 2.6 : 1.9;
        ctx.stroke();
        if (cLabel && !suppressLabel) {
          const cb = computePointsBounds(pts);
          const cSc = worldToScreen(cb.cx, cb.cy, vp);
          drawCustomLabelPill(ctx, cSc.sx, cSc.sy, cLabel, cBorder, pal, ghostMode);
        }
      } else if (prim.shape_mode === "polyline" && Array.isArray(prim.points) && prim.points.length >= 2) {
        const pts = prim.points;
        const thickPx = Math.max(8, Number(prim.thickness_cm || 50) * vp.pxPerCm);
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        const scrPts = pts.map(function (pt) {
          return worldToScreen(pt[0], pt[1], vp);
        });
        traceSmoothPath2D(ctx, scrPts, false);
        ctx.strokeStyle = cBorder;
        ctx.lineWidth = thickPx + (selected ? 4 : 2);
        ctx.stroke();
        if (!ghostMode) {
          ctx.strokeStyle = cColor;
          ctx.globalAlpha = 0.52;
          ctx.lineWidth = Math.max(4, thickPx - 2);
          ctx.stroke();
          ctx.globalAlpha = 1;
        }
        if (cLabel && !suppressLabel) {
          const midPt = pts[Math.floor(pts.length / 2)];
          const mSc = worldToScreen(midPt[0], midPt[1], vp);
          drawCustomLabelPill(ctx, mSc.sx, mSc.sy, cLabel, cBorder, pal, ghostMode);
        }
      } else {
        const pw = Math.max(10, Number(prim.width_cm || 180) * vp.pxPerCm);
        const pd = Math.max(6, Number(prim.depth_cm || 50) * vp.pxPerCm);
        const isCircle = prim.shape_mode === "circle";
        ctx.save();
        ctx.translate(center.sx, center.sy);
        ctx.rotate((Number(prim.angle_deg || 0) * Math.PI) / 180);
        ctx.fillStyle = cColor;
        ctx.globalAlpha = ghostMode ? 0.25 : 0.5;
        if (isCircle) {
          ctx.beginPath();
          ctx.ellipse(0, 0, pw / 2, pd / 2, 0, 0, Math.PI * 2);
          ctx.fill();
        } else {
          ctx.fillRect(-pw / 2, -pd / 2, pw, pd);
        }
        ctx.globalAlpha = 1;
        ctx.strokeStyle = cBorder;
        ctx.lineWidth = selected ? 2.4 : 1.6;
        if (isCircle) {
          ctx.beginPath();
          ctx.ellipse(0, 0, pw / 2, pd / 2, 0, 0, Math.PI * 2);
          ctx.stroke();
        } else {
          ctx.strokeRect(-pw / 2, -pd / 2, pw, pd);
        }
        ctx.restore();
        if (!ghostMode && prim.name && !suppressLabel) {
          const lbl = prim.name + (semCluster && semCluster.hasVerticalLink ? " ⇅跨层" : prim.link_vertical ? " ⇅" : "");
          drawCustomLabelPill(ctx, center.sx, center.sy, lbl, cBorder, pal, false);
        }
      }
    } else {
      if (!ghostMode) {
        drawPointMarker(ctx, center, prim, vp, pal, selected, true);
      }
    }
    ctx.restore();
  }

  function drawPointMarker(ctx, center, prim, vp, pal, selected, showTopdownDir) {
    const kind = prim.kind;
    if (kind === "light") {
      const c = prim.color_hex || pal.lightColor;
      const g = ctx.createRadialGradient(center.sx, center.sy, 2, center.sx, center.sy, 22);
      g.addColorStop(0, c);
      g.addColorStop(1, "transparent");
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(center.sx, center.sy, 22, 0, Math.PI * 2);
      ctx.fill();

      ctx.fillStyle = c;
      ctx.strokeStyle = selected ? pal.selection : "#ffffff";
      ctx.lineWidth = selected ? 2.2 : 1.2;
      ctx.beginPath();
      ctx.arc(center.sx, center.sy, 5.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = pal.hudText;
      ctx.font = "600 9.5px Consolas, monospace";
      ctx.fillText(Math.round(finiteNumberOr(prim.intensity_cd, 320)) + "cd", center.sx + 8, center.sy + 3);
    } else if (kind === "spawn") {
      ctx.translate(center.sx, center.sy);
      if (showTopdownDir) {
        ctx.rotate((Number(prim.yaw_deg || 0) * Math.PI) / 180);
      }
      ctx.strokeStyle = selected ? pal.selection : pal.spawnColor;
      ctx.fillStyle = pal.spawnColor;
      ctx.lineWidth = selected ? 2.5 : 1.8;
      ctx.beginPath();
      ctx.arc(0, 0, 10, 0, Math.PI * 2);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(0, -13);
      ctx.lineTo(6, 4);
      ctx.lineTo(0, 0);
      ctx.lineTo(-6, 4);
      ctx.closePath();
      ctx.fill();
    } else if (kind === "target") {
      const rPx = Math.max(8, Math.min(20, Number(prim.radius_cm || 45) * vp.pxPerCm));
      ctx.strokeStyle = selected ? pal.selection : pal.targetColor;
      ctx.lineWidth = selected ? 2.4 : 1.8;
      ctx.beginPath();
      ctx.arc(center.sx, center.sy, rPx, 0, Math.PI * 2);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(center.sx, center.sy, rPx * 0.45, 0, Math.PI * 2);
      ctx.stroke();
      ctx.fillStyle = pal.targetColor;
      ctx.beginPath();
      ctx.arc(center.sx, center.sy, 2.5, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  function drawInteractionPreview(ctx, vp, pal) {
    const it = studio.interaction;
    if (!it) return;
    ctx.save();
    if (it.type === "draw_wall") {
      const s1 = worldToScreen(it.x1, it.y1, vp);
      const s2 = worldToScreen(it.x2, it.y2, vp);
      ctx.strokeStyle = pal.wallStroke;
      ctx.lineWidth = Math.max(5, Number(getActiveParams().default_wall_thickness_cm || 30) * vp.pxPerCm);
      ctx.globalAlpha = 0.72;
      ctx.beginPath();
      ctx.moveTo(s1.sx, s1.sy);
      ctx.lineTo(s2.sx, s2.sy);
      ctx.stroke();

      const lenCm = Math.round(Math.hypot(it.x2 - it.x1, it.y2 - it.y1));
      const wallDeg = Math.round(((Math.atan2(it.y2 - it.y1, it.x2 - it.x1) * 180) / Math.PI + 360) % 360);
      ctx.globalAlpha = 1;
      drawLiveDimensionHud(ctx, s2.sx, s2.sy, lenCm + " cm · " + wallDeg + "°", pal);
    } else if (it.type === "draw_zone") {
      const minX = Math.min(it.x1, it.x2);
      const maxX = Math.max(it.x1, it.x2);
      const minY = Math.min(it.y1, it.y2);
      const maxY = Math.max(it.y1, it.y2);
      const tl = worldToScreen(minX, maxY, vp);
      const rw = (maxX - minX) * vp.pxPerCm;
      const rh = (maxY - minY) * vp.pxPerCm;
      ctx.strokeStyle = studio.strokeColor;
      ctx.lineWidth = 1.8;
      ctx.setLineDash([5, 4]);
      ctx.strokeRect(tl.sx, tl.sy, rw, rh);
      ctx.fillStyle = pal.hudText;
      ctx.font = "bold 11px Consolas, monospace";
      ctx.fillText(Math.round(maxX - minX) + "×" + Math.round(maxY - minY) + " cm", tl.sx + 6, tl.sy + 16);
    } else if (it.type === "draw_stroke" && it.points && it.points.length > 0) {
      drawSingleStroke(
        ctx,
        vp,
        { role: studio.strokeRole, color_hex: studio.strokeColor, width_px: 4, points: it.points, closed: Boolean(it.willClose) },
        pal,
        false
      );
      if (it.willClose && it.points.length >= 4) {
        const sp0 = worldToScreen(it.points[0][0], it.points[0][1], vp);
        ctx.strokeStyle = "#10b981";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(sp0.sx, sp0.sy, 11, 0, Math.PI * 2);
        ctx.stroke();
      }
    } else if (it.type === "draw_freeform" && it.points && it.points.length > 0) {
      const col = it.targetKind === "cover" ? studio.coverColor : studio.customColor;
      const pts = it.points;
      const s0 = worldToScreen(pts[0][0], pts[0][1], vp);
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      const scrPts = pts.map(function (pt) {
        return worldToScreen(pt[0], pt[1], vp);
      });
      traceSmoothPath2D(ctx, scrPts, Boolean(it.willClose && pts.length >= 4));
      if (it.willClose && pts.length >= 4) {
        ctx.fillStyle = col;
        ctx.globalAlpha = 0.28;
        ctx.fill();
        ctx.globalAlpha = 1;
        ctx.strokeStyle = "#10b981";
        ctx.lineWidth = 2.4;
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(s0.sx, s0.sy, 12, 0, Math.PI * 2);
        ctx.stroke();
        drawCustomLabelPill(ctx, s0.sx, s0.sy - 20, "松手自动闭合", "#10b981", pal, false);
      } else {
        ctx.strokeStyle = col;
        ctx.lineWidth = Math.max(6, Number(studio.drawThicknessCm || 50) * vp.pxPerCm);
        ctx.globalAlpha = 0.45;
        ctx.stroke();
        ctx.globalAlpha = 1;
        ctx.lineWidth = 2.2;
        ctx.stroke();
      }
    } else if (it.type === "draw_rect_shape") {
      const col = it.targetKind === "cover" ? studio.coverColor : studio.customColor;
      const minX = Math.min(it.x1, it.x2);
      const maxX = Math.max(it.x1, it.x2);
      const minY = Math.min(it.y1, it.y2);
      const maxY = Math.max(it.y1, it.y2);
      const tl = worldToScreen(minX, maxY, vp);
      const rw = (maxX - minX) * vp.pxPerCm;
      const rh = (maxY - minY) * vp.pxPerCm;
      ctx.fillStyle = col;
      ctx.globalAlpha = 0.28;
      ctx.fillRect(tl.sx, tl.sy, rw, rh);
      ctx.globalAlpha = 1;
      ctx.strokeStyle = col;
      ctx.lineWidth = 2;
      ctx.setLineDash([5, 4]);
      ctx.strokeRect(tl.sx, tl.sy, rw, rh);
      ctx.setLineDash([]);
      const curScr = worldToScreen(it.x2, it.y2, vp);
      drawLiveDimensionHud(ctx, curScr.sx, curScr.sy, Math.round(maxX - minX) + " × " + Math.round(maxY - minY) + " cm", pal);
    } else if (it.type === "draw_circle_shape") {
      const col = it.targetKind === "cover" ? studio.coverColor : studio.customColor;
      const minX = Math.min(it.x1, it.x2);
      const maxX = Math.max(it.x1, it.x2);
      const minY = Math.min(it.y1, it.y2);
      const maxY = Math.max(it.y1, it.y2);
      const cx = (minX + maxX) * 0.5;
      const cy = (minY + maxY) * 0.5;
      const wCm = Math.max(10, maxX - minX);
      const dCm = Math.max(10, maxY - minY);
      const cSc = worldToScreen(cx, cy, vp);
      const rxPx = Math.max(5, (wCm * vp.pxPerCm) * 0.5);
      const ryPx = Math.max(5, (dCm * vp.pxPerCm) * 0.5);
      ctx.fillStyle = col;
      ctx.globalAlpha = 0.28;
      ctx.beginPath();
      ctx.ellipse(cSc.sx, cSc.sy, rxPx, ryPx, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.strokeStyle = col;
      ctx.lineWidth = 2.2;
      ctx.beginPath();
      ctx.ellipse(cSc.sx, cSc.sy, rxPx, ryPx, 0, 0, Math.PI * 2);
      ctx.stroke();
      const curScr = worldToScreen(it.x2, it.y2, vp);
      const dimTxt = Math.abs(wCm - dCm) <= 2 ? "Ø " + Math.round(wCm) + " cm" : Math.round(wCm) + " × " + Math.round(dCm) + " cm";
      drawLiveDimensionHud(ctx, curScr.sx, curScr.sy, dimTxt, pal);
    } else if (it.type === "resize_gizmo" && it.hudText) {
      drawLiveDimensionHud(ctx, it.lastSx || 120, it.lastSy || 120, it.hudText, pal);
    } else if (it.type === "rotate_gizmo" && it.hudText) {
      drawLiveDimensionHud(ctx, it.lastSx || 120, it.lastSy || 120, it.hudText, pal);
    } else if (it.type === "draw_poly_click" && it.points && it.points.length > 0) {
      const col = it.targetKind === "cover" ? studio.coverColor : studio.customColor;
      const pts = it.points;
      const s0 = worldToScreen(pts[0][0], pts[0][1], vp);
      ctx.strokeStyle = col;
      ctx.lineWidth = 2.2;
      ctx.beginPath();
      ctx.moveTo(s0.sx, s0.sy);
      for (let i = 1; i < pts.length; i += 1) {
        const si = worldToScreen(pts[i][0], pts[i][1], vp);
        ctx.lineTo(si.sx, si.sy);
      }
      if (it.hoverWx !== undefined && it.hoverWy !== undefined) {
        const sh = worldToScreen(it.hoverWx, it.hoverWy, vp);
        ctx.lineTo(sh.sx, sh.sy);
      }
      ctx.stroke();
      for (let i = 0; i < pts.length; i += 1) {
        const si = worldToScreen(pts[i][0], pts[i][1], vp);
        ctx.fillStyle = i === 0 ? "#10b981" : col;
        ctx.beginPath();
        ctx.arc(si.sx, si.sy, i === 0 ? 5.5 : 4, 0, Math.PI * 2);
        ctx.fill();
      }
      drawCustomLabelPill(
        ctx,
        s0.sx,
        s0.sy - 20,
        pts.length >= 3 ? "点绿点闭合 · 双击/Enter完成 · Esc取消" : "继续点选折点 · Esc取消",
        "#10b981",
        pal,
        false
      );
    }
    ctx.restore();
  }

  function drawCompassHud(ctx, canvasWidth, isElev, pal, topY, compact) {
    const boxW = compact ? 114 : 148;
    const boxH = compact ? 38 : 54;
    const bx = canvasWidth - boxW - (compact ? 8 : 14);
    const by = topY;
    ctx.save();
    ctx.fillStyle = pal.hudBg;
    ctx.strokeStyle = pal.gridMajor;
    ctx.lineWidth = 1;
    roundRectPath(ctx, bx, by, boxW, boxH, compact ? 6 : 8);
    ctx.fill();
    ctx.stroke();

    ctx.font = compact
      ? "bold 9px Consolas, 'Microsoft YaHei UI', monospace"
      : "bold 10.5px Consolas, 'Microsoft YaHei UI', monospace";
    const xPad = compact ? 8 : 12;
    const y1 = compact ? 15 : 22;
    const y2 = compact ? 29 : 40;
    if (isElev) {
      ctx.fillStyle = pal.groundLine;
      ctx.fillText(compact ? "↑ UE +Z" : "↑ UE +Z (高度)", bx + xPad, by + y1);
      ctx.fillStyle = pal.wallStroke;
      ctx.fillText(compact ? "→ UE +X" : "→ UE +X (横向)", bx + xPad, by + y2);
    } else {
      ctx.fillStyle = pal.spawnColor;
      ctx.fillText(compact ? "↑ UE +X (北)" : "↑ UE +X (前/北)", bx + xPad, by + y1);
      ctx.fillStyle = pal.wallStroke;
      ctx.fillText(compact ? "→ UE +Y (东)" : "→ UE +Y (右/东)", bx + xPad, by + y2);
    }
    ctx.restore();
  }

  const VIEW3D_FLOOR_WALL_COLORS = [
    [76, 102, 138],
    [94, 114, 162],
    [114, 102, 162],
    [72, 126, 138],
    [134, 116, 94],
    [88, 128, 108],
  ];

  function hexToRgb255(hex, fallback) {
    const clean = sanitizeHexColor(hex, "");
    if (!clean) return fallback || [120, 148, 184];
    return [
      parseInt(clean.slice(1, 3), 16),
      parseInt(clean.slice(3, 5), 16),
      parseInt(clean.slice(5, 7), 16),
    ];
  }

  function shadeRgb(rgb, factor) {
    const r = Math.max(0, Math.min(255, Math.round(rgb[0] * factor)));
    const g = Math.max(0, Math.min(255, Math.round(rgb[1] * factor)));
    const b = Math.max(0, Math.min(255, Math.round(rgb[2] * factor)));
    return "rgb(" + r + "," + g + "," + b + ")";
  }

  function update3dHudBadge() {
    const badge = $("studio-3d-angle-badge");
    if (!badge) return;
    const yaw = Math.round(((studio.view3d.yawDeg % 360) + 360) % 360);
    const pitch = Math.round(studio.view3d.pitchDeg);
    badge.textContent = "3D 轨道 · 方位 " + yaw + "° · 俯仰 " + pitch + "° · 缩放 " + studio.view3d.zoom.toFixed(2) + "x";
  }

  function build3dPreviewBoxes(sk) {
    const boxes = [];
    const polygons = [];
    const labels3d = [];
    const lights3d = [];
    const floors = getSortedFloors(sk);
    const activeFl = getActiveFloor(sk);
    const filter = studio.view3d.floorFilter || "all";
    const useSem = Boolean(studio.view3d.semanticColors);
    const params = getActiveParams();
    const showCurved = Boolean(params.extrude_curved_walls);
    const defaultWallT = finiteNumberOr(params.default_wall_thickness_cm, 30);

    const visibleFloors = floors.filter(function (fl) {
      if (filter === "active") return fl.id === activeFl.id;
      if (filter === "cutaway") return Number(fl.elevation_cm || 0) <= Number(activeFl.elevation_cm || 0) + 1e-3;
      return fl.visible !== false;
    });
    const fbFid = getFallbackFloorId(sk);

    const pushBox = function (cx, cy, cz, sx, sy, sz, yawDeg, rgb, alpha, strokeCss) {
      if (sx <= 1 || sy <= 1 || sz <= 1) return;
      boxes.push({
        cx: cx,
        cy: cy,
        cz: cz,
        sx: sx,
        sy: sy,
        sz: sz,
        yawRad: (Number(yawDeg || 0) * Math.PI) / 180,
        rgb: rgb,
        alpha: alpha === undefined ? 0.94 : alpha,
        stroke: strokeCss || "rgba(15, 23, 42, 0.55)",
      });
    };

    // 立面 XZ 模式专用 3D 竖立投影（画布 X -> 横向 X，画布 Y -> 竖向高度 Z，纵深沿 Y=0）
    if (sk && sk.mode === "elevation_xz") {
      const primsElev = sk.primitives || [];
      let eMinX = -600, eMaxX = 600;
      primsElev.forEach(function (p) {
        if (p.kind === "wall") {
          eMinX = Math.min(eMinX, p.x1, p.x2);
          eMaxX = Math.max(eMaxX, p.x1, p.x2);
        } else {
          eMinX = Math.min(eMinX, p.x);
          eMaxX = Math.max(eMaxX, p.x);
        }
      });
      if (params.floor_enabled !== false) {
        pushBox((eMinX + eMaxX) * 0.5, 0, -10, Math.max(400, eMaxX - eMinX + 240), 420, 20, 0, useSem ? [48, 58, 76] : [100, 116, 139], 0.86);
      }
      primsElev.forEach(function (p) {
        const yBase = Math.max(0, Number(p.y || 0));
        if (p.kind === "wall") {
          const dx = p.x2 - p.x1;
          const dz = p.y2 - p.y1;
          const segLen = Math.hypot(dx, dz);
          const thick = Math.max(14, Number(p.thickness_cm || defaultWallT));
          const dep = Math.max(thick, Number(p.depth_cm || 80));
          const steps = Math.max(1, Math.min(8, Math.ceil(Math.abs(dz) / 80)));
          for (let i = 0; i < steps; i += 1) {
            const t0 = i / steps;
            const t1 = (i + 1) / steps;
            const tm = (t0 + t1) * 0.5;
            pushBox(
              p.x1 + dx * tm,
              0,
              Math.max(0, p.y1 + dz * tm),
              Math.max(thick, Math.abs(dx) / steps + thick * 0.5),
              dep,
              Math.max(thick, Math.abs(dz) / steps + thick * 0.5),
              0,
              useSem ? VIEW3D_FLOOR_WALL_COLORS[0] : [148, 163, 184],
              0.94
            );
          }
        } else if (p.kind === "pillar") {
          const d = Math.max(20, Number(p.radius_cm || 45) * 2);
          const h = Math.max(40, Number(p.height_cm || 360));
          pushBox(p.x, 0, yBase + h * 0.5, d, d, h, 0, useSem ? [124, 138, 162] : [164, 174, 190], 0.95);
        } else if (p.kind === "cover") {
          pushBox(p.x, 0, yBase, Number(p.width_cm || 180), Number(p.depth_cm || 60), Number(p.height_cm || 115), 0, useSem ? [34, 160, 134] : [126, 146, 166], 0.94);
        } else if (p.kind === "door" || p.kind === "window") {
          const oh = Number(p.height_cm || (p.kind === "window" ? 140 : 260));
          pushBox(p.x, 0, yBase + oh * 0.5, Number(p.width_cm || 180), 60, oh, 0, p.kind === "window" ? [56, 189, 248] : [251, 146, 60], 0.42);
        } else if (p.kind === "custom") {
          const ch = Math.max(25, Number(p.height_cm || 120));
          const cRgb = useSem ? hexToRgb255(p.color_hex, [232, 154, 42]) : [168, 158, 138];
          pushBox(p.x, 0, yBase + ch * 0.5, Number(p.width_cm || 120), Number(p.depth_cm || 120), ch, 0, cRgb, 0.94);
          labels3d.push({ x: p.x, y: 0, z: yBase + ch + 28, text: p.name || p.id, color: sanitizeHexColor(p.color_hex, "#f59e0b") });
        } else if (p.kind === "light") {
          lights3d.push({ x: p.x, y: 0, z: yBase, color: sanitizeHexColor(p.color_hex, "#38bdf8") });
        }
      });
      return { boxes: boxes, polygons: polygons, labels3d: labels3d, lights3d: lights3d };
    }

    const projectOpening = function (wall, item) {
      const dx = wall.x2 - wall.x1;
      const dy = wall.y2 - wall.y1;
      const len = Math.hypot(dx, dy);
      if (len < 1) return null;
      const ux = dx / len;
      const uy = dy / len;
      const vx = item.x - wall.x1;
      const vy = item.y - wall.y1;
      const s = vx * ux + vy * uy;
      const perp = Math.abs(vx * -uy + vy * ux);
      const tol = Math.max(Number(wall.thickness_cm || 30), 65);
      if (s < -10 || s > len + 10 || perp > tol) return null;
      return { s: s, perp: perp, len: len };
    };

    visibleFloors.forEach(function (fl, flIdx) {
      const fid = fl.id;
      const flZ = Number(fl.elevation_cm || 0);
      const flH = Number(fl.height_cm || 360);
      const flPrims = (sk.primitives || []).filter(function (p) {
        return belongsToFloor(p, fid, fbFid);
      });
      const flStrokes = (sk.strokes || []).filter(function (st) {
        return belongsToFloor(st, fid, fbFid);
      });
      const wallRgb = useSem
        ? VIEW3D_FLOOR_WALL_COLORS[flIdx % VIEW3D_FLOOR_WALL_COLORS.length]
        : [148, 163, 184];
      const slabRgb = useSem ? [48, 58, 76] : [100, 116, 139];

      // 楼板（有围合外墙时紧贴外墙外皮，无围墙露天场景保留 200cm 托底余量）
      if (params.floor_enabled !== false && fl.has_slab !== false && (flPrims.length > 0 || visibleFloors.length === 1)) {
        const flWallsForSlab = flPrims.filter(function (p) { return p.kind === "wall"; });
        let minX = -600;
        let maxX = 600;
        let minY = -500;
        let maxY = 500;
        let spanX = 1200;
        let spanY = 1000;
        let useWallFlush = false;
        if (flWallsForSlab.length >= 2) {
          let wMinX = Infinity, wMaxX = -Infinity, wMinY = Infinity, wMaxY = -Infinity;
          let maxWThick = Number(params.default_wall_thickness_cm || 30);
          flWallsForSlab.forEach(function (w) {
            wMinX = Math.min(wMinX, w.x1, w.x2);
            wMaxX = Math.max(wMaxX, w.x1, w.x2);
            wMinY = Math.min(wMinY, w.y1, w.y2);
            wMaxY = Math.max(wMaxY, w.y1, w.y2);
            maxWThick = Math.max(maxWThick, Number(w.thickness_cm || maxWThick));
          });
          if (wMaxX - wMinX >= 100 && wMaxY - wMinY >= 100) {
            minX = wMinX;
            maxX = wMaxX;
            minY = wMinY;
            maxY = wMaxY;
            spanX = Math.max(100, maxX - minX + maxWThick);
            spanY = Math.max(100, maxY - minY + maxWThick);
            useWallFlush = true;
          }
        }
        if (!useWallFlush) {
          if (flPrims.length > 0) {
            minX = Infinity;
            maxX = -Infinity;
            minY = Infinity;
            maxY = -Infinity;
            flPrims.forEach(function (p) {
              if (p.kind === "wall") {
                minX = Math.min(minX, p.x1, p.x2);
                maxX = Math.max(maxX, p.x1, p.x2);
                minY = Math.min(minY, p.y1, p.y2);
                maxY = Math.max(maxY, p.y1, p.y2);
              } else if (Array.isArray(p.points) && p.points.length > 0) {
                p.points.forEach(function (pt) {
                  minX = Math.min(minX, pt[0]);
                  maxX = Math.max(maxX, pt[0]);
                  minY = Math.min(minY, pt[1]);
                  maxY = Math.max(maxY, pt[1]);
                });
              } else {
                minX = Math.min(minX, p.x);
                maxX = Math.max(maxX, p.x);
                minY = Math.min(minY, p.y);
                maxY = Math.max(maxY, p.y);
              }
            });
          }
          spanX = Math.max(400, maxX - minX + 200);
          spanY = Math.max(400, maxY - minY + 200);
        }
        pushBox(
          (minX + maxX) * 0.5,
          (minY + maxY) * 0.5,
          flZ - 10,
          spanX,
          spanY,
          20,
          0,
          slabRgb,
          0.86,
          "rgba(56, 189, 248, 0.25)"
        );
      }

      const walls = flPrims.filter(function (p) { return p.kind === "wall"; });
      const doors = flPrims.filter(function (p) { return p.kind === "door"; });
      const windows = flPrims.filter(function (p) { return p.kind === "window"; });

      const wallOpenings = walls.map(function () { return []; });
      const orphanOpenings = [];
      doors.concat(windows).forEach(function (op) {
        let bestW = -1;
        let bestDist = Infinity;
        let bestProj = null;
        walls.forEach(function (w, idx) {
          const pr = projectOpening(w, op);
          if (pr && pr.perp < bestDist) {
            bestDist = pr.perp;
            bestW = idx;
            bestProj = pr;
          }
        });
        if (bestW >= 0 && bestProj) {
          wallOpenings[bestW].push({ op: op, s: bestProj.s, len: bestProj.len });
        } else {
          orphanOpenings.push(op);
        }
      });

      // 墙体 + 实时镂空门/圆拱门/窗
      walls.forEach(function (w, wIdx) {
        const dx = w.x2 - w.x1;
        const dy = w.y2 - w.y1;
        const wLen = Math.hypot(dx, dy);
        if (wLen < 5) return;
        const ux = dx / wLen;
        const uy = dy / wLen;
        const wThick = Math.max(12, Number(w.thickness_cm || defaultWallT));
        const wH = Math.max(50, Number(w.height_cm || flH));
        const yawDeg = (Math.atan2(dy, dx) * 180) / Math.PI;
        const ops = wallOpenings[wIdx].slice().sort(function (a, b) { return a.s - b.s; });

        if (ops.length === 0) {
          pushBox((w.x1 + w.x2) * 0.5, (w.y1 + w.y2) * 0.5, flZ + wH * 0.5, wLen, wThick, wH, yawDeg, wallRgb, 0.94);
          return;
        }
        let cursor = 0;
        ops.forEach(function (entry) {
          const op = entry.op;
          const maxOpenW = Math.max(20, wLen - 20);
          const clampedOpenW = Math.min(maxOpenW, Math.max(40, Number(op.width_cm || 180)));
          const halfW = clampedOpenW * 0.5;
          const s0 = Math.max(cursor, Math.min(wLen, entry.s - halfW));
          const s1 = Math.max(s0, Math.min(wLen, entry.s + halfW));
          if (s0 - cursor > 6) {
            const sm = (cursor + s0) * 0.5;
            pushBox(w.x1 + ux * sm, w.y1 + uy * sm, flZ + wH * 0.5, s0 - cursor, wThick, wH, yawDeg, wallRgb, 0.94);
          }
          const span = s1 - s0;
          if (span > 6) {
            const sm = (s0 + s1) * 0.5;
            const mx = w.x1 + ux * sm;
            const my = w.y1 + uy * sm;
            if (op.kind === "window") {
              const sillH = Math.max(0, Math.min(wH - 40, Number(op.sill_height_cm !== undefined ? op.sill_height_cm : 100)));
              const winH = Math.max(25, Math.min(wH - sillH, Number(op.height_cm || 140)));
              if (sillH > 8) {
                pushBox(mx, my, flZ + sillH * 0.5, span, wThick, sillH, yawDeg, wallRgb, 0.94);
              }
              const topZ = sillH + winH;
              if (wH - topZ > 8) {
                pushBox(mx, my, flZ + topZ + (wH - topZ) * 0.5, span, wThick, wH - topZ, yawDeg, wallRgb, 0.94);
              }
              // 半透明天蓝玻璃层
              pushBox(mx, my, flZ + sillH + winH * 0.5, span - 6, Math.max(6, wThick * 0.25), winH - 6, yawDeg, [56, 189, 248], 0.34, "rgba(56, 189, 248, 0.85)");
            } else {
              const doorH = Math.max(40, Math.min(wH, Number(op.height_cm || 260)));
              if (wH - doorH > 8) {
                pushBox(mx, my, flZ + doorH + (wH - doorH) * 0.5, span, wThick, wH - doorH, yawDeg, wallRgb, 0.94);
              }
              // 圆拱门两侧拱肩近似台阶（视觉立即可辨圆拱）
              if (op.style === "arch" && doorH > span * 0.52) {
                const ar = span * 0.5;
                const spZ = doorH - ar;
                const spSlice = span * 0.18;
                const spH = ar * 0.42;
                [-1, 1].forEach(function (sgn) {
                  const sxOff = sm + sgn * (ar - spSlice * 0.5);
                  pushBox(w.x1 + ux * sxOff, w.y1 + uy * sxOff, flZ + spZ + ar - spH * 0.5, spSlice, wThick, spH, yawDeg, wallRgb, 0.94);
                });
              }
            }
          }
          cursor = Math.max(cursor, s1);
        });
        if (wLen - cursor > 6) {
          const sm = (cursor + wLen) * 0.5;
          pushBox(w.x1 + ux * sm, w.y1 + uy * sm, flZ + wH * 0.5, wLen - cursor, wThick, wH, yawDeg, wallRgb, 0.94);
        }
      });

      // 孤立门/窗框
      orphanOpenings.forEach(function (op) {
        const ow = Number(op.width_cm || 180);
        const oh = Number(op.height_cm || 140);
        const od = Math.max(18, Number(op.depth_cm || defaultWallT));
        const z0 = op.kind === "window" ? Number(op.sill_height_cm || 100) : 0;
        pushBox(op.x, op.y, flZ + z0 + oh * 0.5, ow, od, oh, -Number(op.angle_deg || 0), op.kind === "window" ? [56, 189, 248] : [251, 146, 60], 0.45);
      });

      // 其余结构图元
      flPrims.forEach(function (p) {
        if (p.kind === "wall" || p.kind === "door" || p.kind === "window") return;
        if (p.kind === "pillar") {
          const d = Math.max(20, Number(p.radius_cm || 45) * 2);
          const h = Math.max(40, Number(p.height_cm || flH));
          pushBox(p.x, p.y, flZ + h * 0.5, d, d, h, 0, useSem ? [124, 138, 162] : [164, 174, 190], 0.95);
        } else if (p.kind === "cover") {
          const h = Math.max(15, Number(p.height_cm || 115));
          const lzCov = Number(p.z_cm || 0);
          const covRgb = useSem ? hexToRgb255(p.color_hex, [34, 160, 134]) : [126, 146, 166];
          const covHex = sanitizeHexColor(p.color_hex, "#10b981");
          if (p.shape_mode === "polygon" && Array.isArray(p.points) && p.points.length >= 3) {
            const simp = simplifyPoints2D(p.points, 12, 24);
            if (simp.length >= 3) {
              polygons.push({ pts: simp, z0: flZ + lzCov, z1: flZ + lzCov + h, rgb: covRgb, alpha: 0.94, stroke: "rgba(15, 23, 42, 0.55)" });
            }
          } else if (p.shape_mode === "polyline" && Array.isArray(p.points) && p.points.length >= 2) {
            const simp = simplifyPoints2D(p.points, 12, 18);
            const cThick = Math.max(12, Number(p.thickness_cm || 50));
            for (let si = 0; si < simp.length - 1; si += 1) {
              const p0 = simp[si], p1 = simp[si + 1];
              const segLen = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
              if (segLen < 8) continue;
              const yawDeg = (Math.atan2(p1[1] - p0[1], p1[0] - p0[0]) * 180) / Math.PI;
              pushBox((p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5, flZ + lzCov + h * 0.5, segLen + cThick * 0.25, cThick, h, yawDeg, covRgb, 0.94);
            }
          } else if (p.shape_mode === "circle") {
            const rx = Math.max(10, Number(p.width_cm || 180) * 0.5);
            const ry = Math.max(10, Number(p.depth_cm || 180) * 0.5);
            const rotR = (-Number(p.angle_deg || 0) * Math.PI) / 180;
            const cPts = [];
            for (let k = 0; k < 16; k += 1) {
              const a = (k / 16) * Math.PI * 2;
              const lx = Math.cos(a) * rx;
              const ly = Math.sin(a) * ry;
              cPts.push([
                p.x + lx * Math.cos(rotR) - ly * Math.sin(rotR),
                p.y + lx * Math.sin(rotR) + ly * Math.cos(rotR),
              ]);
            }
            polygons.push({ pts: cPts, z0: flZ + lzCov, z1: flZ + lzCov + h, rgb: covRgb, alpha: 0.94, stroke: "rgba(15, 23, 42, 0.55)" });
          } else {
            pushBox(p.x, p.y, flZ + lzCov + h * 0.5, Number(p.width_cm || 180), Number(p.depth_cm || 50), h, -Number(p.angle_deg || 0), covRgb, 0.94);
          }
          if (p.name) {
            labels3d.push({ x: p.x, y: p.y, z: flZ + lzCov + h + 24, text: p.name, color: covHex });
          }
        } else if (p.kind === "stair") {
          const stSteps = Math.max(3, Math.min(14, Math.round(Number(p.steps || 8))));
          const sw = Number(p.width_cm || 150);
          const sd = Number(p.depth_cm || 300);
          const sh = Number(p.height_cm || flH);
          const lz = Number(p.z_cm || 0);
          const ang = -Number(p.angle_deg || 0);
          const rad = (ang * Math.PI) / 180;
          const stRgb = useSem ? [216, 154, 48] : [182, 164, 134];
          if (p.style === "spiral") {
            const radius = Math.max(45, Math.min(sw, sd) * 0.45);
            const dir = p.clockwise !== false ? 1 : -1;
            const riser = sh / stSteps;
            for (let i = 0; i < stSteps; i += 1) {
              const th = rad - dir * ((i / stSteps) * Math.PI * 1.5);
              const sx = p.x + Math.cos(th) * radius * 0.58;
              const sy = p.y + Math.sin(th) * radius * 0.58;
              pushBox(sx, sy, flZ + lz + (i + 0.5) * riser, radius * 0.85, Math.max(32, radius * 0.42), Math.max(14, riser * 0.72), (th * 180) / Math.PI, stRgb, 0.95);
            }
          } else {
            const riser = sh / stSteps;
            const run = sd / stSteps;
            for (let i = 0; i < stSteps; i += 1) {
              const localY = -sd * 0.5 + (i + 0.5) * run;
              const rx = -localY * Math.sin(rad);
              const ry = localY * Math.cos(rad);
              pushBox(p.x + rx, p.y + ry, flZ + lz + (i + 0.5) * riser, sw, run + 4, Math.max(14, riser), ang, stRgb, 0.95);
            }
          }
        } else if (p.kind === "opening") {
          const ow = Number(p.width_cm || 220);
          const od = Number(p.depth_cm || 260);
          // 标出深色洞口边界与低矮护栏
          pushBox(p.x, p.y, flZ + 2, ow, od, 8, -Number(p.angle_deg || 0), [12, 18, 32], 0.88, "rgba(245, 158, 11, 0.9)");
          if (p.has_railing !== false) {
            const railRgb = useSem ? [218, 116, 56] : [188, 154, 120];
            const railH = 90;
            const rt = 12;
            const ang = -Number(p.angle_deg || 0);
            const rad = (ang * Math.PI) / 180;
            const sides = [
              ["north", 0, od * 0.5 + rt * 0.5, ow, rt],
              ["south", 0, -od * 0.5 - rt * 0.5, ow, rt],
              ["east", ow * 0.5 + rt * 0.5, 0, rt, od],
              ["west", -ow * 0.5 - rt * 0.5, 0, rt, od],
            ];
            sides.forEach(function (sd) {
              if (sd[0] === p.open_side) return;
              const rx = sd[1] * Math.cos(rad) - sd[2] * Math.sin(rad);
              const ry = sd[1] * Math.sin(rad) + sd[2] * Math.cos(rad);
              pushBox(p.x + rx, p.y + ry, flZ + railH * 0.5, sd[3], sd[4], railH, ang, railRgb, 0.85);
            });
          }
        } else if (p.kind === "custom") {
          const ch = Math.max(15, Number(p.height_cm || 120));
          const lz = Number(p.z_cm || 0);
          const cRgb = useSem ? hexToRgb255(p.color_hex, [232, 154, 42]) : [168, 158, 138];
          if (p.shape_mode === "polygon" && Array.isArray(p.points) && p.points.length >= 3) {
            const simp = simplifyPoints2D(p.points, 12, 24);
            if (simp.length >= 3) {
              polygons.push({ pts: simp, z0: flZ + lz, z1: flZ + lz + ch, rgb: cRgb, alpha: 0.94, stroke: "rgba(255,255,255,0.45)" });
            }
          } else if (p.shape_mode === "polyline" && Array.isArray(p.points) && p.points.length >= 2) {
            const simp = simplifyPoints2D(p.points, 12, 18);
            const cThick = Math.max(12, Number(p.thickness_cm || 50));
            for (let si = 0; si < simp.length - 1; si += 1) {
              const p0 = simp[si], p1 = simp[si + 1];
              const segLen = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
              if (segLen < 8) continue;
              const yawDeg = (Math.atan2(p1[1] - p0[1], p1[0] - p0[0]) * 180) / Math.PI;
              pushBox((p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5, flZ + lz + ch * 0.5, segLen + cThick * 0.25, cThick, ch, yawDeg, cRgb, 0.94, "rgba(255,255,255,0.45)");
            }
          } else if (p.shape_mode === "circle") {
            const rx = Math.max(10, Number(p.width_cm || 120) * 0.5);
            const ry = Math.max(10, Number(p.depth_cm || 120) * 0.5);
            const rotR = (-Number(p.angle_deg || 0) * Math.PI) / 180;
            const cPts = [];
            for (let k = 0; k < 16; k += 1) {
              const a = (k / 16) * Math.PI * 2;
              const lx = Math.cos(a) * rx;
              const ly = Math.sin(a) * ry;
              cPts.push([
                p.x + lx * Math.cos(rotR) - ly * Math.sin(rotR),
                p.y + lx * Math.sin(rotR) + ly * Math.cos(rotR),
              ]);
            }
            polygons.push({ pts: cPts, z0: flZ + lz, z1: flZ + lz + ch, rgb: cRgb, alpha: 0.94, stroke: "rgba(255,255,255,0.45)" });
          } else {
            pushBox(p.x, p.y, flZ + lz + ch * 0.5, Number(p.width_cm || 120), Number(p.depth_cm || 120), ch, -Number(p.angle_deg || 0), cRgb, 0.94, "rgba(255,255,255,0.45)");
          }
          labels3d.push({ x: p.x, y: p.y, z: flZ + lz + ch + 28, text: p.name || p.id, color: sanitizeHexColor(p.color_hex, "#f59e0b") });
        } else if (p.kind === "light") {
          lights3d.push({ x: p.x, y: p.y, z: flZ + Number(p.z_cm || 280), color: sanitizeHexColor(p.color_hex, "#38bdf8") });
        } else if (p.kind === "spawn") {
          pushBox(p.x, p.y, flZ + 90, 56, 56, 180, -Number(p.yaw_deg || 0), [16, 185, 129], 0.9);
        } else if (p.kind === "target") {
          const td = Math.max(30, Number(p.radius_cm || 45) * 2);
          pushBox(p.x, p.y, flZ + Number(p.z_cm || 150), td, 22, td, 0, [239, 68, 68], 0.94);
        }
      });

      // 自由笔划挤压弧形墙 / 闭合轮廓预览
      flStrokes.forEach(function (st) {
        const pts = st.points || [];
        if (pts.length < 2) return;
        const canExtrude = showCurved && (st.role === "silhouette" || st.role === "terrain" || (st.closed && st.role === "prop"));
        const cH = Math.max(20, Number(st.height_cm || st.wall_height_cm || flH));
        const cRgb = useSem ? hexToRgb255(st.color_hex, [34, 211, 238]) : [132, 168, 186];
        if (canExtrude) {
          if (st.closed && pts.length >= 3) {
            const simp = simplifyPoints2D(pts, 12, 24);
            if (simp.length >= 3) {
              polygons.push({ pts: simp, z0: flZ, z1: flZ + cH, rgb: cRgb, alpha: 0.9, stroke: "rgba(15, 23, 42, 0.55)" });
            }
          } else {
            const cThick = Math.max(14, Number(st.wall_thickness_cm || defaultWallT));
            const step = Math.max(1, Math.floor((pts.length - 1) / 14));
            for (let i = 0; i < pts.length - 1; i += step) {
              const p0 = pts[i];
              const p1 = pts[Math.min(pts.length - 1, i + step)];
              const segLen = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
              if (segLen < 12) continue;
              const yawDeg = (Math.atan2(p1[1] - p0[1], p1[0] - p0[0]) * 180) / Math.PI;
              pushBox((p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5, flZ + cH * 0.5, segLen + cThick * 0.25, cThick, cH, yawDeg, cRgb, 0.92);
            }
          }
        }
        if (st.label) {
          const sb = computePointsBounds(pts);
          labels3d.push({ x: sb.cx, y: sb.cy, z: flZ + (canExtrude ? cH : 90) + 22, text: st.label, color: sanitizeHexColor(st.color_hex, "#22d3ee") });
        }
      });
    });

    return { boxes: boxes, polygons: polygons, labels3d: labels3d, lights3d: lights3d };
  }

  const PREVIEW_3D_FACE_DEFS = [
    { idx: [4, 5, 6, 7], n: [0, 0, 1], light: 1.08 },   // 顶面
    { idx: [0, 3, 2, 1], n: [0, 0, -1], light: 0.56 },  // 底面
    { idx: [0, 1, 5, 4], n: [0, -1, 0], light: 0.78 },  // 南面
    { idx: [2, 3, 7, 6], n: [0, 1, 0], light: 0.88 },   // 北面
    { idx: [1, 2, 6, 5], n: [1, 0, 0], light: 0.94 },   // 东面
    { idx: [3, 0, 4, 7], n: [-1, 0, 0], light: 0.70 },  // 西面
  ];

  function getCached3dPreviewData(sk) {
    const p = getActiveParams();
    const key = [
      studio.sketchRevision,
      sk.mode,
      sk.active_floor_id || "",
      (sk.primitives || []).length,
      (sk.strokes || []).length,
      (sk.floors || []).length,
      studio.view3d.floorFilter,
      studio.view3d.semanticColors ? 1 : 0,
      p.default_wall_height_cm,
      p.default_wall_thickness_cm,
      p.default_door_height_cm,
      p.floor_enabled ? 1 : 0,
      p.extrude_curved_walls ? 1 : 0,
      p.smart_custom_geometry ? 1 : 0,
      p.include_custom_placeholders ? 1 : 0,
    ].join("|");
    if (studio.cache3dData && studio.cache3dKey === key) {
      return studio.cache3dData;
    }

    const raw = build3dPreviewBoxes(sk);
    const boxes = raw.boxes;
    const rawPolys = raw.polygons || [];
    let minX = -700, maxX = 700, minY = -500, maxY = 500, minZ = 0, maxZ = 360;
    if (boxes.length > 0 || rawPolys.length > 0) {
      minX = Infinity; maxX = -Infinity; minY = Infinity; maxY = -Infinity; minZ = Infinity; maxZ = -Infinity;
    }

    // 预先烘焙每个体块的 8 个世界顶点与 6 个世界法线及面色，3D 旋转拖拽期间零三角函数与字符串分配
    const bakedBoxes = [];
    for (let i = 0; i < boxes.length; i += 1) {
      const b = boxes[i];
      const r = Math.hypot(b.sx, b.sy) * 0.5;
      if (b.cx - r < minX) minX = b.cx - r;
      if (b.cx + r > maxX) maxX = b.cx + r;
      if (b.cy - r < minY) minY = b.cy - r;
      if (b.cy + r > maxY) maxY = b.cy + r;
      if (b.cz - b.sz * 0.5 < minZ) minZ = b.cz - b.sz * 0.5;
      if (b.cz + b.sz * 0.5 > maxZ) maxZ = b.cz + b.sz * 0.5;

      const hx = b.sx * 0.5, hy = b.sy * 0.5, hz = b.sz * 0.5;
      const cw = Math.cos(b.yawRad), sw = Math.sin(b.yawRad);
      const localCorners = [
        [-hx, -hy, -hz], [hx, -hy, -hz], [hx, hy, -hz], [-hx, hy, -hz],
        [-hx, -hy, hz], [hx, -hy, hz], [hx, hy, hz], [-hx, hy, hz],
      ];
      const worldCorners = new Array(8);
      for (let cIdx = 0; cIdx < 8; cIdx += 1) {
        const c = localCorners[cIdx];
        worldCorners[cIdx] = [
          b.cx + c[0] * cw - c[1] * sw,
          b.cy + c[0] * sw + c[1] * cw,
          b.cz + c[2],
        ];
      }
      const worldFaces = new Array(6);
      for (let fIdx = 0; fIdx < 6; fIdx += 1) {
        const fd = PREVIEW_3D_FACE_DEFS[fIdx];
        worldFaces[fIdx] = {
          idx: fd.idx,
          nx: fd.n[0] * cw - fd.n[1] * sw,
          ny: fd.n[0] * sw + fd.n[1] * cw,
          nz: fd.n[2],
          fill: shadeRgb(b.rgb, fd.light),
        };
      }
      bakedBoxes.push({
        worldCorners: worldCorners,
        worldFaces: worldFaces,
        alpha: b.alpha,
        stroke: b.stroke,
      });
    }

    // 预烘焙闭合自由多边形 3D 棱柱（底面/顶面 + 全部外侧面与法线着色）
    const bakedPolygons = [];
    for (let pi = 0; pi < rawPolys.length; pi += 1) {
      const poly = rawPolys[pi];
      const pts = (poly.pts || []).slice();
      if (pts.length < 3) continue;
      let area2 = 0;
      for (let i = 0; i < pts.length; i += 1) {
        const a = pts[i], b = pts[(i + 1) % pts.length];
        area2 += a[0] * b[1] - b[0] * a[1];
      }
      if (Math.abs(area2) < 10) continue;
      if (area2 < 0) pts.reverse(); // 统一 CCW 绕序保证侧面法线朝外
      const z0 = poly.z0, z1 = poly.z1;
      const botPts = [];
      const topPts = [];
      for (let i = 0; i < pts.length; i += 1) {
        const vx = pts[i][0], vy = pts[i][1];
        if (vx < minX) minX = vx;
        if (vx > maxX) maxX = vx;
        if (vy < minY) minY = vy;
        if (vy > maxY) maxY = vy;
        botPts.push([vx, vy, z0]);
        topPts.push([vx, vy, z1]);
      }
      if (z0 < minZ) minZ = z0;
      if (z1 > maxZ) maxZ = z1;
      const sides = [];
      for (let i = 0; i < pts.length; i += 1) {
        const j = (i + 1) % pts.length;
        const ex = pts[j][0] - pts[i][0];
        const ey = pts[j][1] - pts[i][1];
        const elen = Math.hypot(ex, ey) || 1;
        // CCW 边外法线 = (ey, -ex, 0)
        const nx = ey / elen;
        const ny = -ex / elen;
        const lightFactor = 0.72 + Math.max(0, nx * 0.18 + ny * 0.12);
        sides.push({ i: i, j: j, nx: nx, ny: ny, fill: shadeRgb(poly.rgb, lightFactor) });
      }
      bakedPolygons.push({
        botPts: botPts,
        topPts: topPts,
        sides: sides,
        topFill: shadeRgb(poly.rgb, 1.08),
        botFill: shadeRgb(poly.rgb, 0.56),
        alpha: poly.alpha,
        stroke: poly.stroke,
      });
    }

    const bcx = (minX + maxX) * 0.5;
    const bcy = (minY + maxY) * 0.5;
    const bcz = (minZ + maxZ) * 0.5;
    const span = Math.max(600, Math.hypot(maxX - minX, maxY - minY, maxZ - minZ));
    const gridSpan = Math.max(800, Math.ceil(Math.max(maxX - minX, maxY - minY) / 400) * 200);
    const gridStep = gridSpan > 1600 ? 400 : 200;

    const cached = {
      bakedBoxes: bakedBoxes,
      bakedPolygons: bakedPolygons,
      labels3d: raw.labels3d,
      lights3d: raw.lights3d,
      bcx: bcx,
      bcy: bcy,
      bcz: bcz,
      minZ: minZ,
      span: span,
      gridSpan: gridSpan,
      gridStep: gridStep,
    };
    studio.cache3dKey = key;
    studio.cache3dData = cached;
    return cached;
  }

  function drawPreview3DScene(ctx, width, height, sk, opts) {
    const pal = getCanvasPalette(false);
    ctx.save();
    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, width, height);

    const data = getCached3dPreviewData(sk);
    // 停靠视口的观察中心是 UE 世界坐标，画板使用相对原点的 (Y, X, Z)。
    const view = (opts && opts.view) || studio.view3d;
    const target = view.target;
    const origin = sk.origin_cm || [0, 0, 0];
    const bcx = target ? target[1] - origin[1] : data.bcx;
    const bcy = target ? target[0] - origin[0] : data.bcy;
    const bcz = target ? target[2] - origin[2] : data.bcz;
    const minZ = data.minZ;
    const span = data.span;

    const yawRad = (view.yawDeg * Math.PI) / 180;
    const pitchRad = (view.pitchDeg * Math.PI) / 180;
    const cy = Math.cos(yawRad), sy = Math.sin(yawRad);
    const cp = Math.cos(pitchRad), sp = Math.sin(pitchRad);
    const camDist = span * 2.4;
    const scaleFactor = opts && opts.docked3d ? 1.28 : 0.96;
    const baseScale = ((Math.min(width, height) * scaleFactor) / span) * view.zoom;
    const screenCx = width * 0.5 + view.panX;
    const screenCy = height * 0.56 + view.panY;

    // 严格右手正交投影基（行列式 +1，彻底杜绝镜像）：
    // X=东, Y=北, Z=上；yaw=0, pitch=90° 正顶视时 +X 朝右、+Y 朝上，与 2D 画板完全同手性
    const rightVec = [cy, -sy, 0];
    const upVec = [sy * sp, cy * sp, cp];
    const viewDirWorld = [-sy * cp, -cy * cp, sp];
    const r0 = rightVec[0], r1 = rightVec[1];
    const u0 = upVec[0], u1 = upVec[1], u2 = upVec[2];
    const v0 = viewDirWorld[0], v1 = viewDirWorld[1], v2 = viewDirWorld[2];

    const projectPt = function (x, y, z) {
      const dx = x - bcx;
      const dy = y - bcy;
      const dz = z - bcz;
      const rx = dx * r0 + dy * r1;
      const ryUp = dx * u0 + dy * u1 + dz * u2;
      const rz = dx * v0 + dy * v1 + dz * v2;
      const persp = camDist / Math.max(120, camDist - rz);
      return {
        sx: screenCx + rx * baseScale * persp,
        sy: screenCy - ryUp * baseScale * persp,
        depth: rz,
      };
    };

    // 地面参考网格线（合批为 1 次 beginPath + stroke）
    ctx.strokeStyle = pal.gridMinor;
    ctx.lineWidth = 1;
    const gridSpan = data.gridSpan;
    const gridStep = data.gridStep;
    ctx.beginPath();
    for (let g = -gridSpan; g <= gridSpan; g += gridStep) {
      const a1 = projectPt(bcx + g, bcy - gridSpan, minZ);
      const b1 = projectPt(bcx + g, bcy + gridSpan, minZ);
      ctx.moveTo(a1.sx, a1.sy);
      ctx.lineTo(b1.sx, b1.sy);
      const a2 = projectPt(bcx - gridSpan, bcy + g, minZ);
      const b2 = projectPt(bcx + gridSpan, bcy + g, minZ);
      ctx.moveTo(a2.sx, a2.sy);
      ctx.lineTo(b2.sx, b2.sy);
    }
    ctx.stroke();

    // 投影预烘焙世界顶点并收集可见面（按深度画家排序）
    const faces = [];
    const bakedBoxes = data.bakedBoxes;
    for (let i = 0; i < bakedBoxes.length; i += 1) {
      const b = bakedBoxes[i];
      const wc = b.worldCorners;
      const projCorners = new Array(8);
      for (let cIdx = 0; cIdx < 8; cIdx += 1) {
        const pt = wc[cIdx];
        projCorners[cIdx] = projectPt(pt[0], pt[1], pt[2]);
      }
      const wf = b.worldFaces;
      for (let fIdx = 0; fIdx < 6; fIdx += 1) {
        const fd = wf[fIdx];
        const ndotv = fd.nx * v0 + fd.ny * v1 + fd.nz * v2;
        if (ndotv <= -0.05) continue;
        const p0 = projCorners[fd.idx[0]];
        const p1 = projCorners[fd.idx[1]];
        const p2 = projCorners[fd.idx[2]];
        const p3 = projCorners[fd.idx[3]];
        faces.push({
          pts: [p0, p1, p2, p3],
          depth: (p0.depth + p1.depth + p2.depth + p3.depth) * 0.25,
          fill: fd.fill,
          alpha: b.alpha,
          stroke: b.stroke,
        });
      }
    }

    const bakedPolys = data.bakedPolygons || [];
    for (let pi = 0; pi < bakedPolys.length; pi += 1) {
      const bp = bakedPolys[pi];
      const n = bp.botPts.length;
      const pBot = new Array(n);
      const pTop = new Array(n);
      let sumBotD = 0, sumTopD = 0;
      for (let k = 0; k < n; k += 1) {
        const b3 = bp.botPts[k], t3 = bp.topPts[k];
        pBot[k] = projectPt(b3[0], b3[1], b3[2]);
        pTop[k] = projectPt(t3[0], t3[1], t3[2]);
        sumBotD += pBot[k].depth;
        sumTopD += pTop[k].depth;
      }
      if (v2 > -0.05) {
        faces.push({ pts: pTop, depth: sumTopD / n, fill: bp.topFill, alpha: bp.alpha, stroke: bp.stroke });
      }
      if (-v2 > -0.05) {
        faces.push({ pts: pBot, depth: sumBotD / n, fill: bp.botFill, alpha: bp.alpha, stroke: bp.stroke });
      }
      for (let si = 0; si < bp.sides.length; si += 1) {
        const sd = bp.sides[si];
        const ndotv = sd.nx * v0 + sd.ny * v1;
        if (ndotv <= -0.05) continue;
        const q0 = pBot[sd.i], q1 = pBot[sd.j], q2 = pTop[sd.j], q3 = pTop[sd.i];
        faces.push({
          pts: [q0, q1, q2, q3],
          depth: (q0.depth + q1.depth + q2.depth + q3.depth) * 0.25,
          fill: sd.fill,
          alpha: bp.alpha,
          stroke: bp.stroke,
        });
      }
    }

    faces.sort(function (a, b) { return a.depth - b.depth; });

    ctx.lineWidth = 0.9;
    for (let i = 0; i < faces.length; i += 1) {
      const f = faces[i];
      const fPts = f.pts;
      if (!fPts || fPts.length < 3) continue;
      ctx.beginPath();
      ctx.moveTo(fPts[0].sx, fPts[0].sy);
      for (let k = 1; k < fPts.length; k += 1) {
        ctx.lineTo(fPts[k].sx, fPts[k].sy);
      }
      ctx.closePath();
      ctx.globalAlpha = f.alpha;
      ctx.fillStyle = f.fill;
      ctx.fill();
      ctx.globalAlpha = Math.min(1, f.alpha + 0.05);
      ctx.strokeStyle = f.stroke;
      ctx.stroke();
    }
    ctx.globalAlpha = 1;

    // 灯光球体标记
    data.lights3d.forEach(function (lt) {
      const pt = projectPt(lt.x, lt.y, lt.z);
      ctx.beginPath();
      ctx.arc(pt.sx, pt.sy, 10, 0, Math.PI * 2);
      ctx.fillStyle = lt.color;
      ctx.globalAlpha = 0.25;
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.beginPath();
      ctx.arc(pt.sx, pt.sy, 4.5, 0, Math.PI * 2);
      ctx.fillStyle = lt.color;
      ctx.fill();
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 1.2;
      ctx.stroke();
    });

    // 自定义元素漂浮名称标签（按屏幕垂直间距防重叠）
    ctx.font = "bold 10px 'Microsoft YaHei UI', sans-serif";
    ctx.textAlign = "center";
    const placedLabelYs = [];
    data.labels3d.forEach(function (lb) {
      const pt = projectPt(lb.x, lb.y, lb.z);
      let ly = pt.sy;
      placedLabelYs.forEach(function (prevY) {
        if (Math.abs(ly - prevY) < 20) {
          ly = prevY - 21;
        }
      });
      placedLabelYs.push(ly);
      const tw = ctx.measureText(lb.text).width + 10;
      ctx.fillStyle = "rgba(8, 13, 24, 0.86)";
      roundRectPath(ctx, pt.sx - tw * 0.5, ly - 9, tw, 18, 4);
      ctx.fill();
      ctx.strokeStyle = lb.color;
      ctx.lineWidth = 1.0;
      ctx.stroke();
      ctx.fillStyle = "#f8fafc";
      ctx.fillText(lb.text, pt.sx, ly + 3.5);
    });
    ctx.textAlign = "left";

    // 右下角操作提示（停靠 3D 视口自带精简底部胶囊提示时跳过，彻底杜绝双层文字重叠）
    if (!opts || !opts.hideBottomHint) {
      const hint = "左键拖拽 360° 旋转 · 右键平移 · 滚轮缩放 · 双击重置视角";
      ctx.font = "11px 'Microsoft YaHei UI', sans-serif";
      const hw = ctx.measureText(hint).width + 16;
      ctx.fillStyle = pal.hudBg;
      roundRectPath(ctx, width - hw - 12, height - 30, hw, 22, 6);
      ctx.fill();
      ctx.fillStyle = pal.axisText;
      ctx.fillText(hint, width - hw - 4, height - 15);
    }

    update3dHudBadge();
    ctx.restore();
  }

  function renderCanvas() {
    const canvas = $("studio-canvas");
    if (!canvas) return;
    const rect = getCachedCanvasRect(canvas, false);
    if (!rect || rect.width < 10 || rect.height < 10) {
      return;
    }
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const targetW = Math.round(rect.width * dpr);
    const targetH = Math.round(rect.height * dpr);
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }
    studio.viewport.width = rect.width;
    studio.viewport.height = rect.height;
    if (studio.viewport.needsFit && !studio.view3dActive) {
      fitViewportToSketch();
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (studio.view3dActive) {
      drawPreview3DScene(ctx, rect.width, rect.height, studio.sketch);
    } else {
      drawSketchScene(ctx, studio.viewport, studio.sketch, { forceDarkExport: false });
      drawCollabOverlays(ctx, studio.viewport, studio.sketch);
      drawUeLiveLinkOverlay(ctx, studio.viewport, studio.sketch);
    }
    updateCollabSummaryPill();
    // 同步以 60fps 刷新右侧原生停靠的底层 3D 预览画布（左画右看，毫秒级跟手）
    renderDocked3dPreviewCanvas();
  }

  /**
   * 绘制即时协作叠加层（三级结构锁标识 + AI 改动脉冲高亮框）：
   * 1. 为 `lock === "locked"` 图元绘制金色锁标小胶囊，使画板与精修护栏状态一目了然；
   * 2. 为 AI 最近 1.8 秒内新增/修改的图元绘制青色虚线外框与 "AI" 角标，
   *    零 shadowBlur 实现高帧率无卡顿视觉反馈。
   */
  function drawCollabOverlays(ctx, vp, sk) {
    if (!sk || !Array.isArray(sk.primitives)) return;
    const now = Date.now();
    const activeFlId = getActiveFloor(sk).id;
    const fbFlId = getFallbackFloorId(sk);
    const isElev = sk.mode === "elevation_xz";

    let hasActiveHighlight = false;
    Object.keys(studio.aiHighlightIds).forEach(function (id) {
      if (studio.aiHighlightIds[id] <= now) {
        delete studio.aiHighlightIds[id];
      } else {
        hasActiveHighlight = true;
      }
    });

    sk.primitives.forEach(function (p) {
      if (!p || (!isElev && !belongsToFloor(p, activeFlId, fbFlId))) return;
      const isLocked = p.lock === "locked";
      const expireAt = studio.aiHighlightIds[p.id] || 0;
      const isHighlighted = expireAt > now;
      if (!isLocked && !isHighlighted) return;

      let cx = 0;
      let cy = 0;
      let halfW = 36;
      let halfH = 36;
      if (p.kind === "wall") {
        const s1 = worldToScreen(Number(p.x1 || 0), Number(p.y1 || 0), vp);
        const s2 = worldToScreen(Number(p.x2 || 0), Number(p.y2 || 0), vp);
        cx = (s1.sx + s2.sx) / 2;
        cy = (s1.sy + s2.sy) / 2;
        halfW = Math.max(22, Math.abs(s2.sx - s1.sx) / 2 + 10);
        halfH = Math.max(16, Math.abs(s2.sy - s1.sy) / 2 + 10);
      } else {
        const sc = worldToScreen(Number(p.x || 0), Number(p.y || 0), vp);
        cx = sc.sx;
        cy = sc.sy;
        const rPx = Number(p.radius_cm || 0) * vp.pxPerCm;
        const wPx = Number(p.width_cm || 0) * vp.pxPerCm;
        const dPx = Number(p.depth_cm || p.height_cm || 0) * vp.pxPerCm;
        halfW = Math.max(20, (wPx > 0 ? wPx / 2 : rPx) + 8);
        halfH = Math.max(20, (dPx > 0 ? dPx / 2 : rPx) + 8);
      }

      ctx.save();
      if (isHighlighted) {
        const ratio = Math.max(0.25, Math.min(1, (expireAt - now) / 1800));
        ctx.strokeStyle = "#22d3ee";
        ctx.globalAlpha = ratio;
        ctx.lineWidth = 2.4;
        ctx.setLineDash([6, 4]);
        ctx.strokeRect(cx - halfW, cy - halfH, halfW * 2, halfH * 2);
        ctx.setLineDash([]);
        ctx.fillStyle = "#083344";
        ctx.fillRect(cx + halfW - 22, cy - halfH - 14, 22, 14);
        ctx.fillStyle = "#67e8f9";
        ctx.font = "bold 9px monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("AI", cx + halfW - 11, cy - halfH - 7);
      }
      if (isLocked) {
        ctx.globalAlpha = 0.94;
        ctx.fillStyle = "#451a03";
        ctx.strokeStyle = "#f59e0b";
        ctx.lineWidth = 1.2;
        const lx = cx - halfW;
        const ly = cy - halfH - 14;
        ctx.fillRect(lx, ly, 36, 14);
        ctx.strokeRect(lx, ly, 36, 14);
        ctx.fillStyle = "#fcd34d";
        ctx.font = "bold 9px sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("LOCK", lx + 18, ly + 7);
      }
      ctx.restore();
    });

    if (hasActiveHighlight && !studio.aiHighlightTimer) {
      studio.aiHighlightTimer = window.setTimeout(function () {
        studio.aiHighlightTimer = null;
        scheduleRenderCanvas();
      }, 220);
    }
  }

  /**
   * 绘制 UE5 实机双向联动 2D 实时叠加层（零 shadowBlur 高性能绘制）：
   * 1. UE5 自动回传变更脉冲框：最近 2 秒内从 UE5 同步移动/缩放/新增的图元呈翡翠绿虚线高亮 + "UE5" 角标；
   * 2. UE5 编辑器当前选中光环：与 UE5 Outliner / Viewport 选中态实时呼应，绘制琥珀实线框 + "UE5 选中" 胶囊；
   * 3. UE5 编辑器视口相机雷达视锥：按俯视 XY ↔ UE5 左手坐标映射（canvas_x = ue_y - oy,
   *    canvas_y = ue_x - ox；屏幕角度 atan2(-cos(yaw), sin(yaw))）实时绘制青色 FOV 扇形与朝向箭头。
   */
  function drawUeLiveLinkOverlay(ctx, vp, sk) {
    if (!sk || sk.mode === "elevation_xz") return;
    const now = Date.now();
    const activeFlId = getActiveFloor(sk).id;
    const fbFlId = getFallbackFloorId(sk);

    let hasUePulse = false;
    Object.keys(studio.ueHighlightIds || {}).forEach(function (id) {
      if (studio.ueHighlightIds[id] <= now) {
        delete studio.ueHighlightIds[id];
      } else {
        hasUePulse = true;
      }
    });

    const ueSelSet = {};
    (studio.ueSelectedPids || []).forEach(function (pid) {
      if (pid) ueSelSet[String(pid)] = true;
    });

    (sk.primitives || []).forEach(function (p) {
      if (!p || !belongsToFloor(p, activeFlId, fbFlId)) return;
      const expireAt = (studio.ueHighlightIds && studio.ueHighlightIds[p.id]) || 0;
      const isUeUpdated = expireAt > now;
      const isUeSelected = Boolean(ueSelSet[String(p.id)]);
      if (!isUeUpdated && !isUeSelected) return;

      let cx = 0;
      let cy = 0;
      let halfW = 34;
      let halfH = 34;
      if (p.kind === "wall") {
        const s1 = worldToScreen(Number(p.x1 || 0), Number(p.y1 || 0), vp);
        const s2 = worldToScreen(Number(p.x2 || 0), Number(p.y2 || 0), vp);
        cx = (s1.sx + s2.sx) / 2;
        cy = (s1.sy + s2.sy) / 2;
        halfW = Math.max(22, Math.abs(s2.sx - s1.sx) / 2 + 12);
        halfH = Math.max(16, Math.abs(s2.sy - s1.sy) / 2 + 12);
      } else {
        const sc = worldToScreen(Number(p.x || 0), Number(p.y || 0), vp);
        cx = sc.sx;
        cy = sc.sy;
        const rPx = Number(p.radius_cm || 0) * vp.pxPerCm;
        const wPx = Number(p.width_cm || 0) * vp.pxPerCm;
        const dPx = Number(p.depth_cm || p.height_cm || 0) * vp.pxPerCm;
        halfW = Math.max(20, (wPx > 0 ? wPx / 2 : rPx) + 10);
        halfH = Math.max(20, (dPx > 0 ? dPx / 2 : rPx) + 10);
      }

      ctx.save();
      if (isUeUpdated) {
        const ratio = Math.max(0.28, Math.min(1, (expireAt - now) / 2000));
        ctx.globalAlpha = ratio;
        ctx.strokeStyle = "#10b981";
        ctx.lineWidth = 2.6;
        ctx.setLineDash([7, 4]);
        ctx.strokeRect(cx - halfW, cy - halfH, halfW * 2, halfH * 2);
        ctx.setLineDash([]);
        ctx.fillStyle = "#064e3b";
        ctx.fillRect(cx - halfW, cy + halfH + 2, 32, 14);
        ctx.fillStyle = "#6ee7b7";
        ctx.font = "bold 9px monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("UE5", cx - halfW + 16, cy + halfH + 9);
      }
      if (isUeSelected) {
        ctx.globalAlpha = 0.96;
        ctx.strokeStyle = "#f59e0b";
        ctx.lineWidth = 2.0;
        ctx.strokeRect(cx - halfW - 3, cy - halfH - 3, (halfW + 3) * 2, (halfH + 3) * 2);
        ctx.fillStyle = "#451a03";
        ctx.fillRect(cx + halfW - 46, cy + halfH + 2, 46, 14);
        ctx.strokeStyle = "#fbbf24";
        ctx.lineWidth = 1;
        ctx.strokeRect(cx + halfW - 46, cy + halfH + 2, 46, 14);
        ctx.fillStyle = "#fde68a";
        ctx.font = "bold 9px sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("UE5 选中", cx + halfW - 23, cy + halfH + 9);
      }
      ctx.restore();
    });

    // 绘制 UE5 编辑器主视口相机雷达视锥
    const cam = studio.ueLiveCamera;
    if (cam && Number.isFinite(Number(cam.canvas_x)) && Number.isFinite(Number(cam.canvas_y))) {
      const sc = worldToScreen(Number(cam.canvas_x), Number(cam.canvas_y), vp);
      // 仅在屏幕可见区附近绘制，避免坐标极端偏离时溢出
      if (sc.sx >= -120 && sc.sx <= vp.width + 120 && sc.sy >= -120 && sc.sy <= vp.height + 120) {
        const yawRad = (Number(cam.yaw_deg || 0) * Math.PI) / 180;
        // UE yaw=0 -> +UE_X -> +canvas_y -> 屏幕上方 (-sy); yaw=90 -> +UE_Y -> +canvas_x -> 屏幕右方 (+sx)
        const dirAngle = Math.atan2(-Math.cos(yawRad), Math.sin(yawRad));
        const halfFov = (29 * Math.PI) / 180;
        const coneLen = 68;

        ctx.save();
        ctx.translate(sc.sx, sc.sy);

        // 半透明扇形视野
        ctx.beginPath();
        ctx.moveTo(0, 0);
        ctx.arc(0, 0, coneLen, dirAngle - halfFov, dirAngle + halfFov);
        ctx.closePath();
        ctx.fillStyle = "rgba(56, 189, 248, 0.16)";
        ctx.fill();
        ctx.strokeStyle = "rgba(56, 189, 248, 0.65)";
        ctx.lineWidth = 1.25;
        ctx.stroke();

        // 中心视线方向箭头
        const ax = Math.cos(dirAngle) * 30;
        const ay = Math.sin(dirAngle) * 30;
        ctx.beginPath();
        ctx.moveTo(0, 0);
        ctx.lineTo(ax, ay);
        ctx.strokeStyle = "#38bdf8";
        ctx.lineWidth = 2.0;
        ctx.stroke();

        // 相机机身圆点
        ctx.beginPath();
        ctx.arc(0, 0, 5.5, 0, Math.PI * 2);
        ctx.fillStyle = "#0ea5e9";
        ctx.fill();
        ctx.strokeStyle = "#f0f9ff";
        ctx.lineWidth = 1.6;
        ctx.stroke();

        // 迷你中文徽标
        ctx.fillStyle = "rgba(8, 25, 44, 0.9)";
        ctx.strokeStyle = "#38bdf8";
        ctx.lineWidth = 1;
        ctx.fillRect(9, -9, 52, 16);
        ctx.strokeRect(9, -9, 52, 16);
        ctx.fillStyle = "#bae6fd";
        ctx.font = "bold 9.5px sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("UE5 镜头", 35, -1);

        ctx.restore();
      }
    }

    if (hasUePulse && !studio.ueHighlightTimer) {
      studio.ueHighlightTimer = window.setTimeout(function () {
        studio.ueHighlightTimer = null;
        scheduleRenderCanvas();
      }, 220);
    }
  }

  /* =========================================================
     6. 画板交互命中检测、事件与内联属性条
  ========================================================= */
  function hitTestSketch(wx, wy) {
    const tolCm = Math.max(24, 16 / Math.max(0.05, studio.viewport.pxPerCm));
    const isElev = studio.sketch.mode === "elevation_xz";
    const activeFlId = getActiveFloor(studio.sketch).id;
    const fbFlId = getFallbackFloorId(studio.sketch);
    const inActiveScope = function (item) {
      return isElev || belongsToFloor(item, activeFlId, fbFlId);
    };

    const labels = studio.sketch.labels || [];
    for (let i = labels.length - 1; i >= 0; i -= 1) {
      const lb = labels[i];
      if (!inActiveScope(lb)) continue;
      if (Math.hypot(wx - lb.x, wy - lb.y) <= tolCm * 1.35) {
        return { group: "label", id: lb.id, item: lb };
      }
    }

    const prims = studio.sketch.primitives || [];
    for (let i = prims.length - 1; i >= 0; i -= 1) {
      const p = prims[i];
      if (!inActiveScope(p)) continue;
      if (p.kind === "wall") {
        const dEnd1 = Math.hypot(wx - p.x1, wy - p.y1);
        const dEnd2 = Math.hypot(wx - p.x2, wy - p.y2);
        const info = distPointToSegment(wx, wy, p.x1, p.y1, p.x2, p.y2);
        const hitDist = Math.max(tolCm, Number(p.thickness_cm || 30) * 0.7);
        if (info.dist <= hitDist) {
          let handle = "body";
          if (dEnd1 <= tolCm) handle = "p1";
          else if (dEnd2 <= tolCm) handle = "p2";
          return { group: "primitive", id: p.id, item: p, handle: handle };
        }
      } else {
        const py = isElev ? Math.max(0, Number(p.y || 0)) : Number(p.y || 0);
        if (p.kind === "pillar" && isElev) {
          const halfW = Math.max(tolCm, Number(p.radius_cm || 45));
          const hCm = Number(p.height_cm || 360);
          if (wx >= p.x - halfW && wx <= p.x + halfW && wy >= py && wy <= py + hCm) {
            return { group: "primitive", id: p.id, item: p };
          }
        } else if (
          !isElev &&
          (p.kind === "cover" || p.kind === "custom") &&
          Array.isArray(p.points) &&
          p.points.length >= 2 &&
          (p.shape_mode === "polygon" || p.shape_mode === "polyline")
        ) {
          const pts = p.points;
          if (p.shape_mode === "polygon" && pts.length >= 3 && pointInPolygon2D(wx, wy, pts)) {
            return { group: "primitive", id: p.id, item: p };
          }
          const edgeTol = p.shape_mode === "polyline" ? Math.max(tolCm, Number(p.thickness_cm || 50) * 0.65) : tolCm;
          const nEdge = p.shape_mode === "polygon" ? pts.length : pts.length - 1;
          for (let ei = 0; ei < nEdge; ei += 1) {
            const pa = pts[ei];
            const pb = pts[(ei + 1) % pts.length];
            if (distPointToSegment(wx, wy, pa[0], pa[1], pb[0], pb[1]).dist <= edgeTol) {
              return { group: "primitive", id: p.id, item: p };
            }
          }
        } else if (p.kind === "custom" || p.kind === "stair" || p.kind === "opening") {
          const halfW = Math.max(tolCm, Number(p.width_cm || 140) * 0.56);
          if (isElev) {
            if (p.kind === "opening") continue;
            const ch = Math.max(tolCm * 1.5, Number(p.height_cm || 120));
            const halfX = p.kind === "stair" ? Math.max(tolCm, Number(p.depth_cm || 260) * 0.56) : halfW;
            if (Math.abs(wx - p.x) <= halfX && wy >= py - tolCm && wy <= py + ch + tolCm) {
              return { group: "primitive", id: p.id, item: p };
            }
          } else {
            const halfH = Math.max(tolCm, Number(p.depth_cm || 140) * 0.56);
            const rad = (Number(p.angle_deg || 0) * Math.PI) / 180;
            const sdx = wx - p.x;
            const sdy = -(wy - py);
            const lx = sdx * Math.cos(rad) + sdy * Math.sin(rad);
            const ly = -sdx * Math.sin(rad) + sdy * Math.cos(rad);
            if (p.shape_mode === "circle") {
              const nx = lx / halfW;
              const ny = ly / halfH;
              if (nx * nx + ny * ny <= 1.15) {
                return { group: "primitive", id: p.id, item: p };
              }
            } else if (Math.abs(lx) <= halfW && Math.abs(ly) <= halfH) {
              return { group: "primitive", id: p.id, item: p };
            }
          }
        } else if (p.kind === "cover" || p.kind === "door" || p.kind === "window") {
          const halfW = Math.max(tolCm, Number(p.width_cm || 180) * 0.6);
          if (isElev) {
            if (p.kind === "door" || p.kind === "window") {
              const dh = Number(p.height_cm || (p.kind === "window" ? 140 : 260));
              if (Math.abs(wx - p.x) <= halfW && wy >= py - tolCm && wy <= py + dh + tolCm) {
                return { group: "primitive", id: p.id, item: p };
              }
            } else {
              const halfH = Math.max(tolCm, Number(p.height_cm || 115) * 0.6);
              if (Math.abs(wx - p.x) <= halfW && Math.abs(wy - py) <= halfH) {
                return { group: "primitive", id: p.id, item: p };
              }
            }
          } else {
            const halfH = Math.max(tolCm, Number(p.depth_cm || 60) * 0.7);
            const rad = (Number(p.angle_deg || 0) * Math.PI) / 180;
            const sdx = wx - p.x;
            const sdy = -(wy - py);
            const lx = sdx * Math.cos(rad) + sdy * Math.sin(rad);
            const ly = -sdx * Math.sin(rad) + sdy * Math.cos(rad);
            if (p.shape_mode === "circle") {
              const nx = lx / halfW;
              const ny = ly / halfH;
              if (nx * nx + ny * ny <= 1.15) {
                return { group: "primitive", id: p.id, item: p };
              }
            } else if (Math.abs(lx) <= halfW && Math.abs(ly) <= halfH) {
              return { group: "primitive", id: p.id, item: p };
            }
          }
        } else {
          const rad = Math.max(tolCm, Number(p.radius_cm || 45));
          if (Math.hypot(wx - p.x, wy - py) <= rad) {
            return { group: "primitive", id: p.id, item: p };
          }
        }
      }
    }

    const strokes = studio.sketch.strokes || [];
    for (let i = strokes.length - 1; i >= 0; i -= 1) {
      const st = strokes[i];
      if (!inActiveScope(st)) continue;
      const pts = st.points || [];
      for (let j = 0; j < pts.length; j += 1) {
        if (j === 0 && Math.hypot(wx - pts[0][0], wy - pts[0][1]) <= tolCm) {
          return { group: "stroke", id: st.id, item: st };
        }
        if (j > 0) {
          const d = distPointToSegment(wx, wy, pts[j - 1][0], pts[j - 1][1], pts[j][0], pts[j][1]);
          if (d.dist <= tolCm) {
            return { group: "stroke", id: st.id, item: st };
          }
        }
      }
    }

    const zones = studio.sketch.zones || [];
    for (let i = zones.length - 1; i >= 0; i -= 1) {
      const z = zones[i];
      if (!inActiveScope(z)) continue;
      if (wx >= z.x && wx <= z.x + z.w && wy >= z.y && wy <= z.y + z.h) {
        return { group: "zone", id: z.id, item: z };
      }
    }

    return null;
  }

  function deleteSketchEntity(group, id) {
    if (!group || !id) return false;
    pushUndoSnapshot();
    let removed = false;
    if (group === "primitive") {
      const next = studio.sketch.primitives.filter(function (p) {
        return p.id !== id;
      });
      removed = next.length !== studio.sketch.primitives.length;
      studio.sketch.primitives = next;
    } else if (group === "stroke") {
      const next = studio.sketch.strokes.filter(function (s) {
        return s.id !== id;
      });
      removed = next.length !== studio.sketch.strokes.length;
      studio.sketch.strokes = next;
    } else if (group === "zone") {
      const next = studio.sketch.zones.filter(function (z) {
        return z.id !== id;
      });
      removed = next.length !== studio.sketch.zones.length;
      studio.sketch.zones = next;
    } else if (group === "label") {
      const next = studio.sketch.labels.filter(function (lb) {
        return lb.id !== id;
      });
      removed = next.length !== studio.sketch.labels.length;
      studio.sketch.labels = next;
    }
    if (studio.selectedItem && studio.selectedItem.group === group && studio.selectedItem.id === id) {
      studio.selectedItem = null;
      renderSelectionBar();
    }
    if (removed) {
      markSketchChanged(false);
    }
    return removed;
  }

  function findSelectedRecord() {
    if (!studio.selectedItem) return null;
    const g = studio.selectedItem.group;
    const id = studio.selectedItem.id;
    const list =
      g === "primitive"
        ? studio.sketch.primitives
        : g === "stroke"
        ? studio.sketch.strokes
        : g === "zone"
        ? studio.sketch.zones
        : studio.sketch.labels;
    return (
      (list || []).find(function (item) {
        return item.id === id;
      }) || null
    );
  }

  function renderSelectionBar() {
    const bar = $("studio-selection-bar");
    if (!bar) return;
    const rec = findSelectedRecord();
    if (!rec || !studio.selectedItem) {
      bar.replaceChildren();
      bar.classList.add("hidden");
      return;
    }
    const group = studio.selectedItem.group;
    const kind = group === "primitive" ? rec.kind : group;
    const actions = el("div", "studio-selection-actions");
    bar.replaceChildren();
    bar.classList.remove("hidden");
    bar.appendChild(el("span", "mono-badge", (PRIMITIVE_KIND_LABELS[kind] || kind) + " · " + rec.id));

    if (group === "primitive" && rec.kind === "custom") {
      bar.appendChild(el("span", "muted-note", "名称:"));
      const nmInp = document.createElement("input");
      nmInp.type = "text";
      nmInp.maxLength = 64;
      nmInp.className = "text-input studio-sel-input";
      nmInp.placeholder = "自定义名称（必填）";
      nmInp.value = String(rec.name || "");
      nmInp.addEventListener("change", function () {
        const clean = cleanSingleLine(nmInp.value, 64);
        if (!clean) {
          notify("自定义元素名称不能为空。", "error");
          nmInp.value = String(rec.name || "");
          return;
        }
        pushUndoSnapshot();
        rec.name = clean;
        rememberCustomName(clean);
        markSketchChanged(false);
      });
      bar.appendChild(nmInp);

      bar.appendChild(el("span", "muted-note", "备注:"));
      const noteInp = document.createElement("input");
      noteInp.type = "text";
      noteInp.maxLength = 160;
      noteInp.className = "text-input studio-sel-input";
      noteInp.style.width = "140px";
      noteInp.placeholder = "给 AI 的补充说明（可选）";
      noteInp.value = String(rec.note || "");
      noteInp.addEventListener("change", function () {
        pushUndoSnapshot();
        rec.note = cleanSingleLine(noteInp.value, 160);
        markSketchChanged(false);
      });
      bar.appendChild(noteInp);

      const addDimField = function (lbl, key, minV, fallback) {
        bar.appendChild(el("span", "muted-note", lbl));
        const inp = document.createElement("input");
        inp.type = "number";
        if (minV !== null) inp.min = String(minV);
        inp.step = "10";
        inp.className = "text-input studio-sel-num";
        inp.value = String(finiteNumberOr(rec[key], fallback));
        inp.addEventListener("change", function () {
          const v = parseFloat(inp.value);
          if (!Number.isFinite(v) || (minV !== null && v < minV)) {
            inp.value = String(finiteNumberOr(rec[key], fallback));
            return;
          }
          pushUndoSnapshot();
          rec[key] = v;
          markSketchChanged(false);
        });
        bar.appendChild(inp);
      };
      const isCustomFreeform =
        Array.isArray(rec.points) &&
        rec.points.length >= 2 &&
        (rec.shape_mode === "polygon" || rec.shape_mode === "polyline");
      if (!isCustomFreeform) {
        addDimField("宽:", "width_cm", 10, 120);
        addDimField("深:", "depth_cm", 10, 120);
      }
      addDimField("高:", "height_cm", 10, 120);
      addDimField("Z:", "z_cm", -5000, 0);

      const colInp = document.createElement("input");
      colInp.type = "color";
      colInp.className = "studio-custom-color";
      colInp.title = "标记色";
      colInp.value = sanitizeHexColor(rec.color_hex, "#f59e0b");
      colInp.addEventListener("change", function () {
        pushUndoSnapshot();
        rec.color_hex = sanitizeHexColor(colInp.value, "#f59e0b");
        markSketchChanged(false);
      });
      bar.appendChild(colInp);

      if (isCustomFreeform) {
        if (rec.shape_mode === "polyline") {
          addDimField("厚:", "thickness_cm", 10, 50);
        }
        if (rec.points.length >= 3) {
          const togglePolyBtn = el("button", "btn btn-secondary btn-xs", rec.shape_mode === "polygon" ? "闭合实心 → 折线" : "折线路径 → 闭合");
          togglePolyBtn.type = "button";
          togglePolyBtn.addEventListener("click", function () {
            pushUndoSnapshot();
            rec.shape_mode = rec.shape_mode === "polygon" ? "polyline" : "polygon";
            renderSelectionBar();
            markSketchChanged(false);
          });
          bar.appendChild(togglePolyBtn);
        }
      } else {
        const shapeBtn = el("button", "btn btn-ghost btn-xs", rec.shape_mode === "circle" ? "圆形 → 矩形" : "矩形 → 圆形");
        shapeBtn.type = "button";
        shapeBtn.title = "在矩形白模与圆形/圆柱基座之间切换";
        shapeBtn.addEventListener("click", function () {
          pushUndoSnapshot();
          rec.shape_mode = rec.shape_mode === "circle" ? "rect" : "circle";
          renderSelectionBar();
          markSketchChanged(false);
        });
        bar.appendChild(shapeBtn);
      }

      // 融合体状态徽章、玩家可控跨层连通开关、独立不合并开关与一键存为标签
      const semInfoSel = computeClientSemanticClusters(studio.sketch, rec.floor_id || getActiveFloor(studio.sketch).id);
      const myCluster = semInfoSel.primToCluster[rec.id];
      if (myCluster && myCluster.count >= 2) {
        const fb = el("span", "studio-fusion-badge", "融合体 " + myCluster.count + " 块");
        fb.title = "同名且空间相连块已自动融合为一个语义实体；直接拖拽整组移动，按住 Alt 拖拽可单独微调本块";
        bar.appendChild(fb);
      }

      const lvWrap = el("label", "studio-sel-check");
      lvWrap.title = "勾选后：若上下相邻楼层有同名且投影重叠的语义块，编译上下文将标出垂直跨层连通关系（如楼梯或双层炮塔）";
      const lvChk = document.createElement("input");
      lvChk.type = "checkbox";
      lvChk.checked = Boolean(rec.link_vertical);
      lvChk.addEventListener("change", function () {
        pushUndoSnapshot();
        rec.link_vertical = Boolean(lvChk.checked);
        renderSelectionBar();
        markSketchChanged(false);
      });
      lvWrap.appendChild(lvChk);
      lvWrap.appendChild(el("span", "", "跨层连通"));
      bar.appendChild(lvWrap);

      const nmWrap = el("label", "studio-sel-check");
      nmWrap.title = "勾选后强制保持独立，不与同层邻近同名语义块自动融合";
      const nmChk = document.createElement("input");
      nmChk.type = "checkbox";
      nmChk.checked = Boolean(rec.no_merge);
      nmChk.addEventListener("change", function () {
        pushUndoSnapshot();
        rec.no_merge = Boolean(nmChk.checked);
        renderSelectionBar();
        markSketchChanged(false);
      });
      nmWrap.appendChild(nmChk);
      nmWrap.appendChild(el("span", "", "独立不合并"));
      bar.appendChild(nmWrap);

      const saveTagQuickBtn = el("button", "btn btn-ghost btn-xs", "+ 存为标签");
      saveTagQuickBtn.type = "button";
      saveTagQuickBtn.title = "将本图元的名称、颜色、高度与跨层设定存入自定义标签库";
      saveTagQuickBtn.addEventListener("click", function () {
        saveCurrentCustomTag({
          name: rec.name,
          color_hex: rec.color_hex,
          default_height_cm: rec.height_cm,
          default_note: rec.note || "",
          default_link_vertical: Boolean(rec.link_vertical),
          default_shape_mode: rec.shape_mode === "circle" ? "circle" : "rect",
        });
      });
      bar.appendChild(saveTagQuickBtn);
    } else if (group === "primitive" && rec.kind === "cover") {
      bar.appendChild(el("span", "muted-note", "标签:"));
      const cNmInp = document.createElement("input");
      cNmInp.type = "text";
      cNmInp.maxLength = 64;
      cNmInp.className = "text-input studio-sel-input";
      cNmInp.placeholder = "语义标签（给 AI 看）";
      cNmInp.value = String(rec.name || rec.tag || "");
      cNmInp.addEventListener("change", function () {
        pushUndoSnapshot();
        rec.name = cleanSingleLine(cNmInp.value, 64);
        markSketchChanged(false);
      });
      bar.appendChild(cNmInp);

      bar.appendChild(el("span", "muted-note", "高:"));
      const chInp = document.createElement("input");
      chInp.type = "number";
      chInp.min = "10";
      chInp.max = "2000";
      chInp.step = "10";
      chInp.className = "text-input studio-sel-num";
      chInp.value = String(finiteNumberOr(rec.height_cm, 115));
      chInp.addEventListener("change", function () {
        const v = parseFloat(chInp.value);
        if (!Number.isFinite(v) || v < 10) return;
        pushUndoSnapshot();
        rec.height_cm = Math.min(2000, v);
        markSketchChanged(false);
      });
      bar.appendChild(chInp);

      bar.appendChild(el("span", "muted-note", "Z:"));
      const czInp = document.createElement("input");
      czInp.type = "number";
      czInp.min = "-5000";
      czInp.step = "10";
      czInp.className = "text-input studio-sel-num";
      czInp.value = String(finiteNumberOr(rec.z_cm, 0));
      czInp.addEventListener("change", function () {
        const v = parseFloat(czInp.value);
        if (!Number.isFinite(v)) return;
        pushUndoSnapshot();
        rec.z_cm = v;
        markSketchChanged(false);
      });
      bar.appendChild(czInp);

      if (rec.shape_mode === "polyline") {
        bar.appendChild(el("span", "muted-note", "厚:"));
        const ctInp = document.createElement("input");
        ctInp.type = "number";
        ctInp.min = "10";
        ctInp.max = "400";
        ctInp.step = "5";
        ctInp.className = "text-input studio-sel-num";
        ctInp.value = String(finiteNumberOr(rec.thickness_cm, 50));
        ctInp.addEventListener("change", function () {
          const v = parseFloat(ctInp.value);
          if (!Number.isFinite(v) || v < 10) return;
          pushUndoSnapshot();
          rec.thickness_cm = Math.min(400, v);
          markSketchChanged(false);
        });
        bar.appendChild(ctInp);
      }

      const cColInp = document.createElement("input");
      cColInp.type = "color";
      cColInp.className = "studio-custom-color";
      cColInp.title = "标记色";
      cColInp.value = sanitizeHexColor(rec.color_hex, "#10b981");
      cColInp.addEventListener("change", function () {
        pushUndoSnapshot();
        rec.color_hex = sanitizeHexColor(cColInp.value, "#10b981");
        markSketchChanged(false);
      });
      bar.appendChild(cColInp);

      if (Array.isArray(rec.points) && rec.points.length >= 3 && (rec.shape_mode === "polygon" || rec.shape_mode === "polyline")) {
        const toggleCovBtn = el("button", "btn btn-secondary btn-xs", rec.shape_mode === "polygon" ? "闭合实心 → 折线" : "折线路径 → 闭合");
        toggleCovBtn.type = "button";
        toggleCovBtn.addEventListener("click", function () {
          pushUndoSnapshot();
          rec.shape_mode = rec.shape_mode === "polygon" ? "polyline" : "polygon";
          renderSelectionBar();
          markSketchChanged(false);
        });
        bar.appendChild(toggleCovBtn);
      } else if (rec.shape_mode !== "polyline" && rec.shape_mode !== "polygon") {
        const cShapeBtn = el("button", "btn btn-ghost btn-xs", rec.shape_mode === "circle" ? "圆形 → 矩形" : "矩形 → 圆形");
        cShapeBtn.type = "button";
        cShapeBtn.addEventListener("click", function () {
          pushUndoSnapshot();
          rec.shape_mode = rec.shape_mode === "circle" ? "rect" : "circle";
          renderSelectionBar();
          markSketchChanged(false);
        });
        bar.appendChild(cShapeBtn);
      }

      const cLvWrap = el("label", "studio-sel-check");
      cLvWrap.title = "勾选后与相邻上下楼层同名语义块标记垂直跨层连通";
      const cLvChk = document.createElement("input");
      cLvChk.type = "checkbox";
      cLvChk.checked = Boolean(rec.link_vertical);
      cLvChk.addEventListener("change", function () {
        pushUndoSnapshot();
        rec.link_vertical = Boolean(cLvChk.checked);
        renderSelectionBar();
        markSketchChanged(false);
      });
      cLvWrap.appendChild(cLvChk);
      cLvWrap.appendChild(el("span", "", "跨层连通"));
      bar.appendChild(cLvWrap);

      const cNmWrap = el("label", "studio-sel-check");
      cNmWrap.title = "勾选后不与同层同名邻近块融合";
      const cNmChk = document.createElement("input");
      cNmChk.type = "checkbox";
      cNmChk.checked = Boolean(rec.no_merge);
      cNmChk.addEventListener("change", function () {
        pushUndoSnapshot();
        rec.no_merge = Boolean(cNmChk.checked);
        renderSelectionBar();
        markSketchChanged(false);
      });
      cNmWrap.appendChild(cNmChk);
      cNmWrap.appendChild(el("span", "", "独立不合并"));
      bar.appendChild(cNmWrap);
    } else if (group === "stroke") {
      bar.appendChild(el("span", "muted-note", "标签:"));
      const sLblInp = document.createElement("input");
      sLblInp.type = "text";
      sLblInp.maxLength = 64;
      sLblInp.className = "text-input studio-sel-input";
      sLblInp.placeholder = "语义标签（给 AI 看）";
      sLblInp.value = String(rec.label || "");
      sLblInp.addEventListener("change", function () {
        pushUndoSnapshot();
        rec.label = cleanSingleLine(sLblInp.value, 64);
        markSketchChanged(false);
      });
      bar.appendChild(sLblInp);

      bar.appendChild(el("span", "muted-note", "高:"));
      const sHInp = document.createElement("input");
      sHInp.type = "number";
      sHInp.min = "10";
      sHInp.max = "2000";
      sHInp.step = "10";
      sHInp.className = "text-input studio-sel-num";
      sHInp.placeholder = "可选";
      sHInp.value = rec.height_cm ? String(rec.height_cm) : "";
      sHInp.addEventListener("change", function () {
        const v = parseFloat(sHInp.value);
        pushUndoSnapshot();
        if (Number.isFinite(v) && v >= 10) {
          rec.height_cm = Math.min(2000, v);
        } else {
          delete rec.height_cm;
        }
        markSketchChanged(false);
      });
      bar.appendChild(sHInp);

      if (Array.isArray(rec.points) && rec.points.length >= 3) {
        const clBtn = el("button", "btn btn-secondary btn-xs", rec.closed ? "闭合轮廓 → 开放" : "开放笔划 → 闭合");
        clBtn.type = "button";
        clBtn.addEventListener("click", function () {
          pushUndoSnapshot();
          rec.closed = !rec.closed;
          renderSelectionBar();
          markSketchChanged(false);
        });
        bar.appendChild(clBtn);
      }
    } else if (group === "label" || group === "zone" || group === "primitive") {
      const labelField = group === "label" ? "text" : group === "zone" ? "label" : "tag";
      const txtInp = document.createElement("input");
      txtInp.type = "text";
      txtInp.className = "text-input studio-sel-input";
      txtInp.placeholder = group === "primitive" ? "标签 (tag)" : "名称文案";
      txtInp.value = String(rec[labelField] || "");
      txtInp.addEventListener("change", function () {
        pushUndoSnapshot();
        rec[labelField] = txtInp.value;
        markSketchChanged(false);
      });
      bar.appendChild(txtInp);
    }

    if (group === "primitive") {
      const isFreeformShape =
        (rec.kind === "cover" || rec.kind === "custom") &&
        Array.isArray(rec.points) &&
        rec.points.length >= 2 &&
        (rec.shape_mode === "polygon" || rec.shape_mode === "polyline");
      if (
        !isFreeformShape &&
        (rec.kind === "door" || rec.kind === "window" || rec.kind === "cover" || rec.kind === "spawn" || rec.kind === "custom" || rec.kind === "stair" || rec.kind === "opening")
      ) {
        const angKey = rec.kind === "spawn" ? "yaw_deg" : "angle_deg";
        bar.appendChild(el("span", "muted-note", "角度:"));
        const angInp = document.createElement("input");
        angInp.type = "number";
        angInp.step = "15";
        angInp.className = "text-input studio-sel-num";
        angInp.value = String(finiteNumberOr(rec[angKey], 0));
        angInp.addEventListener("change", function () {
          const v = parseFloat(angInp.value);
          if (!Number.isFinite(v)) return;
          pushUndoSnapshot();
          rec[angKey] = v;
          markSketchChanged(false);
        });
        bar.appendChild(angInp);

        const rotBtn = el("button", "btn btn-ghost btn-xs", "+45°");
        rotBtn.type = "button";
        rotBtn.addEventListener("click", function () {
          pushUndoSnapshot();
          rec[angKey] = (finiteNumberOr(rec[angKey], 0) + 45) % 360;
          angInp.value = String(rec[angKey]);
          markSketchChanged(false);
        });
        actions.appendChild(rotBtn);
      }

      if (
        !isFreeformShape &&
        (rec.kind === "door" || rec.kind === "window" || rec.kind === "cover" || rec.kind === "stair" || rec.kind === "opening")
      ) {
        const minW = rec.kind === "stair" ? 50 : 20;
        bar.appendChild(el("span", "muted-note", "宽:"));
        const wInp = document.createElement("input");
        wInp.type = "number";
        wInp.min = String(minW);
        wInp.step = "10";
        wInp.className = "text-input studio-sel-num";
        wInp.value = String(rec.width_cm || 180);
        wInp.addEventListener("change", function () {
          const v = parseFloat(wInp.value);
          if (!Number.isFinite(v)) return;
          const clamped = Math.max(minW, v);
          wInp.value = String(clamped);
          pushUndoSnapshot();
          rec.width_cm = clamped;
          markSketchChanged(false);
        });
        bar.appendChild(wInp);
      }

      if (!isFreeformShape && rec.kind === "cover") {
        bar.appendChild(el("span", "muted-note", "深:"));
        const cdInp = document.createElement("input");
        cdInp.type = "number";
        cdInp.min = "20";
        cdInp.step = "10";
        cdInp.className = "text-input studio-sel-num";
        cdInp.value = String(rec.depth_cm || 50);
        cdInp.addEventListener("change", function () {
          const v = parseFloat(cdInp.value);
          if (!Number.isFinite(v)) return;
          const clamped = Math.max(20, v);
          cdInp.value = String(clamped);
          pushUndoSnapshot();
          rec.depth_cm = clamped;
          markSketchChanged(false);
        });
        bar.appendChild(cdInp);
      }

      if (rec.kind === "door") {
        bar.appendChild(el("span", "muted-note", "造型:"));
        const dStyleBtn = el("button", "btn btn-secondary btn-xs", rec.style === "arch" ? "圆拱门" : "矩形门");
        dStyleBtn.type = "button";
        dStyleBtn.title = "切换门洞样式（开启布尔门窗后圆拱门将在 UE5 真布尔挖弧）";
        dStyleBtn.addEventListener("click", function () {
          pushUndoSnapshot();
          rec.style = rec.style === "arch" ? "rect" : "arch";
          renderSelectionBar();
          markSketchChanged(false);
        });
        bar.appendChild(dStyleBtn);
      }

      if (rec.kind === "window") {
        bar.appendChild(el("span", "muted-note", "高:"));
        const whInp = document.createElement("input");
        whInp.type = "number";
        whInp.min = "30";
        whInp.max = "1200";
        whInp.step = "10";
        whInp.className = "text-input studio-sel-num";
        whInp.value = String(finiteNumberOr(rec.height_cm, 140));
        whInp.addEventListener("change", function () {
          const v = parseFloat(whInp.value);
          if (!Number.isFinite(v)) return;
          const clamped = Math.max(30, Math.min(1200, v));
          whInp.value = String(clamped);
          pushUndoSnapshot();
          rec.height_cm = clamped;
          markSketchChanged(false);
        });
        bar.appendChild(whInp);

        bar.appendChild(el("span", "muted-note", "窗台:"));
        const sillInp = document.createElement("input");
        sillInp.type = "number";
        sillInp.min = "0";
        sillInp.max = "1000";
        sillInp.step = "10";
        sillInp.className = "text-input studio-sel-num";
        sillInp.value = String(finiteNumberOr(rec.sill_height_cm, 100));
        sillInp.addEventListener("change", function () {
          const v = parseFloat(sillInp.value);
          if (!Number.isFinite(v)) return;
          const clamped = Math.max(0, Math.min(1000, v));
          sillInp.value = String(clamped);
          pushUndoSnapshot();
          rec.sill_height_cm = clamped;
          markSketchChanged(false);
        });
        bar.appendChild(sillInp);
      }

      if (rec.kind === "stair" || rec.kind === "opening") {
        const minD = rec.kind === "stair" ? 80 : 40;
        bar.appendChild(el("span", "muted-note", "深:"));
        const dInp = document.createElement("input");
        dInp.type = "number";
        dInp.min = String(minD);
        dInp.step = "10";
        dInp.className = "text-input studio-sel-num";
        dInp.value = String(rec.depth_cm || 260);
        dInp.addEventListener("change", function () {
          const v = parseFloat(dInp.value);
          if (!Number.isFinite(v)) return;
          const clamped = Math.max(minD, v);
          dInp.value = String(clamped);
          pushUndoSnapshot();
          rec.depth_cm = clamped;
          markSketchChanged(false);
        });
        bar.appendChild(dInp);
      }

      if (rec.kind === "stair") {
        const stBtn = el("button", "btn btn-secondary btn-xs", rec.style === "spiral" ? "螺旋梯" : "直跑梯");
        stBtn.type = "button";
        stBtn.addEventListener("click", function () {
          pushUndoSnapshot();
          rec.style = rec.style === "spiral" ? "straight" : "spiral";
          renderSelectionBar();
          markSketchChanged(false);
        });
        bar.appendChild(stBtn);

        bar.appendChild(el("span", "muted-note", "级:"));
        const spInp = document.createElement("input");
        spInp.type = "number";
        spInp.min = "3";
        spInp.max = "16";
        spInp.step = "1";
        spInp.className = "text-input studio-sel-num";
        spInp.style.width = "48px";
        spInp.value = String(finiteNumberOr(rec.steps, 8));
        spInp.addEventListener("change", function () {
          const v = Math.max(3, Math.min(16, Math.round(parseFloat(spInp.value) || 8)));
          pushUndoSnapshot();
          rec.steps = v;
          spInp.value = String(v);
          markSketchChanged(false);
        });
        bar.appendChild(spInp);

        const railLbl = el("label", "studio-floor-check");
        const rChk = document.createElement("input");
        rChk.type = "checkbox";
        rChk.checked = rec.style === "spiral" ? rec.clockwise !== false : Boolean(rec.has_railing);
        rChk.addEventListener("change", function () {
          pushUndoSnapshot();
          if (rec.style === "spiral") rec.clockwise = Boolean(rChk.checked);
          else rec.has_railing = Boolean(rChk.checked);
          markSketchChanged(false);
        });
        railLbl.appendChild(rChk);
        railLbl.appendChild(el("span", "", rec.style === "spiral" ? "顺时针" : "护栏"));
        bar.appendChild(railLbl);
      }

      if (rec.kind === "opening") {
        const railLbl = el("label", "studio-floor-check");
        const rChk = document.createElement("input");
        rChk.type = "checkbox";
        rChk.checked = rec.has_railing !== false;
        rChk.addEventListener("change", function () {
          pushUndoSnapshot();
          rec.has_railing = Boolean(rChk.checked);
          markSketchChanged(false);
        });
        railLbl.appendChild(rChk);
        railLbl.appendChild(el("span", "", "护栏"));
        bar.appendChild(railLbl);

        bar.appendChild(el("span", "muted-note", "开口:"));
        const osSel = document.createElement("select");
        osSel.className = "select-input compact";
        [
          ["none", "四周闭合"],
          ["north", "北口 (+X)"],
          ["south", "南口 (-X)"],
          ["east", "东口 (+Y)"],
          ["west", "西口 (-Y)"],
        ].forEach(function (pair) {
          const opt = el("option", "", pair[1]);
          opt.value = pair[0];
          osSel.appendChild(opt);
        });
        osSel.value = String(rec.open_side || "none");
        osSel.addEventListener("change", function () {
          pushUndoSnapshot();
          rec.open_side = osSel.value;
          markSketchChanged(false);
        });
        bar.appendChild(osSel);
      }

      if (rec.kind === "pillar") {
        const shapeBtn = el("button", "btn btn-secondary btn-xs", rec.shape === "cube" ? "方柱" : "圆柱");
        shapeBtn.type = "button";
        shapeBtn.addEventListener("click", function () {
          pushUndoSnapshot();
          rec.shape = rec.shape === "cube" ? "cylinder" : "cube";
          shapeBtn.textContent = rec.shape === "cube" ? "方柱" : "圆柱";
          markSketchChanged(false);
        });
        bar.appendChild(shapeBtn);
      }

      if (rec.kind === "light") {
        bar.appendChild(el("span", "muted-note", "亮度(cd):"));
        const cdInp = document.createElement("input");
        cdInp.type = "number";
        cdInp.min = "0";
        cdInp.step = "20";
        cdInp.className = "text-input studio-sel-num";
        cdInp.value = String(finiteNumberOr(rec.intensity_cd, 320));
        cdInp.addEventListener("change", function () {
          const v = parseFloat(cdInp.value);
          if (!Number.isFinite(v) || v < 0) return;
          pushUndoSnapshot();
          rec.intensity_cd = v;
          markSketchChanged(false);
        });
        bar.appendChild(cdInp);
      }
    }

    const allFloors = getSortedFloors(studio.sketch);
    if (allFloors.length >= 2 && studio.sketch.mode === "topdown_xy") {
      bar.appendChild(el("span", "muted-note", "楼层:"));
      const flSel = document.createElement("select");
      flSel.className = "select-input compact";
      allFloors.forEach(function (fl) {
        const opt = el("option", "", fl.id);
        opt.value = fl.id;
        flSel.appendChild(opt);
      });
      flSel.value = rec.floor_id || getActiveFloor(studio.sketch).id;
      flSel.addEventListener("change", function () {
        pushUndoSnapshot();
        rec.floor_id = flSel.value;
        studio.selectedItem = null;
        renderSelectionBar();
        markSketchChanged(false);
        notify("已将元素移至楼层 " + flSel.value + "。", "info");
      });
      bar.appendChild(flSel);
    }

    const delBtn = el("button", "btn btn-danger-confirm btn-xs", "删除选中");
    delBtn.type = "button";
    delBtn.addEventListener("click", function () {
      deleteSketchEntity(group, rec.id);
    });
    actions.appendChild(delBtn);
    bar.appendChild(actions);
  }

  function closeInlineLabelEditor() {
    studio.pendingLabelWorld = null;
    const box = $("studio-inline-label-box");
    if (box) {
      box.replaceChildren();
      box.classList.add("hidden");
    }
  }

  function openInlineLabelEditor(sx, sy, wx, wy) {
    const box = $("studio-inline-label-box");
    const stage = $("studio-canvas-stage");
    if (!box || !stage) return;
    studio.pendingLabelWorld = { x: wx, y: wy };
    box.replaceChildren();
    box.classList.remove("hidden");
    const left = Math.max(8, Math.min(stage.clientWidth - 260, sx));
    const top = Math.max(8, Math.min(stage.clientHeight - 54, sy));
    box.style.left = left + "px";
    box.style.top = top + "px";

    const inp = document.createElement("input");
    inp.type = "text";
    inp.className = "text-input";
    inp.style.width = "160px";
    inp.placeholder = "输入标注文字...";
    const okBtn = el("button", "btn btn-primary btn-xs", "添加");
    okBtn.type = "button";
    const cancelBtn = el("button", "btn btn-ghost btn-xs", "取消");
    cancelBtn.type = "button";

    const closeBox = function () {
      studio.pendingLabelWorld = null;
      box.replaceChildren();
      box.classList.add("hidden");
    };
    const commitLabel = function () {
      const txt = (inp.value || "").trim();
      if (txt && studio.pendingLabelWorld) {
        pushUndoSnapshot();
        const nid = makeUid("lb");
        studio.sketch.labels.push({
          id: nid,
          floor_id: getActiveFloor(studio.sketch).id,
          x: studio.pendingLabelWorld.x,
          y: studio.pendingLabelWorld.y,
          text: txt,
        });
        studio.selectedItem = { group: "label", id: nid };
        renderSelectionBar();
        markSketchChanged(false);
      }
      closeBox();
    };

    okBtn.addEventListener("click", commitLabel);
    cancelBtn.addEventListener("click", closeBox);
    inp.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") {
        ev.preventDefault();
        commitLabel();
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        closeBox();
      }
    });

    box.appendChild(inp);
    box.appendChild(okBtn);
    box.appendChild(cancelBtn);
    setTimeout(function () {
      inp.focus();
    }, 15);
  }

  function floorCountText(sk, floor, localCount) {
    const total = sk.primitives.length;
    if (sk.mode !== "topdown_xy" || sk.floors.length < 2) return floor.id + " · " + total + " 图元";
    const count = localCount ?? getFloorEntityCounts(sk, floor.id).primitives;
    return floor.id + " 本层 " + count + " · 全图 " + total;
  }

  function updateCursorStatus() {
    const node = $("studio-cursor-coords");
    if (!node) return;
    const sk = studio.sketch;
    const yLbl = sk.mode === "elevation_xz" ? "Z" : "Y";
    const primCnt = (sk.primitives || []).length;
    const stCnt = (sk.strokes || []).length;
    const zCnt = (sk.zones || []).length;
    const floors = getSortedFloors(sk);
    const activeFl = getActiveFloor(sk);
    let prefix = "", localCount;
    if (floors.length >= 2 && sk.mode === "topdown_xy") {
      const flCnt = getFloorEntityCounts(sk, activeFl.id);
      localCount = flCnt.primitives;
      prefix =
        "[" +
        activeFl.id +
        " · Z=" +
        Math.round(activeFl.elevation_cm) +
        " cm · 本层 " +
        flCnt.primitives +
        " 图元] ";
    }
    const nextText =
      prefix +
      "X: " +
      Math.round(studio.cursorWorld.x) +
      " cm · " +
      yLbl +
      ": " +
      Math.round(studio.cursorWorld.y) +
      " cm | 图元 " +
      primCnt +
      " · 笔划 " +
      stCnt +
      " · 分区 " +
      zCnt;
    if (studio.lastCursorText !== nextText) {
      studio.lastCursorText = nextText;
      node.textContent = nextText;
    }
    const miniCoords = $("studio-mini-coords");
    if (miniCoords) {
      const summary = localCount === undefined ? primCnt + "项" : floorCountText(sk, activeFl, localCount);
      miniCoords.textContent = Math.round(studio.cursorWorld.x) + ", " + Math.round(studio.cursorWorld.y) + " cm · " + summary;
    }
    const floorFabText = $("studio-floor-fab-text");
    if (floorFabText && activeFl) {
      floorFabText.textContent = activeFl.id + " · " + Math.round(activeFl.height_cm || 360) + "cm";
    }
  }

  function setActiveTool(toolName) {
    cancelPendingPolyClick();
    closeInlineLabelEditor();
    studio.activeTool = toolName || "select";
    document.querySelectorAll("[data-studio-tool]").forEach(function (btn) {
      btn.classList.toggle("active", btn.dataset.studioTool === studio.activeTool);
    });
    syncDockToolbarState();
    const canvas = $("studio-canvas");
    if (canvas) {
      canvas.classList.toggle("tool-select", studio.activeTool === "select");
    }
    if (studio.activeTool === "cover" && studio.drawHeightCm === 120) {
      studio.drawHeightCm = 115;
    }
    const strokeBar = $("studio-stroke-options");
    if (strokeBar) {
      strokeBar.classList.toggle("hidden", studio.activeTool !== "stroke");
    }
    renderCustomBar();
    if (studio.activeTool === "custom") {
      const inp = $("studio-custom-name-input");
      if (inp && !cleanSingleLine(inp.value, 64)) {
        setTimeout(function () {
          inp.focus();
        }, 15);
      }
    }
  }

  function commitFreeformEntity(targetKind, shapeMode, rawPts, rectBox) {
    const isElev = studio.sketch.mode === "elevation_xz";
    const activeFl = getActiveFloor(studio.sketch);
    const flId = activeFl.id;
    const isCover = targetKind === "cover";
    const nameInp = $("studio-custom-name-input");
    const rawNm = nameInp ? nameInp.value : (isCover ? studio.coverName : studio.customName);
    let cleanNm = cleanSingleLine(rawNm, 64);
    let autoNamed = false;
    if (!isCover && !cleanNm) {
      // 先落块后改名：绝不丢弃用户刚画好的手绘轮廓，自动赋予默认语义名并引导命名
      const existingCustomCount = (studio.sketch.primitives || []).filter(function (p) {
        return p && p.kind === "custom";
      }).length;
      cleanNm = "未命名实体 #" + (existingCustomCount + 1);
      autoNamed = true;
    }
    if (isCover && !cleanNm) {
      cleanNm = "战术掩体";
    }
    if (!isCover) {
      if (!autoNamed) {
        studio.customName = cleanNm;
        rememberCustomName(cleanNm);
      }
    } else {
      studio.coverName = cleanNm;
    }
    const colHex = sanitizeHexColor(isCover ? studio.coverColor : studio.customColor, isCover ? "#10b981" : "#f59e0b");
    const hCm = Math.max(10, Math.min(2000, finiteNumberOr(studio.drawHeightCm, isCover ? 115 : 120)));
    const thickCm = Math.max(10, Math.min(400, finiteNumberOr(studio.drawThicknessCm, 50)));
    const nid = makeUid(isCover ? "co" : "cu");

    pushUndoSnapshot();
    if (shapeMode === "polygon" || shapeMode === "polyline") {
      const simplified = simplifyPoints2D(rawPts, 10, 48);
      const minPts = shapeMode === "polygon" ? 3 : 2;
      const effMode = simplified.length >= minPts ? shapeMode : (simplified.length >= 2 ? "polyline" : "rect");
      if (effMode === "rect") {
        const p0 = rawPts[0] || [0, 0];
        const recFallback = isCover
          ? {
              id: nid, kind: "cover", floor_id: flId, name: cleanNm, shape_mode: "rect",
              x: snapCoord(p0[0]), y: isElev ? Math.max(0, snapCoord(p0[1])) : snapCoord(p0[1]),
              width_cm: 180, depth_cm: 50, height_cm: hCm, angle_deg: 0, color_hex: colHex, tag: "",
            }
          : {
              id: nid, kind: "custom", floor_id: flId, name: cleanNm, note: "", shape_mode: "rect",
              x: snapCoord(p0[0]), y: isElev ? Math.max(0, snapCoord(p0[1])) : snapCoord(p0[1]),
              z_cm: 0, width_cm: 120, depth_cm: 120, height_cm: hCm, angle_deg: 0, color_hex: colHex, tag: "",
            };
        studio.sketch.primitives.push(recFallback);
      } else {
        const b = computePointsBounds(simplified);
        const recFree = isCover
          ? {
              id: nid, kind: "cover", floor_id: flId, name: cleanNm, shape_mode: effMode, points: simplified,
              x: b.cx, y: b.cy, width_cm: b.widthCm, depth_cm: b.depthCm, height_cm: hCm, thickness_cm: thickCm,
              angle_deg: 0, color_hex: colHex, tag: "",
            }
          : {
              id: nid, kind: "custom", floor_id: flId, name: cleanNm, note: "", shape_mode: effMode, points: simplified,
              x: b.cx, y: b.cy, z_cm: 0, width_cm: b.widthCm, depth_cm: b.depthCm, height_cm: hCm, thickness_cm: thickCm,
              angle_deg: 0, color_hex: colHex, tag: "",
            };
        studio.sketch.primitives.push(recFree);
      }
    } else {
      const bx = rectBox || { cx: 0, cy: 0, widthCm: isCover ? 180 : 120, depthCm: isCover ? 50 : 120 };
      const finalSm = shapeMode === "circle" ? "circle" : "rect";
      const recRect = isCover
        ? {
            id: nid, kind: "cover", floor_id: flId, name: cleanNm, shape_mode: finalSm,
            x: bx.cx, y: isElev ? Math.max(0, bx.cy) : bx.cy,
            width_cm: Math.max(20, bx.widthCm), depth_cm: Math.max(20, bx.depthCm),
            height_cm: hCm, angle_deg: 0, color_hex: colHex, tag: "",
          }
        : {
            id: nid, kind: "custom", floor_id: flId, name: cleanNm, note: String(studio.customNote || ""), shape_mode: finalSm,
            x: bx.cx, y: isElev ? Math.max(0, bx.cy) : bx.cy, z_cm: 0,
            width_cm: Math.max(20, bx.widthCm), depth_cm: Math.max(20, bx.depthCm),
            height_cm: hCm, angle_deg: 0, color_hex: colHex, tag: "",
          };
      if (studio.customLinkVertical) {
        recRect.link_vertical = true;
      }
      studio.sketch.primitives.push(recRect);
    }
    studio.selectedItem = { group: "primitive", id: nid };
    renderSelectionBar();
    markSketchChanged(false);
  }

  function bindCanvasEvents() {
    const canvas = $("studio-canvas");
    if (!canvas) return;

    canvas.addEventListener("contextmenu", function (ev) {
      ev.preventDefault();
    });

    canvas.addEventListener("wheel", function (ev) {
      ev.preventDefault();
      if (studio.view3dActive) {
        const factor3d = ev.deltaY < 0 ? 1.1 : 1 / 1.1;
        studio.view3d.zoom = Math.max(0.35, Math.min(2.6, studio.view3d.zoom * factor3d));
        scheduleRenderCanvas();
        return;
      }
      const rect = getCachedCanvasRect(canvas, true);
      if (!rect) return;
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      const before = screenToWorld(sx, sy, studio.viewport);
      const factor = ev.deltaY < 0 ? 1.12 : 1 / 1.12;
      const nextScale = Math.max(0.06, Math.min(2.6, studio.viewport.pxPerCm * factor));
      studio.viewport.pxPerCm = nextScale;
      const after = screenToWorld(sx, sy, studio.viewport);
      studio.viewport.cx += before.wx - after.wx;
      studio.viewport.cy += before.wy - after.wy;
      scheduleRenderCanvas();
    }, { passive: false });

    canvas.addEventListener("dblclick", function () {
      if (studio.interaction && studio.interaction.type === "draw_poly_click") {
        const itP = studio.interaction;
        studio.interaction = null;
        setFxInteractiveBusy(false);
        const pts = (itP.points || []).slice();
        // 剔除双击产生的重复尾点
        if (pts.length >= 2 && Math.hypot(pts[pts.length - 1][0] - pts[pts.length - 2][0], pts[pts.length - 1][1] - pts[pts.length - 2][1]) < 5) {
          pts.pop();
        }
        if (pts.length >= 2) {
          commitFreeformEntity(itP.targetKind, "polyline", pts, null);
        } else {
          scheduleRenderCanvas();
        }
        return;
      }
      if (!studio.view3dActive) return;
      studio.view3d.yawDeg = 38;
      studio.view3d.pitchDeg = 28;
      studio.view3d.zoom = 1.0;
      studio.view3d.panX = 0;
      studio.view3d.panY = 0;
      scheduleRenderCanvas();
    });

    canvas.addEventListener("pointerdown", function (ev) {
      canvas.focus();
      const rect = getCachedCanvasRect(canvas, true);
      if (!rect) return;
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      if (studio.view3dActive) {
        const isPan3d = ev.button === 1 || ev.button === 2 || studio.spaceDown;
        studio.interaction = {
          type: isPan3d ? "pan_3d" : "orbit_3d",
          startSx: sx,
          startSy: sy,
          origYaw: studio.view3d.yawDeg,
          origPitch: studio.view3d.pitchDeg,
          origPanX: studio.view3d.panX,
          origPanY: studio.view3d.panY,
        };
        setFxInteractiveBusy(true);
        if (isPan3d) canvas.classList.add("tool-pan");
        try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
        return;
      }
      const rawW = screenToWorld(sx, sy, studio.viewport);
      const wx = snapCoord(rawW.wx);
      const wy = snapCoord(rawW.wy);
      studio.cursorWorld = { x: wx, y: wy };
      updateCursorStatus();

      if (ev.button === 1 || ev.button === 2 || studio.spaceDown) {
        studio.interaction = {
          type: "pan",
          startSx: sx,
          startSy: sy,
          origCx: studio.viewport.cx,
          origCy: studio.viewport.cy,
        };
        setFxInteractiveBusy(true);
        canvas.classList.add("tool-pan");
        try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
        return;
      }

      if (ev.button !== 0) return;

      const tool = studio.activeTool;
      const p = getActiveParams();
      const isElev = studio.sketch.mode === "elevation_xz";

      if (tool === "select") {
        // 1. 优先命中当前选中图元的 8 控制点缩放或顶部旋转 Transform Gizmo 手柄
        const gizmoHit = hitTestGizmoHandle(sx, sy, studio.viewport);
        if (gizmoHit && gizmoHit.prim) {
          const gp = gizmoHit.prim;
          if (gizmoHit.handle.id === "rotate") {
            studio.interaction = {
              type: "rotate_gizmo",
              primId: gp.id,
              origItem: deepClone(gp),
              pushedUndo: false,
              lastSx: sx,
              lastSy: sy,
              hudText: Math.round(Number(gp.angle_deg || 0)) + "°",
            };
          } else {
            studio.interaction = {
              type: "resize_gizmo",
              primId: gp.id,
              handle: gizmoHit.handle,
              origItem: deepClone(gp),
              pushedUndo: false,
              lastSx: sx,
              lastSy: sy,
              hudText: Math.round(Number(gp.width_cm || 120)) + " × " + Math.round(Number(gp.depth_cm || 120)) + " cm",
            };
          }
          setFxInteractiveBusy(true);
          try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
          renderCanvas();
          return;
        }

        const hit = hitTestSketch(rawW.wx, rawW.wy);
        if (!hit) {
          studio.selectedItem = null;
          renderSelectionBar();
          renderCanvas();
          return;
        }
        studio.selectedItem = { group: hit.group, id: hit.id };
        renderSelectionBar();
        if (studio.cameraFollowEnabled && hit.group === "primitive") {
          scheduleAutoFocusUeCamera(hit.id);
        }

        // 2. 语义融合簇整组搬运：未按 Alt 时拖动融合体任意一块将协同移动整簇（按住 Alt 可单移子块）
        let clusterOrigItems = null;
        if (!ev.altKey && hit.group === "primitive" && hit.item && (hit.item.kind === "custom" || hit.item.kind === "cover")) {
          const semNow = computeClientSemanticClusters(studio.sketch, getActiveFloor(studio.sketch).id);
          const clHit = semNow.primToCluster[hit.id];
          if (clHit && clHit.count >= 2) {
            clusterOrigItems = [];
            clHit.memberIds.forEach(function (mid) {
              const mp = (studio.sketch.primitives || []).find(function (x) { return x.id === mid; });
              if (mp && mp.lock !== "locked") {
                clusterOrigItems.push({ id: mp.id, orig: deepClone(mp) });
              }
            });
          }
        }

        studio.interaction = {
          type: "drag_item",
          hit: hit,
          startRawX: rawW.wx,
          startRawY: rawW.wy,
          origItem: deepClone(hit.item),
          clusterOrigItems: clusterOrigItems,
          pushedUndo: false,
        };
        try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
        renderCanvas();
        return;
      }

      if (tool === "erase") {
        const hit = hitTestSketch(rawW.wx, rawW.wy);
        if (hit) {
          deleteSketchEntity(hit.group, hit.id);
        }
        studio.interaction = { type: "erase_sweep" };
        try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
        return;
      }

      if (tool === "wall") {
        studio.interaction = { type: "draw_wall", x1: wx, y1: wy, x2: wx, y2: wy };
        try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
        renderCanvas();
        return;
      }

      if (tool === "zone") {
        studio.interaction = { type: "draw_zone", x1: wx, y1: wy, x2: wx, y2: wy };
        try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
        renderCanvas();
        return;
      }

      if (tool === "stroke") {
        studio.interaction = {
          type: "draw_stroke",
          points: [[Math.round(rawW.wx * 10) / 10, Math.round(rawW.wy * 10) / 10]],
          lastSx: sx,
          lastSy: sy,
          startSx: sx,
          startSy: sy,
          willClose: false,
        };
        setFxInteractiveBusy(true);
        try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
        renderCanvas();
        return;
      }

      if (tool === "label") {
        openInlineLabelEditor(sx, sy, wx, wy);
        return;
      }

      // 自由造型绘制类（掩体 / 自定义元素：支持手绘自由形、拖拽矩形、折线点选）
      if (tool === "cover" || tool === "custom") {
        if (tool === "custom") {
          const nameInp = $("studio-custom-name-input");
          const rawName = nameInp ? nameInp.value : studio.customName;
          let cleanName = cleanSingleLine(rawName, 64);
          if (!cleanName) {
            const existingCustomCount = (studio.sketch.primitives || []).filter(function (p) {
              return p && p.kind === "custom";
            }).length;
            cleanName = "未命名实体 #" + (existingCustomCount + 1);
            if (nameInp) nameInp.value = cleanName;
            notify("未填写语义名称，已自动命名为「" + cleanName + "」（可随时在选中条重命名）。", "info");
          }
          studio.customName = cleanName;
        }
        const drawMode = isElev ? "rect" : (studio.shapeDrawMode || "freehand");
        if (drawMode === "poly_click") {
          if (studio.interaction && studio.interaction.type === "draw_poly_click" && studio.interaction.targetKind === tool) {
            const pts = studio.interaction.points;
            if (pts.length >= 3) {
              const s0 = worldToScreen(pts[0][0], pts[0][1], studio.viewport);
              if (Math.hypot(sx - s0.sx, sy - s0.sy) <= 22) {
                const donePts = pts.slice();
                studio.interaction = null;
                setFxInteractiveBusy(false);
                commitFreeformEntity(tool, "polygon", donePts, null);
                return;
              }
            }
            pts.push([wx, wy]);
            studio.interaction.hoverWx = wx;
            studio.interaction.hoverWy = wy;
            scheduleRenderCanvas();
            return;
          }
          studio.interaction = {
            type: "draw_poly_click",
            targetKind: tool,
            points: [[wx, wy]],
            hoverWx: wx,
            hoverWy: wy,
          };
          setFxInteractiveBusy(true);
          scheduleRenderCanvas();
          return;
        }
        if (drawMode === "circle") {
          studio.interaction = {
            type: "draw_circle_shape",
            targetKind: tool,
            x1: wx,
            y1: isElev ? Math.max(0, wy) : wy,
            x2: wx,
            y2: isElev ? Math.max(0, wy) : wy,
            startSx: sx,
            startSy: sy,
          };
          setFxInteractiveBusy(true);
          try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
          scheduleRenderCanvas();
          return;
        }
        if (drawMode === "rect") {
          studio.interaction = {
            type: "draw_rect_shape",
            targetKind: tool,
            x1: wx,
            y1: isElev ? Math.max(0, wy) : wy,
            x2: wx,
            y2: isElev ? Math.max(0, wy) : wy,
            startSx: sx,
            startSy: sy,
          };
          setFxInteractiveBusy(true);
          try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
          scheduleRenderCanvas();
          return;
        }
        // 默认：手绘自由形（靠近起点自动闭合为实心多边形，否则为折线路径）
        studio.interaction = {
          type: "draw_freeform",
          targetKind: tool,
          points: [[Math.round(rawW.wx * 10) / 10, Math.round(rawW.wy * 10) / 10]],
          lastSx: sx,
          lastSy: sy,
          startSx: sx,
          startSy: sy,
          willClose: false,
        };
        setFxInteractiveBusy(true);
        try { canvas.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
        scheduleRenderCanvas();
        return;
      }

      // 单击放置类结构图元
      const activeFl = getActiveFloor(studio.sketch);
      const flId = activeFl.id;
      const flHeight = finiteNumberOr(activeFl.height_cm, Number(p.default_wall_height_cm || 360));
      const effY = isElev ? Math.max(0, wy) : wy;

      pushUndoSnapshot();
      const nid = makeUid(tool.slice(0, 2));
      if (tool === "door") {
        const align = isElev ? null : findNearestWallAlignment(rawW.wx, rawW.wy);
        studio.sketch.primitives.push({
          id: nid,
          kind: "door",
          style: "rect",
          floor_id: flId,
          x: align ? align.x : wx,
          y: align ? align.y : effY,
          width_cm: 220,
          height_cm: Math.min(flHeight, Number(p.default_door_height_cm || 260)),
          depth_cm: Math.max(40, Number(p.default_wall_thickness_cm || 30)),
          angle_deg: align ? align.angle_deg : 0,
          tag: "",
        });
      } else if (tool === "window") {
        const alignW = isElev ? null : findNearestWallAlignment(rawW.wx, rawW.wy);
        studio.sketch.primitives.push({
          id: nid,
          kind: "window",
          floor_id: flId,
          x: alignW ? alignW.x : wx,
          y: alignW ? alignW.y : effY,
          width_cm: 180,
          height_cm: Math.min(Math.max(60, flHeight - 120), 140),
          sill_height_cm: 100,
          depth_cm: Math.max(30, Number(p.default_wall_thickness_cm || 30)),
          angle_deg: alignW ? alignW.angle_deg : 0,
          tag: "",
        });
      } else if (tool === "pillar") {
        studio.sketch.primitives.push({
          id: nid,
          kind: "pillar",
          floor_id: flId,
          x: wx,
          y: effY,
          radius_cm: 45,
          height_cm: flHeight,
          shape: "cylinder",
          tag: "",
        });
      } else if (tool === "light") {
        studio.sketch.primitives.push({
          id: nid,
          kind: "light",
          floor_id: flId,
          x: wx,
          y: effY,
          z_cm: Math.max(80, Math.round(flHeight - 50)),
          intensity_cd: 320,
          color_hex: "#38bdf8",
          tag: "",
        });
      } else if (tool === "spawn") {
        studio.sketch.primitives.push({
          id: nid,
          kind: "spawn",
          floor_id: flId,
          x: wx,
          y: effY,
          z_cm: 100,
          yaw_deg: 0,
          tag: "player_start",
        });
      } else if (tool === "stair") {
        studio.sketch.primitives.push({
          id: nid,
          kind: "stair",
          floor_id: flId,
          style: "straight",
          x: wx,
          y: effY,
          z_cm: 0,
          width_cm: 150,
          depth_cm: 300,
          height_cm: flHeight,
          steps: Math.max(4, Math.min(12, Math.round(flHeight / 36))),
          angle_deg: 0,
          clockwise: true,
          has_railing: true,
          tag: "",
        });
      } else if (tool === "opening") {
        studio.sketch.primitives.push({
          id: nid,
          kind: "opening",
          floor_id: flId,
          x: wx,
          y: effY,
          width_cm: 220,
          depth_cm: 280,
          angle_deg: 0,
          has_railing: true,
          open_side: "none",
          railing_height_cm: 95,
          tag: "",
        });
      } else if (tool === "target") {
        studio.sketch.primitives.push({
          id: nid,
          kind: "target",
          floor_id: flId,
          x: wx,
          y: effY,
          z_cm: 150,
          radius_cm: 45,
          tag: "",
        });
      }
      studio.selectedItem = { group: "primitive", id: nid };
      renderSelectionBar();
      markSketchChanged(false);
    });

    canvas.addEventListener("pointermove", function (ev) {
      const it = studio.interaction;
      if (studio.view3dActive && !it) return;
      const rect = getCachedCanvasRect(canvas, false);
      if (!rect) return;
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      if (it && it.type === "orbit_3d") {
        studio.view3d.yawDeg = (it.origYaw + (sx - it.startSx) * 0.45) % 360;
        studio.view3d.pitchDeg = Math.max(5, Math.min(85, it.origPitch + (sy - it.startSy) * 0.35));
        scheduleRenderCanvas();
        return;
      }
      if (it && it.type === "pan_3d") {
        studio.view3d.panX = it.origPanX + (sx - it.startSx);
        studio.view3d.panY = it.origPanY + (sy - it.startSy);
        scheduleRenderCanvas();
        return;
      }
      if (studio.view3dActive) return;

      const rawW = screenToWorld(sx, sy, studio.viewport);
      const wx = snapCoord(rawW.wx);
      const wy = snapCoord(rawW.wy);
      if (wx !== studio.cursorWorld.x || wy !== studio.cursorWorld.y) {
        studio.cursorWorld = { x: wx, y: wy };
        updateCursorStatus();
      }

      if (!it) {
        if (studio.activeTool === "select") {
          const hov = hitTestGizmoHandle(sx, sy, studio.viewport);
          const nextId = hov ? hov.handle.id : null;
          if (studio.hoverGizmoHandle !== nextId) {
            studio.hoverGizmoHandle = nextId;
            canvas.style.cursor = hov ? hov.handle.cursor : "";
            scheduleRenderCanvas();
          }
        } else if (studio.hoverGizmoHandle) {
          studio.hoverGizmoHandle = null;
          canvas.style.cursor = "";
        }
        return;
      }

      if (it.type === "rotate_gizmo") {
        const target = (studio.sketch.primitives || []).find(function (p) { return p.id === it.primId; });
        if (!target) return;
        const cSc = worldToScreen(Number(target.x || 0), Number(target.y || 0), studio.viewport);
        let deg = (Math.atan2(sy - cSc.sy, sx - cSc.sx) * 180) / Math.PI + 90;
        deg = ((deg % 360) + 360) % 360;
        if (ev.shiftKey) {
          deg = Math.round(deg / 15) * 15;
        } else {
          deg = Math.round(deg);
        }
        if (!it.pushedUndo && Math.abs(deg - Number(it.origItem.angle_deg || 0)) >= 1) {
          pushUndoSnapshot();
          it.pushedUndo = true;
        }
        if (it.pushedUndo) {
          target.angle_deg = deg % 360;
          it.lastSx = sx;
          it.lastSy = sy;
          it.hudText = "旋转 " + (deg % 360) + "°" + (ev.shiftKey ? " (15°吸附)" : "");
          scheduleRenderCanvas();
        }
        return;
      }

      if (it.type === "resize_gizmo") {
        const target = (studio.sketch.primitives || []).find(function (p) { return p.id === it.primId; });
        if (!target) return;
        const orig = it.origItem;
        const rad = (Number(orig.angle_deg || 0) * Math.PI) / 180;
        const cosA = Math.cos(rad);
        const sinA = Math.sin(rad);
        const wxUse = studio.snapEnabled ? wx : rawW.wx;
        const wyUse = studio.snapEnabled ? wy : rawW.wy;
        const sdx = wxUse - Number(orig.x || 0);
        const sdy = -(wyUse - Number(orig.y || 0));
        // 投影回原图元旋转局部坐标（屏幕 +X 对应局部宽度，屏幕 +Y 对应局部深度）
        const localX = sdx * cosA + sdy * sinA;
        const localY = -sdx * sinA + sdy * cosA;
        const origW = Math.max(20, Number(orig.width_cm || 120));
        const origD = Math.max(20, Number(orig.depth_cm || (orig.kind === "cover" ? 50 : 120)));
        let left = -origW * 0.5;
        let right = origW * 0.5;
        let top = -origD * 0.5;
        let bottom = origD * 0.5;
        const h = it.handle;
        if (h.nx < 0) left = Math.min(right - 20, localX);
        if (h.nx > 0) right = Math.max(left + 20, localX);
        if (h.ny < 0) top = Math.min(bottom - 20, localY);
        if (h.ny > 0) bottom = Math.max(top + 20, localY);

        let newW = Math.max(20, Math.round((right - left) * 10) / 10);
        let newD = Math.max(20, Math.round((bottom - top) * 10) / 10);
        // 按住 Shift 拖动四角时保持原始宽高比等比缩放
        if (ev.shiftKey && h.nx !== 0 && h.ny !== 0) {
          const ratio = origW / origD;
          if (newW / newD > ratio) {
            newD = Math.max(20, Math.round((newW / ratio) * 10) / 10);
            if (h.ny < 0) top = bottom - newD;
            else bottom = top + newD;
          } else {
            newW = Math.max(20, Math.round((newD * ratio) * 10) / 10);
            if (h.nx < 0) left = right - newW;
            else right = left + newW;
          }
        }
        const midLx = (left + right) * 0.5;
        const midLy = (top + bottom) * 0.5;
        const shiftWx = midLx * cosA - midLy * sinA;
        const shiftWy = -(midLx * sinA + midLy * cosA);
        if (!it.pushedUndo && (Math.abs(newW - origW) > 1 || Math.abs(newD - origD) > 1)) {
          pushUndoSnapshot();
          it.pushedUndo = true;
        }
        if (it.pushedUndo) {
          target.width_cm = newW;
          target.depth_cm = newD;
          target.x = Math.round((Number(orig.x || 0) + shiftWx) * 10) / 10;
          target.y = Math.round((Number(orig.y || 0) + shiftWy) * 10) / 10;
          it.lastSx = sx;
          it.lastSy = sy;
          it.hudText = Math.round(newW) + " × " + Math.round(newD) + " cm" + (ev.shiftKey ? " (等比)" : "");
          scheduleRenderCanvas();
        }
        return;
      }

      if (it.type === "pan") {
        studio.viewport.cx = it.origCx - (sx - it.startSx) / studio.viewport.pxPerCm;
        studio.viewport.cy = it.origCy + (sy - it.startSy) / studio.viewport.pxPerCm;
        scheduleRenderCanvas();
        return;
      }

      if (it.type === "erase_sweep") {
        const hit = hitTestSketch(rawW.wx, rawW.wy);
        if (hit) {
          deleteSketchEntity(hit.group, hit.id);
        }
        return;
      }

      if (it.type === "draw_wall") {
        if (ev.shiftKey) {
          const lockW = constrainAngleShift(it.x1, it.y1, wx, wy, 15);
          it.x2 = lockW.x;
          it.y2 = lockW.y;
        } else {
          it.x2 = wx;
          it.y2 = wy;
        }
        scheduleRenderCanvas();
        return;
      }

      if (it.type === "draw_zone") {
        it.x2 = wx;
        it.y2 = wy;
        scheduleRenderCanvas();
        return;
      }

      if (it.type === "draw_stroke") {
        if (Math.hypot(sx - it.lastSx, sy - it.lastSy) >= 6) {
          // 轻量 EMA 指数平滑滤波（alpha=0.55），过滤鼠标微抖锯齿
          const prev = it.points[it.points.length - 1];
          const smX = prev ? prev[0] * 0.45 + rawW.wx * 0.55 : rawW.wx;
          const smY = prev ? prev[1] * 0.45 + rawW.wy * 0.55 : rawW.wy;
          it.points.push([Math.round(smX * 10) / 10, Math.round(smY * 10) / 10]);
          it.lastSx = sx;
          it.lastSy = sy;
          it.willClose = it.points.length >= 4 && Math.hypot(sx - it.startSx, sy - it.startSy) <= 22;
          scheduleRenderCanvas();
        }
        return;
      }

      if (it.type === "draw_freeform") {
        if (Math.hypot(sx - it.lastSx, sy - it.lastSy) >= 6) {
          const prev = it.points[it.points.length - 1];
          const smX = prev ? prev[0] * 0.45 + rawW.wx * 0.55 : rawW.wx;
          const smY = prev ? prev[1] * 0.45 + rawW.wy * 0.55 : rawW.wy;
          it.points.push([Math.round(smX * 10) / 10, Math.round(smY * 10) / 10]);
          it.lastSx = sx;
          it.lastSy = sy;
          it.willClose = it.points.length >= 4 && Math.hypot(sx - it.startSx, sy - it.startSy) <= 22;
          scheduleRenderCanvas();
        }
        return;
      }

      if (it.type === "draw_rect_shape" || it.type === "draw_circle_shape") {
        let tx = wx;
        let ty = studio.sketch.mode === "elevation_xz" ? Math.max(0, wy) : wy;
        if (ev.shiftKey) {
          const sq = constrainSquareShift(it.x1, it.y1, tx, ty);
          tx = sq.x;
          ty = studio.sketch.mode === "elevation_xz" ? Math.max(0, sq.y) : sq.y;
        }
        it.x2 = tx;
        it.y2 = ty;
        scheduleRenderCanvas();
        return;
      }

      if (it.type === "draw_poly_click") {
        if (ev.shiftKey && it.points && it.points.length >= 1) {
          const anchor = it.points[it.points.length - 1];
          const lockP = constrainAngleShift(anchor[0], anchor[1], wx, wy, 15);
          it.hoverWx = lockP.x;
          it.hoverWy = lockP.y;
        } else {
          it.hoverWx = wx;
          it.hoverWy = wy;
        }
        scheduleRenderCanvas();
        return;
      }

      if (it.type === "drag_item") {
        const dxRaw = rawW.wx - it.startRawX;
        const dyRaw = rawW.wy - it.startRawY;
        const dx = studio.snapEnabled ? snapCoord(dxRaw) : Math.round(dxRaw * 10) / 10;
        const dy = studio.snapEnabled ? snapCoord(dyRaw) : Math.round(dyRaw * 10) / 10;
        if (!it.pushedUndo && (Math.abs(dx) > 1e-3 || Math.abs(dy) > 1e-3)) {
          pushUndoSnapshot();
          it.pushedUndo = true;
        }
        if (!it.pushedUndo) return;

        // 融合簇整体协同移动
        if (Array.isArray(it.clusterOrigItems) && it.clusterOrigItems.length >= 2) {
          let shiftX = studio.snapEnabled ? snapCoord(dxRaw) : Math.round(dxRaw * 10) / 10;
          let shiftY = studio.snapEnabled ? snapCoord(dyRaw) : Math.round(dyRaw * 10) / 10;
          const movingIds = it.clusterOrigItems.map(function (c) { return c.id; });
          const refOrig = it.origItem;
          const guideRes = computeSmartSnapGuides(
            movingIds,
            Number(refOrig.x || 0) + shiftX,
            Number(refOrig.y || 0) + shiftY,
            Number(refOrig.width_cm || 120) * 0.5,
            Number(refOrig.depth_cm || 120) * 0.5,
            studio.viewport
          );
          if (guideRes.snappedX) shiftX = Math.round((shiftX + guideRes.dx) * 10) / 10;
          if (guideRes.snappedY) shiftY = Math.round((shiftY + guideRes.dy) * 10) / 10;
          studio.activeSnapGuides = guideRes.guides;

          it.clusterOrigItems.forEach(function (entry) {
            const pRef = (studio.sketch.primitives || []).find(function (x) { return x.id === entry.id; });
            if (!pRef) return;
            const o = entry.orig;
            pRef.x = Math.round((Number(o.x || 0) + shiftX) * 10) / 10;
            pRef.y = Math.round((Number(o.y || 0) + shiftY) * 10) / 10;
            if (Array.isArray(o.points) && o.points.length >= 2) {
              pRef.points = o.points.map(function (pt) {
                return [Math.round((pt[0] + shiftX) * 10) / 10, Math.round((pt[1] + shiftY) * 10) / 10];
              });
            }
          });
          scheduleRenderCanvas();
          return;
        }

        const target = findSelectedRecord();
        if (!target) return;
        const orig = it.origItem;
        if (it.hit.group === "primitive" && target.kind === "wall") {
          studio.activeSnapGuides = [];
          if (it.hit.handle === "p1") {
            target.x1 = snapCoord(orig.x1 + dxRaw);
            target.y1 = snapCoord(orig.y1 + dyRaw);
          } else if (it.hit.handle === "p2") {
            target.x2 = snapCoord(orig.x2 + dxRaw);
            target.y2 = snapCoord(orig.y2 + dyRaw);
          } else {
            target.x1 = snapCoord(orig.x1 + dxRaw);
            target.y1 = snapCoord(orig.y1 + dyRaw);
            target.x2 = target.x1 + (orig.x2 - orig.x1);
            target.y2 = target.y1 + (orig.y2 - orig.y1);
          }
        } else if (it.hit.group === "stroke") {
          studio.activeSnapGuides = [];
          target.points = (orig.points || []).map(function (pt) {
            return [Math.round((pt[0] + dxRaw) * 10) / 10, Math.round((pt[1] + dyRaw) * 10) / 10];
          });
        } else if (
          it.hit.group === "primitive" &&
          Array.isArray(orig.points) &&
          orig.points.length >= 2 &&
          (target.shape_mode === "polygon" || target.shape_mode === "polyline")
        ) {
          let shiftX = studio.snapEnabled ? snapCoord(dxRaw) : dxRaw;
          let shiftY = studio.snapEnabled ? snapCoord(dyRaw) : dyRaw;
          const gRes = computeSmartSnapGuides(
            [target.id],
            Number(orig.x || 0) + shiftX,
            Number(orig.y || 0) + shiftY,
            Number(orig.width_cm || 120) * 0.5,
            Number(orig.depth_cm || 120) * 0.5,
            studio.viewport
          );
          if (gRes.snappedX) shiftX += gRes.dx;
          if (gRes.snappedY) shiftY += gRes.dy;
          studio.activeSnapGuides = gRes.guides;
          target.x = Math.round((orig.x + shiftX) * 10) / 10;
          target.y = Math.round((orig.y + shiftY) * 10) / 10;
          target.points = orig.points.map(function (pt) {
            return [Math.round((pt[0] + shiftX) * 10) / 10, Math.round((pt[1] + shiftY) * 10) / 10];
          });
        } else {
          let nx = snapCoord(orig.x + dxRaw);
          let ny = snapCoord(orig.y + dyRaw);
          if (it.hit.group === "primitive" && studio.sketch.mode !== "elevation_xz") {
            const gRes2 = computeSmartSnapGuides(
              [target.id],
              nx,
              ny,
              Number(orig.width_cm || (orig.radius_cm ? orig.radius_cm * 2 : 0)) * 0.5,
              Number(orig.depth_cm || (orig.radius_cm ? orig.radius_cm * 2 : 0)) * 0.5,
              studio.viewport
            );
            if (gRes2.snappedX) nx = Math.round((nx + gRes2.dx) * 10) / 10;
            if (gRes2.snappedY) ny = Math.round((ny + gRes2.dy) * 10) / 10;
            studio.activeSnapGuides = gRes2.guides;
          } else {
            studio.activeSnapGuides = [];
          }
          target.x = nx;
          target.y = ny;
        }
        scheduleRenderCanvas();
      }
    });

    const finishInteraction = function () {
      const it = studio.interaction;
      if (it && it.type === "draw_poly_click") {
        return;
      }
      studio.interaction = null;
      studio.activeSnapGuides = [];
      setFxInteractiveBusy(false);
      canvas.classList.remove("tool-pan");
      if (!it) return;

      if (it.type === "draw_wall") {
        if (Math.hypot(it.x2 - it.x1, it.y2 - it.y1) >= 10) {
          pushUndoSnapshot();
          const p = getActiveParams();
          const activeFl = getActiveFloor(studio.sketch);
          const nid = makeUid("w");
          studio.sketch.primitives.push({
            id: nid,
            kind: "wall",
            floor_id: activeFl.id,
            x1: it.x1,
            y1: it.y1,
            x2: it.x2,
            y2: it.y2,
            thickness_cm: Number(p.default_wall_thickness_cm || 30),
            height_cm: finiteNumberOr(activeFl.height_cm, Number(p.default_wall_height_cm || 360)),
            tag: "",
          });
          studio.selectedItem = { group: "primitive", id: nid };
          renderSelectionBar();
          markSketchChanged(false);
          return;
        }
      } else if (it.type === "draw_zone") {
        const w = Math.abs(it.x2 - it.x1);
        const h = Math.abs(it.y2 - it.y1);
        if (w >= 20 && h >= 20) {
          pushUndoSnapshot();
          const nid = makeUid("z");
          studio.sketch.zones.push({
            id: nid,
            floor_id: getActiveFloor(studio.sketch).id,
            x: Math.min(it.x1, it.x2),
            y: Math.min(it.y1, it.y2),
            w: w,
            h: h,
            color_hex: studio.strokeColor || "#6366f1",
            label: "语义分区 " + (studio.sketch.zones.length + 1),
          });
          studio.selectedItem = { group: "zone", id: nid };
          renderSelectionBar();
          markSketchChanged(false);
          return;
        }
      } else if (it.type === "draw_stroke" && it.points && it.points.length >= 1) {
        pushUndoSnapshot();
        const nid = makeUid("s");
        const stRec = {
          id: nid,
          floor_id: getActiveFloor(studio.sketch).id,
          role: studio.strokeRole || "silhouette",
          color_hex: studio.strokeColor || "#22d3ee",
          width_px: 4,
          points: simplifyPoints2D(it.points, 6, 60),
        };
        if (studio.strokeLabel) {
          stRec.label = studio.strokeLabel;
        }
        if (it.willClose && stRec.points.length >= 3) {
          stRec.closed = true;
        }
        if (Number.isFinite(studio.strokeHeightCm) && studio.strokeHeightCm >= 10) {
          stRec.height_cm = studio.strokeHeightCm;
        }
        studio.sketch.strokes.push(stRec);
        studio.selectedItem = { group: "stroke", id: nid };
        renderSelectionBar();
        markSketchChanged(false);
        return;
      } else if (it.type === "draw_freeform" && it.points && it.points.length >= 1) {
        const pts = it.points;
        const maxSpanPx = Math.hypot(it.lastSx - it.startSx, it.lastSy - it.startSy);
        if (pts.length <= 2 && maxSpanPx < 12) {
          const p0 = pts[0];
          commitFreeformEntity(it.targetKind, "rect", null, {
            cx: snapCoord(p0[0]),
            cy: snapCoord(p0[1]),
            widthCm: it.targetKind === "cover" ? 180 : 120,
            depthCm: it.targetKind === "cover" ? 50 : 120,
          });
        } else if (it.willClose && pts.length >= 4) {
          commitFreeformEntity(it.targetKind, "polygon", pts.slice(0, -1), null);
        } else {
          commitFreeformEntity(it.targetKind, "polyline", pts, null);
        }
        return;
      } else if (it.type === "draw_rect_shape") {
        const w = Math.abs(it.x2 - it.x1);
        const h = Math.abs(it.y2 - it.y1);
        if (w < 18 && h < 18) {
          commitFreeformEntity(it.targetKind, "rect", null, {
            cx: it.x1,
            cy: it.y1,
            widthCm: it.targetKind === "cover" ? 180 : 120,
            depthCm: it.targetKind === "cover" ? 50 : 120,
          });
        } else {
          commitFreeformEntity(it.targetKind, "rect", null, {
            cx: Math.round(((it.x1 + it.x2) * 0.5) * 10) / 10,
            cy: Math.round(((it.y1 + it.y2) * 0.5) * 10) / 10,
            widthCm: Math.max(20, Math.round(w * 10) / 10),
            depthCm: Math.max(20, Math.round(h * 10) / 10),
          });
        }
        return;
      } else if (it.type === "draw_circle_shape") {
        const w = Math.abs(it.x2 - it.x1);
        const h = Math.abs(it.y2 - it.y1);
        if (w < 18 && h < 18) {
          commitFreeformEntity(it.targetKind, "circle", null, {
            cx: it.x1,
            cy: it.y1,
            widthCm: 160,
            depthCm: 160,
          });
        } else {
          commitFreeformEntity(it.targetKind, "circle", null, {
            cx: Math.round(((it.x1 + it.x2) * 0.5) * 10) / 10,
            cy: Math.round(((it.y1 + it.y2) * 0.5) * 10) / 10,
            widthCm: Math.max(20, Math.round(w * 10) / 10),
            depthCm: Math.max(20, Math.round(h * 10) / 10),
          });
        }
        return;
      } else if ((it.type === "resize_gizmo" || it.type === "rotate_gizmo") && it.pushedUndo) {
        renderSelectionBar();
        markSketchChanged(false);
        return;
      } else if (it.type === "drag_item" && it.pushedUndo) {
        renderSelectionBar();
        markSketchChanged(false);
        return;
      }
      renderCanvas();
    };

    canvas.addEventListener("pointerup", finishInteraction);
    canvas.addEventListener("pointercancel", finishInteraction);

    canvas.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && studio.interaction && studio.interaction.type === "draw_poly_click") {
        ev.preventDefault();
        cancelPendingPolyClick();
        return;
      }
      if (ev.key === "Enter" && studio.interaction && studio.interaction.type === "draw_poly_click") {
        ev.preventDefault();
        const itP = studio.interaction;
        studio.interaction = null;
        setFxInteractiveBusy(false);
        if (itP.points && itP.points.length >= 2) {
          commitFreeformEntity(itP.targetKind, "polyline", itP.points.slice(), null);
        } else {
          scheduleRenderCanvas();
        }
        return;
      }
      if (ev.code === "Space") {
        studio.spaceDown = true;
        canvas.classList.add("tool-pan");
        ev.preventDefault();
        return;
      }
      // 撤销与重做只交给 document 处理，避免画布事件冒泡后执行两次。
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "d") {
        if (studio.selectedItem && studio.selectedItem.group === "primitive") {
          const src = findSelectedRecord();
          if (src) {
            ev.preventDefault();
            const step = Number(studio.sketch.grid_cm || 100);
            const dup = deepClone(src);
            dup.id = makeUid(String(src.kind || "p").slice(0, 2));
            delete dup.copied_from;
            if (dup.kind === "custom" || dup.kind === "cover") {
              delete dup.entity_uid;
              delete dup.entity_primary;
              dup.no_merge = true;
            }
            if (dup.kind === "wall") {
              dup.x1 = Number(dup.x1 || 0) + step;
              dup.x2 = Number(dup.x2 || 0) + step;
            } else {
              dup.x = Number(dup.x || 0) + step;
              if (Array.isArray(dup.points)) {
                dup.points = dup.points.map(function (pt) { return [pt[0] + step, pt[1]]; });
              }
            }
            pushUndoSnapshot();
            studio.sketch.primitives.push(dup);
            studio.selectedItem = { group: "primitive", id: dup.id };
            renderSelectionBar();
            markSketchChanged(false);
            notify("已复制选中图元（向右偏移 " + step + " cm）。", "info");
            return;
          }
        }
      }
      if (ev.key === "Delete" || ev.key === "Backspace") {
        if (studio.selectedItem) {
          ev.preventDefault();
          deleteSketchEntity(studio.selectedItem.group, studio.selectedItem.id);
        }
      }
    });
    canvas.addEventListener("keyup", function (ev) {
      if (ev.code === "Space") {
        studio.spaceDown = false;
        canvas.classList.remove("tool-pan");
      }
    });
    const resetSpacePan = function () {
      studio.spaceDown = false;
      canvas.classList.remove("tool-pan");
    };
    canvas.addEventListener("blur", resetSpacePan);
    window.addEventListener("blur", resetSpacePan);

    if (typeof ResizeObserver === "function") {
      const ro = new ResizeObserver(function () {
        invalidateCanvasRectCache();
        scheduleRenderCanvas();
      });
      ro.observe(canvas);
    }
    window.addEventListener("resize", function () {
      invalidateCanvasRectCache();
      scheduleRenderCanvas();
    });
  }

  /* =========================================================
     7. 1200×800 高对比 PNG 渲染、落盘、路径复制与同源下载
  ========================================================= */
  function drawExportFooterBar(ctx, outW, outH, pxPerCm) {
    ctx.save();
    ctx.fillStyle = "rgba(8, 13, 24, 0.92)";
    ctx.fillRect(0, outH - 40, outW, 40);
    ctx.strokeStyle = "rgba(56, 189, 248, 0.3)";
    ctx.beginPath();
    ctx.moveTo(0, outH - 40);
    ctx.lineTo(outW, outH - 40);
    ctx.stroke();

    const legend = [
      { c: "#cbd5e1", t: "墙/梁" },
      { c: "#fbbf24", t: "门洞" },
      { c: "#818cf8", t: "柱子" },
      { c: "#38bdf8", t: "掩体" },
      { c: "#34d399", t: "楼梯^" },
      { c: "#2dd4bf", t: "开洞X" },
      { c: "#fde047", t: "灯光" },
      { c: "#10b981", t: "出生" },
      { c: "#fb7185", t: "靶标" },
      { c: "#f59e0b", t: "自定义@", diamond: true },
      { c: "#22d3ee", t: "笔划" },
    ];
    let lx = 16;
    ctx.font = "600 10.5px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
    legend.forEach(function (item) {
      ctx.fillStyle = item.c;
      if (item.diamond) {
        ctx.beginPath();
        ctx.moveTo(lx + 5, outH - 25);
        ctx.lineTo(lx + 9.5, outH - 20);
        ctx.lineTo(lx + 5, outH - 15);
        ctx.lineTo(lx + 0.5, outH - 20);
        ctx.closePath();
        ctx.fill();
      } else {
        ctx.fillRect(lx, outH - 25, 9, 9);
      }
      ctx.fillStyle = "#e2e8f0";
      ctx.fillText(item.t, lx + 13, outH - 16);
      lx += item.diamond ? 74 : 58;
    });

    // 动态比例标尺
    let scaleCm = 200;
    if (200 * pxPerCm < 42) scaleCm = 500;
    else if (200 * pxPerCm > 180) scaleCm = 100;
    if (500 * pxPerCm < 36) scaleCm = 1000;
    const barPx = scaleCm * pxPerCm;
    const rx = outW - 24;
    const ry = outH - 18;
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(rx - barPx, ry - 5);
    ctx.lineTo(rx - barPx, ry);
    ctx.lineTo(rx, ry);
    ctx.lineTo(rx, ry - 5);
    ctx.stroke();
    ctx.fillStyle = "#f1f5f9";
    ctx.font = "bold 11px Consolas, monospace";
    ctx.textAlign = "right";
    ctx.fillText("标尺 " + scaleCm + " cm", rx - barPx - 10, ry - 1);
    ctx.restore();
  }

  function renderExportPngDataUrl() {
    const sk = normalizeClientSketch(studio.sketch);
    const floors = getSortedFloors(sk);
    const nonEmptyFloors = floors.filter(function (fl) {
      return getFloorEntityCounts(sk, fl.id).total > 0;
    });
    const useContactSheet = sk.mode === "topdown_xy" && nonEmptyFloors.length >= 2;
    const outW = useContactSheet && nonEmptyFloors.length >= 5 ? 1400 : EXPORT_WIDTH;
    const outH = useContactSheet && nonEmptyFloors.length >= 5 ? 920 : EXPORT_HEIGHT;

    const off = document.createElement("canvas");
    off.width = outW;
    off.height = outH;
    const ctx = off.getContext("2d");
    if (!ctx) return "";

    const recipe = getRecipeDef(studio.recipeId);
    const bounds = computeSketchBounds2D(sk);
    const spanX = Math.max(400, bounds.maxX - bounds.minX);
    const spanY = Math.max(400, bounds.maxY - bounds.minY);
    const sharedCx = (bounds.minX + bounds.maxX) / 2;
    const sharedCy = (bounds.minY + bounds.maxY) / 2;
    let footerPxPerCm = 0.25;

    if (useContactSheet) {
      ctx.fillStyle = "#030712";
      ctx.fillRect(0, 0, outW, outH);

      const cols = 2;
      const rows = Math.ceil(nonEmptyFloors.length / cols);
      const headerH = 42;
      const footerH = 40;
      const pad = 12;
      const gap = 10;
      const tileHeadH = 26;
      const tileW = Math.floor((outW - pad * 2 - gap * (cols - 1)) / cols);
      const tileH = Math.floor((outH - headerH - footerH - pad * 2 - gap * (rows - 1)) / rows);
      const bodyH = Math.max(80, tileH - tileHeadH);
      const tilePxPerCm = Math.max(0.03, Math.min((tileW * 0.88) / spanX, (bodyH * 0.84) / spanY));
      footerPxPerCm = tilePxPerCm;

      nonEmptyFloors.forEach(function (fl, idx) {
        const col = idx % cols;
        const row = Math.floor(idx / cols);
        const tx = pad + col * (tileW + gap);
        const ty = headerH + pad + row * (tileH + gap);
        const flCnt = getFloorEntityCounts(sk, fl.id);
        const z0 = Math.round(fl.elevation_cm);
        const z1 = Math.round(fl.elevation_cm + fl.height_cm);

        // 分镜卡片标题栏
        ctx.save();
        ctx.fillStyle = "#0c1426";
        ctx.fillRect(tx, ty, tileW, tileHeadH);
        ctx.fillStyle = fl.id === sk.active_floor_id ? "#38bdf8" : "#e2e8f0";
        ctx.font = "bold 11.5px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
        ctx.fillText(
          fl.name + " (" + fl.id + ")  ·  UE_Z " + z0 + "–" + z1 + " cm  ·  H=" + Math.round(fl.height_cm) + " cm",
          tx + 10,
          ty + 17
        );
        ctx.font = "10px Consolas, 'Microsoft YaHei UI', monospace";
        ctx.textAlign = "right";
        ctx.fillStyle = flCnt.custom > 0 ? "#fbbf24" : "#94a3b8";
        const rightTag =
          (fl.has_slab ? "有楼板" : "无楼板") +
          " · " +
          flCnt.primitives +
          " 图元" +
          (flCnt.custom > 0 ? " · ★" + flCnt.custom + " 自定义" : "");
        ctx.fillText(rightTag, tx + tileW - 10, ty + 16.5);
        ctx.restore();

        // 分镜裁剪绘制区（同比例 1:1 垂直对齐）
        ctx.save();
        ctx.translate(tx, ty + tileHeadH);
        if (typeof ctx.rect === "function" && typeof ctx.clip === "function") {
          ctx.beginPath();
          ctx.rect(0, 0, tileW, bodyH);
          ctx.clip();
        }
        drawSketchScene(
          ctx,
          {
            width: tileW,
            height: bodyH,
            cx: sharedCx,
            cy: sharedCy,
            pxPerCm: tilePxPerCm,
          },
          sk,
          {
            forceDarkExport: true,
            skipInteraction: true,
            skipEmptyHint: true,
            skipSelection: true,
            skipOnionSkin: true,
            hideFloorBadge: true,
            renderFloorId: fl.id,
            topHudOffset: 8,
            compactCompass: true,
          }
        );
        ctx.restore();

        // 外框
        ctx.save();
        ctx.strokeStyle = fl.id === sk.active_floor_id ? "rgba(56, 189, 248, 0.72)" : "rgba(56, 189, 248, 0.28)";
        ctx.lineWidth = fl.id === sk.active_floor_id ? 1.6 : 1;
        ctx.strokeRect(tx, ty, tileW, tileH);
        ctx.restore();
      });

      // 奇数层时在右下空位绘制建筑竖向总览卡
      if (nonEmptyFloors.length % 2 === 1) {
        const ovX = pad + (tileW + gap);
        const ovY = headerH + pad + (rows - 1) * (tileH + gap);
        ctx.save();
        ctx.fillStyle = "#080f1f";
        ctx.fillRect(ovX, ovY, tileW, tileH);
        ctx.strokeStyle = "rgba(56, 189, 248, 0.24)";
        ctx.lineWidth = 1;
        ctx.strokeRect(ovX, ovY, tileW, tileH);
        ctx.fillStyle = "#38bdf8";
        ctx.font = "bold 12px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
        ctx.fillText("建筑竖向堆叠与自定义元素总览", ovX + 16, ovY + 28);
        const compactOv = floors.length >= 6 || tileH < 220;
        const stepY = compactOv ? 14 : 19;
        let ly = ovY + (compactOv ? 42 : 50);
        ctx.font = (compactOv ? "9.5px" : "10.8px") + " Consolas, 'Microsoft YaHei UI', monospace";
        if (compactOv) {
          const halfW = Math.floor((tileW - 28) / 2);
          floors.forEach(function (fl, fIdx) {
            const cnt = getFloorEntityCounts(sk, fl.id);
            const colX = ovX + 14 + (fIdx >= 4 ? halfW : 0);
            const rowY = ly + (fIdx % 4) * stepY;
            if (rowY > ovY + tileH - 12) return;
            ctx.fillStyle = "#e2e8f0";
            ctx.fillText(
              fl.id + " Z[" + Math.round(fl.elevation_cm) + "," + Math.round(fl.elevation_cm + fl.height_cm) + "] (" + cnt.total + ")",
              colX,
              rowY
            );
          });
          ly += Math.min(4, floors.length) * stepY + 6;
        } else {
          floors.forEach(function (fl) {
            if (ly > ovY + tileH - 18) return;
            const cnt = getFloorEntityCounts(sk, fl.id);
            ctx.fillStyle = "#e2e8f0";
            ctx.fillText(
              fl.id +
                "  " +
                fl.name +
                "  Z=[" +
                Math.round(fl.elevation_cm) +
                ", " +
                Math.round(fl.elevation_cm + fl.height_cm) +
                "] cm  (" +
                cnt.total +
                " 项)",
              ovX + 16,
              ly
            );
            ly += stepY;
          });
        }
        const customs = (sk.primitives || []).filter(function (p) {
          return p.kind === "custom";
        });
        if (customs.length > 0 && ly < ovY + tileH - 18) {
          ly += 4;
          ctx.fillStyle = "#fbbf24";
          ctx.fillText("自定义语义元素 (@) 共 " + customs.length + " 个：", ovX + 14, ly);
          ly += stepY;
          const summaryStr = customs
            .slice(0, compactOv ? 8 : 6)
            .map(function (ce) {
              return "[" + ce.floor_id + "]" + ce.name;
            })
            .join(" · ");
          if (compactOv) {
            ctx.fillStyle = "#fde68a";
            ctx.fillText(summaryStr.slice(0, 72) + (summaryStr.length > 72 ? "…" : ""), ovX + 14, ly);
          } else {
            customs.slice(0, 6).forEach(function (ce) {
              if (ly > ovY + tileH - 12) return;
              ctx.fillStyle = "#fde68a";
              ctx.fillText("• [" + ce.floor_id + "] " + ce.name, ovX + 20, ly);
              ly += 16;
            });
          }
        }
        ctx.restore();
      }
    } else {
      const pxPerCm = Math.max(0.05, Math.min((outW * 0.84) / spanX, (outH * 0.76) / spanY));
      footerPxPerCm = pxPerCm;
      const exportVp = {
        width: outW,
        height: outH,
        cx: sharedCx,
        cy: sharedCy,
        pxPerCm: pxPerCm,
      };
      drawSketchScene(ctx, exportVp, sk, {
        forceDarkExport: true,
        skipInteraction: true,
        skipEmptyHint: true,
        skipSelection: true,
        skipOnionSkin: true,
        renderFloorId: sk.mode === "topdown_xy" && nonEmptyFloors.length === 1 ? nonEmptyFloors[0].id : undefined,
        topHudOffset: 54,
      });
    }

    // 顶部标题水印条
    ctx.save();
    ctx.fillStyle = "rgba(8, 13, 24, 0.9)";
    ctx.fillRect(0, 0, outW, 42);
    ctx.strokeStyle = "rgba(56, 189, 248, 0.35)";
    ctx.beginPath();
    ctx.moveTo(0, 42);
    ctx.lineTo(outW, 42);
    ctx.stroke();

    ctx.fillStyle = "#38bdf8";
    ctx.font = "bold 14px 'Segoe UI', 'Microsoft YaHei UI', sans-serif";
    const modeText = useContactSheet
      ? "多楼层分镜 XY (" + nonEmptyFloors.length + " 层同比例对齐)"
      : sk.mode === "elevation_xz"
      ? "立面 XZ (elevation_xz)"
      : "俯视 XY (topdown_xy)";
    ctx.fillText(
      "UE5 Agent Harness · 创作工坊草图 | " + (recipe ? recipe.title : studio.recipeId) + " | " + modeText,
      18,
      26
    );
    ctx.fillStyle = "#94a3b8";
    ctx.font = "11px Consolas, monospace";
    ctx.textAlign = "right";
    ctx.fillText("Grid " + (sk.grid_cm || 100) + " cm · " + outW + "×" + outH, outW - 18, 25);
    ctx.restore();

    drawExportFooterBar(ctx, outW, outH, footerPxPerCm);
    return off.toDataURL("image/png");
  }

  async function ensureWorkspaceRoot() {
    if (studio.workspaceRoot) {
      return studio.workspaceRoot;
    }
    try {
      const res = await apiJson("/api/workbench/mcp-snippet");
      if (res.ok && res.data && res.data.stdio_mcp && res.data.stdio_mcp.env) {
        const pyPath = String(res.data.stdio_mcp.env.PYTHONPATH || "");
        if (pyPath.endsWith("\\src") || pyPath.endsWith("/src")) {
          studio.workspaceRoot = pyPath.slice(0, -4);
        }
      }
    } catch (_err) {
      // 回退到相对路径
    }
    return studio.workspaceRoot;
  }

  function buildSketchLocalPath(filename) {
    if (!filename) return "";
    const root = studio.workspaceRoot;
    if (root) {
      const sep = root.includes("\\") ? "\\" : "/";
      return root + sep + ".harness" + sep + "studio" + sep + "sketches" + sep + filename;
    }
    return ".harness/studio/sketches/" + filename;
  }

  async function saveSketchPng(silent) {
    const dataUrl = renderExportPngDataUrl();
    if (!dataUrl || !dataUrl.startsWith("data:image/png;base64,")) {
      notify("浏览器无法导出 PNG 画布。", "error");
      return null;
    }
    const recipe = getRecipeDef(studio.recipeId);
    const res = await apiJson("/api/workbench/studio/sketches", {
      method: "POST",
      body: {
        image_data_url: dataUrl,
        mode: studio.sketch.mode,
        label: (recipe ? recipe.title : studio.recipeId) + " 草图",
      },
    });
    if (!res.ok || !res.data || !res.data.ok || !res.data.sketch) {
      notify("保存草图 PNG 失败：" + ((res.data && res.data.error) || "校验失败"), "error");
      return null;
    }
    await ensureWorkspaceRoot();
    studio.lastSavedSketch = res.data.sketch;
    studio.lastSavedSketchPath = buildSketchLocalPath(res.data.sketch.filename);
    studio.sketchDirtySinceSave = false;
    if (!silent) {
      notify(
        "已保存高对比草图 PNG：" + res.data.sketch.filename + " (" + res.data.sketch.width + "×" + res.data.sketch.height + ")",
        "success"
      );
    }
    scheduleCompile();
    return res.data.sketch;
  }

  async function copyPngLocalPath() {
    let sk = studio.lastSavedSketch;
    if (!sk || studio.sketchDirtySinceSave) {
      sk = await saveSketchPng(true);
    }
    if (!sk) return;
    await ensureWorkspaceRoot();
    const localPath = buildSketchLocalPath(sk.filename);
    studio.lastSavedSketchPath = localPath;
    const ok = await copyTextSafe(localPath);
    if (ok) {
      notify("已复制草图本地路径供 agy 读取：" + localPath, "success");
    } else {
      notify("复制未成功，路径为：" + localPath, "info");
    }
  }

  async function downloadSketchPng() {
    let sk = studio.lastSavedSketch;
    if (!sk || studio.sketchDirtySinceSave) {
      sk = await saveSketchPng(true);
    }
    if (!sk || !sk.filename) return;
    const baseSketchUrl = `/api/workbench/studio/sketches/${encodeURIComponent(sk.filename)}`;
    const link = document.createElement("a");
    link.href = baseSketchUrl + "?download=1";
    link.setAttribute("download", sk.filename);
    link.style.display = "none";
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    notify("已触发同源 PNG 下载：" + sk.filename, "info");
  }

  /* =========================================================
     8. 实时编译、遥测预览与双出口（对话 / 直出 UE5）
  ========================================================= */
  function buildCompilePayload() {
    return {
      recipe_id: studio.recipeId,
      output_lang: studio.outputLang,
      params: deepClone(getActiveParams()),
      sketch: deepClone(studio.sketch),
      enabled_block_ids: studio.enabledBlockIds.slice(),
      block_order: studio.blockOrder.slice(),
      intent_text: studio.intentText,
      include_handoff: Boolean(studio.includeHandoff && studio.lastHandoff),
      handoff: studio.includeHandoff && studio.lastHandoff ? deepClone(studio.lastHandoff) : null,
      sketch_png_path: studio.lastSavedSketchPath || "",
    };
  }

  function scheduleCompile() {
    if (draftSession) draftSession.changed();
    invalidate3dCache();
    if (studio.compileTimer) {
      clearTimeout(studio.compileTimer);
    }
    studio.compileTimer = setTimeout(function () {
      compileNow();
    }, 170);
  }

  async function compileNow() {
    if (studio.compileTimer) {
      clearTimeout(studio.compileTimer);
      studio.compileTimer = null;
    }
    const seq = ++studio.compileSeq;
    try {
      const res = await apiJson("/api/workbench/studio/compile", {
        method: "POST",
        body: buildCompilePayload(),
      });
      if (seq !== studio.compileSeq) {
        return null;
      }
      if (!res.ok || !res.data || !res.data.ok) {
        const errTxt = (res.data && res.data.error) || "编译参数校验未通过";
        renderCompileError(errTxt);
        return null;
      }
      studio.lastCompiled = res.data;
      renderCompiledBundle(res.data);
      return res.data;
    } catch (err) {
      if (seq === studio.compileSeq) {
        renderCompileError("编译请求异常：" + err.message);
      }
      return null;
    }
  }

  function renderCompileError(errTxt) {
    const astBadge = $("studio-ast-badge");
    if (astBadge) {
      astBadge.classList.remove("pass");
      astBadge.classList.add("fail");
      astBadge.textContent = "编译告警";
    }
    const warnBox = $("studio-warnings-box");
    if (warnBox) {
      warnBox.classList.remove("hidden");
      warnBox.textContent = errTxt;
    }
  }

  function renderCompiledBundle(compiled) {
    const tokBadge = $("studio-token-badge");
    if (tokBadge) {
      tokBadge.textContent = "估算 " + (compiled.estimated_tokens || 0) + " tokens";
    }
    const actBadge = $("studio-actor-badge");
    if (actBadge) {
      if (compiled.recipe_id === "neon_material_pack") {
        const instCnt = finiteNumberOr(getActiveParams().instance_count, 4);
        actBadge.textContent = "1 母材质 + " + instCnt + " 实例";
      } else {
        actBadge.textContent = "预计 " + (compiled.estimated_actor_count || 0) + " Actors";
      }
    }
    const astBadge = $("studio-ast-badge");
    if (astBadge) {
      const passed = Boolean(compiled.ast_check && compiled.ast_check.passed);
      astBadge.classList.remove("pass", "fail");
      astBadge.classList.add(passed ? "pass" : "fail");
      astBadge.textContent = passed ? "AST PASS" : "AST BLOCKED";
    }

    const promptPre = $("studio-preview-prompt");
    if (promptPre) {
      promptPre.textContent = compiled.prompt || "";
    }
    const pyPre = $("studio-preview-python");
    if (pyPre) {
      pyPre.textContent = compiled.python_code || "";
    }

    const sumPane = $("studio-preview-summary");
    if (sumPane) {
      sumPane.replaceChildren();
      const s = compiled.sketch_summary;
      if (!s) {
        sumPane.appendChild(el("div", "muted-note", "暂无草图摘要"));
      } else {
        const flSums = Array.isArray(s.floors_summary) ? s.floors_summary : [];
        const isMultiTopdown = s.mode === "topdown_xy" && flSums.length >= 2;
        if (isMultiTopdown) {
          flSums.forEach(function (fs) {
            const card = el(
              "div",
              "studio-floor-summary-card" + (fs.id === s.active_floor_id ? " is-active-floor" : "")
            );
            const head = el("div", "studio-floor-summary-head");
            head.appendChild(
              el("span", "", fs.name + " (" + fs.id + ")" + (fs.id === s.active_floor_id ? " · 当前层" : ""))
            );
            const zr = Array.isArray(fs.z_range_cm) ? fs.z_range_cm : [fs.elevation_cm, fs.elevation_cm + fs.height_cm];
            head.appendChild(
              el(
                "span",
                "studio-floor-summary-sub",
                "Z " + zr[0] + "–" + zr[1] + " cm · H=" + fs.height_cm + " · " + (fs.has_slab ? "有楼板" : "无楼板")
              )
            );
            card.appendChild(head);
            if (fs.has_content) {
              card.appendChild(el("pre", "studio-ascii-pre", fs.ascii_map || ""));
            } else {
              card.appendChild(el("div", "muted-note", "（本层当前为空白）"));
            }
            const fc = fs.counts || {};
            card.appendChild(
              el(
                "div",
                "studio-floor-summary-sub",
                "墙 " +
                  (fc.walls || 0) +
                  " / 门 " +
                  (fc.doors || 0) +
                  ((fc.windows || 0) > 0 ? " / 窗W " + fc.windows : "") +
                  " / 柱 " +
                  (fc.pillars || 0) +
                  " / 掩体 " +
                  (fc.covers || 0) +
                  " / 灯 " +
                  (fc.lights || 0) +
                  ((fc.stairs || 0) > 0 ? " / 楼梯^ " + fc.stairs : "") +
                  ((fc.openings || 0) > 0 ? " / 开洞X " + fc.openings : "") +
                  " / 自定义@ " +
                  (fc.customs || 0) +
                  " / 笔划 " +
                  (fc.strokes || 0)
              )
            );
            const flCustom = Array.isArray(fs.custom_elements) ? fs.custom_elements : [];
            if (flCustom.length > 0) {
              const pillBox = el("div", "studio-custom-summary-list");
              flCustom.forEach(function (ce) {
                pillBox.appendChild(el("span", "studio-custom-summary-pill", "@" + ce.name));
              });
              card.appendChild(pillBox);
            }
            sumPane.appendChild(card);
          });
        } else {
          sumPane.appendChild(el("pre", "studio-ascii-pre", s.ascii_map || ""));
          const allCustom = Array.isArray(s.custom_elements) ? s.custom_elements : [];
          if (allCustom.length > 0) {
            const pillBox = el("div", "studio-custom-summary-list");
            allCustom.forEach(function (ce) {
              pillBox.appendChild(el("span", "studio-custom-summary-pill", "@" + ce.name));
            });
            sumPane.appendChild(pillBox);
          }
        }
        const meta = el("div", "studio-summary-meta");
        const b = s.bounds_cm || {};
        const c = s.counts || {};
        meta.textContent =
          "模式：" +
          s.mode +
          " · 楼层 " +
          Math.max(1, flSums.length) +
          " 层 · 网格 " +
          s.grid_cm +
          " cm\n世界边界框 (cm)：" +
          JSON.stringify(b) +
          "\n总计：墙 " +
          (c.walls || 0) +
          " / 门 " +
          (c.doors || 0) +
          ((c.windows || 0) > 0 ? " / 窗W " + c.windows : "") +
          " / 柱 " +
          (c.pillars || 0) +
          " / 掩体 " +
          (c.covers || 0) +
          " / 灯 " +
          (c.lights || 0) +
          ((c.stairs || 0) > 0 ? " / 楼梯^ " + c.stairs : "") +
          ((c.openings || 0) > 0 ? " / 开洞X " + c.openings : "") +
          " / 自定义@ " +
          (c.customs || 0) +
          " / 笔划 " +
          (c.strokes || 0) +
          " / 分区 " +
          (c.zones || 0);
        sumPane.appendChild(meta);
      }
    }

    const warnBox = $("studio-warnings-box");
    if (warnBox) {
      const warns = Array.isArray(compiled.warnings) ? compiled.warnings.slice() : [];
      if (compiled.ast_check && !compiled.ast_check.passed && Array.isArray(compiled.ast_check.errors)) {
        warns.push.apply(warns, compiled.ast_check.errors);
      }
      if (warns.length === 0) {
        warnBox.replaceChildren();
        warnBox.classList.add("hidden");
      } else {
        warnBox.replaceChildren();
        warnBox.classList.remove("hidden");
        warns.forEach(function (w) {
          warnBox.appendChild(el("div", "", "• " + w));
        });
      }
    }
  }

  function switchPreviewTab(tabName) {
    studio.activePreviewTab = tabName || "prompt";
    document.querySelectorAll("[data-studio-tab]").forEach(function (btn) {
      const active = btn.dataset.studioTab === studio.activePreviewTab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    const pPrompt = $("studio-preview-prompt");
    const pPython = $("studio-preview-python");
    const pSummary = $("studio-preview-summary");
    if (pPrompt) pPrompt.classList.toggle("hidden", studio.activePreviewTab !== "prompt");
    if (pPython) pPython.classList.toggle("hidden", studio.activePreviewTab !== "python");
    if (pSummary) pSummary.classList.toggle("hidden", studio.activePreviewTab !== "summary");

    const eng = fx();
    if (eng) {
      eng.syncSegmentedSlider($("studio-preview-tabs"));
    }
  }

  function updateExecuteMeta() {
    const sub = $("studio-execute-sub");
    if (!sub) return;
    const params = getActiveParams();
    const rawPrefix = String(params.prefix || "Arena").trim();
    const prefix = PREFIX_RE.test(rawPrefix) ? rawPrefix : "Arena";
    const modeLabel = studio.backendMode === "ue5_live" ? "UE 5.8.4 实机写入" : "Sim 仿真演练";
    let scopeSuffix = "";
    if (studio.recipeId === "sketch_blockout") {
      const floors = getSortedFloors(studio.sketch);
      const activeFl = getActiveFloor(studio.sketch);
      if (params.floor_scope === "active") {
        scopeSuffix = " · 仅 " + activeFl.id;
      } else if (floors.length >= 2) {
        scopeSuffix = " · 全部 " + floors.length + " 层";
      }
    }
    sub.textContent = modeLabel + " · UEH_Studio_" + prefix + scopeSuffix;
  }

  function updateHandoffBanner() {
    const banner = $("studio-handoff-banner");
    const txt = $("studio-handoff-text");
    const chk = $("studio-include-handoff");
    if (!banner || !txt || !chk) return;
    if (!studio.lastHandoff) {
      banner.classList.remove("has-handoff");
      chk.checked = false;
      chk.disabled = true;
      txt.textContent = "接力上下文：尚未直出白盒（直出后自动注入标签锁与边界框）";
      return;
    }
    const h = studio.lastHandoff;
    const isLive = h.backend_mode === "ue5_live";
    banner.classList.add("has-handoff");
    chk.disabled = false;
    chk.checked = Boolean(studio.includeHandoff);
    txt.textContent =
      "接力上下文已就绪：" +
      h.studio_tag +
      " · 已生成 " +
      h.created_count +
      " 项 (" +
      (isLive ? "UE 5.8.4 实机" : "Sim 仿真演练") +
      ")，勾选后自动注入提示词";
  }

  async function executeRecipeToUe() {
    if (studio.executing) return;
    cancelPendingAutoExec();
    const btn = $("btn-studio-execute");
    const topBtn = $("btn-top-sync-ue");
    const topLbl = $("btn-top-sync-ue-label");
    const statusBox = $("studio-exec-status");
    const startScope = canvasExecutionScope();
    studio.executing = true;
    if (btn) btn.disabled = true;
    if (topBtn) topBtn.disabled = true;
    if (topLbl) topLbl.textContent = "⏳ 生成中...";

    try {
      const res = await apiJson("/api/workbench/studio/execute", {
        method: "POST",
        body: buildCompilePayload(),
      });
      const body = res.data || {};
      if (body.compiled) {
        studio.lastCompiled = body.compiled;
        renderCompiledBundle(body.compiled);
      }

      if (statusBox) {
        statusBox.classList.remove("hidden", "pass", "fail");
      }

      if (res.ok && body.ok && body.success) {
        studio.lastHandoff = body.handoff || null;
        if (studio.lastHandoff) {
          studio.includeHandoff = true;
        }
        updateHandoffBanner();
        const h = studio.lastHandoff || {};
        const modeTxt = body.backend_mode === "ue5_live" ? "UE 5.8.4 实机" : "Sim 仿真演练";
        const msg =
          studio.recipeId === "collision_lod_audit"
            ? "只读关卡体检完成 [" + modeTxt + "] · 标签 " + (h.studio_tag || "") + "（可在日志监控查看详细 JSON）"
            : "直出成功 [" +
              modeTxt +
              "] · 标签 " +
              (h.studio_tag || "") +
              " · 新建 " +
              (h.created_count || 0) +
              " / 清理旧对象 " +
              (h.removed_count || 0) +
              (h.step_index !== undefined ? " (step=" + h.step_index + ")" : "");
        if (statusBox) {
          statusBox.classList.add("pass");
          statusBox.textContent = msg;
        }
        notify(msg, "success");
        studio.execSeq = (studio.execSeq || 0) + 1;
        resetSyncScope();
        // 解耦「画板同步状态(ueDirty)」与「实景帧显示状态(vpFrameStale)」：
        // 若执行期间画板与后端未再变化，则 UE5 实景已更新，允许刷新 3D 实景帧；
        // 但局部直出（单层/关占位块）或非白盒配方仍保留 ueDirty=true，防止自动回读误删未直出内容。
        const sameScope = startScope === canvasExecutionScope() &&
          (!body.backend_mode || body.backend_mode === studio.backendMode);
        if (sameScope) {
          if (studio.recipeId !== "collision_lod_audit") {
            invalidateViewportRequests();
            studio.vpFrameStale = false;
          }
          if (studio.recipeId === "sketch_blockout") {
            const params = getActiveParams();
            const partial = (params.floor_scope === "active" && studio.sketch.floors.length > 1) ||
              (params.spawn_custom_placeholders === false && studio.sketch.primitives.some(p => p.kind === "custom"));
            setUeDirty(partial);
          } else {
            setUeDirty(studio.ueDirty);
          }
        }
        await compileNow();
        triggerLiveViewportAutoRefresh();
        if (
          studio.cameraFollowEnabled &&
          studio.recipeId !== "collision_lod_audit" &&
          studio.recipeId !== "neon_material_pack"
        ) {
          focusUeCameraNow({ silent: true, focusWhole: true });
        }
        if (
          studio.autoCaptureAfterExec &&
          studio.recipeId !== "collision_lod_audit" &&
          studio.recipeId !== "neon_material_pack"
        ) {
          await captureViewportNow(true, true);
        }
      } else {
        const toolErr = (body.result && body.result.error) || body.error || "执行未通过护栏校验";
        const errMsg =
          typeof toolErr === "string"
            ? toolErr
            : (toolErr.code ? toolErr.code + ": " : "") + (toolErr.message || JSON.stringify(toolErr));
        if (statusBox) {
          statusBox.classList.add("fail");
          statusBox.textContent = "直出被拦截或失败：" + errMsg;
        }
        notify("直出未完成：" + errMsg, "error");
      }

      const br = bridge();
      if (br && typeof br.refreshTelemetry === "function") {
        await br.refreshTelemetry();
      }
    } catch (err) {
      if (statusBox) {
        statusBox.classList.remove("hidden", "pass");
        statusBox.classList.add("fail");
        statusBox.textContent = "直出请求异常：" + err.message;
      }
      notify("直出请求异常：" + err.message, "error");
    } finally {
      studio.executing = false;
      if (btn) btn.disabled = false;
      if (topBtn) topBtn.disabled = false;
      if (topLbl) topLbl.textContent = "⚡ 生成到 UE5";
      if (studio.pendingAutoExec) {
        const scope = studio.pendingAutoExec;
        studio.pendingAutoExec = null;
        scheduleAiExec(scope, 120);
      }
    }
  }

  function renderViewportPreviewCard() {
    const card = $("studio-viewport-preview-card");
    const thumb = $("studio-viewport-thumb");
    const meta = $("studio-viewport-meta");
    if (!card || !thumb || !meta) return;
    const cap = studio.lastViewportCapture;
    if (!cap || !cap.url) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");
    thumb.src = cap.url;
    const modeTag = cap.backend_mode === "ue5_live" ? "UE5 实机" : "Sim 预览";
    meta.textContent =
      modeTag +
      " · " +
      (cap.angle_label || cap.angle || "视角") +
      " · " +
      (cap.width || 0) +
      "×" +
      (cap.height || 0);
  }

  function currentViewportStateKey() {
    const ap = typeof getActiveParams === "function" ? getActiveParams() : {};
    const sortedParams = {};
    Object.keys(ap || {})
      .sort()
      .forEach(function (k) {
        sortedParams[k] = ap[k];
      });
    const activeFloorId =
      sortedParams.floor_scope === "active" && studio.sketch
        ? String(studio.sketch.active_floor_id || "")
        : "";
    return JSON.stringify([
      studio.recipeId || "sketch_blockout",
      studio.sketchRevision || 0,
      studio.execSeq || 0,
      studio.captureAngle || "iso_overview",
      studio.backendMode || "sim",
      activeFloorId,
      sortedParams,
    ]);
  }

  async function captureViewportNow(silent, queueIfBusy) {
    if (studio.capturingViewport) {
      if (queueIfBusy) {
        studio.pendingAutoCapture = true;
      }
      if (studio.capturePromise) {
        return await studio.capturePromise;
      }
      return studio.lastViewportCapture;
    }
    studio.capturingViewport = true;
    const btn = $("btn-studio-capture-viewport");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "截屏中...";
    }
    const snapKey = currentViewportStateKey();
    const run = (async function () {
      try {
        const payload = Object.assign(buildCompilePayload(), {
          angle: studio.captureAngle || "iso_overview",
          width: studio.backendMode === "ue5_live" ? 1280 : 960,
          height: studio.backendMode === "ue5_live" ? 720 : 540,
          restore_camera: true,
        });
        const res = await apiJson("/api/workbench/studio/capture-viewport", {
          method: "POST",
          body: payload,
        });
        if (!res.ok || !res.data || !res.data.ok || !res.data.sketch) {
          if (!silent) {
            notify("视口截屏失败：" + ((res.data && res.data.error) || "编辑器未就绪"), "error");
          }
          return null;
        }
        studio.lastViewportCapture = res.data.sketch;
        studio.lastViewportKey = snapKey;
        studio.lastVisualReviewPrompt = res.data.review_prompt || "";
        renderViewportPreviewCard();
        if (!silent) {
          const tag = res.data.sketch.backend_mode === "ue5_live" ? "UE 5.8.4 实机" : "Sim 3D 预览";
          notify(
            "已截取 " + tag + " 视口 PNG (" + res.data.sketch.width + "×" + res.data.sketch.height + ")",
            "success"
          );
        }
        return res.data.sketch;
      } catch (err) {
        if (!silent) {
          notify("视口截屏异常：" + err.message, "error");
        }
        return null;
      } finally {
        studio.capturingViewport = false;
        studio.capturePromise = null;
        if (btn) {
          btn.disabled = false;
          btn.textContent = "截视口";
        }
      }
    })();
    studio.capturePromise = run;
    let captured = await run;
    if (studio.pendingAutoCapture) {
      studio.pendingAutoCapture = false;
      captured = await captureViewportNow(true, false);
    }
    return captured;
  }

  async function sendDualImageVisualReview() {
    if (studio.sendingVisualReview) return;
    studio.sendingVisualReview = true;
    const rvBtn = $("btn-studio-visual-review");
    if (rvBtn) rvBtn.disabled = true;
    try {
      if (studio.capturingViewport && studio.capturePromise) {
        await studio.capturePromise;
      }
      const wantKey = currentViewportStateKey();
      let vpAtt =
        studio.lastViewportCapture && studio.lastViewportKey === wantKey
          ? studio.lastViewportCapture
          : null;
      if (!vpAtt) {
        vpAtt = await captureViewportNow(true, false);
        if (vpAtt && studio.lastViewportKey !== currentViewportStateKey()) {
          vpAtt = await captureViewportNow(true, false);
        }
      }
      if (!vpAtt) {
        notify("尚未获取最新视口截图，无法发起双图视觉自检。", "error");
        return;
      }
      const attachments = [];
      if (hasSketchContent()) {
        const skAtt =
          studio.lastSavedSketch && !studio.sketchDirtySinceSave
            ? studio.lastSavedSketch
            : await saveSketchPng(true);
        if (skAtt) attachments.push(skAtt);
      }
      attachments.push(vpAtt);
      const prompt =
        studio.lastVisualReviewPrompt ||
        "# 多模态视觉自检与迭代优化任务（草图 vs 视口双图对比）\n\n请对比附带的 2D 草图与视口截图，检查墙体闭合、门洞/楼板开洞、楼梯动线、悬空对象与自定义占位元素细化建议。";
      const br = bridge();
      if (br && typeof br.sendChat === "function") {
        await br.sendChat(prompt, attachments.slice(0, 2));
      }
    } finally {
      studio.sendingVisualReview = false;
      if (rvBtn) rvBtn.disabled = false;
    }
  }

  function parseOrbitSpec() {
    const raw = String(studio.orbitSpec || "8:turntable_360");
    const parts = raw.split(":");
    const frames = parseInt(parts[0], 10);
    const preset = parts[1] === "quad_inspection" ? "quad_inspection" : "turntable_360";
    return {
      frames: Number.isFinite(frames) && frames >= 4 && frames <= 16 ? frames : 8,
      preset: preset,
    };
  }

  function currentOrbitStateKey() {
    const sp = parseOrbitSpec();
    return JSON.stringify([currentViewportStateKey(), sp.frames, sp.preset]);
  }

  function renderOrbitPreviewCard() {
    const card = $("studio-orbit-preview-card");
    const thumb = $("studio-orbit-thumb");
    const meta = $("studio-orbit-meta");
    const dlLink = $("btn-studio-download-orbit-gif");
    const quadBtn = $("btn-studio-view-orbit-quad");
    if (!card || !thumb || !meta) return;
    const res = studio.lastOrbitResult;
    if (!res || (!res.gif && !res.quad_sketch)) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");
    const gifInfo = res.gif || null;
    const quadInfo = res.quad_sketch || null;
    thumb.src = gifInfo ? gifInfo.url : quadInfo.url;
    const modeTag = res.backend_mode === "ue5_live" ? "UE5 实机" : "Sim 预览";
    const sizeKb = gifInfo ? Math.round((gifInfo.bytes || 0) / 1024) + " KB GIF" : "2×2 PNG";
    meta.textContent = modeTag + " · " + (res.captured_frames || 0) + " 帧 · " + sizeKb;
    if (dlLink) {
      if (gifInfo && gifInfo.download_url) {
        dlLink.href = gifInfo.download_url;
        dlLink.setAttribute("download", gifInfo.filename || "ue5_orbit_turntable.gif");
        dlLink.classList.remove("hidden");
      } else {
        dlLink.classList.add("hidden");
      }
    }
    if (quadBtn) {
      quadBtn.classList.toggle("hidden", !quadInfo);
    }
  }

  async function captureOrbitNow(silent) {
    if (studio.capturingOrbit) {
      if (studio.orbitPromise) {
        return await studio.orbitPromise;
      }
      return studio.lastOrbitResult;
    }
    studio.capturingOrbit = true;
    const btn = $("btn-studio-capture-orbit");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "环拍中...";
    }
    const spec = parseOrbitSpec();
    const snapKey = currentOrbitStateKey();
    const run = (async function () {
      try {
        const payload = Object.assign(buildCompilePayload(), {
          preset: spec.preset,
          frames: spec.frames,
          width: 640,
          height: 360,
          elevation_deg: 32,
          frame_duration_ms: spec.frames >= 12 ? 220 : 280,
          export_gif: true,
          export_quad_sheet: true,
          restore_camera: true,
        });
        const res = await apiJson("/api/workbench/studio/capture-orbit", {
          method: "POST",
          body: payload,
        });
        if (!res.ok || !res.data || !res.data.ok) {
          if (!silent) {
            notify("360° 环拍失败：" + ((res.data && res.data.error) || "编辑器未就绪"), "error");
          }
          return null;
        }
        studio.lastOrbitResult = res.data;
        studio.lastOrbitKey = snapKey;
        renderOrbitPreviewCard();
        if (!silent) {
          const tag = res.data.backend_mode === "ue5_live" ? "UE 5.8.4 实机" : "Sim 3D";
          const gifNote = res.data.gif ? " · GIF " + Math.round(res.data.gif.bytes / 1024) + " KB" : "";
          notify("已完成 " + tag + " " + res.data.captured_frames + " 帧环拍" + gifNote, "success");
        }
        return res.data;
      } catch (err) {
        if (!silent) {
          notify("360° 环拍异常：" + err.message, "error");
        }
        return null;
      } finally {
        studio.capturingOrbit = false;
        studio.orbitPromise = null;
        if (btn) {
          btn.disabled = false;
          btn.textContent = "360° 环拍 GIF";
        }
      }
    })();
    studio.orbitPromise = run;
    return await run;
  }

  async function sendOrbitQuadVisualReview() {
    if (studio.sendingOrbitReview) return;
    studio.sendingOrbitReview = true;
    const rvBtn = $("btn-studio-orbit-review");
    if (rvBtn) rvBtn.disabled = true;
    try {
      if (studio.capturingOrbit && studio.orbitPromise) {
        await studio.orbitPromise;
      }
      const wantKey = currentOrbitStateKey();
      let orb =
        studio.lastOrbitResult && studio.lastOrbitResult.quad_sketch && studio.lastOrbitKey === wantKey
          ? studio.lastOrbitResult
          : null;
      if (!orb) {
        orb = await captureOrbitNow(true);
        if (orb && studio.lastOrbitKey !== currentOrbitStateKey()) {
          orb = await captureOrbitNow(true);
        }
      }
      if (!orb || !orb.quad_sketch) {
        notify("尚未获取最新 2×2 四视图巡检 PNG，无法发起巡检。", "error");
        return;
      }
      const attachments = [];
      if (hasSketchContent()) {
        const skAtt =
          studio.lastSavedSketch && !studio.sketchDirtySinceSave
            ? studio.lastSavedSketch
            : await saveSketchPng(true);
        if (skAtt) attachments.push(skAtt);
      }
      attachments.push(orb.quad_sketch);
      const prompt =
        orb.review_prompt ||
        "# 多模态 360° 四视图视觉巡检与迭代优化任务（草图 vs 2×2 四视图双图对比）\n\n请交叉对比 2D 草图与 2×2 四视图巡检 PNG，核查背面墙体闭合、开洞与布尔挖孔穿透、楼梯动线及自定义占位元素细化建议。";
      const br = bridge();
      if (br && typeof br.sendChat === "function") {
        await br.sendChat(prompt, attachments.slice(0, 2));
      }
    } finally {
      studio.sendingOrbitReview = false;
      if (rvBtn) rvBtn.disabled = false;
    }
  }

  async function exportToChat(shouldSend) {
    const attachToggle = $("studio-attach-png-toggle");
    const wantAttach = attachToggle ? Boolean(attachToggle.checked) : true;
    let attachments = [];
    if (wantAttach && hasSketchContent()) {
      const sk =
        studio.lastSavedSketch && !studio.sketchDirtySinceSave
          ? studio.lastSavedSketch
          : await saveSketchPng(true);
      if (sk) {
        attachments = [sk];
      }
    }

    const compiled = (await compileNow()) || studio.lastCompiled;
    const promptText = compiled ? compiled.prompt || "" : "";
    if (!promptText.trim()) {
      notify("提示词为空，请先选择配方或输入创作意图。", "error");
      return;
    }

    const br = bridge();
    if (!br) return;
    if (shouldSend) {
      await br.sendChat(promptText, attachments);
    } else {
      br.prefillChat(promptText, attachments);
      notify(
        attachments.length > 0 ? "已填入提示词并挂载草图 PNG，可检查后发送。" : "已将编译提示词填入对话输入框。",
        "info"
      );
    }
  }

  /* =========================================================
     9. 事件绑定与对 app.js 的生命周期入口
  ========================================================= */
  function renderSyncDiffPanel() {
    const panel = $("studio-sync-diff-panel");
    if (!panel) return;
    const payload = studio.lastSyncPayload;
    if (!payload) {
      panel.replaceChildren();
      panel.classList.add("hidden");
      return;
    }
    const diff = payload.diff || { counts: { added: 0, modified: 0, removed: 0, unchanged: 0 }, added: [], modified: [], removed: [] };
    const counts = diff.counts || {};
    panel.replaceChildren();
    panel.classList.remove("hidden");

    const head = el("div", "studio-sync-diff-head");
    const modeTxt = payload.backend_mode === "ue5_live" ? "UE 5.8.4 实机" : "Sim 仿真场景";
    const title = el(
      "span",
      "studio-sync-diff-title",
      "双向同步快照 · " + modeTxt + " · 前缀 " + (payload.prefix || "Arena") + " (" + (payload.matched_actor_count || 0) + " Actors)"
    );
    head.appendChild(title);

    const pills = el("div", "studio-sync-diff-pills");
    pills.appendChild(el("span", "studio-sync-pill added", "+" + (counts.added || 0) + " 新增"));
    pills.appendChild(el("span", "studio-sync-pill modified", "✎ " + (counts.modified || 0) + " 修改"));
    pills.appendChild(el("span", "studio-sync-pill removed", "-" + (counts.removed || 0) + " 删除"));
    pills.appendChild(el("span", "studio-sync-pill", "=" + (counts.unchanged || 0) + " 未变"));
    head.appendChild(pills);
    panel.appendChild(head);

    const allItems = []
      .concat(diff.modified || [])
      .concat(diff.added || [])
      .concat(diff.removed || []);

    if (Array.isArray(payload.notes) && payload.notes.length > 0) {
      panel.appendChild(el("div", "muted-note", payload.notes.join(" ")));
    }
    if (Array.isArray(payload.warnings) && payload.warnings.length > 0) {
      panel.appendChild(el("div", "muted-note", "提示：" + payload.warnings.join(" ")));
    }

    if (allItems.length === 0) {
      panel.appendChild(el("div", "muted-note", diff.summary || "画板与场景完全一致，无需合并。"));
    } else {
      const list = el("div", "studio-sync-diff-list");
      allItems.forEach(function (item) {
        const row = el("label", "studio-sync-item");
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = studio.syncSelectedIds[item.id] !== false;
        chk.addEventListener("change", function () {
          studio.syncSelectedIds[item.id] = Boolean(chk.checked);
        });
        row.appendChild(chk);

        const badgeTxt = item.change_type === "added" ? "新增" : item.change_type === "removed" ? "删除" : "修改";
        row.appendChild(el("span", "studio-sync-item-badge " + item.change_type, badgeTxt));
        row.appendChild(
          el(
            "span",
            "studio-sync-item-text",
            "[" + (item.floor_id || "F1") + "] " + item.id + " · " + (item.summary || item.kind)
          )
        );
        list.appendChild(row);
      });
      panel.appendChild(list);
    }

    const actions = el("div", "studio-sync-diff-actions");
    const mergeBtn = el("button", "btn btn-primary btn-xs", "增量合并入画板");
    mergeBtn.type = "button";
    mergeBtn.id = "btn-studio-sync-merge";
    mergeBtn.disabled = allItems.length === 0;
    mergeBtn.addEventListener("click", function () {
      applySyncToCanvas("merge");
    });

    const replaceBtn = el("button", "btn btn-secondary btn-xs", "全量替换画板");
    replaceBtn.type = "button";
    replaceBtn.id = "btn-studio-sync-replace";
    replaceBtn.disabled = !payload.synced_sketch;
    replaceBtn.addEventListener("click", function () {
      applySyncToCanvas("replace");
    });

    const closeBtn = el("button", "btn btn-ghost btn-xs", "收起");
    closeBtn.type = "button";
    closeBtn.id = "btn-studio-sync-close";
    closeBtn.addEventListener("click", function () {
      studio.lastSyncPayload = null;
      renderSyncDiffPanel();
    });

    actions.appendChild(mergeBtn);
    actions.appendChild(replaceBtn);
    actions.appendChild(closeBtn);
    panel.appendChild(actions);
  }

  async function applySyncToCanvas(mergeMode) {
    if (studio.syncApplying) return;
    const payload = studio.lastSyncPayload;
    if (!payload || !payload.synced_sketch) return;
    const stale = function () {
      if (payload === studio.lastSyncPayload && payload.scope === syncScope() &&
          !studio.interaction && !studio.executing && !payload.truncated) return false;
      studio.lastSyncPayload = null;
      renderSyncDiffPanel();
      notify("回读结果已失效，请重新从 UE 读取。", "info");
      return true;
    };
    if (stale()) return;
    studio.syncApplying = true;
    const mergeBtn = $("btn-studio-sync-merge");
    const replaceBtn = $("btn-studio-sync-replace");
    const closeBtn = $("btn-studio-sync-close");
    if (mergeBtn) mergeBtn.disabled = true;
    if (replaceBtn) replaceBtn.disabled = true;
    if (closeBtn) closeBtn.disabled = true;
    try {
      const selectedIds = [];
      const diff = payload.diff || {};
      []
        .concat(diff.modified || [])
        .concat(diff.added || [])
        .concat(diff.removed || [])
        .forEach(function (item) {
          if (studio.syncSelectedIds[item.id] !== false) {
            selectedIds.push(item.id);
          }
        });

      const res = await apiJson("/api/workbench/studio/sync-apply", {
        method: "POST",
        body: {
          current_sketch: studio.sketch,
          synced_sketch: payload.synced_sketch,
          merge_mode: mergeMode === "replace" ? "replace" : "merge",
          selected_ids: mergeMode === "replace" ? undefined : selectedIds,
        },
      });
      if (stale()) return;
      if (!res.ok || !res.data || !res.data.ok || !res.data.merged_sketch) {
        notify("应用同步失败：" + ((res.data && res.data.error) || "服务端校验失败"), "error");
        return;
      }
      pushUndoSnapshot();
      studio.sketch = normalizeClientSketch(res.data.merged_sketch);
      studio.selectedItem = null;
      studio.lastSyncPayload = null;
      renderSyncDiffPanel();
      renderSelectionBar();
      renderFloorBar();
      syncModeControls();
      const sum = res.data.applied_summary || {};
      const counts = diff.counts || {};
      const complete = mergeMode === "replace" || ["added", "modified", "removed"].every(function (kind) {
        return (sum["applied_" + kind] || 0) === (counts[kind] || 0);
      });
      resetSyncScope();
      markSketchChanged(false, { keepUeFresh: complete });
      if (!complete) {
        studio.vpFrameStale = true;
      }
      setUeDirty(!complete);
      notify(
        mergeMode === "replace"
          ? "已全量同步 UE 场景至画板（共 " + (sum.total_primitives || 0) + " 图元，可 Ctrl+Z 撤销）。"
          : "已增量合并（+" +
              (sum.applied_added || 0) +
              " / ✎ " +
              (sum.applied_modified || 0) +
              " / -" +
              (sum.applied_removed || 0) +
              "，可 Ctrl+Z 撤销）。",
        "success"
      );
    } finally {
      studio.syncApplying = false;
      if (mergeBtn) mergeBtn.disabled = false;
      if (replaceBtn) replaceBtn.disabled = false;
      if (closeBtn) closeBtn.disabled = false;
    }
  }

  function updateLiveSyncIndicator(status, titleText) {
    studio.liveSyncStatus = status || "idle";
    const dot = $("studio-live-sync-dot");
    if (!dot) return;
    dot.classList.remove("is-connected", "is-pie", "is-error");
    if (status === "connected") {
      dot.classList.add("is-connected");
    } else if (status === "pie") {
      dot.classList.add("is-pie");
    } else if (status === "error") {
      dot.classList.add("is-error");
    }
    if (titleText) {
      dot.title = titleText;
    }
  }

  async function controlUeWindow(action) {
    if (studio.ueWindowBusy) return;
    studio.ueWindowBusy = true;
    const openBtn = $("btn-studio-open-ue");
    const splitBtn = $("btn-studio-split-ue");
    if (openBtn) openBtn.disabled = true;
    if (splitBtn) splitBtn.disabled = true;
    try {
      const res = await apiJson("/api/workbench/ue/window", {
        method: "POST",
        body: {
          action: action,
          launch_if_missing: true,
          left_ratio: 0.48,
        },
      });
      const data = (res && res.data) || {};
      if (res && res.ok && data.ok) {
        let msg = data.message || "UE5 窗口控制已执行。";
        if (data.rc_online && studio.backendMode !== "ue5_live") {
          msg += "（检测到 UE5 30010 在线，可点顶栏「UE 5.8.4 实机」开始联动）";
        }
        notify(msg, "success");
      } else {
        notify("UE5 窗口操作未完成：" + (data.error || "未检测到可操控的本地 UE5 窗口"), "error");
      }
    } catch (err) {
      notify("UE5 窗口控制请求异常：" + (err && err.message ? err.message : String(err)), "error");
    } finally {
      studio.ueWindowBusy = false;
      if (openBtn) openBtn.disabled = false;
      if (splitBtn) splitBtn.disabled = false;
    }
  }

  function scheduleAutoFocusUeCamera(selectedId) {
    if (studio.cameraFocusTimer) {
      window.clearTimeout(studio.cameraFocusTimer);
      studio.cameraFocusTimer = null;
    }
    studio.cameraFocusTimer = window.setTimeout(function () {
      studio.cameraFocusTimer = null;
      focusUeCameraNow({ silent: true, selectedId: selectedId });
    }, 220);
  }

  async function focusUeCameraNow(opts) {
    const options = opts || {};
    const silent = Boolean(options.silent);
    if (studio.ueFocusBusy && silent) return;
    studio.ueFocusBusy = true;
    const focusBtn = $("btn-studio-focus-ue");
    if (focusBtn && !silent) focusBtn.disabled = true;
    try {
      const params = getActiveParams();
      const prefix = String(params.prefix || "Arena");
      const angle = studio.captureAngle && studio.captureAngle !== "current" ? studio.captureAngle : "iso_overview";
      let selId = options.selectedId ? String(options.selectedId) : "";
      if (!options.focusWhole && !selId && studio.selectedItem && studio.selectedItem.group === "primitive") {
        selId = String(studio.selectedItem.id || "");
      }
      const payload = {
        prefix: prefix,
        angle: angle,
        select_in_ue: true,
        origin_cm: (studio.sketch && studio.sketch.origin_cm) || [0, 0, 0],
        sketch: studio.sketch,
      };
      if (selId) {
        payload.selected_id = selId;
      } else if (studio.lastCompiled && studio.lastCompiled.bounds_cm) {
        payload.bounds_cm = studio.lastCompiled.bounds_cm;
      }

      const res = await apiJson("/api/workbench/studio/focus-ue", {
        method: "POST",
        body: payload,
      });
      const data = (res && res.data) || {};
      if (res && res.ok && data.ok) {
        if (data.camera) {
          studio.ueLiveCamera = data.camera;
          scheduleRenderCanvas();
        }
        if (!silent) {
          notify(data.message || "UE5 视口镜头已聚焦。", "success");
        }
      } else if (!silent) {
        notify("UE5 镜头聚焦失败：" + (data.error || "请先切换至 UE 5.8.4 实机模式并确认编辑器在线"), "error");
      }
    } catch (err) {
      if (!silent) {
        notify("UE5 镜头聚焦异常：" + (err && err.message ? err.message : String(err)), "error");
      }
    } finally {
      studio.ueFocusBusy = false;
      if (focusBtn && !silent) focusBtn.disabled = false;
    }
  }

  // 画板修订号只记录编辑。切换后端、过滤范围或快速关闭再开启同步也须让旧响应失效。
  function resetSyncScope() {
    studio.syncEpoch += 1;
    studio.liveSyncFingerprint = "";
    if (studio.lastSyncPayload) {
      studio.lastSyncPayload = null;
      renderSyncDiffPanel();
    }
  }

  function syncScope() {
    return JSON.stringify([
      studio.syncEpoch, canvasExecutionScope(), studio.syncIncludeUntagged, studio.execSeq,
    ]);
  }

  function stopUeLiveSyncLoop() {
    resetSyncScope();
    if (studio.liveSyncTimer) {
      window.clearTimeout(studio.liveSyncTimer);
      studio.liveSyncTimer = null;
    }
    studio.liveSyncEnabled = false;
    updateLiveSyncIndicator("idle", "实时回传已关闭");
  }

  function scheduleNextUeLiveSync(delayMs) {
    if (!studio.liveSyncEnabled) return;
    if (studio.liveSyncTimer) {
      window.clearTimeout(studio.liveSyncTimer);
    }
    studio.liveSyncTimer = window.setTimeout(function () {
      studio.liveSyncTimer = null;
      pollUeLiveSyncOnce();
    }, delayMs || 1800);
  }

  async function pollUeLiveSyncOnce() {
    if (!studio.liveSyncEnabled) return;
    // 标签页不可见、用户正在拖拽交互或执行直出期间自动避让，防止冲突与浪费资源
    if (
      (typeof document !== "undefined" && document.hidden) ||
      studio.interaction ||
      studio.executing ||
      studio.syncApplying || studio.syncLoading || studio.lastSyncPayload ||
      studio.liveSyncInFlight
    ) {
      scheduleNextUeLiveSync(1200);
      return;
    }
    if (studio.sketch && studio.sketch.mode === "elevation_xz") {
      updateLiveSyncIndicator("idle", "立面模式暂不轮询俯视回传");
      scheduleNextUeLiveSync(2200);
      return;
    }

    studio.liveSyncInFlight = true;
    const scope = syncScope();
    try {
      const params = getActiveParams();
      const prefix = String(params.prefix || "Arena");
      const res = await apiJson("/api/workbench/studio/live-sync/poll", {
        method: "POST",
        body: {
          prefix: prefix,
          last_fingerprint: studio.liveSyncFingerprint || "",
          include_untagged: Boolean(studio.syncIncludeUntagged),
          auto_merge: !studio.ueDirty,
          current_sketch: studio.sketch,
          origin_cm: (studio.sketch && studio.sketch.origin_cm) || [0, 0, 0],
        },
      });
      if (!studio.liveSyncEnabled || scope !== syncScope() || studio.interaction ||
          studio.executing || studio.syncApplying || studio.syncLoading || studio.lastSyncPayload) return;
      const data = (res && res.data) || {};
      if (data.backend_mode && data.backend_mode !== studio.backendMode) return;
      if (!res || !res.ok || !data.ok) {
        updateLiveSyncIndicator("error", data.error || "UE5 实时回传连接断开");
        const nowTs = Date.now();
        if (nowTs - (studio.liveSyncLastErrorAt || 0) > 15000) {
          studio.liveSyncLastErrorAt = nowTs;
          notify("UE5 实时回传暂时未连通，将自动重试：" + (data.error || "通道离线"), "info");
        }
        return;
      }

      if (data.is_pie) {
        updateLiveSyncIndicator("pie", "UE5 正在 PIE 试玩，已自动暂停回传");
        if (data.camera) {
          studio.ueLiveCamera = data.camera;
          scheduleRenderCanvas();
        }
        return;
      }

      updateLiveSyncIndicator(
        "connected",
        "已连通 [" + (data.backend_mode || studio.backendMode) + "] · 跟踪 " + (data.matched_actor_count || 0) + " 个 Actor"
      );

      let needRedraw = false;
      if (data.camera) {
        studio.ueLiveCamera = data.camera;
        needRedraw = true;
      }
      const nextSel = Array.isArray(data.selected_pids) ? data.selected_pids : [];
      if (JSON.stringify(nextSel) !== JSON.stringify(studio.ueSelectedPids || [])) {
        studio.ueSelectedPids = nextSel;
        needRedraw = true;
      }
      // 可继续显示镜头和选中态。仅在当前快照被接受后推进几何指纹。
      if (data.truncated || studio.ueDirty) {
        const reason = data.truncated
          ? (data.warnings || [])[0] || "场景回传不完整，暂停自动合并"
          : "画板有未同步修改，生成到 UE5 或手动回读后继续合并";
        updateLiveSyncIndicator("idle", reason);
        if (needRedraw) scheduleRenderCanvas();
        return;
      }
      if (data.changed && !data.merged_sketch) return;
      if (data.changed) {
        pushUndoSnapshot();
        const preservedStrokes = Array.isArray(studio.sketch.strokes) ? deepClone(studio.sketch.strokes) : [];
        const preservedZones = Array.isArray(studio.sketch.zones) ? deepClone(studio.sketch.zones) : [];
        const preservedLabels = Array.isArray(studio.sketch.labels) ? deepClone(studio.sketch.labels) : [];
        const nextSketch = deepClone(data.merged_sketch);
        if (!Array.isArray(nextSketch.strokes) || nextSketch.strokes.length === 0) {
          nextSketch.strokes = preservedStrokes;
        }
        if (!Array.isArray(nextSketch.zones) || nextSketch.zones.length === 0) {
          nextSketch.zones = preservedZones;
        }
        if (!Array.isArray(nextSketch.labels) || nextSketch.labels.length === 0) {
          nextSketch.labels = preservedLabels;
        }
        studio.sketch = normalizeClientSketch(nextSketch);
        studio.selectedItem = preserveSelectionIfExists(studio.selectedItem);

        const expireTs = Date.now() + 2000;
        const cids = Array.isArray(data.changed_ids) ? data.changed_ids : [];
        cids.forEach(function (id) {
          studio.ueHighlightIds[id] = expireTs;
        });

        renderFloorBar();
        renderSelectionBar();
        updateExecuteMeta();
        updateHistoryButtons();
        updateCursorStatus();
        updateCollabSummaryPill();
        markSketchChanged(true, { keepUeFresh: true });
        needRedraw = true;

        const counts = (data.diff && data.diff.counts) || {};
        const totalDelta = (counts.added || 0) + (counts.modified || 0) + (counts.removed || 0);
        if (totalDelta > 0) {
          notify(
            "UE5 已自动回传 " + totalDelta + " 项变动（" + ((data.diff && data.diff.summary) || "已同步") + "，Ctrl+Z 可撤回）",
            "success"
          );
          triggerLiveViewportAutoRefresh();
        }
      }
      if (typeof data.fingerprint === "string" && data.fingerprint) {
        studio.liveSyncFingerprint = data.fingerprint;
      }

      if (needRedraw) {
        scheduleRenderCanvas();
      }
    } catch (_err) {
      if (studio.liveSyncEnabled && scope === syncScope()) {
        updateLiveSyncIndicator("error", "实时回传网络异常");
      }
    } finally {
      studio.liveSyncInFlight = false;
      if (studio.liveSyncEnabled) {
        scheduleNextUeLiveSync(1800);
      }
    }
  }

  function startUeLiveSyncLoop() {
    resetSyncScope();
    studio.liveSyncEnabled = true;
    studio.liveSyncLastErrorAt = 0;
    pollUeLiveSyncOnce();
  }

  /* =========================================================
     8.5 原生停靠双层融合「3D 实时视口」（底层 60fps Canvas + 上层 UE5 真光影高清帧）
     与画布底部 6 枚 Figma 级悬浮胶囊工具栏、单键快捷键（V/W/R/P/M/T/F）
  ========================================================= */
  const DOCK_GROUP_ITEMS = {
    arch: [
      { tool: "wall", label: "墙/梁" },
      { tool: "door", label: "门洞" },
      { tool: "window", label: "窗洞" },
      { tool: "stair", label: "楼梯" },
      { tool: "opening", label: "开洞" },
    ],
    object: [
      { tool: "custom", label: "语义块" },
      { tool: "cover", label: "掩体" },
      { tool: "pillar", label: "柱子" },
    ],
    marker: [
      { tool: "light", label: "点光源" },
      { tool: "spawn", label: "出生点" },
      { tool: "target", label: "靶标" },
    ],
    annotate: [
      { tool: "zone", label: "语义分区" },
      { tool: "label", label: "文字标注" },
      { tool: "erase", label: "橡皮擦 (E)" },
    ],
  };

  function resolveDockGroupForTool(tool) {
    if (tool === "select") return "select";
    if (tool === "stroke") return "stroke";
    const keys = Object.keys(DOCK_GROUP_ITEMS);
    for (let i = 0; i < keys.length; i += 1) {
      const g = keys[i];
      if (DOCK_GROUP_ITEMS[g].some(function (it) { return it.tool === tool; })) {
        return g;
      }
    }
    return "select";
  }

  function syncDockToolbarState() {
    const activeGroup = resolveDockGroupForTool(studio.activeTool);
    if (DOCK_GROUP_ITEMS[activeGroup]) {
      studio.dockGroupSelection[activeGroup] = studio.activeTool;
      const lblSpan = document.querySelector('[data-dock-label="' + activeGroup + '"]');
      const found = DOCK_GROUP_ITEMS[activeGroup].find(function (it) {
        return it.tool === studio.activeTool;
      });
      if (lblSpan && found) {
        lblSpan.textContent = found.label.replace(/\s*\(E\)$/, "");
      }
    }
    document.querySelectorAll("[data-dock-group]").forEach(function (btn) {
      const g = btn.getAttribute("data-dock-group") || "";
      const isAct = g === activeGroup;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-pressed", isAct ? "true" : "false");
      if (btn.hasAttribute("aria-expanded")) {
        btn.setAttribute("aria-expanded", studio.dockOpenGroup === g ? "true" : "false");
      }
    });
  }

  function closeFloorPopover() {
    const flBar = $("studio-floor-bar");
    const flFab = $("btn-studio-floor-fab");
    if (flBar) flBar.classList.remove("is-popover-open");
    if (flFab) flFab.setAttribute("aria-expanded", "false");
  }

  function closeDockSubpop() {
    studio.dockOpenGroup = "";
    const pop = $("studio-dock-subpop");
    if (pop) pop.classList.add("hidden");
    document.querySelectorAll("[data-dock-group][aria-expanded]").forEach(function (btn) {
      btn.setAttribute("aria-expanded", "false");
    });
  }

  function closeStudioPopovers() {
    draftSession?.close();
    closeDockSubpop();
    closeFloorPopover();
  }

  function openDockSubpop(groupKey) {
    const pop = $("studio-dock-subpop");
    const items = DOCK_GROUP_ITEMS[groupKey];
    if (!pop || !items) {
      closeDockSubpop();
      return;
    }
    closeFloorPopover();
    draftSession?.close();
    const br = bridge();
    if (br && typeof br.closeGlobalPopovers === "function") {
      br.closeGlobalPopovers();
    }
    studio.dockOpenGroup = groupKey;
    pop.replaceChildren();
    items.forEach(function (it) {
      const isAct = studio.activeTool === it.tool;
      const b = el("button", "dock-sub-btn" + (isAct ? " active" : ""), it.label);
      b.type = "button";
      b.setAttribute("role", "menuitemradio");
      b.setAttribute("aria-checked", isAct ? "true" : "false");
      b.addEventListener("click", function (ev) {
        ev.stopPropagation();
        studio.dockGroupSelection[groupKey] = it.tool;
        setActiveTool(it.tool);
        closeDockSubpop();
      });
      pop.appendChild(b);
    });
    pop.classList.remove("hidden");
    syncDockToolbarState();
  }

  function renderDocked3dPreviewCanvas() {
    const vp = studio.liveVp;
    if (!vp || !vp.open) return;
    const canvas = $("studio-live-3d-canvas");
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (!rect || rect.width < 20 || rect.height < 20) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const tw = Math.round(rect.width * dpr);
    const th = Math.round(rect.height * dpr);
    if (canvas.width !== tw || canvas.height !== th) {
      canvas.width = tw;
      canvas.height = th;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const orbit = vp.orbit;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    drawPreview3DScene(ctx, rect.width, rect.height, studio.sketch, {
      hideBottomHint: true,
      docked3d: true,
      view: {
        yawDeg: finiteNumberOr(orbit.yaw_deg, 43),
        pitchDeg: -finiteNumberOr(orbit.pitch_deg, -24),
        zoom: Math.max(0.42, Math.min(2.6, 1300 / Math.max(240, finiteNumberOr(orbit.distance_cm, 1300)))),
        target: vp.mode === "orbit" ? orbit.target : null,
        panX: 0,
        panY: 0,
      },
    });
  }

  function beginOrbit() {
    const vp = studio.liveVp;
    if (vp.mode !== "orbit") {
      const center = getCached3dPreviewData(studio.sketch);
      const origin = studio.sketch.origin_cm || [0, 0, 0];
      vp.orbit.target = [center.bcy + origin[0], center.bcx + origin[1], center.bcz + origin[2]];
    }
    vp.mode = "orbit";
  }

  function updateLiveViewportPresetButtons() {
    const vp = studio.liveVp;
    document.querySelectorAll("[data-ue-vp-preset]").forEach(function (btn) {
      const p = btn.getAttribute("data-ue-vp-preset") || "";
      const isAct = vp.mode === "preset" && vp.preset === p;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-pressed", isAct ? "true" : "false");
    });
  }

  function updateLiveViewportStatusBar(text, statusState) {
    const statusEl = $("ue-live-vp-status");
    const dotEl = $("ue-live-vp-dot");
    const badgeEl = $("ue-live-vp-mode-badge");
    if (statusEl && text) {
      statusEl.textContent = text;
    }
    if (dotEl && statusState) {
      dotEl.classList.remove("is-connected", "is-pie", "is-error");
      if (statusState === "connected") dotEl.classList.add("is-connected");
      else if (statusState === "error") dotEl.classList.add("is-error");
    }
    if (badgeEl) {
      badgeEl.textContent =
        studio.backendMode === "ue5_live" && studio.rcOnline && studio.liveVp.ueFrameFresh
          ? (studio.ueDirty ? "UE5 局部实景" : "UE5 实景")
          : "本地 3D";
    }
  }

  async function requestLiveViewportFrame(quality, overrideOpts) {
    const vp = studio.liveVp;
    if (!vp.open) return;
    const opts = overrideOpts || {};
    // Sim 离线、UE5 尚未就绪、或实景帧落后于草图且非强制刷新时，均保持 60fps 本地实时 3D 预览，绝不拿旧 UE5 画面“诈尸覆盖”
    if (studio.backendMode !== "ue5_live" || !studio.rcOnline || (isViewportFrameStale() && !opts.forceFetch)) {
      vp.ueFrameFresh = false;
      const imgEl = $("ue-live-vp-img");
      if (imgEl) imgEl.classList.add("hidden");
      const emptyBanner = $("ue-live-vp-empty-level-banner");
      if (emptyBanner) emptyBanner.classList.add("hidden");
      renderDocked3dPreviewCanvas();
      const tailHint = !studio.rcOnline && studio.backendMode === "ue5_live"
        ? "等待 UE5 启动中 · 当前为 60fps 本地实时 3D"
        : isViewportFrameStale()
          ? "草图已改动 · 60fps 本地实时 3D（点「⚡ 生成到 UE5」出真光影）"
          : "60fps 本地实时 3D · Yaw " + Math.round(vp.orbit.yaw_deg) + "° · Pitch " + Math.round(vp.orbit.pitch_deg) + "°";
      updateLiveViewportStatusBar(tailHint, "connected");
      return;
    }

    const reqQuality = quality === "fast" ? "fast" : "hd";
    if (vp.inFlight) {
      vp.pendingQuality = vp.pendingQuality === "hd" || reqQuality === "hd" ? "hd" : "fast";
      vp.pendingOpts = Object.assign({}, opts);
      return;
    }

    const mySeq = (vp.frameSeq || 0) + 1;
    vp.frameSeq = mySeq;
    vp.inFlight = true;
    const busyPill = $("ue-live-vp-busy-pill");
    if (busyPill) busyPill.classList.remove("hidden");

    try {
      const params = getActiveParams();
      const prefix = String(params.prefix || "Arena");
      const reqMode = opts.mode || vp.mode || "preset";
      const payload = {
        prefix: prefix,
        mode: reqMode,
        quality: reqQuality,
        angle: opts.preset || vp.preset || "iso_overview",
        force_light: Boolean(vp.forceLight),
        origin_cm: (studio.sketch && studio.sketch.origin_cm) || [0, 0, 0],
        sketch: studio.sketch,
      };
      if (reqMode === "orbit") {
        payload.orbit = {
          target: vp.orbit.target.slice(0, 3),
          yaw_deg: vp.orbit.yaw_deg,
          pitch_deg: vp.orbit.pitch_deg,
          distance_cm: vp.orbit.distance_cm,
        };
      }
      if (studio.lastCompiled && studio.lastCompiled.bounds_cm) {
        payload.bounds_cm = studio.lastCompiled.bounds_cm;
      }

      const res = await apiJson("/api/workbench/studio/live-viewport/frame", {
        method: "POST",
        body: payload,
      });
      // 若请求在途期间用户发起了新拖拽/滚轮/预设切换或修改了画布，直接丢弃过期帧，绝不弹回旧视角
      if (mySeq !== vp.frameSeq || !vp.open || vp.orbitDrag || studio.backendMode !== "ue5_live" ||
          !studio.rcOnline || (isViewportFrameStale() && !opts.forceFetch)) {
        return;
      }
      const data = (res && res.data) || {};
      if (!res || !res.ok || !data.ok || !data.data_url) {
        updateLiveViewportStatusBar(
          "UE5 实景暂未就绪（当前显示 60fps 本地 3D）：" + (data.error || "通道未响应"),
          "error"
        );
        return;
      }

      const imgEl = $("ue-live-vp-img");
      if (imgEl && !vp.orbitDrag) {
        imgEl.src = data.data_url;
        vp.ueFrameFresh = true;
        imgEl.classList.remove("hidden");
      }

      if (data.orbit && typeof data.orbit === "object" && !vp.orbitDrag) {
        if (Array.isArray(data.orbit.target) && data.orbit.target.length === 3) {
          vp.orbit.target = [
            Number(data.orbit.target[0]) || 0,
            Number(data.orbit.target[1]) || 0,
            finiteNumberOr(data.orbit.target[2], 140),
          ];
        }
        if (Number.isFinite(Number(data.orbit.yaw_deg))) {
          vp.orbit.yaw_deg = Number(data.orbit.yaw_deg);
        }
        if (Number.isFinite(Number(data.orbit.pitch_deg))) {
          vp.orbit.pitch_deg = Number(data.orbit.pitch_deg);
        }
        if (Number.isFinite(Number(data.orbit.distance_cm))) {
          vp.orbit.distance_cm = Number(data.orbit.distance_cm);
        }
        renderDocked3dPreviewCanvas();
      }

      if (data.camera) {
        studio.ueLiveCamera = data.camera;
        scheduleRenderCanvas();
      }

      const emptyBanner = $("ue-live-vp-empty-level-banner");
      const actorCnt = typeof data.actor_count === "number" ? data.actor_count : -1;
      const worldLabel = data.world_name ? String(data.world_name) : "";
      if (emptyBanner) {
        if (actorCnt === 0) {
          emptyBanner.textContent =
            "当前 UE 关卡" +
            (worldLabel ? "「" + worldLabel + "」" : "") +
            "为空（0 物体）：点顶部「⚡ 生成到 UE5」立即在真引擎中建模。";
          emptyBanner.classList.remove("hidden");
        } else {
          emptyBanner.classList.add("hidden");
        }
      }

      const sizeText = (data.width || 0) + "×" + (data.height || 0);
      const msText = Math.round(Number(data.elapsed_ms || 0)) + " ms";
      const litTag = data.used_studio_light ? " · 补光" : "";
      const worldTag =
        worldLabel && actorCnt >= 0
          ? worldLabel + " (" + actorCnt + " 物体) · "
          : actorCnt >= 0
            ? actorCnt + " 物体 · "
            : "";
      const orbTxt =
        "Yaw " +
        Math.round(vp.orbit.yaw_deg) +
        "° · Pitch " +
        Math.round(vp.orbit.pitch_deg) +
        "°";
      updateLiveViewportStatusBar(worldTag + sizeText + " · " + msText + litTag + " | " + orbTxt, "connected");
    } catch (err) {
      if (mySeq === vp.frameSeq) {
        updateLiveViewportStatusBar(
          "UE5 视口离线，已保持 60fps 预览：" + (err && err.message ? err.message : String(err)),
          "error"
        );
      }
    } finally {
      vp.inFlight = false;
      if (busyPill) busyPill.classList.add("hidden");
      if (vp.pendingQuality && vp.open && !vp.orbitDrag) {
        const nextQ = vp.pendingQuality;
        const nextOpts = vp.pendingOpts || {};
        vp.pendingQuality = null;
        vp.pendingOpts = null;
        requestLiveViewportFrame(nextQ, nextOpts);
      }
    }
  }

  function scheduleLiveViewportHdRefine(delayMs, overrideOpts) {
    const vp = studio.liveVp;
    if (vp.hdRefineTimer) {
      window.clearTimeout(vp.hdRefineTimer);
      vp.hdRefineTimer = null;
    }
    vp.hdRefineTimer = window.setTimeout(function () {
      vp.hdRefineTimer = null;
      if (vp.open && !vp.orbitDrag) {
        requestLiveViewportFrame("hd", overrideOpts || {});
      }
    }, delayMs || 200);
  }

  function triggerLiveViewportAutoRefresh() {
    renderDocked3dPreviewCanvas();
    const vp = studio.liveVp;
    if (!vp.open || !vp.autoRefresh) return;
    scheduleLiveViewportHdRefine(260);
  }

  function setDocked3dVisible(visible) {
    const split = $("studio-stage-split");
    const toggleBtn = $("btn-toggle-3d-pane");
    studio.liveVp.open = Boolean(visible);
    if (!studio.liveVp.open) invalidateViewportRequests();
    if (split) {
      split.classList.toggle("is-3d-hidden", !studio.liveVp.open);
      if (!studio.liveVp.open) {
        split.classList.remove("is-3d-expanded");
        studio.liveVp.expanded = false;
      }
    }
    if (toggleBtn) {
      toggleBtn.classList.toggle("active", studio.liveVp.open);
      toggleBtn.setAttribute("aria-pressed", studio.liveVp.open ? "true" : "false");
    }
    invalidateCanvasRectCache();
    window.requestAnimationFrame(function () {
      invalidateCanvasRectCache();
      renderCanvas();
      if (studio.liveVp.open) {
        updateLiveViewportPresetButtons();
        renderDocked3dPreviewCanvas();
        requestLiveViewportFrame("hd");
      }
    });
  }

  function openLiveViewportWindow() {
    setDocked3dVisible(true);
  }

  function closeLiveViewportWindow() {
    setDocked3dVisible(false);
  }

  function bindLiveViewportWindowEvents() {
    const openBtn = $("btn-studio-live-viewport");
    const toggle3dBtn = $("btn-toggle-3d-pane");
    const topExecBtn = $("btn-top-sync-ue");
    const topSampleSel = $("top-sample-quick");
    const connOpenUe = $("btn-conn-open-ue");
    const connSplitUe = $("btn-conn-split-ue");
    const vpFocusBtn = $("btn-ue-vp-focus");
    const vpSyncBtn = $("btn-ue-vp-sync");
    const split = $("studio-stage-split");
    const splitter = $("studio-3d-splitter");
    const pane2d = $("studio-2d-pane");
    const pane3d = $("ue-live-viewport-modal");
    const stage = $("ue-live-vp-stage");
    const closeBtn = $("btn-ue-vp-close");
    const expandBtn = $("btn-ue-vp-expand");
    const refreshBtn = $("btn-ue-vp-refresh");
    const resetBtn = $("btn-ue-vp-reset");
    const lightChk = $("ue-vp-force-light-toggle");
    const autoChk = $("ue-vp-auto-refresh-toggle");

    if (topExecBtn) {
      topExecBtn.addEventListener("click", executeRecipeToUe);
    }
    if (topSampleSel) {
      topSampleSel.addEventListener("change", function () {
        const sid = topSampleSel.value;
        if (!sid) return;
        loadSampleSketch(sid);
        topSampleSel.value = "";
        if (studio.backendMode === "ue5_live") {
          renderDocked3dPreviewCanvas();
        }
      });
    }
    if (connOpenUe) {
      connOpenUe.addEventListener("click", function () {
        controlUeWindow("focus");
      });
    }
    if (connSplitUe) {
      connSplitUe.addEventListener("click", function () {
        controlUeWindow("split");
      });
    }
    if (vpFocusBtn) {
      vpFocusBtn.addEventListener("click", function () {
        focusUeCameraNow({ silent: false });
      });
    }
    if (vpSyncBtn) {
      vpSyncBtn.addEventListener("click", syncFromUE);
    }
    if (openBtn) {
      openBtn.addEventListener("click", function () {
        setDocked3dVisible(!studio.liveVp.open);
      });
    }
    if (toggle3dBtn) {
      toggle3dBtn.addEventListener("click", function () {
        setDocked3dVisible(!studio.liveVp.open);
      });
    }
    if (closeBtn) {
      closeBtn.addEventListener("click", closeLiveViewportWindow);
    }
    if (expandBtn && split) {
      expandBtn.addEventListener("click", function () {
        studio.liveVp.expanded = !studio.liveVp.expanded;
        split.classList.toggle("is-3d-expanded", studio.liveVp.expanded);
        expandBtn.textContent = studio.liveVp.expanded ? "还原" : "放大";
        expandBtn.setAttribute("aria-pressed", studio.liveVp.expanded ? "true" : "false");
        window.requestAnimationFrame(function () {
          invalidateCanvasRectCache();
          renderDocked3dPreviewCanvas();
          if (!isViewportFrameStale()) {
            requestLiveViewportFrame("hd");
          }
        });
      });
    }
    const dirtySyncBtn = $("btn-ue-vp-sync-now");
    if (dirtySyncBtn) {
      dirtySyncBtn.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
      });
      dirtySyncBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        executeRecipeToUe();
      });
    }
    if (refreshBtn) {
      refreshBtn.addEventListener("click", function () {
        requestLiveViewportFrame("hd", { forceFetch: true });
      });
    }
    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        invalidateViewportRequests();
        studio.liveVp.mode = "preset";
        studio.liveVp.preset = "iso_overview";
        studio.liveVp.orbit = { target: [0, 0, 140], yaw_deg: 43, pitch_deg: -24, distance_cm: 1450 };
        updateLiveViewportPresetButtons();
        renderDocked3dPreviewCanvas();
        requestLiveViewportFrame("hd", { mode: "preset", preset: "iso_overview" });
      });
    }
    if (lightChk) {
      lightChk.checked = Boolean(studio.liveVp.forceLight);
      lightChk.addEventListener("change", function () {
        studio.liveVp.forceLight = Boolean(lightChk.checked);
        requestLiveViewportFrame("hd", { forceFetch: true });
      });
    }
    if (autoChk) {
      autoChk.checked = Boolean(studio.liveVp.autoRefresh);
      autoChk.addEventListener("change", function () {
        studio.liveVp.autoRefresh = Boolean(autoChk.checked);
      });
    }

    document.querySelectorAll("[data-ue-vp-preset]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const preset = btn.getAttribute("data-ue-vp-preset") || "iso_overview";
        invalidateViewportRequests();
        studio.liveVp.mode = "preset";
        studio.liveVp.preset = preset;
        if (preset === "topdown_check") {
          studio.liveVp.orbit.pitch_deg = -86;
          studio.liveVp.orbit.yaw_deg = 0;
        } else if (preset === "entry_pov") {
          studio.liveVp.orbit.pitch_deg = -10;
          studio.liveVp.orbit.yaw_deg = 0;
        } else if (preset === "iso_overview") {
          studio.liveVp.orbit.pitch_deg = -26;
          studio.liveVp.orbit.yaw_deg = 43;
        }
        updateLiveViewportPresetButtons();
        renderDocked3dPreviewCanvas();
        requestLiveViewportFrame("hd", { mode: "preset", preset: preset });
      });
    });

    // 原生左右 2D/3D 拉帘子拖拽缩放
    if (splitter && split && pane2d && pane3d) {
      let splitDrag = null;
      splitter.addEventListener("pointerdown", function (ev) {
        if (ev.button !== 0) return;
        ev.preventDefault();
        splitDrag = { startX: ev.clientX, totalW: split.getBoundingClientRect().width, orig3dW: pane3d.getBoundingClientRect().width };
        try { splitter.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
      });
      splitter.addEventListener("pointermove", function (ev) {
        if (!splitDrag || splitDrag.totalW < 200) return;
        const delta = splitDrag.startX - ev.clientX;
        const next3dPct = Math.max(24, Math.min(72, ((splitDrag.orig3dW + delta) / splitDrag.totalW) * 100));
        pane3d.style.flex = "0 0 " + next3dPct.toFixed(1) + "%";
        invalidateCanvasRectCache();
        renderCanvas();
      });
      const endSplit = function () {
        splitDrag = null;
      };
      splitter.addEventListener("pointerup", endSplit);
      splitter.addEventListener("pointercancel", endSplit);
      splitter.addEventListener("dblclick", function () {
        pane3d.style.flex = "0 0 44%";
        invalidateCanvasRectCache();
        renderCanvas();
      });
    }

    // 底部 6 枚 Figma 级悬浮胶囊工具栏与楼层胶囊事件
    document.querySelectorAll("[data-dock-group]").forEach(function (btn) {
      btn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        const g = btn.getAttribute("data-dock-group") || "select";
        const defaultTool = btn.getAttribute("data-dock-tool") || "select";
        if (DOCK_GROUP_ITEMS[g]) {
          const curTool = studio.dockGroupSelection[g] || defaultTool;
          const wasSameGroup = resolveDockGroupForTool(studio.activeTool) === g;
          setActiveTool(curTool);
          if (wasSameGroup && studio.dockOpenGroup === g) {
            closeDockSubpop();
          } else {
            openDockSubpop(g);
          }
        } else {
          closeDockSubpop();
          setActiveTool(defaultTool);
        }
      });
    });
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      document.addEventListener("pointerdown", function (ev) {
        const dock = $("studio-dock-toolbar");
        const flBar = $("studio-floor-bar");
        const flFab = $("btn-studio-floor-fab");
        let dismissedAny = false;
        if (studio.dockOpenGroup && dock && !dock.contains(ev.target)) {
          closeDockSubpop();
          dismissedAny = true;
        }
        if (
          flBar &&
          flBar.classList.contains("is-popover-open") &&
          !flBar.contains(ev.target) &&
          ev.target !== flFab &&
          !(flFab && flFab.contains(ev.target))
        ) {
          closeFloorPopover();
          dismissedAny = true;
        }
        // 若本次点击仅用于收起浮层且落在了 2D 画布上，阻断穿透防止误落点或误选墙体
        if (dismissedAny && ev.target === $("studio-canvas")) {
          ev.stopPropagation();
        }
      }, true);
    }

    const dockUndo = $("btn-dock-undo");
    if (dockUndo) dockUndo.addEventListener("click", performUndo);
    const dockFit = $("btn-dock-fit");
    if (dockFit) {
      dockFit.addEventListener("click", function () {
        fitViewportToSketch();
        renderCanvas();
      });
    }
    const dockClear = $("btn-dock-clear");
    if (dockClear) {
      const resetClearArm = function () {
        if (studio.clearArmedTimer) {
          window.clearTimeout(studio.clearArmedTimer);
          studio.clearArmedTimer = null;
        }
        dockClear.classList.remove("is-armed");
        dockClear.textContent = "⌫";
      };
      dockClear.addEventListener("click", function (ev) {
        ev.stopPropagation();
        if (!hasSketchContent()) {
          notify("画布当前已为空。", "info");
          return;
        }
        if (!dockClear.classList.contains("is-armed")) {
          dockClear.classList.add("is-armed");
          dockClear.textContent = "确认?";
          studio.clearArmedTimer = window.setTimeout(resetClearArm, 3200);
          return;
        }
        resetClearArm();
        const oldClear = $("btn-studio-clear-all");
        if (oldClear) oldClear.click();
      });
    }
    const floorFab = $("btn-studio-floor-fab");
    if (floorFab) {
      floorFab.addEventListener("click", function (ev) {
        ev.stopPropagation();
        const flBar = $("studio-floor-bar");
        if (flBar) {
          const opening = !flBar.classList.contains("is-popover-open");
          if (opening) draftSession?.close();
          closeDockSubpop();
          const br = bridge();
          if (opening && br && typeof br.closeGlobalPopovers === "function") {
            br.closeGlobalPopovers();
          }
          flBar.classList.toggle("is-popover-open", opening);
          floorFab.setAttribute("aria-expanded", opening ? "true" : "false");
        }
      });
    }

    // 全局键盘守卫（支持无焦点依赖的 Ctrl+Z/Ctrl+Y/Delete 以及 Figma 单键 V/W/R/P/M/T/E/F，严格排除弹窗/输入法/折线中）
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      document.addEventListener("keydown", function (ev) {
        if (ev.defaultPrevented || ev.isComposing || ev.keyCode === 229) return;
        const ws = $("view-workspace");
        if (!ws || !ws.classList.contains("active")) return;
        if (typeof document.querySelector === "function" && document.querySelector(".modal:not(.hidden)")) return;
        const targetEl = ev.target;
        const isEditingText =
          targetEl &&
          typeof targetEl.closest === "function" &&
          Boolean(targetEl.closest('input, textarea, select, [contenteditable="true"], [contenteditable=""]'));
        if (isEditingText) return;

        const lowKey = String(ev.key || "").toLowerCase();
        if ((ev.ctrlKey || ev.metaKey) && !ev.altKey) {
          if (lowKey === "s" && !ev.shiftKey && draftSession) {
            ev.preventDefault();
            if (!studio.interaction && !ev.repeat) $("btn-draft-save").click();
            return;
          }
          if (lowKey === "z") {
            ev.preventDefault();
            if (ev.shiftKey) performRedo();
            else performUndo();
            return;
          }
          if (lowKey === "y") {
            ev.preventDefault();
            performRedo();
            return;
          }
          return;
        }
        if (ev.altKey) return;
        if (studio.pendingLabelWorld !== null) return;

        if (ev.key === "Delete" || ev.key === "Backspace") {
          if (studio.selectedItem) {
            ev.preventDefault();
            deleteSketchEntity(studio.selectedItem.group, studio.selectedItem.id);
          }
          return;
        }

        if (studio.interaction && studio.interaction.type === "draw_poly_click") {
          // 折线点选绘制期间禁止单键误切销毁顶点
          return;
        }

        if (lowKey === "v") {
          closeDockSubpop();
          setActiveTool("select");
        } else if (lowKey === "w") {
          setActiveTool(studio.dockGroupSelection.arch || "wall");
        } else if (lowKey === "r") {
          setActiveTool(studio.dockGroupSelection.object || "custom");
        } else if (lowKey === "p") {
          closeDockSubpop();
          setActiveTool("stroke");
        } else if (lowKey === "m") {
          setActiveTool(studio.dockGroupSelection.marker || "light");
        } else if (lowKey === "t") {
          setActiveTool(studio.dockGroupSelection.annotate || "zone");
        } else if (lowKey === "e") {
          closeDockSubpop();
          setActiveTool("erase");
        } else if (lowKey === "f") {
          ev.preventDefault();
          focusUeCameraNow({ silent: false });
        }
      });
    }

    // 镜头移动时用本地预览，松手后按帧状态刷新，局部直出仍禁止自动合并。
    if (stage) {
      stage.addEventListener("contextmenu", function (ev) {
        ev.preventDefault();
      });
      stage.addEventListener("pointerdown", function (ev) {
        if (ev.button !== 0 && ev.button !== 2) return;
        // 点击舞台内覆盖层按钮（如待同步横幅中的「⚡ 同步到 UE5」）时严禁被 3D 拖转接管吞掉 click
        if (ev.target && typeof ev.target.closest === "function" && ev.target.closest("button, a, input, select, #ue-live-vp-dirty-banner")) {
          return;
        }
        ev.preventDefault();
        invalidateViewportRequests();
        const isPan = ev.button === 2 || ev.shiftKey;
        beginOrbit();
        updateLiveViewportPresetButtons();
        // 拖动瞬间隐去静态图片，立即展现 60fps 丝滑本地 3D 预览
        const imgEl = $("ue-live-vp-img");
        if (imgEl) imgEl.classList.add("hidden");
        studio.liveVp.orbitDrag = {
          mode: isPan ? "pan" : "rotate",
          startX: ev.clientX,
          startY: ev.clientY,
          origYaw: studio.liveVp.orbit.yaw_deg,
          origPitch: studio.liveVp.orbit.pitch_deg,
          origTarget: studio.liveVp.orbit.target.slice(0, 3),
        };
        stage.classList.add("is-dragging");
        renderDocked3dPreviewCanvas();
        try { stage.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
      });
      stage.addEventListener("pointermove", function (ev) {
        const od = studio.liveVp.orbitDrag;
        if (!od) return;
        const dx = ev.clientX - od.startX;
        const dy = ev.clientY - od.startY;
        if (od.mode === "rotate") {
          studio.liveVp.orbit.yaw_deg = od.origYaw + dx * 0.45;
          studio.liveVp.orbit.pitch_deg = Math.max(-85, Math.min(60, od.origPitch - dy * 0.36));
        } else {
          const yawRad = (studio.liveVp.orbit.yaw_deg * Math.PI) / 180;
          const panScale = Math.max(0.8, studio.liveVp.orbit.distance_cm * 0.0018);
          const rightX = -Math.sin(yawRad);
          const rightY = Math.cos(yawRad);
          // 沿相机的屏幕上方向平移，顶视时纵向拖拽也能在地面移动。
          const pitchRad = (studio.liveVp.orbit.pitch_deg * Math.PI) / 180;
          const ground = -dy * Math.sin(pitchRad);
          studio.liveVp.orbit.target[0] = od.origTarget[0] + panScale * (ground * Math.cos(yawRad) - dx * rightX);
          studio.liveVp.orbit.target[1] = od.origTarget[1] + panScale * (ground * Math.sin(yawRad) - dx * rightY);
          studio.liveVp.orbit.target[2] = od.origTarget[2] + dy * panScale * Math.cos(pitchRad);
        }
        renderDocked3dPreviewCanvas();
        const modeTxt = od.mode === "pan" ? "60fps 平移中" : "60fps 旋转中";
        updateLiveViewportStatusBar(
          modeTxt +
            " · Yaw " +
            Math.round(studio.liveVp.orbit.yaw_deg) +
            "° · Pitch " +
            Math.round(studio.liveVp.orbit.pitch_deg) +
            (isViewportFrameStale() || !studio.rcOnline || studio.backendMode !== "ue5_live"
              ? "°（本地实时预览）" : "°（松手刷新 UE5 实景）"),
          "connected"
        );
      });
      const settleOrbit = function (delay) {
        const live = !isViewportFrameStale() && studio.backendMode === "ue5_live" && studio.rcOnline;
        updateLiveViewportStatusBar(live ? "正在刷新 UE5 实景…" : "本地 3D 预览", "connected");
        if (live) scheduleLiveViewportHdRefine(delay);
      };
      const finishOrbitDrag = function () {
        if (!studio.liveVp.orbitDrag) return;
        studio.liveVp.orbitDrag = null;
        stage.classList.remove("is-dragging");
        settleOrbit(180);
      };
      stage.addEventListener("pointerup", finishOrbitDrag);
      stage.addEventListener("pointercancel", finishOrbitDrag);

      stage.addEventListener(
        "wheel",
        function (ev) {
          ev.preventDefault();
          invalidateViewportRequests();
          beginOrbit();
          updateLiveViewportPresetButtons();
          const imgEl = $("ue-live-vp-img");
          if (imgEl) imgEl.classList.add("hidden");
          const factor = ev.deltaY > 0 ? 1.14 : 0.87;
          studio.liveVp.orbit.distance_cm = Math.max(
            160,
            Math.min(12000, studio.liveVp.orbit.distance_cm * factor)
          );
          renderDocked3dPreviewCanvas();
          settleOrbit(220);
        },
        { passive: false }
      );
    }

    syncDockToolbarState();
  }

  async function syncFromUE() {
    if (studio.syncLoading || studio.syncApplying) return;
    if (studio.sketch && studio.sketch.mode === "elevation_xz") {
      notify("UE5 双向同步仅支持俯视 XY 关卡平面模式，请先切换至「俯视 XY · 关卡白盒」后再同步。", "info");
      return;
    }
    const scope = syncScope();
    studio.syncLoading = true;
    studio.lastSyncPayload = null;
    renderSyncDiffPanel();
    const btn = $("btn-studio-sync-ue");
    const origText = btn ? btn.textContent : "从 UE 同步";
    if (btn) {
      btn.disabled = true;
      btn.textContent = "同步扫描中...";
    }
    try {
      const params = getActiveParams();
      const prefix = String(params.prefix || "Arena");
      const res = await apiJson("/api/workbench/studio/sync-from-ue", {
        method: "POST",
        body: {
          prefix: prefix,
          include_untagged: Boolean(studio.syncIncludeUntagged),
          current_sketch: studio.sketch,
          origin_cm: studio.sketch.origin_cm || [0, 0, 0],
        },
      });
      if (!res.ok || !res.data || !res.data.ok) {
        notify("UE 场景同步失败：" + ((res.data && res.data.error) || "无法连接或读取场景"), "error");
        return;
      }
      if (scope !== syncScope() || studio.interaction || studio.executing || res.data.truncated) {
        notify("场景回读不完整或画板已变化，请重新回读。", "info");
        return;
      }
      studio.lastSyncPayload = Object.assign({}, res.data, { scope: scope });
      studio.syncSelectedIds = {};
      const diff = res.data.diff || {};
      []
        .concat(diff.modified || [])
        .concat(diff.added || [])
        .concat(diff.removed || [])
        .forEach(function (item) {
          studio.syncSelectedIds[item.id] = true;
        });
      renderSyncDiffPanel();
      notify("双向同步扫描完成：" + (diff.summary || "就绪"), "success");
    } finally {
      studio.syncLoading = false;
      if (btn) {
        btn.disabled = false;
        btn.textContent = origText || "从 UE 同步";
      }
    }
  }

  function bindStaticControls() {
    const recipeSel = $("studio-recipe-select");
    if (recipeSel) {
      recipeSel.addEventListener("change", function () {
        selectRecipe(recipeSel.value);
      });
    }

    const presetSel = $("studio-preset-select");
    if (presetSel) {
      presetSel.addEventListener("change", function () {
        applyPresetById(presetSel.value);
      });
    }

    const savePresetBtn = $("btn-studio-preset-save");
    if (savePresetBtn) {
      savePresetBtn.addEventListener("click", function () {
        if (studio.activePresetId) {
          const cur = studio.presets.find(function (p) {
            return p.id === studio.activePresetId;
          });
          if (cur) {
            persistPreset(cur.name, cur.id);
            return;
          }
        }
        const rec = getRecipeDef(studio.recipeId);
        openPresetNameInlineForm(rec ? rec.title + " 预设" : "工坊预设", "");
      });
    }

    const saveAsBtn = $("btn-studio-preset-save-as");
    if (saveAsBtn) {
      saveAsBtn.addEventListener("click", function () {
        const rec = getRecipeDef(studio.recipeId);
        openPresetNameInlineForm((rec ? rec.title : "工坊") + "_自定义", "");
      });
    }

    const delPresetBtn = $("btn-studio-preset-delete");
    if (delPresetBtn) {
      delPresetBtn.addEventListener("click", function () {
        if (!studio.activePresetId) {
          notify("请先在预设下拉框中选择要删除的预设。", "info");
          return;
        }
        const cur = studio.presets.find(function (p) {
          return p.id === studio.activePresetId;
        });
        if (cur) {
          openPresetDeleteInlineBar(cur);
        }
      });
    }

    document.querySelectorAll("[data-studio-mode]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        switchSketchMode(btn.dataset.studioMode);
      });
    });

    const sampleSel = $("studio-sample-select");
    if (sampleSel) {
      sampleSel.addEventListener("change", function () {
        const sid = sampleSel.value;
        if (sid) {
          loadSampleSketch(sid);
          sampleSel.value = "";
        }
      });
    }

    const intentInp = $("studio-intent-input");
    if (intentInp) {
      intentInp.addEventListener("input", function () {
        studio.intentText = intentInp.value || "";
        scheduleCompile();
      });
    }

    const addBlkBtn = $("btn-studio-block-add");
    if (addBlkBtn) addBlkBtn.addEventListener("click", toggleAddBlockForm);

    const resetBlkBtn = $("btn-studio-block-reset");
    if (resetBlkBtn) resetBlkBtn.addEventListener("click", toggleResetBlocksConfirm);

    // 画板工具按钮
    document.querySelectorAll("[data-studio-tool]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        setActiveTool(btn.dataset.studioTool);
      });
    });

    const roleSel = $("studio-stroke-role");
    if (roleSel) {
      roleSel.addEventListener("change", function () {
        studio.strokeRole = roleSel.value || "silhouette";
        setActiveTool("stroke");
      });
    }

    document.querySelectorAll("[data-stroke-color]").forEach(function (sw) {
      sw.addEventListener("click", function () {
        studio.strokeColor = sw.dataset.strokeColor || "#22d3ee";
        document.querySelectorAll("[data-stroke-color]").forEach(function (other) {
          other.classList.toggle("active", other === sw);
        });
        setActiveTool("stroke");
      });
    });

    const snapChk = $("studio-snap-toggle");
    if (snapChk) {
      snapChk.addEventListener("change", function () {
        studio.snapEnabled = Boolean(snapChk.checked);
      });
    }

    const gridSel = $("studio-grid-select");
    if (gridSel) {
      gridSel.addEventListener("change", function () {
        const g = parseInt(gridSel.value, 10);
        if (g === 50 || g === 100 || g === 200) {
          pushUndoSnapshot();
          studio.sketch.grid_cm = g;
          markSketchChanged(false);
        }
      });
    }

    const undoBtn = $("btn-studio-undo");
    if (undoBtn) undoBtn.addEventListener("click", performUndo);
    const redoBtn = $("btn-studio-redo");
    if (redoBtn) redoBtn.addEventListener("click", performRedo);

    const clearStrokesBtn = $("btn-studio-clear-strokes");
    if (clearStrokesBtn) {
      clearStrokesBtn.addEventListener("click", function () {
        const isMultiXy = studio.sketch.mode === "topdown_xy" && getSortedFloors(studio.sketch).length >= 2;
        const activeFl = getActiveFloor(studio.sketch);
        const fb = getFallbackFloorId(studio.sketch);
        if (isMultiXy) {
          const flCnt = getFloorEntityCounts(studio.sketch, activeFl.id);
          if (flCnt.strokes === 0 && flCnt.zones === 0 && flCnt.labels === 0) return;
          pushUndoSnapshot();
          studio.sketch.strokes = studio.sketch.strokes.filter(function (s) {
            return !belongsToFloor(s, activeFl.id, fb);
          });
          studio.sketch.zones = studio.sketch.zones.filter(function (z) {
            return !belongsToFloor(z, activeFl.id, fb);
          });
          studio.sketch.labels = studio.sketch.labels.filter(function (lb) {
            return !belongsToFloor(lb, activeFl.id, fb);
          });
        } else {
          if (
            studio.sketch.strokes.length === 0 &&
            studio.sketch.zones.length === 0 &&
            studio.sketch.labels.length === 0
          ) {
            return;
          }
          pushUndoSnapshot();
          studio.sketch.strokes = [];
          studio.sketch.zones = [];
          studio.sketch.labels = [];
        }
        if (studio.selectedItem && studio.selectedItem.group !== "primitive") {
          studio.selectedItem = null;
          renderSelectionBar();
        }
        markSketchChanged(false);
        notify(
          isMultiXy
            ? "已清空当前层 (" + activeFl.id + ") 的自由造型层（其他楼层已保留）。"
            : "已清空自由造型层（可用撤销恢复）。",
          "info"
        );
      });
    }

    const clearAllBtn = $("btn-studio-clear-all");
    if (clearAllBtn) {
      clearAllBtn.addEventListener("click", function () {
        const isMultiXy = studio.sketch.mode === "topdown_xy" && getSortedFloors(studio.sketch).length >= 2;
        const activeFl = getActiveFloor(studio.sketch);
        const fb = getFallbackFloorId(studio.sketch);
        if (isMultiXy) {
          if (getFloorEntityCounts(studio.sketch, activeFl.id).total === 0) return;
          pushUndoSnapshot();
          studio.sketch.primitives = studio.sketch.primitives.filter(function (p) {
            return !belongsToFloor(p, activeFl.id, fb);
          });
          studio.sketch.strokes = studio.sketch.strokes.filter(function (s) {
            return !belongsToFloor(s, activeFl.id, fb);
          });
          studio.sketch.zones = studio.sketch.zones.filter(function (z) {
            return !belongsToFloor(z, activeFl.id, fb);
          });
          studio.sketch.labels = studio.sketch.labels.filter(function (lb) {
            return !belongsToFloor(lb, activeFl.id, fb);
          });
        } else {
          if (!hasSketchContent()) return;
          pushUndoSnapshot();
          studio.sketch.primitives = [];
          studio.sketch.strokes = [];
          studio.sketch.zones = [];
          studio.sketch.labels = [];
        }
        cancelPendingAutoExec();
        closeInlineLabelEditor();
        studio.selectedItem = null;
        renderSelectionBar();
        markSketchChanged(false);
        const token = bindUndoToken();
        notify(
          isMultiXy
            ? "已清空当前层 (" + activeFl.id + ") 内容，其他楼层已保留。"
            : "已清空画布内容。",
          "info",
          {
            label: "立即撤销 Ctrl+Z",
            onClick: function () {
              undoIfCurrent(token);
            },
          }
        );
      });
    }

    // 多楼层管理条事件
    const addFloorBtn = $("btn-studio-floor-add");
    if (addFloorBtn) addFloorBtn.addEventListener("click", function () { addFloor(false); });
    const addBasementBtn = $("btn-studio-floor-add-b");
    if (addBasementBtn) addBasementBtn.addEventListener("click", function () { addFloor(true); });
    const delFloorBtn = $("btn-studio-floor-del");
    if (delFloorBtn) delFloorBtn.addEventListener("click", requestDeleteActiveFloor);
    const copyLowerBtn = $("btn-studio-copy-lower");
    if (copyLowerBtn) copyLowerBtn.addEventListener("click", copyLowerFloorStructure);

    const floorHeightInp = $("studio-floor-height");
    if (floorHeightInp) {
      floorHeightInp.addEventListener("change", function () {
        const v = parseFloat(floorHeightInp.value);
        const active = getActiveFloor(studio.sketch);
        if (!Number.isFinite(v) || v < 10 || v > 5000) {
          floorHeightInp.value = String(Math.round(active.height_cm));
          notify("层高须在 10–5000 cm 之间。", "error");
          return;
        }
        const cleanH = Math.round(v * 10) / 10;
        if (Math.abs(cleanH - active.height_cm) < 1e-3) return;
        pushUndoSnapshot();
        active.height_cm = cleanH;
        recomputeStackedElevations(studio.sketch, active.id);
        if (studio.sketch.floors.length === 1 && studio.recipeId === "sketch_blockout") {
          getActiveParams().default_wall_height_cm = Math.max(100, Math.min(1200, cleanH));
          renderSlidersPanel();
        }
        markSketchChanged(false);
      });
    }

    const floorElevInp = $("studio-floor-elev");
    if (floorElevInp) {
      floorElevInp.addEventListener("change", function () {
        const v = parseFloat(floorElevInp.value);
        const active = getActiveFloor(studio.sketch);
        if (!Number.isFinite(v) || v < -20000 || v > 20000) {
          floorElevInp.value = String(Math.round(active.elevation_cm));
          notify("标高须在 -20000 到 20000 cm 之间。", "error");
          return;
        }
        const cleanE = Math.round(v * 10) / 10;
        if (Math.abs(cleanE - active.elevation_cm) < 1e-3) return;
        pushUndoSnapshot();
        active.elevation_cm = cleanE;
        recomputeStackedElevations(studio.sketch, active.id);
        normalizeClientSketch(studio.sketch);
        markSketchChanged(false);
      });
    }

    const autoStackChk = $("studio-floor-autostack");
    if (autoStackChk) {
      autoStackChk.addEventListener("change", function () {
        pushUndoSnapshot();
        studio.sketch.auto_stack_floors = Boolean(autoStackChk.checked);
        if (studio.sketch.auto_stack_floors) {
          const sorted = getSortedFloors(studio.sketch);
          recomputeStackedElevations(studio.sketch, sorted[0].id);
        }
        markSketchChanged(false);
      });
    }

    const slabChk = $("studio-floor-slab");
    if (slabChk) {
      slabChk.addEventListener("change", function () {
        pushUndoSnapshot();
        getActiveFloor(studio.sketch).has_slab = Boolean(slabChk.checked);
        markSketchChanged(false);
      });
    }

    const onionChk = $("studio-onion-toggle");
    if (onionChk) {
      onionChk.addEventListener("change", function () {
        studio.onionSkinEnabled = Boolean(onionChk.checked);
        renderCanvas();
      });
    }

    // 自由造型与语义标签上下文条事件（服务掩体与自定义元素）
    document.querySelectorAll("[data-shape-draw]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        cancelPendingPolyClick();
        studio.shapeDrawMode = btn.dataset.shapeDraw || "freehand";
        renderCustomBar();
      });
    });

    const customNameInp = $("studio-custom-name-input");
    if (customNameInp) {
      customNameInp.addEventListener("input", function () {
        const cleaned = cleanSingleLine(customNameInp.value, 64);
        if (studio.activeTool === "cover") {
          studio.coverName = cleaned;
        } else {
          studio.customName = cleaned;
        }
      });
      customNameInp.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter") {
          ev.preventDefault();
          const clean = cleanSingleLine(customNameInp.value, 64);
          if (clean) {
            if (studio.activeTool === "cover") {
              studio.coverName = clean;
            } else {
              studio.customName = clean;
              rememberCustomName(clean);
            }
            const cv = $("studio-canvas");
            if (cv) cv.focus();
            notify("已就绪语义标签「" + clean + "」，直接在画板自由绘制即可。", "info");
          }
        }
      });
    }

    const shapeHeightInp = $("studio-shape-height-input");
    if (shapeHeightInp) {
      shapeHeightInp.addEventListener("change", function () {
        const v = parseFloat(shapeHeightInp.value);
        if (Number.isFinite(v) && v >= 10) {
          studio.drawHeightCm = Math.min(2000, v);
          shapeHeightInp.value = String(studio.drawHeightCm);
        }
      });
    }

    const shapeThickInp = $("studio-shape-thick-input");
    if (shapeThickInp) {
      shapeThickInp.addEventListener("change", function () {
        const v = parseFloat(shapeThickInp.value);
        if (Number.isFinite(v) && v >= 10) {
          studio.drawThicknessCm = Math.min(400, v);
          shapeThickInp.value = String(studio.drawThicknessCm);
        }
      });
    }

    const customColInp = $("studio-custom-color-input");
    if (customColInp) {
      customColInp.addEventListener("input", function () {
        if (studio.activeTool === "cover") {
          studio.coverColor = sanitizeHexColor(customColInp.value, "#10b981");
        } else {
          studio.customColor = sanitizeHexColor(customColInp.value, "#f59e0b");
        }
      });
    }

    const saveTagBtn = $("btn-studio-save-tag");
    if (saveTagBtn) {
      saveTagBtn.addEventListener("click", function () {
        saveCurrentCustomTag();
      });
    }

    const strokeLabelInp = $("studio-stroke-label-input");
    if (strokeLabelInp) {
      strokeLabelInp.addEventListener("input", function () {
        studio.strokeLabel = cleanSingleLine(strokeLabelInp.value, 64);
      });
    }

    const strokeHeightInp = $("studio-stroke-height-input");
    if (strokeHeightInp) {
      strokeHeightInp.addEventListener("change", function () {
        const v = parseFloat(strokeHeightInp.value);
        studio.strokeHeightCm = Number.isFinite(v) && v >= 10 ? Math.min(2000, v) : null;
      });
    }

    // 右栏快捷楼层直出范围与自定义占位块开关（与左栏配方参数双向同步）
    const scopeSel = $("studio-floor-scope-select");
    if (scopeSel) {
      scopeSel.addEventListener("change", function () {
        if (studio.recipeId !== "sketch_blockout") return;
        getActiveParams().floor_scope = scopeSel.value === "active" ? "active" : "all";
        renderSlidersPanel();
        updateExecuteMeta();
        scheduleCompile();
      });
    }

    const phToggle = $("studio-custom-placeholder-toggle");
    if (phToggle) {
      phToggle.addEventListener("change", function () {
        if (studio.recipeId !== "sketch_blockout") return;
        getActiveParams().spawn_custom_placeholders = Boolean(phToggle.checked);
        renderSlidersPanel();
        scheduleCompile();
      });
    }

    const smartToggle = $("studio-smart-custom-toggle");
    if (smartToggle) {
      smartToggle.addEventListener("change", function () {
        if (studio.recipeId !== "sketch_blockout") return;
        getActiveParams().smart_custom_geometry = Boolean(smartToggle.checked);
        renderSlidersPanel();
        scheduleCompile();
      });
    }
    const gsSlabToggle = $("studio-gs-slab-toggle");
    if (gsSlabToggle) {
      gsSlabToggle.addEventListener("change", function () {
        if (studio.recipeId !== "sketch_blockout") return;
        getActiveParams().use_geometry_script_slabs = Boolean(gsSlabToggle.checked);
        renderSlidersPanel();
        scheduleCompile();
      });
    }
    const gsWallToggle = $("studio-gs-wall-toggle");
    if (gsWallToggle) {
      gsWallToggle.addEventListener("change", function () {
        if (studio.recipeId !== "sketch_blockout") return;
        getActiveParams().use_geometry_script_walls = Boolean(gsWallToggle.checked);
        renderSlidersPanel();
        renderCanvas();
        scheduleCompile();
      });
    }
    const curvedWallToggle = $("studio-curved-wall-toggle");
    if (curvedWallToggle) {
      curvedWallToggle.addEventListener("change", function () {
        if (studio.recipeId !== "sketch_blockout") return;
        getActiveParams().extrude_curved_walls = Boolean(curvedWallToggle.checked);
        renderSlidersPanel();
        renderCanvas();
        scheduleCompile();
      });
    }
    const semColorToggle = $("studio-semantic-color-toggle");
    if (semColorToggle) {
      semColorToggle.addEventListener("change", function () {
        if (studio.recipeId !== "sketch_blockout") return;
        getActiveParams().semantic_blockout_colors = Boolean(semColorToggle.checked);
        studio.view3d.semanticColors = Boolean(semColorToggle.checked);
        const hudSem = $("studio-3d-semantic-toggle");
        if (hudSem) hudSem.checked = studio.view3d.semanticColors;
        renderSlidersPanel();
        renderCanvas();
        scheduleCompile();
      });
    }

    // 3D 离线预览 HUD 控件
    const floorFilter3d = $("studio-3d-floor-filter");
    if (floorFilter3d) {
      floorFilter3d.addEventListener("change", function () {
        studio.view3d.floorFilter = floorFilter3d.value || "all";
        renderCanvas();
      });
    }
    const semToggle3d = $("studio-3d-semantic-toggle");
    if (semToggle3d) {
      semToggle3d.addEventListener("change", function () {
        studio.view3d.semanticColors = Boolean(semToggle3d.checked);
        renderCanvas();
      });
    }
    const reset3dBtn = $("btn-studio-3d-reset");
    if (reset3dBtn) {
      reset3dBtn.addEventListener("click", function () {
        studio.view3d.yawDeg = 38;
        studio.view3d.pitchDeg = 28;
        studio.view3d.zoom = 1.0;
        studio.view3d.panX = 0;
        studio.view3d.panY = 0;
        renderCanvas();
      });
    }

    // UE5 窗口联动、镜头自动聚焦与实时回传控制
    const openUeBtn = $("btn-studio-open-ue");
    if (openUeBtn) {
      openUeBtn.addEventListener("click", function () {
        controlUeWindow("focus");
      });
    }
    const splitUeBtn = $("btn-studio-split-ue");
    if (splitUeBtn) {
      splitUeBtn.addEventListener("click", function () {
        controlUeWindow("split");
      });
    }
    const focusUeBtn = $("btn-studio-focus-ue");
    if (focusUeBtn) {
      focusUeBtn.addEventListener("click", function () {
        focusUeCameraNow({ silent: false });
      });
    }
    const liveSyncChk = $("studio-live-sync-toggle");
    if (liveSyncChk) {
      liveSyncChk.addEventListener("change", function () {
        if (liveSyncChk.checked) {
          startUeLiveSyncLoop();
          notify("已开启 UE5 实时回传（每 1.8 秒零步数预算只读同步，拖拽与 PIE 期间自动避让）。", "info");
        } else {
          stopUeLiveSyncLoop();
          studio.ueSelectedPids = [];
          scheduleRenderCanvas();
          notify("已关闭 UE5 实时回传。", "info");
        }
      });
    }
    const camFollowChk = $("studio-camera-follow-toggle");
    if (camFollowChk) {
      camFollowChk.addEventListener("change", function () {
        studio.cameraFollowEnabled = Boolean(camFollowChk.checked);
        notify(
          studio.cameraFollowEnabled
            ? "已开启「跟随镜头」：在画板点选图元或直出白盒时，UE5 视口镜头将自动飞向目标。"
            : "已关闭「跟随镜头」。",
          "info"
        );
      });
    }

    // UE5 双向同步控件与内联 Diff 审查面板
    const syncUntaggedChk = $("studio-sync-untagged-toggle");
    if (syncUntaggedChk) {
      syncUntaggedChk.addEventListener("change", function () {
        studio.syncIncludeUntagged = Boolean(syncUntaggedChk.checked);
        resetSyncScope();
      });
    }
    const syncUeBtn = $("btn-studio-sync-ue");
    if (syncUeBtn) {
      syncUeBtn.addEventListener("click", syncFromUE);
    }

    // 网页内嵌 UE5 实机 3D 视口浮窗事件绑定
    bindLiveViewportWindowEvents();

    // 视口自动截图与双图 AI 视觉自检事件
    const angleSel = $("studio-capture-angle");
    if (angleSel) {
      angleSel.addEventListener("change", function () {
        studio.captureAngle = angleSel.value || "iso_overview";
      });
    }
    const autoCapChk = $("studio-auto-capture-toggle");
    if (autoCapChk) {
      autoCapChk.addEventListener("change", function () {
        studio.autoCaptureAfterExec = Boolean(autoCapChk.checked);
      });
    }
    const capBtn = $("btn-studio-capture-viewport");
    if (capBtn) {
      capBtn.addEventListener("click", function () {
        captureViewportNow(false);
      });
    }
    const vpThumb = $("studio-viewport-thumb");
    if (vpThumb) {
      vpThumb.addEventListener("click", function () {
        const cap = studio.lastViewportCapture;
        const br = bridge();
        if (cap && cap.url && br && typeof br.openLightbox === "function") {
          br.openLightbox(cap.url, cap.label || "UE5 视口截图");
        }
      });
    }
    const reviewBtn = $("btn-studio-visual-review");
    if (reviewBtn) {
      reviewBtn.addEventListener("click", sendDualImageVisualReview);
    }
    const orbitFramesSel = $("studio-orbit-frames");
    if (orbitFramesSel) {
      orbitFramesSel.addEventListener("change", function () {
        studio.orbitSpec = String(orbitFramesSel.value || "8:turntable_360");
      });
    }
    const orbitBtn = $("btn-studio-capture-orbit");
    if (orbitBtn) {
      orbitBtn.addEventListener("click", function () {
        captureOrbitNow(false);
      });
    }
    const orbitThumb = $("studio-orbit-thumb");
    if (orbitThumb) {
      orbitThumb.addEventListener("click", function () {
        const res = studio.lastOrbitResult;
        const br = bridge();
        if (!res || !br || typeof br.openLightbox !== "function") return;
        if (res.gif && res.gif.url) {
          br.openLightbox(res.gif.url, res.gif.label || "360° 环拍动画 GIF");
        } else if (res.quad_sketch && res.quad_sketch.url) {
          br.openLightbox(res.quad_sketch.url, res.quad_sketch.label || "2×2 四视图巡检 PNG");
        }
      });
    }
    const orbitQuadBtn = $("btn-studio-view-orbit-quad");
    if (orbitQuadBtn) {
      orbitQuadBtn.addEventListener("click", function () {
        const res = studio.lastOrbitResult;
        const br = bridge();
        if (res && res.quad_sketch && res.quad_sketch.url && br && typeof br.openLightbox === "function") {
          br.openLightbox(res.quad_sketch.url, res.quad_sketch.label || "2×2 四视图巡检 PNG");
        }
      });
    }
    const orbitReviewBtn = $("btn-studio-orbit-review");
    if (orbitReviewBtn) {
      orbitReviewBtn.addEventListener("click", sendOrbitQuadVisualReview);
    }

    const fitBtn = $("btn-studio-fit");
    if (fitBtn) {
      fitBtn.addEventListener("click", function () {
        if (studio.view3dActive) {
          studio.view3d.yawDeg = 38;
          studio.view3d.pitchDeg = 28;
          studio.view3d.zoom = 1.0;
          studio.view3d.panX = 0;
          studio.view3d.panY = 0;
          renderCanvas();
          return;
        }
        fitViewportToSketch();
        renderCanvas();
      });
    }

    const savePngBtn = $("btn-studio-save-png");
    if (savePngBtn) savePngBtn.addEventListener("click", function () { saveSketchPng(false); });
    const copyPathBtn = $("btn-studio-copy-png-path");
    if (copyPathBtn) copyPathBtn.addEventListener("click", copyPngLocalPath);
    const dlPngBtn = $("btn-studio-download-png");
    if (dlPngBtn) dlPngBtn.addEventListener("click", downloadSketchPng);

    // 右栏预览页签、语言、接力与出口
    document.querySelectorAll("[data-studio-tab]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        switchPreviewTab(btn.dataset.studioTab);
      });
    });

    const langSel = $("studio-lang-select");
    if (langSel) {
      langSel.addEventListener("change", function () {
        studio.outputLang = langSel.value === "bilingual" ? "bilingual" : "zh_ue";
        scheduleCompile();
      });
    }

    const handoffChk = $("studio-include-handoff");
    if (handoffChk) {
      handoffChk.addEventListener("change", function () {
        studio.includeHandoff = Boolean(handoffChk.checked && studio.lastHandoff);
        scheduleCompile();
      });
    }

    const copyPromptBtn = $("btn-studio-copy-prompt");
    if (copyPromptBtn) {
      copyPromptBtn.addEventListener("click", async function () {
        const compiled = (await compileNow()) || studio.lastCompiled;
        const txt = (compiled && compiled.prompt) || "";
        if (!txt) {
          notify("当前没有可复制的提示词。", "error");
          return;
        }
        const ok = await copyTextSafe(txt);
        notify(ok ? "已复制提示词到剪贴板，可直接粘贴给 agy / Claude Code。" : "剪贴板写入失败。", ok ? "success" : "error");
      });
    }

    const fillChatBtn = $("btn-studio-fill-chat");
    if (fillChatBtn) {
      fillChatBtn.addEventListener("click", function () {
        exportToChat(false);
      });
    }

    const sendChatBtn = $("btn-studio-send-chat");
    if (sendChatBtn) {
      sendChatBtn.addEventListener("click", function () {
        exportToChat(true);
      });
    }

    const execBtn = $("btn-studio-execute");
    if (execBtn) {
      execBtn.addEventListener("click", executeRecipeToUe);
    }

    if (fx() && typeof fx().onThemeChange === "function") {
      fx().onThemeChange(function () {
        renderCanvas();
      });
    }
  }

  function ensureInitialized() {
    if (studio.initialized) return;
    studio.initialized = true;
    const br = bridge();
    if (br && typeof br.getBackendMode === "function") {
      studio.backendMode = br.getBackendMode() || "sim";
    }
    studio.recentCustomNames = loadRecentCustomNames();
    studio.savedCustomTags = loadSavedTagsLocal();
    normalizeClientSketch(studio.sketch);
    bindStaticControls();
    bindCanvasEvents();
    renderFloorBar();
    renderCustomBar();
    syncScopeControls();
    updateHistoryButtons();
    updateCursorStatus();
    loadCatalog(false);
  }

  /**
   * 同步更新横向拉帘子上的实时画板协作徽章（当前楼层、图元数、锁定数与选中对象）。
   */
  function updateCollabSummaryPill() {
    const pill = $("collab-studio-summary");
    if (!pill) return;
    const fl = getActiveFloor(studio.sketch);
    const prims = studio.sketch.primitives || [];
    const lockedCount = prims.filter(function (p) {
      return p && p.lock === "locked";
    }).length;
    let selText = "";
    if (studio.selectedItem && studio.selectedItem.group === "primitive") {
      const sp = prims.find(function (p) {
        return p && p.id === studio.selectedItem.id;
      });
      if (sp) {
        selText = " · 选中 " + (sp.name || PRIMITIVE_KIND_LABELS[sp.kind] || sp.kind);
      }
    }
    pill.textContent =
      "已关联画板 · " +
      floorCountText(studio.sketch, fl) +
      (lockedCount > 0 ? " (" + lockedCount + " 锁)" : "") +
      selText;
  }

  /**
   * 构造发送给后端 /api/workbench/chat 的画板协同精简上下文快照。
   * 包含当前楼层、世界尺寸、网格粒度、选中图元 ID 及全量精简图元清单，
   * 使 AI 对话引擎可精准理解“把选中的墙右移 200”“锁定全部墙体”等即时指令。
   */
  function buildCollabContextSnapshot() {
    ensureInitialized();
    const sk = studio.sketch;
    const fl = getActiveFloor(sk);
    let selId = "";
    let selKind = "";
    if (studio.selectedItem && studio.selectedItem.group === "primitive") {
      selId = String(studio.selectedItem.id || "");
      const found = (sk.primitives || []).find(function (p) {
        return p && p.id === selId;
      });
      if (found) selKind = String(found.kind || "");
    }
    updateCollabSummaryPill();
    return {
      allow_edit: true,
      mode: sk.mode || "topdown_xy",
      grid_cm: Number(sk.grid_cm || 100),
      world_width_cm: Number(sk.world_width_cm || 2400),
      world_depth_cm: Number(sk.world_depth_cm || 1800),
      active_floor_id: fl.id,
      floor_height_cm: Number(fl.height_cm || 360),
      selected_id: selId,
      selected_kind: selKind,
      intent: String(studio.intentText || ""),
      origin_cm: Array.isArray(sk.origin_cm) && sk.origin_cm.length === 3
        ? [Number(sk.origin_cm[0] || 0), Number(sk.origin_cm[1] || 0), Number(sk.origin_cm[2] || 0)]
        : [0, 0, 0],
      primitives: (sk.primitives || []).slice(0, 200).map(function (p) {
        return deepClone(p);
      }),
      strokes: (sk.strokes || []).slice(0, 64).map(function (st) {
        const pts = Array.isArray(st && st.points) ? st.points : [];
        let minX = 0;
        let maxX = 0;
        let minY = 0;
        let maxY = 0;
        if (pts.length > 0) {
          minX = Number(pts[0][0] || 0);
          maxX = minX;
          minY = Number(pts[0][1] || 0);
          maxY = minY;
          pts.forEach(function (pt) {
            const px = Number(pt[0] || 0);
            const py = Number(pt[1] || 0);
            if (px < minX) minX = px;
            if (px > maxX) maxX = px;
            if (py < minY) minY = py;
            if (py > maxY) maxY = py;
          });
        }
        return {
          id: String((st && st.id) || ""),
          floor_id: String((st && st.floor_id) || fl.id),
          role: String((st && st.role) || "silhouette"),
          label: String((st && st.label) || ""),
          height_cm: st && st.height_cm !== null && st.height_cm !== undefined ? Number(st.height_cm) : null,
          color_hex: String((st && st.color_hex) || "#22d3ee"),
          point_count: pts.length,
          bbox_cm: [Math.round(minX), Math.round(minY), Math.round(maxX), Math.round(maxY)],
        };
      }),
      zones: (sk.zones || []).slice(0, 64).map(function (z) {
        return deepClone(z);
      }),
      labels: (sk.labels || []).slice(0, 64).map(function (lb) {
        return deepClone(lb);
      }),
      floors: (sk.floors || []).slice(0, 8).map(function (flItem) {
        return {
          id: flItem.id,
          elevation_cm: Number(flItem.elevation_cm || 0),
          height_cm: Number(flItem.height_cm || 360),
        };
      }),
    };
  }

  /**
   * 即时应用后端返回的 AI 画板协作原子操作列表（studio_ops）。
   *
   * 核心算法与安全护栏：
   * 1. 单事务历史压栈：整轮 AI 修改仅执行一次 pushUndoSnapshot()，保证 Ctrl+Z 一键完整撤回。
   * 2. 客户端二次结构锁兜底：即使在极端竞态下，仍拒绝移动/修改/删除/清空 lock === "locked" 的图元。
   * 3. 墙体按中点等比缩放算法：scale_factor 作用于 wall 时围绕线段中点 (mx, my) 向两端对称伸缩，
   *    避免端点漂移；其余图元按宽/深/半径等比缩放。
   * 4. 视觉反馈：所有新建或改动图元写入 aiHighlightIds 持续 1.8s 脉冲高亮，
   *    并自动触发重编译（更新提示词、Actor 估算与 Python 预览）。
   */
  function applyAiOpsToStudio(ops, meta, opts) {
    ensureInitialized();
    if (!Array.isArray(ops) || ops.length === 0) {
      return { applied: 0, touchedIds: [] };
    }
    const skipAutoExec = Boolean(opts && opts.skipAutoExec);

    const wasEmpty = (studio.sketch.primitives || []).length === 0;
    const before = { sketch: deepClone(studio.sketch) };
    const beforeIntent = studio.intentText;
    const sk = studio.sketch;
    const activeFlId = getActiveFloor(sk).id;
    const touchedIds = [];
    let applied = 0;

    function findPrim(id) {
      return (sk.primitives || []).find(function (p) {
        return p && p.id === id;
      });
    }

    ops.forEach(function (opObj) {
      if (!opObj || typeof opObj !== "object") return;
      const opType = String(opObj.op || "").toLowerCase();

      if (opType === "add_primitive" && opObj.primitive && typeof opObj.primitive === "object") {
        const prim = deepClone(opObj.primitive);
        delete prim.entity_uid;
        delete prim.entity_primary;
        if (!prim.id) prim.id = "ai_" + Math.random().toString(36).slice(2, 8);
        if (!prim.floor_id) prim.floor_id = activeFlId;
        sk.primitives.push(prim);
        touchedIds.push(prim.id);
        applied += 1;
      } else if (opType === "move_primitive") {
        const target = findPrim(opObj.id);
        if (!target || target.lock === "locked") return;
        if (target.kind === "wall") {
          const dx = finiteNumberOr(opObj.dx, 0);
          const dy = finiteNumberOr(opObj.dy, 0);
          target.x1 = Math.round((Number(target.x1 || 0) + dx) * 10) / 10;
          target.y1 = Math.round((Number(target.y1 || 0) + dy) * 10) / 10;
          target.x2 = Math.round((Number(target.x2 || 0) + dx) * 10) / 10;
          target.y2 = Math.round((Number(target.y2 || 0) + dy) * 10) / 10;
        } else {
          if (opObj.x !== undefined && opObj.x !== null) {
            target.x = finiteNumberOr(opObj.x, Number(target.x || 0));
          } else {
            target.x = Math.round((Number(target.x || 0) + finiteNumberOr(opObj.dx, 0)) * 10) / 10;
          }
          if (opObj.y !== undefined && opObj.y !== null) {
            target.y = finiteNumberOr(opObj.y, Number(target.y || 0));
          } else {
            target.y = Math.round((Number(target.y || 0) + finiteNumberOr(opObj.dy, 0)) * 10) / 10;
          }
        }
        touchedIds.push(target.id);
        applied += 1;
      } else if (opType === "update_primitive" && opObj.fields && typeof opObj.fields === "object") {
        const target = findPrim(opObj.id);
        if (!target || target.lock === "locked") return;
        const fields = opObj.fields;
        if (fields.scale_factor !== undefined) {
          const sf = Math.max(0.2, Math.min(5.0, finiteNumberOr(fields.scale_factor, 1.0)));
          if (target.kind === "wall") {
            const mx = (Number(target.x1 || 0) + Number(target.x2 || 0)) / 2;
            const my = (Number(target.y1 || 0) + Number(target.y2 || 0)) / 2;
            target.x1 = Math.round((mx + (Number(target.x1 || 0) - mx) * sf) * 10) / 10;
            target.y1 = Math.round((my + (Number(target.y1 || 0) - my) * sf) * 10) / 10;
            target.x2 = Math.round((mx + (Number(target.x2 || 0) - mx) * sf) * 10) / 10;
            target.y2 = Math.round((my + (Number(target.y2 || 0) - my) * sf) * 10) / 10;
          } else {
            if (target.width_cm) target.width_cm = Math.round(Number(target.width_cm) * sf);
            if (target.depth_cm) target.depth_cm = Math.round(Number(target.depth_cm) * sf);
            if (target.radius_cm) target.radius_cm = Math.round(Number(target.radius_cm) * sf);
          }
        }
        [
          "width_cm",
          "depth_cm",
          "height_cm",
          "thickness_cm",
          "radius_cm",
          "angle_deg",
          "z_cm",
          "intensity_cd",
          "link_vertical",
          "no_merge",
          "shape_mode",
          "name",
          "note",
          "color_hex",
        ].forEach(function (k) {
          if (fields[k] !== undefined && fields[k] !== null) {
            target[k] = fields[k];
          }
        });
        touchedIds.push(target.id);
        applied += 1;
      } else if (opType === "delete_primitive") {
        const idx = (sk.primitives || []).findIndex(function (p) {
          return p && p.id === opObj.id;
        });
        if (idx >= 0 && sk.primitives[idx].lock !== "locked") {
          sk.primitives.splice(idx, 1);
          if (studio.selectedItem && studio.selectedItem.id === opObj.id) {
            studio.selectedItem = null;
          }
          applied += 1;
        }
      } else if (opType === "set_lock") {
        const target = findPrim(opObj.id);
        if (!target) return;
        const lv = String(opObj.lock || "locked");
        if (lv === "locked" || lv === "protected" || lv === "editable") {
          target.lock = lv;
          touchedIds.push(target.id);
          applied += 1;
        }
      } else if (opType === "add_zone" && opObj.zone && typeof opObj.zone === "object") {
        const z = deepClone(opObj.zone);
        if (!z.floor_id) z.floor_id = activeFlId;
        sk.zones.push(z);
        applied += 1;
      } else if (opType === "add_label" && opObj.label && typeof opObj.label === "object") {
        const lb = deepClone(opObj.label);
        if (!lb.floor_id) lb.floor_id = activeFlId;
        sk.labels.push(lb);
        applied += 1;
      } else if (opType === "set_intent" && typeof opObj.intent === "string") {
        studio.intentText = opObj.intent;
        const intentInput = $("studio-intent-input");
        if (intentInput) intentInput.value = opObj.intent;
        applied += 1;
      } else if (opType === "clear_primitives") {
        const targetFl = String(opObj.floor_id || activeFlId);
        const fbFl = getFallbackFloorId(sk);
        const oldLength = sk.primitives.length;
        sk.primitives = (sk.primitives || []).filter(function (p) {
          if (!p) return false;
          if (!belongsToFloor(p, targetFl, fbFl)) return true;
          return p.lock === "locked";
        });
        if (sk.primitives.length === oldLength) return;
        studio.selectedItem = preserveSelectionIfExists(studio.selectedItem);
        applied += 1;
      }
    });

    if (!applied) return { applied: 0, touchedIds: [] };
    if (beforeIntent !== studio.intentText) {
      before.intent = { from: studio.intentText, to: beforeIntent };
    }
    pushUndoSnapshot(before);
    normalizeClientSketch(sk);
    const expireTs = Date.now() + 1800;
    touchedIds.forEach(function (id) {
      studio.aiHighlightIds[id] = expireTs;
    });
    if (wasEmpty && (sk.primitives || []).length > 0 && !studio.view3dActive) {
      studio.viewport.needsFit = true;
    }

    renderFloorBar();
    renderSelectionBar();
    updateExecuteMeta();
    updateHistoryButtons();
    updateCursorStatus();
    updateCollabSummaryPill();
    markSketchChanged(false);

    const tip = (meta && meta.summary) || "AI 已同步修改画板（按 Ctrl+Z 可撤销）。";
    notify(tip, "success");
    renderDocked3dPreviewCanvas();
    // UE5 实机在线且本轮 AI 未直接用 execute_python 精雕引擎时，450ms 后自动热推同步到 UE5
    const autoExec = studio.recipeId === "sketch_blockout" && studio.backendMode === "ue5_live" &&
      studio.rcOnline && !skipAutoExec;
    if (autoExec) {
      const scope = canvasExecutionScope();
      if (studio.executing) studio.pendingAutoExec = scope;
      else scheduleAiExec(scope, 450);
    }
    return { applied: applied, touchedIds: touchedIds, undoToken: bindUndoToken(), autoExec: autoExec };
  }

  window.UE5Studio = {
    onActivated: function () {
      ensureInitialized();
      invalidateCanvasRectCache();
      window.requestAnimationFrame(function () {
        invalidateCanvasRectCache();
        renderCanvas();
        if (studio.liveVp && studio.liveVp.open) {
          updateLiveViewportPresetButtons();
          renderDocked3dPreviewCanvas();
          if (studio.backendMode === "ue5_live") {
            requestLiveViewportFrame("hd");
          }
        }
        const eng = fx();
        if (eng) {
          eng.syncSegmentedSlider($("studio-mode-switch"));
          eng.syncSegmentedSlider($("studio-preview-tabs"));
        }
      });
    },
    handleResize: function () {
      if (!studio.initialized) return;
      invalidateCanvasRectCache();
      scheduleRenderCanvas();
      renderDocked3dPreviewCanvas();
    },
    syncBackendMode: function (mode, rcOnline) {
      const nextMode = mode === "ue5_live" ? "ue5_live" : "sim";
      const nextRc = rcOnline === undefined ? studio.rcOnline : Boolean(rcOnline);
      const changed = studio.backendMode !== nextMode;
      const rcBecameOnline = !studio.rcOnline && nextRc;
      const rcLost = studio.rcOnline && !nextRc;
      studio.backendMode = nextMode;
      studio.rcOnline = nextRc;
      if (nextMode === "sim" || rcLost) {
        cancelPendingAutoExec();
      }
      if (changed || rcBecameOnline || rcLost) {
        resetSyncScope();
        invalidateViewportRequests();
      }
      updateExecuteMeta();
      setUeDirty(studio.ueDirty);
      if (changed && studio.liveSyncEnabled) {
        pollUeLiveSyncOnce();
      }
      if (
        studio.liveVp &&
        studio.liveVp.open &&
        (changed || rcBecameOnline || rcLost || !studio.liveVp.initialFrameRequested)
      ) {
        studio.liveVp.initialFrameRequested = true;
        const fetchFirst = function () {
          if (nextMode === "ue5_live" && nextRc) {
            updateLiveViewportStatusBar("已连 UE 5.8.4，正在同步真光影...", "connected");
            requestLiveViewportFrame("hd");
          } else {
            requestLiveViewportFrame("hd");
          }
        };
        if (studio.loadingCatalog && typeof studio.loadingCatalog.then === "function") {
          studio.loadingCatalog.then(fetchFirst);
        } else {
          fetchFirst();
        }
      }
    },
    set3dVisible: setDocked3dVisible,
    closeStudioPopovers: closeStudioPopovers,
    onWorkbenchReconnect: () => draftSession?.onReconnect(),
    handleEscape: function () {
      if (studio.pendingLabelWorld !== null) {
        closeInlineLabelEditor();
        return true;
      }
      if (studio.interaction && studio.interaction.type === "draw_poly_click") {
        cancelPendingPolyClick();
        return true;
      }
      let closed = false;
      const flBar = $("studio-floor-bar");
      if (flBar && flBar.classList.contains("is-popover-open")) {
        closeFloorPopover();
        closed = true;
      }
      if (studio.dockOpenGroup) {
        closeDockSubpop();
        closed = true;
      }
      if (closed) return true;
      if (studio.selectedItem) {
        studio.selectedItem = null;
        renderSelectionBar();
        scheduleRenderCanvas();
        return true;
      }
      return false;
    },
    notifySceneMutated: function () {
      triggerLiveViewportAutoRefresh();
    },
    selectRecipe: function (recipeId) {
      ensureInitialized();
      selectRecipe(recipeId);
    },
    getCollabContext: buildCollabContextSnapshot,
    applyAiOps: applyAiOpsToStudio,
    getCollabScope: function () {
      if (!studio.initialized || studio.interaction) return null;
      return JSON.stringify([canvasExecutionScope(), studio.sketch.mode, studio.intentText]);
    },
    undoLastAiPatch: undoIfCurrent,
  };

  // 首屏即默认停留在「创作与 AI 协作」视图时，自动完成画板初始化与首次渲染
  function autoActivateStudioIfVisible() {
    const ws = $("view-workspace");
    if (ws && ws.classList.contains("active") && !studio.initialized) {
      window.UE5Studio.onActivated();
    }
  }
  if (typeof document !== "undefined" && document.readyState === "loading" && typeof document.addEventListener === "function") {
    document.addEventListener("DOMContentLoaded", autoActivateStudioIfVisible, { once: true });
  } else if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
    window.requestAnimationFrame(autoActivateStudioIfVisible);
  }
})();
