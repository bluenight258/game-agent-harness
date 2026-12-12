// 每个工作台独立持有自己的画板、历史栈和请求序号。此模块不访问 DOM。
export function createDefaultFloor(heightCm) {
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

export function createEmptySketch(mode) {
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

export function deepClone(obj) {
  return JSON.parse(JSON.stringify(obj));
}

export function finiteNumberOr(val, fallback) {
  if (val !== undefined && val !== null && val !== "" && typeof val !== "boolean") {
    const num = Number(val);
    if (Number.isFinite(num)) {
      return num;
    }
  }
  return fallback;
}

export function makeUid(prefix) {
  return prefix + "_" + Math.random().toString(36).slice(2, 8);
}

// synced 可回读、可刷帧。partial 只允许刷帧。edited 等待下一次生成。
export function createStudioState() {
  let scene = "synced";
  let executing = false;
  return {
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
    get executing() { return executing; },
    beginExecution() {
      if (executing) return false;
      executing = true;
      return true;
    },
    endExecution() { executing = false; },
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
    incrementalPlan: null,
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
    get ueDirty() { return scene !== "synced"; },
    get vpFrameStale() { return scene === "edited"; },
    markLocalEdit() { scene = "edited"; },
    markSynced() { scene = "synced"; },
    markPartial() { scene = "partial"; },
    // 仅对作用域仍一致的成功响应调用。只读体检不能使旧帧变新。
    acceptGeneration(params) {
      if (this.recipeId === "collision_lod_audit") return;
      if (this.recipeId !== "sketch_blockout") {
        if (scene === "edited") scene = "partial";
        return;
      }
      const partial = (params.floor_scope === "active" && this.sketch.floors.length > 1) ||
        (params.spawn_custom_placeholders === false && this.sketch.primitives.some(p => p.kind === "custom"));
      scene = partial ? "partial" : "synced";
    },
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
}
