"use strict";

// 只在 VM 内暴露闭包函数。手动释放网络响应，不依赖真实计时、UE 或外部服务。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const vm = require("node:vm");
const loadStudio = require("./studio_vm.cjs");
// 保留 node studio_regressions.js 入口。Node 目前需要该开关才能在 VM 内链接 ESM。
if (typeof vm.SourceTextModule !== "function") {
  if (process.execArgv.includes("--experimental-vm-modules")) throw new Error("Node VM modules unavailable");
  const child = require("node:child_process").spawnSync(process.execPath,
    ["--experimental-vm-modules", __filename], { stdio: "inherit", windowsHide: true });
  if (child.error) throw child.error;
  process.exit(child.status ?? 1);
}
const staticDir = path.resolve(__dirname, "../../src/ue_harness/workbench/static");
const elements = {};
const intervals = new Set();
let nowMs = 0;
const context = vm.createContext({
  performance: {now: () => nowMs},
  window: {
    setTimeout: () => 1, clearTimeout() {}, requestAnimationFrame() {},
    setInterval(fn) { intervals.add(fn); return fn; },
    clearInterval(fn) { intervals.delete(fn); },
  },
  document: {
    readyState: "loading", addEventListener() {}, getElementById: id => elements[id] || null,
    querySelectorAll: () => [],
  },
  console,
});
function load(name, marker, code) {
  const source = fs.readFileSync(path.join(staticDir, name), "utf8");
  assert.ok(source.includes(marker));
  if (name === "app.js") {
    // Capture the real document listener without initializing unrelated UI controls.
    const listener = source.match(/document\.addEventListener\("keydown", (function \(ev\) \{[\s\S]*?\n    })\);/);
    assert.ok(listener);
    code += "\nwindow.testChat.documentKeydown = " + listener[1] + ";";
  }
  vm.runInContext(source.replace(marker, code + "\n" + marker), context, { filename: name });
}

const studioHooks = `
  studio.initialized = true;
  compileNow = function () {};
  scheduleCompile = function () { incremental.invalidate(); draftSession?.changed(); };
  window.testStudio = {
    bindCanvasEvents, bindViewportEvents, bindGlobalShortcuts, copyLowerFloorStructure, snapshotWorkspace, restoreWorkspace,
    drawProposalDiff, proposal, entityTools, studio, markSketchChanged, performUndo, performRedo, pushUndoSnapshot,
    loadSampleSketch, updateCursorStatus, updateCollabSummaryPill, visibility, hitTestSketch,
    runStudioOps, deleteSketchEntity,
    setDraftSession(session) { draftSession = session; },
    setObjectTools(tools) { objects = tools; },
    pollUeLiveSyncOnce, stopUeLiveSyncLoop, requestLiveViewportFrame,
    beginOrbit, renderDocked3dPreviewCanvas, syncFromUE, applySyncToCanvas, executeRecipeToUe,
  };
`;

async function setup() {
  await loadStudio(path.join(staticDir, "studio.js"), context, (name, source) => {
    if (name === "studio.js") {
      const marker = "window.UE5Studio = {";
      assert.ok(source.includes(marker));
      return source.replace(marker, studioHooks + marker);
    }
    if (name === "viewport3d.mjs") {
      const marker = "function drawPreview3DScene(ctx, width, height, sk, opts) {";
      assert.ok(source.includes(marker));
      return source.replace(marker, "window.pickSolidBox = pickSolidBox;\n" + marker +
        "\n    if (window.captureView) return window.captureView(ctx, width, height, sk, opts);");
    }
    return source;
  });
  ({ UE5Studio: port, testStudio: hooks, testChat: chat } = context.window);
  studio = hooks.studio;
  hooks.setApi = (fn, { incremental = false } = {}) => {
    context.fetch = async (url, opts) => {
      if (!incremental && url === "/api/workbench/studio/incremental/plan") {
        return { ok:true, status:200, json:async () => ({ok:true, plan_id:"first", base_revision:0,
          actions:[], conflicts:[], fallbacks:[], summary:{}, mode:"incremental"}) };
      }
      const res = await fn(url, { ...opts, body: opts.body && JSON.parse(opts.body) });
      return { ok: res.ok, status: res.status, json: async () => res.data };
    };
  };
}

load("app.js", "window.UE5WorkbenchBridge = {", `
  const checkReconnect = refreshState;
  applyStateSnapshot = function () {};
  renderChatMessages = renderGuardrailPipeline = refreshState = pollEvents = fetchPendingApprovals = function () {};
  showToast = function (message, kind) { window.lastToast = {message, kind}; };
  window.testChat = { checkReconnect, submitChatMessage, applyChatStudioPatch, resolveApprovalById, state, setApi(fn) { apiRequest = fn; } };
`);
let port, hooks, chat, studio;
const box = { id: "box", kind: "cover", x: 30, y: 20, floor_id: "F1", width_cm: 100, depth_cm: 80, height_cm: 120 };
const ops = [{ op: "add_primitive", primitive: box }, { op: "set_intent", intent: "from AI" }];

async function checkStateModule() {
  // 单独用 Node 原生 ESM 导入，不提供 window、VM 变换或工作台 DOM。
  const { pathToFileURL } = require("node:url");
  const { createStudioState } = await import(pathToFileURL(path.join(staticDir, "studio/state.mjs")));
  const a = createStudioState(), b = createStudioState();
  const flags = s => [s.ueDirty, s.vpFrameStale];
  a.sketch.primitives.push({ kind:"custom" });
  a.markLocalEdit();
  assert.deepEqual(flags(a), [true,true]);
  assert.deepEqual(flags(b), [false,false]);
  assert.equal(b.sketch.primitives.length, 0);
  assert.notEqual(a.liveVp.orbit.target, b.liveVp.orbit.target);
  assert.notEqual(a.undoStack, b.undoStack);
  assert.equal(a.beginExecution(), true);
  assert.equal(a.beginExecution(), false, "执行期间不能重复生成");
  a.endExecution();
  assert.equal(a.executing, false);
  a.recipeId = "collision_lod_audit";
  a.acceptGeneration({});
  assert.deepEqual(flags(a), [true,true], "只读体检不能解除本地编辑保护");
  a.recipeId = "lighting_rig";
  a.acceptGeneration({});
  assert.deepEqual(flags(a), [true,false], "灯光生成允许刷帧，不能覆盖在编画板");
  a.recipeId = "sketch_blockout";
  a.acceptGeneration({ spawn_custom_placeholders:false });
  assert.deepEqual(flags(a), [true,false], "跳过自定义块时不能自动回读");
  a.acceptGeneration({ floor_scope:"active" });
  assert.deepEqual(flags(a), [false,false], "只有一层的全量直出可以自动回读");
  a.markLocalEdit();
  a.markSynced();
  assert.deepEqual(flags(a), [false,false]);
}

function checkUndo() {
  const patch = port.applyAiOps(ops);
  assert.equal(patch.applied, 2);
  assert.equal(studio.undoStack.length, 1);
  assert.ok(port.undoLastAiPatch(patch.undoToken));
  assert.equal(studio.intentText, "");
  assert.equal(studio.sketch.primitives.length, 0);
  assert.equal(port.undoLastAiPatch(patch.undoToken), false);
  const revision = studio.sketchRevision;
  assert.equal(port.applyAiOps([{ op: "delete_primitive", id: "missing" }]).applied, 0);
  assert.equal(studio.sketchRevision, revision);
  assert.equal(studio.redoStack.length, 1);
  hooks.performRedo();
  assert.equal(studio.intentText, "from AI");
  studio.intentText = "typed manually";
  hooks.performUndo();
  assert.equal(studio.intentText, "typed manually");
  const next = port.applyAiOps(ops);
  hooks.pushUndoSnapshot();
  studio.sketch.primitives[0].x = 88;
  hooks.markSketchChanged(false);
  assert.equal(port.undoLastAiPatch(next.undoToken), false);
  assert.equal(studio.sketch.primitives[0].x, 88);
  assert.equal(studio.undoStack.length, 2);
}

async function checkApproval() {
  const trace = [{ success: false, tool_call_id: "a" }];
  const body = { studio_patch: { ops: [{ op: "move_primitive", id: "box", dx: 5 }] },
    tool_trace: trace.concat({ success: true, tool_call_id: "a" }) };
  chat.setApi(async () => ({ ok: true, data: body }));
  const pause = id => chat.applyChatStudioPatch({ pending_approval: { approval_id: id } }, trace, port.getCollabScope());
  pause("pending");
  await chat.resolveApprovalById("pending", true, false);
  assert.equal(context.window.lastToast.kind, "success");
  assert.equal(studio.sketch.primitives[0].x, 93);
  assert.ok(chat.state.chatRecords[0].studio_patch.undoToken);
  pause("stale");
  hooks.markSketchChanged(false);
  await chat.resolveApprovalById("stale", true, false);
  assert.equal(chat.state.chatRecords[1].studio_patch.applied_count, 0);
  assert.equal(studio.sketch.primitives[0].x, 93);
  elements["chat-collab-toggle"] = { checked: false };
  assert.equal(chat.applyChatStudioPatch(body, [], port.getCollabScope()).applied_count, 0);
  assert.equal(studio.sketch.primitives[0].x, 93);
}

function deferResponse() {
  const job = {};
  hooks.setApi((url, opts) => new Promise(resolve => {
    job.payload = opts.body;
    job.finish = data => resolve({ ok: true, data: { ok: true, ...data } });
  }));
  return job;
}

async function checkSync() {
  studio.liveSyncEnabled = true;
  studio.markSynced();
  const incoming = { changed: true, fingerprint: "new",
    merged_sketch: { ...studio.sketch, primitives: [{ ...box, x: 124 }] } };
  const n = studio.undoStack.length;
  for (const scenario of ["restart", "drag", "truncated", "dirty", "accepted"]) {
    const job = deferResponse();
    if (scenario === "dirty") studio.markLocalEdit();
    else studio.markSynced();
    const pending = hooks.pollUeLiveSyncOnce();
    assert.equal(job.payload.auto_merge, !studio.ueDirty);
    if (scenario === "restart") {
      hooks.stopUeLiveSyncLoop();
      studio.liveSyncEnabled = true;
    }
    if (scenario === "drag") studio.interaction = {};
    job.finish({ ...incoming, truncated: scenario === "truncated" });
    await pending;
    studio.interaction = null;
    const accepted = scenario === "accepted";
    assert.equal(studio.liveSyncFingerprint, accepted ? "new" : "", scenario);
    assert.equal(studio.sketch.primitives[0].x, accepted ? 124 : 93, scenario);
    assert.equal(studio.undoStack.length, n + Number(accepted), scenario);
  }
  hooks.stopUeLiveSyncLoop();
}

async function checkManualSync() {
  const next = { ...studio.sketch, primitives: [{ ...box, x: 160 }] };
  const scan = { synced_sketch: next, diff: { counts: { modified: 1 }, modified: [{ id: "box" }] } };
  const n = studio.undoStack.length;
  for (const scenario of ["stale scan", "stale merge", "partial", "complete"]) {
    const job = deferResponse();
    const pending = hooks.syncFromUE();
    if (scenario === "stale scan") hooks.markSketchChanged(false);
    job.finish(scan);
    await pending;
    if (scenario === "stale scan") {
      assert.equal(studio.lastSyncPayload, null);
      continue;
    }
    if (scenario === "partial") studio.syncSelectedIds.box = false;
    const merge = deferResponse();
    const applying = hooks.applySyncToCanvas("merge");
    const full = scenario !== "partial";
    assert.equal(merge.payload.selected_ids.length, Number(full));
    if (scenario === "stale merge") hooks.markSketchChanged(false);
    merge.finish({ merged_sketch: full ? next : studio.sketch, applied_summary: { applied_modified: Number(full) } });
    await applying;
    assert.equal(studio.sketch.primitives[0].x, scenario === "complete" ? 160 : 124);
    assert.equal(studio.ueDirty, scenario !== "complete");
    if (scenario === "stale merge") assert.equal(studio.undoStack.length, n);
  }
}

async function checkExecScope() {
  studio.backendMode = "ue5_live";
  studio.rcOnline = true;
  const params = studio.paramsByRecipe.sketch_blockout;
  let delayed;
  context.window.setTimeout = fn => { delayed = fn; return 1; };
  let requests = 0;
  hooks.setApi(async () => { requests++; return { ok: true, data: { ok: true, success: true } }; });
  const result = port.applyAiOps([{ op: "set_intent", intent: "new" }]);
  assert.equal(result.autoExec, true);
  params.prefix = "different";
  delayed();
  assert.equal(requests, 0, "切换前缀后不可自动写入新场景");
  studio.cameraFollowEnabled = studio.autoCaptureAfterExec = false;
  studio.liveVp.open = false;
  studio.sketch.floors.push({ ...studio.sketch.floors[0], id: "F2" });
  params.floor_scope = "active";
  studio.liveVp.open = true;
  studio.liveVp.autoRefresh = true;
  let delayedVp;
  context.window.setTimeout = fn => { delayedVp = fn; return 1; };
  await hooks.executeRecipeToUe();
  assert.equal(requests, 1);
  assert.ok(studio.ueDirty, "单层直出后仍需保护其他楼层不被自动回传删除");
  assert.equal(studio.vpFrameStale, false, "单层直出完成且期间未再编辑，3D 实景帧应允许刷新");
  assert.equal(typeof delayedVp, "function");
  elements["ue-live-vp-img"] = { classList: { add() {}, remove() {}, toggle() {} } };
  let vpJob = deferResponse();
  delayedVp();
  vpJob.finish({ data_url: "data:image/png;base64,iVBORw0KGgo=", orbit: { yaw_deg: 43, pitch_deg: -24, target: [0, 0, 140] } });
  await new Promise(r => setImmediate(r));
  assert.equal(elements["ue-live-vp-img"].src, "data:image/png;base64,iVBORw0KGgo=", "局部直出后 3D 视口应自动刷出 UE5 实景帧");

  // 局部直出期间若用户又改了画板，过期保护必须拦截旧帧与旧自动刷新
  const execJob = deferResponse();
  const inFlightExec = hooks.executeRecipeToUe();
  await new Promise(resolve => setImmediate(resolve)); // Initial plan must reach the legacy execute request.
  hooks.markSketchChanged(false);
  delayedVp = null;
  execJob.finish({ success: true });
  await inFlightExec;
  assert.equal(studio.vpFrameStale, true, "直出在途被新编辑打断时，实景帧必须继续保持 stale");
  assert.equal(studio.ueDirty, true);
  if (delayedVp) {
    let blockedFetch = false;
    hooks.setApi(async () => { blockedFetch = true; return { ok: true, data: { ok: true } }; });
    delayedVp();
    assert.equal(blockedFetch, false, "画板已改且实景帧 stale 时不得拉取过期 UE5 帧");
  }

  studio.liveVp.open = false;
  hooks.setApi(async () => { requests++; return { ok: true, data: { ok: true, success: true } }; });
  params.floor_scope = "all";
  await hooks.executeRecipeToUe();
  assert.equal(requests, 2);
  assert.equal(studio.executing, false);
  assert.equal(studio.ueDirty, false);
  assert.equal(studio.vpFrameStale, false);

  // 命令执行成功后回读失败，不能继续使用先前的实景、接力信息或自动重试。
  const status = elements["studio-exec-status"] = fakeElement();
  const prompt = elements["studio-preview-prompt"] = {textContent:"旧接力"};
  studio.lastHandoff = {studio_tag:"old"};
  studio.includeHandoff = true;
  const before = JSON.stringify(studio.sketch);
  const why = "生成命令已执行，回读核对失败。对象数量不符。";
  const job = deferResponse();
  const pending = hooks.executeRecipeToUe();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(job.payload.include_handoff, true);
  studio.pendingAutoExec = "retry";
  job.finish({ok:false, success:false, result:{success:true}, readback:{verified:false,error:why},
    compiled:{prompt:"旧接力"}});
  await pending;
  assert.ok(status.classList.contains("fail") && status.textContent.includes(why));
  assert.equal(context.window.lastToast.kind, "error");
  assert.ok(context.window.lastToast.message.includes(why));
  assert.ok(studio.ueDirty && studio.vpFrameStale && !studio.executing);
  assert.equal(studio.lastHandoff, null);
  assert.ok(!studio.includeHandoff && !studio.lastCompiled && !prompt.textContent);
  assert.ok(!studio.autoExecAfterAiTimer && !studio.pendingAutoExec);
  assert.equal(JSON.stringify(studio.sketch), before);
  delete elements["studio-exec-status"];
  delete elements["studio-preview-prompt"];
}

async function checkIncremental() {
  const planUrl = "/api/workbench/studio/incremental/plan";
  const applyUrl = "/api/workbench/studio/incremental/apply";
  const saved = JSON.stringify(studio.sketch);
  const doc = context.document, create = doc.createElement;
  const uid = n => "f449d119-7c7d-46b2-9a1b-25a5b22b4b4" + n;
  function node(tag) {
    return { ...fakeElement(), tagName: tag.toUpperCase(), children: [], dataset: {}, style: {},
      append(...items) { this.children.push(...items); },
      querySelectorAll: () => findAll().filter(n => n.tagName === "SELECT" && n.dataset.uid),
    };
  }
  doc.createElement = node;
  const panel = elements["studio-incremental-panel"] = node("section");
  const findAll = (root = panel) => [root, ...(root.children || []).flatMap(findAll)];
  const byId = id => findAll().find(n => n.id === id);
  const change = target => (target.onchange || target.change)?.call(target, {target});
  const prims = [1, 2, 3].map(n => ({id:"pillar" + n, kind:"pillar", floor_id:"F1",
    entity_uid:uid(n), x:10 * n, y:10, height_cm:360, radius_cm:30}));
  studio.sketch.primitives = structuredClone(prims);
  hooks.markSketchChanged(false);
  const calls = [];
  let preview, result;
  const plan = {ok:true, plan_id:"plan", base_revision:7, mode:"incremental", actions:[
    {entity_uid:uid(1),action:"update"}], conflicts:[], fallbacks:[], summary:{update:1}};
  const success = {ok:true, revision:8, applied:[uid(1)], preserved:[], skipped:[], partial:false,
    canvas_patch:{upsert:[],delete_uids:[]}};
  hooks.setApi(async (url, opts) => {
    calls.push({url, ...opts});
    const data = url === planUrl ? preview : result;
    return {ok:data.ok, status:data.ok ? 200 : 409, data};
  }, {incremental:true});
  const start = async (next = plan, reply = success) => {
    calls.length = 0;
    preview = next;
    result = reply;
    await hooks.executeRecipeToUe();
  };
  const routes = () => calls.map(c => c.url);
  await start();
  assert.deepEqual(routes(), [planUrl, applyUrl]);
  assert.ok(calls.every(c => c.method === "POST"));
  assert.equal(calls[0].body.recipe_id, "sketch_blockout");
  assert.equal(calls[0].body.sketch.primitives[0].entity_uid, uid(1));
  assert.equal(calls[1].body.plan_id, "plan");
  assert.equal(calls[1].body.base_revision, 7);
  assert.ok(!studio.ueDirty && !studio.vpFrameStale);

  const conflicts = prims.map(p => ({entity_uid:p.entity_uid, action:"conflict"}));
  const pending = {...plan, actions:conflicts, conflicts, summary:{conflict:3}};
  const patch = {upsert:[{...prims[1],x:205}], delete_uids:[]};
  const depth = studio.undoStack.length;
  await start(pending, {...success, preserved:[uid(2)], skipped:[uid(3)], canvas_patch:patch, partial:true});
  assert.deepEqual(routes(), [planUrl]);
  assert.ok(studio.incrementalPlan);
  const choices = {[uid(1)]:"canvas_wins", [uid(2)]:"ue_wins", [uid(3)]:"skip"};
  const selects = panel.querySelectorAll("select[data-uid]");
  assert.equal(selects.length, 3);
  for (const select of selects) {
    assert.equal(select.value, "skip");
    assert.deepEqual(select.children.map(option => option.value), ["canvas_wins", "ue_wins", "skip"]);
    select.value = choices[select.dataset.uid];
    change(select);
  }
  await byId("btn-inc-apply").click();
  assert.deepEqual(routes(), [planUrl, applyUrl]);
  assert.deepEqual(calls[1].body.resolutions, choices);
  assert.equal(studio.sketch.primitives.find(p => p.entity_uid === uid(2)).x, 205);
  assert.equal(studio.sketch.primitives.find(p => p.entity_uid === uid(3)).x, 30);
  assert.ok(studio.ueDirty && !studio.vpFrameStale, "跳过冲突后允许刷新视口，仍需保护画板");
  assert.equal(studio.undoStack.length, depth + 1);
  hooks.performUndo();
  assert.equal(studio.sketch.primitives.find(p => p.entity_uid === uid(2)).x, 20);

  await start({...plan, mode:"fallback", fallbacks:[{reason:"slab_bbox", affected_uids:[uid(1)]}]});
  assert.deepEqual(routes(), [planUrl]);
  assert.ok(byId("btn-inc-apply").disabled);
  const checkbox = byId("inc-confirm-fallback");
  assert.ok(!checkbox.checked);
  checkbox.checked = true;
  change(checkbox);
  assert.ok(!byId("btn-inc-apply").disabled);
  await byId("btn-inc-apply").click();
  assert.deepEqual(routes(), [planUrl, applyUrl]);
  assert.equal(calls[1].body.confirm_fallback, true);

  const before = JSON.stringify(studio.sketch);
  hooks.markSketchChanged(false);
  await start(plan, {ok:false,code:"STALE_PLAN",error:"stale",canvas_patch:patch});
  assert.deepEqual(routes(), [planUrl, applyUrl], "409 不得自动重试或回退全量直出");
  assert.equal(JSON.stringify(studio.sketch), before);
  assert.ok(studio.ueDirty && !studio.incrementalPlan);
  await start(pending);
  studio.sketch.primitives[0].x++;
  hooks.markSketchChanged(false);
  assert.ok(!studio.incrementalPlan);
  assert.deepEqual(routes(), [planUrl]);
  await start(pending);
  assert.ok(studio.incrementalPlan);
  assert.ok(port.handleEscape());
  assert.ok(!studio.incrementalPlan);
  assert.deepEqual(routes(), [planUrl]);
  assert.equal(studio.executing, false);
  delete elements["studio-incremental-panel"];
  doc.createElement = create;
  studio.sketch = JSON.parse(saved);
  hooks.markSketchChanged(false);
}

async function checkViewport() {
  const vp = studio.liveVp;
  vp.open = true;
  studio.backendMode = "ue5_live";
  studio.rcOnline = true;
  studio.markSynced();
  const frame = { data_url: "data:image/png;base64,QUJDRA==", orbit: { yaw_deg: 0, pitch_deg: 0, target: [110, 220, 0] } };
  elements["ue-live-vp-img"] = { classList: { add() {}, remove() {}, toggle() {} } };
  let job = deferResponse();
  const stale = hooks.requestLiveViewportFrame("hd", { forceFetch: true });
  hooks.markSketchChanged(false);
  job.finish(frame);
  await stale;
  assert.equal(elements["ue-live-vp-img"].src, undefined);
  studio.markSynced();
  job = deferResponse();
  const pending = hooks.requestLiveViewportFrame("hd");
  job.finish(frame);
  await pending;
  assert.equal(elements["ue-live-vp-img"].src, "data:image/png;base64,QUJDRA==");
  // 非法/SVG/外链 data_url 必须被白名单拦截，不得写入 img.src
  for (const badUrl of ["https://evil.example/a.png", "javascript:alert(1)", "data:image/svg+xml;base64,PHN2Zz4="]) {
    const prevSrc = elements["ue-live-vp-img"].src;
    job = deferResponse();
    const badReq = hooks.requestLiveViewportFrame("hd");
    job.finish({ data_url: badUrl });
    await badReq;
    assert.equal(elements["ue-live-vp-img"].src, prevSrc, "非法实景帧 URL 必须被拦截: " + badUrl);
  }
  assert.equal(vp.orbit.target[2], 0);
  const previous = JSON.stringify(studio.view3d);
  elements["studio-live-3d-canvas"] = {
    getBoundingClientRect: () => ({ width: 400, height: 280 }),
    getContext: () => ({ setTransform() {} }),
  };
  let view;
  context.window.captureView = (ctx, w, h, sk, opts) => { view = opts.view; };
  vp.mode = "orbit";
  hooks.renderDocked3dPreviewCanvas();
  assert.equal(view.yawDeg, 0);
  assert.equal(Math.abs(view.pitchDeg), 0);
  assert.deepEqual([...view.target], [110, 220, 0]);
  assert.equal(JSON.stringify(studio.view3d), previous);
  vp.mode = "preset";
  studio.sketch.origin_cm = [1000, 2000, 30];
  hooks.beginOrbit();
  assert.equal(vp.mode, "orbit");
  assert.deepEqual([...vp.orbit.target], [studio.cache3dData.bcy + 1000, studio.cache3dData.bcx + 2000, studio.cache3dData.bcz + 30]);
}

function fakeElement() {
  const classes = new Set();
  return {
    classList: {
      add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c),
      toggle(c, on) { if (on) classes.add(c); else classes.delete(c); }
    },
    addEventListener(key, fn) { this[key] = fn; },
    closest() { return null; },
    replaceChildren() { this.children = []; },
    appendChild(child) { this.children.push(child); },
    setAttribute(key, value) { this[key] = value; },
    contains(node) { return node === this; },
    focus() {},
  };
}

async function checkSculptRetry(find, target) {
  const fetch = context.fetch, present = hooks.proposal.presentProposal;
  const selected = studio.selectedItem, uid = target.entity_uid;
  const before = JSON.stringify(hooks.snapshotWorkspace());
  const pending = [], revisions = [];
  hooks.setApi((url, {body}) => new Promise(resolve => {
    assert.equal(url, "/api/workbench/studio/sculpt");
    const studio_patch = {target_entity_uid:uid, member_ids:[target.id], generation:{generator:body.generator}};
    pending.push((ok = true) => resolve({ok, status:ok ? 200 : 502, data:{ok, studio_patch}}));
  }));
  hooks.proposal.presentProposal = (_, meta) => revisions.push(meta.onRevise);
  const submit = () => find("btn-sculpt-submit").onclick();
  const openModel = () => {
    hooks.entityTools.openSculpt(target);
    const generator = find("sculpt-generator");
    generator.value = "model";
    generator.onchange();
    find("sculpt-style").value = "scifi";
    find("sculpt-prompt-input").value = "  加灯和顶盖  ";
  };
  try {
    openModel();
    const late = submit();
    assert.equal(intervals.size, 1);
    assert.equal(find("sculpt-elapsed").textContent, "已等待 0 秒");
    nowMs += 5700;
    for (const tick of intervals) tick();
    assert.equal(find("sculpt-elapsed").textContent, "已等待 5 秒");
    find("btn-sculpt-cancel").onclick();
    assert.equal(intervals.size, 0);
    openModel();
    const retry = submit();
    pending[0]();
    await late;
    assert.equal(revisions.length, 0, "关闭后到达的结果不可覆盖新会话");
    assert.equal(intervals.size, 1);
    assert.ok(find("btn-sculpt-submit").disabled);
    pending[1](false);
    await retry;
    assert.equal(intervals.size, 0);
    assert.ok(find("sculpt-elapsed").hidden && !find("btn-sculpt-submit").disabled);
    const success = submit();
    pending[2]();
    await success;
    assert.equal(intervals.size, 0);
    assert.ok(!hooks.entityTools.isOpen());
    revisions[0]();
    assert.equal(find("sculpt-generator").value, "model");
    assert.equal(find("sculpt-style").value, "scifi");
    assert.equal(find("sculpt-prompt-input").value, "  加灯和顶盖  ");
    assert.equal(studio.selectedItem, selected);
    assert.equal(pending.length, 3, "调整方案时不可自动发送模型请求");
    assert.equal(JSON.stringify(hooks.snapshotWorkspace()), before, "调整指令不得写入草稿");

    const stale = submit();
    studio.selectedItem = null;
    hooks.entityTools.invalidate();
    assert.equal(intervals.size, 0);
    pending[3]();
    await stale;
    assert.equal(revisions.length, 1);
    revisions[0]();
    assert.ok(!hooks.entityTools.isOpen());
    studio.selectedItem = selected;
    target.entity_uid = "another-entity";
    revisions[0]();
    assert.ok(!hooks.entityTools.isOpen());
    target.entity_uid = uid;
    studio.sketch.primitives.push({...target, id:"new-member"});
    revisions[0]();
    assert.ok(!hooks.entityTools.isOpen(), "融合成员改变后不得复用旧方案");
    studio.sketch.primitives.pop();
    studio.sketchRevision++;
    revisions[0]();
    assert.ok(!hooks.entityTools.isOpen());
    studio.sketchRevision--;

    hooks.entityTools.openSculpt(target);
    assert.equal(find("sculpt-prompt-input").value, "");
    find("sculpt-style").value = "cyber";
    const local = submit();
    assert.equal(intervals.size, 0, "本地模板不启动模型计时器");
    pending[4]();
    await local;
    revisions[1]();
    assert.equal(find("sculpt-generator").value, "template");
    assert.equal(find("sculpt-style").value, "cyber");
    assert.ok(find("sculpt-prompt-input").hidden);
    assert.equal(pending.length, 5);
  } finally {
    hooks.entityTools.close();
    hooks.proposal.presentProposal = present;
    context.fetch = fetch;
  }
}

async function checkInteractions() {
  const reset = elements["btn-ue-vp-reset"] = fakeElement();
  const expand = elements["btn-ue-vp-expand"] = fakeElement();
  elements["studio-stage-split"] = fakeElement();
  const stage = elements["ue-live-vp-stage"] = fakeElement();
  const image = elements["ue-live-vp-img"] = fakeElement();
  const badge = elements["ue-live-vp-mode-badge"] = fakeElement();
  const ws = elements["view-workspace"] = fakeElement();
  ws.classList.add("active");
  const doc = context.document;
  doc.addEventListener = (key, fn, capture) => {
    if (key === "keydown" && capture) doc.captureKeydown = fn;
    else doc[key] = fn;
  };
  context.window.addEventListener = () => {};
  hooks.bindViewportEvents();
  hooks.bindGlobalShortcuts();
  const canvas = elements["studio-canvas"] = fakeElement();
  hooks.bindCanvasEvents();
  delete elements["studio-canvas"]; // 事件仍由该节点触发，渲染交给独立 Canvas 测试。
  const evt = { button: 0, pointerId: 1, clientX: 1, clientY: 1, preventDefault() { this.defaultPrevented = true; } };
  const vp = studio.liveVp;
  vp.open = true;
  studio.acceptGeneration({ floor_scope:"active" });
  assert.ok(studio.ueDirty && !studio.vpFrameStale);
  let delayed;
  context.window.setTimeout = fn => { delayed = fn; return 1; };
  for (const mode of ["drag", "wheel"]) {
    delayed = null;
    if (mode === "drag") {
      stage.pointerdown(evt);
      stage.pointermove({ ...evt, clientX: 90 });
      stage.pointerup(evt);
    } else stage.wheel({ ...evt, deltaY: 5 });
    assert.equal(typeof delayed, "function", mode);
    assert.ok(image.classList.contains("hidden"));
    const job = deferResponse();
    delayed();
    const validUrl = "data:image/png;base64," + Buffer.from(mode).toString("base64");
    job.finish({ data_url: validUrl });
    await new Promise(r => setImmediate(r));
    assert.equal(image.src, validUrl);
    assert.equal(badge.textContent, "UE5 局部实景");
    assert.ok(studio.ueDirty);
  }

  for (const button of [reset, expand]) {
    const job = deferResponse();
    const request = context.window.requestAnimationFrame;
    context.window.requestAnimationFrame = fn => fn();
    button.click();
    context.window.requestAnimationFrame = request;
    assert.equal(job.payload.quality, "hd");
    const hdUrl = "data:image/png;base64,SEQtRlJBTUU=";
    job.finish({ data_url: hdUrl });
    await new Promise(r => setImmediate(r));
    assert.equal(image.src, hdUrl);
    assert.ok(studio.ueDirty);
  }
  studio.markLocalEdit();
  const stale = deferResponse();
  reset.click();
  assert.equal(stale.payload, undefined);
  assert.equal(badge.textContent, "本地 3D");
  const sk = studio.sketch;
  sk.active_floor_id = "F2";
  sk.floors[1].elevation_cm = 360;
  sk.primitives = [{ kind:"pillar", id:"p", x:10, y:20, floor_id:"F1", height_cm:360 }];
  elements["studio-cursor-coords"] = {};
  const coords = elements["studio-mini-coords"] = {};
  const summary = elements["collab-studio-summary"] = {};
  hooks.updateCursorStatus();
  hooks.updateCollabSummaryPill();
  assert.match(coords.textContent, /F2 本层 0 · 全图 1/);
  assert.match(summary.textContent, /F2 本层 0 · 全图 1/);
  hooks.copyLowerFloorStructure();
  hooks.updateCollabSummaryPill();
  assert.match(coords.textContent, /F2 本层 1 · 全图 2/);
  assert.match(summary.textContent, /F2 本层 1 · 全图 2/);
  assert.equal(sk.primitives.length, 2);
  sk.primitives[1].x = 500;
  const count = studio.undoStack.length;
  hooks.copyLowerFloorStructure();
  assert.equal(studio.undoStack.length, count);
  assert.equal(sk.primitives.length, 2);
  sk.primitives.push({kind:"wall",id:"w",floor_id:"F1",x1:0,y1:0,x2:100,y2:0});
  hooks.copyLowerFloorStructure();
  assert.equal(sk.primitives.length, 4);
  assert.equal(sk.primitives[1].x, 500);
  function key(k, shiftKey = false) {
    const ev = { ...evt, key:k, ctrlKey:true, shiftKey, target:canvas, defaultPrevented:false };
    canvas.keydown(ev);
    doc.keydown(ev);
  }
  for (const redo of [() => key("z", true), () => key("y")]) {
    key("z");
    assert.equal(studio.sketch.primitives.length, 3);
    redo();
    assert.equal(studio.sketch.primitives.length, 4);
  }
  doc.keydown({ ...evt, key:"z", ctrlKey:true, target:{closest: () => true}, defaultPrevented:false });
  assert.equal(studio.sketch.primitives.length, 4);
  let saved = 0;
  elements["btn-draft-save"] = { click: () => { saved++; } };
  const saveKey = () => doc.keydown({ ...evt, key:"s", ctrlKey:true, target:canvas, defaultPrevented:false });
  saveKey();
  assert.equal(saved, 0);
  hooks.setDraftSession({ changed() {} });
  saveKey();
  assert.equal(saved, 1, "目录加载后注册的草稿会话也能用 Ctrl+S");
  function canvasKey(k, extra = {}) {
    const ev = { ...evt, key:k, target:canvas, defaultPrevented:false, ...extra };
    canvas.keydown(ev);
    doc.keydown(ev);
    return ev;
  }
  // Alt+单击展开候选时，悬停只预览，原先的选中项仍在菜单下方。
  {
    const selected = studio.selectedItem = {group:"primitive", id:studio.sketch.primitives[0].id};
    const preview = hooks.visibility.peek = studio.sketch.primitives[1];
    const before = JSON.stringify(studio.sketch);
    let open = true;
    hooks.setObjectTools({
      isMenuOpen: () => open,
      closeMenu() { open = false; hooks.visibility.peek = null; },
      invalidate() { assert.fail("重叠菜单打开时不应编辑场景"); },
      shortcut() { assert.fail("重叠菜单打开时不应改变可见性"); },
    });
    function menuKey(key, target, extra = {}) {
      const e = { ...evt, key, target, defaultPrevented:false,
        stopImmediatePropagation() { this.stopped = true; }, ...extra };
      doc.captureKeydown(e);
      if (!e.stopped && target === canvas) canvas.keydown(e);
      if (!e.stopped) doc.keydown(e);
      if (!e.stopped) chat.documentKeydown(e);
      return e;
    }
    for (const target of [stage, canvas, fakeElement()]) {
      for (const key of ["Delete", "Backspace", "h", "i", "e", "w", "f", " "]) {
        menuKey(key, target, {code:key === " " ? "Space" : ""});
      }
      for (const key of ["d", "z", "y", "s", "k"]) {
        assert.ok(menuKey(key, target, {ctrlKey:true}).defaultPrevented, key);
      }
      assert.equal(JSON.stringify(studio.sketch), before);
      assert.equal(studio.selectedItem, selected);
      assert.equal(hooks.visibility.peek, preview);
      assert.ok(open && !studio.spaceDown);
      assert.equal(saved, 1);
    }
    const input = {closest: () => true};
    assert.ok(!menuKey("Backspace", input).defaultPrevented);
    assert.ok(!menuKey("z", input, {ctrlKey:true}).defaultPrevented);
    assert.ok(menuKey("s", input, {ctrlKey:true}).defaultPrevented);
    assert.equal(saved, 1);
    assert.ok(!menuKey("Enter", fakeElement()).defaultPrevented);
    assert.ok(menuKey("Escape", stage).defaultPrevented);
    assert.ok(!open && !hooks.visibility.peek);
    menuKey("Escape", stage, {repeat:true});
    assert.equal(studio.selectedItem, selected);
    doc.keyup({key:"Escape"});
    hooks.setObjectTools(null);
    studio.selectedItem = null;
  }
  const pendingLine = () => ({ type:"draw_poly_click", targetKind:"stroke", points:[[0,0],[100,100]] });
  delete elements["view-workspace"];
  canvasKey(" ", { code:"Space" });
  assert.ok(canvas.classList.contains("tool-pan"));
  canvas.keyup({ code:"Space" });
  saveKey();
  assert.equal(saved, 1, "缺少工作区时全局快捷键仍应禁用");
  elements["view-workspace"] = ws;
  const undoDepth = studio.undoStack.length;
  for (const k of ["z", "y"]) {
    studio.interaction = pendingLine();
    key(k);
    assert.equal(studio.interaction, null);
    assert.equal(studio.sketch.primitives.length, 4);
    assert.equal(studio.undoStack.length, undoDepth);
    saveKey();
    assert.equal(saved, k === "z" ? 2 : 3);
    assert.equal(canvasKey("Enter").defaultPrevented, false);
    if (k === "z") {
      key("z");
      assert.equal(studio.sketch.primitives.length, 3, "第二次撤销才回退已提交图元");
    }
  }
  hooks.setDraftSession(null);
  delete elements["btn-draft-save"];

  studio.sketch.primitives = [{...box, kind: "custom", name:"窗台", floor_id:"F2"}];
  hooks.markSketchChanged(false);
  const uid = studio.sketch.primitives[0].entity_uid;
  assert.match(uid, /^[a-f0-9-]{36}$/);
  studio.selectedItem = { group:"primitive", id:"box" };
  // A positive plan angle turns the first edge toward negative world Y.
  for (const threeD of [false, true]) {
    const points = [];
    const ctx = { save() {}, restore() {}, setLineDash() {}, beginPath() {}, closePath() {},
      stroke() {}, moveTo() {}, lineTo() {} };
    hooks.drawProposalDiff(ctx, { lines: [[{...box, angle_deg:30}, "green", false]] },
      (_, sx, sy) => { points.push({sx, sy}); return {sx, sy}; }, false, threeD);
    assert.ok(Math.abs(points[1].sy - points[0].sy + box.width_cm / 2) < 1e-8);
  }

  // v0.6a: exercise the actual group checkbox, chat card and Ctrl+Z paths.
  {
    const patch = {
      proposal_mode: true,
      ops: [{op:"move_primitive", id:"box", dx:50}, {op:"update_primitive", id:"box", fields:{height_cm:200}},
        {op:"add_primitive", primitive:{...box, id:"extra"}}],
      proposal: { counts:{added:1, modified:2, removed:0, blocked:0}, blocked:[], groups:[
        {group_id:"move", label:"调整", summary:"位置和高度", op_indices:[1,0,0]},
        {group_id:"add", label:"新增", summary:"掩体", op_indices:[2]},
      ] },
    };
    const node = () => ({ children:[], style:{}, append(...items) { this.children.push(...items); },
      replaceChildren() { this.children = []; } });
    const ids = ["studio-proposal","proposal-counts","proposal-groups","btn-proposal-accept-all",
      "btn-proposal-accept-selected","btn-proposal-discard"];
    for (const id of ids) elements[id] = node();
    doc.createElement = node;
    elements["chat-collab-toggle"].checked = true;
    // v0.6d / v0.6e: real proposal, local restore and keyboard undo.
    const sculpt = elements["studio-sculpt-panel"] = node();
    const history = elements["studio-versions-panel"] = node();
    const all = n => [n, ...n.children.flatMap(all)];
    const find = id => [...all(sculpt), ...all(history)].find(n => n.id === id);
    const target = studio.sketch.primitives[0];
    const requests = [];
    const previousFetch = context.fetch;
    const meta = {version_id:"a", expected_head:"b"};
    hooks.setApi(async (url, {body}) => {
      requests.push({url,body});
      const data = url.endsWith("/sculpt") ? {studio_patch:{...patch,target_entity_uid:uid,
        generation:{generator:body.generator, model:"local-test", attempts:2},
        ops:[{op:"update_primitive",id:"box",fields:{kit_blueprint:{entity_uid:uid,
          parts:[{part_id:"b",shape:"box",size:[10,10,10],material:{color:[0,0.5,1]}}]}}}],
        proposal:{...patch.proposal,groups:[{...patch.proposal.groups[0],op_indices:[0]}]}}}
        : url.includes("compare_to") ? {diff:{added_member_ids:[],removed_member_ids:[],
          geometry_changes:{box:{}},attribute_changes:{}}}
        : url.endsWith("/restore") ? {restore_meta:meta,canvas_patch:{upsert:[{...target,x:777}]}}
        : url.endsWith("/plan") ? {base_revision:0}
        : {head_version_id:"b",versions:["a","b"].map((version_id,i) =>
          ({version_id,rev_num:i+1,created_at_utc:"2026-01-01",label:"快照"}))};
      return {ok:true,status:200,data:{ok:true,...data}};
    }, {incremental:true});
    hooks.entityTools.openSculpt(target);
    assert.equal(find("sculpt-generator").value, "template");
    assert.equal(find("sculpt-prompt-input").hidden, true);
    assert.ok(canvasKey("Delete").defaultPrevented && studio.sketch.primitives[0] === target);
    const esc = canvasKey("Escape",{stopPropagation(){this.stopped=true;}});
    assert.ok(esc.stopped && sculpt.hidden && studio.selectedItem.id === "box");
    hooks.entityTools.openSculpt(target);
    const generator = find("sculpt-generator");
    generator.value = "model";
    generator.onchange();
    assert.equal(find("sculpt-prompt-input").hidden, false);
    await find("btn-sculpt-submit").onclick();
    assert.equal(requests.length, 0, "缺少指令和风格时不应请求模型");
    find("sculpt-prompt-input").value = "加灯";
    const submitSculpt = find("btn-sculpt-submit");
    await Promise.all([submitSculpt.onclick(), submitSculpt.onclick()]);
    assert.equal(requests.length, 1, "重复点击不能并发请求模型");
    assert.equal(requests[0].body.proposal_mode,true);
    assert.equal(requests[0].body.generator, "model");
    assert.equal(requests[0].body.prompt, "加灯");
    assert.equal(requests[0].body.style, "");
    const details = elements["proposal-groups"].children.find(n => n.className === "sculpt-details");
    assert.match(details.children[0].textContent, /local-test · 已纠错 · 查看 1 个部件/);
    const [chip, caption] = details.children[1].children[0].children;
    assert.equal(chip.style.backgroundColor, "#0080ff");
    assert.match(caption.textContent, /长方体 · 10 × 10 × 10 cm/);
    assert.equal(hooks.proposal.getPreviewSketch().primitives[0].kit_blueprint.entity_uid,uid);
    assert.ok(canvasKey("Backspace").defaultPrevented && studio.sketch.primitives[0] === target);
    hooks.proposal.discardProposal();
    await checkSculptRetry(find, target);
    studio.sketch.primitives.push({...box,id:"neighbor",x:900});
    hooks.markSketchChanged(false);
    const before = JSON.stringify(studio.sketch.primitives);
    const neighbor = JSON.stringify(studio.sketch.primitives[1]);
    await hooks.entityTools.openVersions(target);
    find("version-label-input").value = "保存测试";
    await find("btn-version-save").onclick();
    assert.equal(requests[2].body.label,"保存测试");
    await all(history).filter(n => n.textContent === "对比").pop().onclick();
    assert.match(requests.at(-1).url,/versions\/a\?compare_to=b/);
    assert.ok(all(history).some(n => n.textContent?.includes("几何变化 1")));
    await all(history).filter(n => n.textContent === "恢复此版本").pop().onclick();
    assert.equal(requests.at(-1).body.target_uid,uid);
    assert.equal(studio.sketch.primitives.find(p => p.id === "box").x,777);
    assert.equal(JSON.stringify(studio.sketch.primitives.find(p => p.id === "neighbor")),neighbor);
    key("z");
    assert.equal(JSON.stringify(studio.sketch.primitives),before);
    studio.sketch.primitives.pop();
    studio.selectedItem = {group:"primitive",id:"box"};
    context.fetch = previousFetch;
    delete elements["studio-sculpt-panel"];
    delete elements["studio-versions-panel"];
    const base = JSON.stringify(studio.sketch), depth = studio.undoStack.length;
    const timer = context.window.setTimeout;
    context.window.setTimeout = (fn, delay) => { assert.notEqual(delay, 450); return 1; };
    const present = () => chat.applyChatStudioPatch({studio_patch:patch}, [], port.getCollabScope());
    present();
    assert.equal(hooks.proposal.getPreviewSketch().primitives.length, 2);
    assert.equal(hooks.proposal.getOverlayData().modifiedItems[0].after.x, 80);
    assert.equal(JSON.stringify(studio.sketch), base);
    assert.equal(studio.undoStack.length, depth);
    const escape = canvasKey("Escape", { stopPropagation() { this.stopped = true; } });
    assert.ok(escape.defaultPrevented && escape.stopped);
    // Force delivery despite stopPropagation to verify the app's second guard.
    chat.documentKeydown(escape);
    assert.equal(port.hasActiveProposal(), false);
    assert.equal(studio.selectedItem.id, "box");
    assert.equal(hooks.proposal.getPreviewSketch(), null);
    assert.equal(JSON.stringify(studio.sketch), base);
    present();
    studio.sketch.primitives[0].x++;
    hooks.markSketchChanged(false);
    assert.ok(!port.hasActiveProposal());
    assert.equal(studio.undoStack.length, depth);
    studio.sketch.primitives[0].x--;
    hooks.markSketchChanged(false);
    const card = present();
    const toggle = elements["proposal-groups"].children[1].children[0];
    toggle.checked = false;
    toggle.onchange();
    assert.equal(hooks.proposal.getPreviewSketch().primitives.length, 1);
    assert.equal(studio.undoStack.length, depth);
    context.window.setTimeout = timer;
    elements["btn-proposal-accept-selected"].onclick();
    assert.equal(card.applied_count, 2);
    assert.ok(card.undoToken);
    assert.equal(studio.undoStack.length, depth + 1);
    assert.equal(studio.sketch.primitives.length, 1);
    assert.equal(studio.sketch.primitives[0].entity_uid, uid);
    assert.equal(studio.sketch.primitives[0].height_cm, 200);
    assert.equal(studio.sketch.primitives[0].x, 80);
    key("z");
    assert.equal(studio.sketch.primitives[0].height_cm, box.height_cm);
    assert.equal(studio.sketch.primitives[0].x, box.x);
    assert.equal(studio.undoStack.length, depth);
    for (const id of ids) delete elements[id];
    delete doc.createElement;
    elements["chat-collab-toggle"].checked = false;
    studio.selectedItem = { group:"primitive", id:"box" };
  }
  const line = studio.interaction = pendingLine();
  for (const k of ["Delete", "Backspace"]) {
    assert.ok(canvasKey(k).defaultPrevented);
    assert.equal(studio.sketch.primitives.length, 1);
    assert.equal(studio.selectedItem.id, "box");
    assert.equal(studio.interaction, line);
  }
  for (const guard of ["modal", "inactive", "label", "isComposing", "keyCode", "defaultPrevented"]) {
    doc.querySelector = selector => guard === "modal" && selector === ".modal:not(.hidden)" ? {} : null;
    if (guard === "inactive") ws.classList.remove("active");
    studio.pendingLabelWorld = guard === "label" ? {x:0,y:0} : null;
    for (const k of ["Delete", "Backspace", "d", "Enter", " "]) {
      const ev = canvasKey(k, { ctrlKey:k === "d", code:k === " " ? "Space" : "",
        isComposing:guard === "isComposing", keyCode:guard === "keyCode" ? 229 : 0,
        defaultPrevented:guard === "defaultPrevented" });
      assert.equal(ev.defaultPrevented, guard === "defaultPrevented", guard + k);
      assert.equal(studio.sketch.primitives.length, 1);
      assert.equal(studio.interaction, line);
      assert.ok(!studio.spaceDown);
    }
    ws.classList.add("active");
  }
  delete doc.querySelector;
  studio.pendingLabelWorld = null;
  studio.interaction = null;
  key("d");
  assert.equal(studio.sketch.primitives.length, 2);
  const dup = studio.sketch.primitives[1];
  assert.ok(dup.entity_uid && dup.entity_uid !== uid && dup.no_merge);
  key("z");
  assert.equal(studio.sketch.primitives[0].entity_uid, uid);
  key("y");
  assert.equal(studio.sketch.primitives[1].entity_uid, dup.entity_uid);
  studio.sketch.primitives.splice(1);
  studio.sketch.primitives.unshift({...box, kind:"custom", floor_id:"F2", id:"new", x:130, name:"窗台"});
  hooks.markSketchChanged(false);
  assert.equal(studio.sketch.primitives[0].entity_uid, uid);
  assert.ok(studio.sketch.primitives[1].entity_primary);
  studio.sketch.primitives[0].x = 600;
  hooks.markSketchChanged(false);
  assert.equal(studio.sketch.primitives[1].entity_uid, uid);
  assert.notEqual(studio.sketch.primitives[0].entity_uid, uid);

  const parts = studio.sketch.primitives;
  studio.sketch.primitives = [
    {kind:"pillar",id:"pa",floor_id:"F1",x:0.49,y:100},
    {kind:"pillar",id:"pb",floor_id:"F2",x:0.51,y:100},
    {kind:"wall",id:"wa",floor_id:"F1",x1:0,y1:0,x2:110,y2:50},
    {kind:"wall",id:"wb",floor_id:"F2",x1:110.01,y1:50,x2:0,y2:0.01},
  ];
  const history = studio.undoStack.length;
  hooks.copyLowerFloorStructure();
  assert.equal(studio.sketch.primitives.length, 4);
  assert.equal(studio.undoStack.length, history);
  studio.sketch.primitives[1].x = 0.65;
  hooks.copyLowerFloorStructure();
  assert.equal(studio.sketch.primitives.length, 5);
  assert.equal(studio.sketch.primitives[4].copied_from,"pa");
  studio.sketch.primitives = parts;

  const input = elements["chat-input"] = {value: "修改本层"};
  const send = elements["btn-chat-send"] = {};
  const label = elements["ue-conn-pill-text"] = {};
  chat.state.settings = {provider:"mock_demo"};
  chat.setApi(async () => {throw new Error("Failed to fetch");});
  await chat.submitChatMessage(input.value);
  assert.equal(input.value, "修改本层");
  assert.equal(send.textContent, "重试");
  assert.equal(label.textContent, "工作台断连");
  assert.ok(!chat.state.chatRecords.at(-1).authFailure);
  assert.ok(!chat.state.chatBusy);
}

function checkPreviewSelection() {
  delete context.window.captureView;
  context.document.documentElement = { getAttribute: () => "obsidian" };
  const canvas = elements["studio-live-3d-canvas"];
  const stage = elements["ue-live-vp-stage"];
  const noop = () => {};
  const ctx = { canvas, setTransform:noop, save:noop, restore:noop, fillRect:noop,
    beginPath:noop, moveTo:noop, lineTo:noop, closePath:noop, fill:noop, stroke:noop };
  canvas.getContext = () => ctx;
  canvas.getBoundingClientRect = () => ({ left:100, top:50, width:400, height:300 });
  const base = { ...box, x:0, y:0 };
  const top = { ...base, id:"upper", depth_cm:20, angle_deg:45, z_cm:140, height_cm:50 };
  studio.sketch = { ...studio.sketch, mode:"topdown_xy", active_floor_id:"F1", strokes:[],
    floors:[{ id:"F1", height_cm:360, elevation_cm:0 }], primitives:[top,base] };
  studio.backendMode = "sim";
  studio.selectedItem = null;
  studio.activeTool = "select";
  studio.markLocalEdit();
  const vp = studio.liveVp;
  Object.assign(vp, { open:true, mode:"preset", preset:"topdown_check", ueFrameFresh:false });
  Object.assign(vp.orbit, { yaw_deg:0, pitch_deg:-90, distance_cm:1300 });
  hooks.renderDocked3dPreviewCanvas();
  const data = studio.cache3dData;
  const camera = { origin:[0,0,100], right:[1,0,0], up:[0,1,0], eye:[0,0,1],
    scale:1, distance:data.span*2.4, cx:200, cy:168 };
  const pick = (x,y) => context.window.pickSolidBox(data, camera, 200+x, 168+y);
  assert.equal(pick(0,0), top, "点击重叠面取最近物块，不能依赖图元顺序");
  assert.equal(pick(20,20), top);
  assert.equal(pick(20,-20), base, "旋转后包围矩形中的空隙应透出底层");
  assert.equal(pick(75,0), null, "自动生成的地面不可编辑");
  // 极近距 distance <= span 不得使 far 变负而让拾取失效
  const nearCam = { ...camera, distance: data.span * 0.5 };
  assert.equal(context.window.pickSolidBox(data, nearCam, 200, 168), top, "distance <= span 时 3D 拾取仍须命中");
  // 共面楼板（owner===null）不得吞掉同深度的可编辑物体
  const slabFirst = {
    ...data,
    bakedBoxes: [
      { ...data.bakedBoxes.find(b => b.owner === top), owner: null },
      ...data.bakedBoxes,
    ],
  };
  const coplanarStack = new Set();
  assert.equal(context.window.pickSolidBox(slabFirst, camera, 200, 168, coplanarStack), top, "共面楼板不得截断可编辑实体");
  assert.ok(coplanarStack.has(top));

  const count = studio.undoStack.length;
  const press = { button:0, pointerId:1, clientX:300, clientY:218, preventDefault(){} };
  const release = { ...press, type:"pointerup" };
  studio.cache3dData = null; // scheduleCompile may evict a perfectly current painted frame.
  stage.pointerdown(press);
  stage.pointermove({ ...press, clientX:302 });
  stage.pointerup(release);
  assert.equal(studio.selectedItem?.id, "upper", "Canvas 备用预览也可选择");
  assert.equal(vp.mode, "preset", "轻微抖动不能改变镜头");
  const blank = { ...release, clientX:110 };
  stage.pointerdown(blank);
  stage.pointercancel({ ...blank, type:"pointercancel" });
  assert.equal(studio.selectedItem.id, "upper");
  stage.pointerdown(blank);
  stage.pointerup(blank);
  assert.equal(studio.selectedItem, null);
  stage.pointerdown(press);
  stage.pointermove({ ...press, clientX:370 });
  stage.pointerup(release);
  assert.equal(vp.mode, "orbit");
  assert.equal(studio.selectedItem, null, "拖动后回到起点也不能误选");
  assert.equal(studio.undoStack.length, count, "选择和转动视角不写入历史");

  const { visibility, hitTestSketch, runStudioOps, deleteSketchEntity } = hooks;
  const stack = () => Array.from(hitTestSketch(0, 0, true), h => h.id);
  const before = JSON.stringify(studio.sketch);
  assert.deepEqual(stack(), ["upper","box"], "同层优先按 Z，不依赖创建顺序");
  visibility.apply("ghost", [top]);
  assert.deepEqual(stack(), ["box"]);
  const ghost = visibility.section(data);
  assert.equal(ghost.bakedBoxes.find(b => b.owner === top).alpha, .15);
  assert.equal(context.window.pickSolidBox(ghost, camera, 200,168), base, "3D 穿透与 2D 命中一致");
  assert.equal(deleteSketchEntity("primitive",top.id), false);
  const copy = JSON.parse(before);
  runStudioOps(copy, [
    {op:"move_primitive",id:top.id,dx:100}, {op:"delete_primitive",id:top.id},
    {op:"clear_primitives",floor_id:"F1"},
  ]);
  assert.equal(copy.primitives.length,1);
  assert.equal(copy.primitives[0].id,top.id);
  assert.equal(copy.primitives[0].x,0);
  visibility.apply("restore", [top]);
  visibility.apply("isolate", [base,top]);
  assert.equal(visibility.only.size, 2);
  visibility.apply("isolate", [base]);
  assert.deepEqual(stack(), ["box"]);
  visibility.apply("isolate");
  visibility.apply("hide", [base]);
  assert.deepEqual(stack(), ["upper"]);
  visibility.apply("restore", [base]);
  visibility.apply("cut", [], 60);
  assert.deepEqual(stack(), ["box"]);
  const cut = visibility.section(data);
  assert.equal(cut.bakedBoxes.some(b => b.owner === top), false);
  assert.equal(cut.bakedBoxes.find(b => b.owner === base).worldCorners[6][2],60);
  visibility.reset();
  assert.equal(visibility.section(data),data);
  assert.deepEqual(stack(), ["upper","box"]);
  assert.equal(JSON.stringify(studio.sketch),before, "临时视图不得写回草图");
  assert.equal(studio.undoStack.length,count);
}

async function checkDrafts() {
  const tick = () => new Promise(resolve => setImmediate(resolve));
  const timers = new Map(), storage = new Map();
  const workspace = "test";
  // 固定毫秒，避免高频切换靠定时器精度或随机键的排序碰巧通过。
  class DraftClock extends Date {
    static now() { return DraftClock.stamp; }
  }
  DraftClock.stamp = 1800000000000;
  const entries = () => [...storage.values()].map(raw => JSON.parse(raw).entry);
  let timerId = 0;
  const localStorage = {
    get length() { return storage.size; },
    key(i) { return [...storage.keys()][i]; },
    getItem(key) { return storage.get(key); },
    setItem(key, value) { storage.set(key, value); },
    removeItem(key) { storage.delete(key); },
  };
  function boot(api, state, overrides = {}) {
    const nodes = {}, handlers = {};
    for (const id of ["studio-draft-tools","btn-draft-save","btn-draft-history","studio-draft-menu",
      "draft-list","draft-hint","draft-named","draft-name","draft-save-copy","draft-save-as"]) nodes[id] = fakeElement();
    nodes["studio-draft-menu"].classList.add("hidden");
    const ui = vm.createContext({
      window: {
        localStorage, clearTimeout(id) { timers.delete(id); },
        setTimeout(fn, ms) { timers.set(++timerId, { fn, ms }); return timerId; },
      },
      document: { getElementById: id => nodes[id], createElement: fakeElement,
        addEventListener(event, fn, capture) { handlers[event] = { fn, capture }; } },
      AbortController, Date: DraftClock,
    });
    vm.runInContext(fs.readFileSync(path.join(staticDir,"studio_drafts.js"),"utf8"), ui);
    const session = ui.window.UE5Drafts.create({
      workspace, api, presets: () => [], snapshot: () => structuredClone(state),
      restore: entry => { Object.assign(state, entry); return true; }, notify() {}, ...overrides,
    });
    return { nodes, session, handlers };
  }
  function debounce() {
    const tasks = [...timers].filter(([,t]) => t.ms === 900);
    assert.equal(tasks.length, 1);
    timers.delete(tasks[0][0]);
    return tasks[0][1].fn();
  }
  const state = {sketch:{primitives:[],floors:[]},intent_text:"示例"};
  let head = "", revision = 0, posts = 0, online = true, conflict = false, release;
  const api = async (url, opts) => {
    const copy = url === "/api/workbench/studio/drafts/copy";
    assert.ok(copy || url === "/api/workbench/studio/drafts");
    if (opts.method === "GET") return {ok:true, data:{ok:true, drafts:head ? [
      {id:head, revision, sketch:{primitives:[],floors:[]}, updated_at_utc:new Date().toISOString()},
    ] : []}};
    posts++;
    if (!online) throw new Error("offline");
    if (conflict) {
      head = "other";
      conflict = false;
      return {ok:false, data:{code:"DRAFT_CONFLICT",error:"新版本"}};
    }
    if (!copy) assert.equal(opts.body.head_id, head);
    assert.equal(opts.body.workspace, workspace);
    if (posts === 1) await new Promise(resolve => { release = resolve; });
    head = "id" + (++revision);
    return {ok:true, data:{ok:true,draft:{...opts.body,id:head,revision,updated_at_utc:new Date().toISOString()}}};
  };
  const html = fs.readFileSync(path.join(staticDir, "index.html"), "utf8");
  assert.ok(html.includes("/static/studio_drafts.js"));
  assert.ok(html.indexOf("/static/studio_drafts.js") < html.indexOf("/static/studio.js"));
  const moduleSource = fs.readFileSync(path.join(staticDir, "studio_drafts.js"), "utf8");
  for (const match of moduleSource.matchAll(/\$\("([\w-]+)"\)/g)) {
    assert.equal(html.split('id="' + match[1] + '"').length, 2, match[1]);
  }
  const a = boot(api, state);
  await tick();
  a.session.changed();
  assert.equal(storage.size, 0);
  assert.equal(posts, 0);
  state.intent_text = "甲";
  a.session.changed();
  const save1 = debounce();
  state.intent_text = "乙";
  a.session.changed();
  release();
  await save1;
  assert.equal(entries()[0].intent_text, "乙");
  await debounce();
  assert.equal(storage.size, 0);
  assert.equal(revision, 2);
  online = false;
  state.intent_text = "断网前最后一笔";
  a.session.changed();
  await debounce();
  assert.equal(a.nodes["btn-draft-save"].textContent,"暂存");
  assert.equal(storage.size, 1);
  online = true;
  const restarted = { sketch:{primitives:[]},intent_text:"初始" };
  const b = boot(api, restarted);
  await tick();
  assert.equal(restarted.intent_text, "初始");
  assert.match(b.nodes["btn-draft-history"].textContent,/待恢复/);
  b.nodes["draft-list"].children[0].click();
  await tick();
  assert.equal(restarted.intent_text, "断网前最后一笔");
  assert.equal(storage.size, 0);
  conflict = true;
  restarted.intent_text = "本窗口的修改";
  b.session.changed();
  await debounce();
  assert.equal(b.nodes["btn-draft-save"].textContent, "冲突");
  assert.equal(revision, 3);
  assert.equal(storage.size, 1);
  // 另一个窗口在冲突菜单打开时又保存过一次。
  head = "advanced";
  await b.nodes["draft-save-copy"].click();
  await tick();
  assert.equal(revision, 4);
  assert.equal(storage.size, 0);

  studio.recipes = [{ id:"sketch_blockout", defaults:{} }];
  studio.recipeId = "sketch_blockout";
  studio.intentText = "原画板";
  studio.activePresetId = "named";
  studio.paramsByRecipe.sketch_blockout = { prefix:"Before" };
  const before = hooks.snapshotWorkspace();
  const next = hooks.snapshotWorkspace();
  next.intent_text = "恢复的画板";
  next.params.prefix = "After";
  next.sketch.primitives = [];
  assert.ok(hooks.restoreWorkspace(next));
  assert.equal(studio.activePresetId, "");
  assert.equal(studio.sketch.primitives.length, 0);
  assert.ok(studio.ueDirty);
  hooks.performUndo();
  assert.equal(studio.activePresetId, "named");
  assert.equal(studio.intentText, "原画板");
  assert.equal(hooks.snapshotWorkspace().params.prefix, "Before");
  assert.equal(studio.sketch.primitives[0].entity_uid, before.sketch.primitives[0].entity_uid);
  hooks.performRedo();
  assert.equal(studio.intentText, "恢复的画板");
  assert.equal(hooks.snapshotWorkspace().params.prefix, "After");

  // 两个窗口共用同一服务端。用真实的画板载入、撤销和样例切换验证暂存边界。
  const base = "/api/workbench/studio/drafts";
  const calls = [], db = [];
  const append = (name, snapshot = hooks.snapshotWorkspace()) => {
    const revision = db.length + 1;
    db.unshift({...structuredClone(snapshot), id:"r" + revision, revision, intent_text:name,
      updated_at_utc:new Date().toISOString()});
  };
  append("初始");
  let fail = false, hold, heldResponse;
  const server = async (url, opts) => {
    if (opts.method === "GET") {
      calls.push("GET");
      const data = {ok:true,drafts:structuredClone(db.slice(0,5))};
      if (hold) {
        hold = false;
        await new Promise(resolve => { heldResponse = resolve; });
      }
      return { ok:true, data };
    }
    const isCopy = url === base + "/copy";
    calls.push((isCopy ? "COPY " : "POST ") + opts.body.head_id);
    if (fail) throw new Error("offline");
    if (!isCopy && opts.body.head_id !== db[0].id) {
      return {ok:false,status:409,data:{ok:false,code:"DRAFT_CONFLICT",error:"冲突"}};
    }
    append(opts.body.intent_text,opts.body);
    return {ok:true,data:{ok:true,draft:db[0]}};
  };
  const init = {
    snapshot:hooks.snapshotWorkspace, restore:hooks.restoreWorkspace,
    presets:() => studio.presets,
    onOffline:context.window.UE5WorkbenchBridge.markDisconnected,
  };
  const t = boot(server, {}, init);
  const status = () => t.nodes["btn-draft-save"].textContent;
  const menu = t.nodes["btn-draft-history"];
  const latest = () => t.nodes["draft-list"].children.find(el => el.textContent.startsWith("#"));
  const edit = name => { studio.intentText = name; t.session.changed(); };
  const local = () => entries().map(entry => entry.intent_text);
  hooks.setDraftSession(t.session);
  await tick();
  append("A1");
  edit("B1");
  await debounce();
  assert.equal(status(),"冲突");
  assert.equal(studio.intentText,"B1");
  const countBefore = calls.length;
  assert.match(t.nodes["draft-list"].children[0].textContent, /#2 .*采用此版本/);
  latest().click();
  await tick();
  assert.equal(studio.intentText,"A1");
  assert.equal(status(),"已保存");
  assert.equal(calls.length,countBefore, "采纳最新版本不产生多余 POST");
  assert.deepEqual(local(), ["B1"], "采纳后原编辑可找回");
  assert.ok(![...timers.values()].some(t=>t.ms===900));
  edit("B2");
  await debounce();
  assert.equal(db[0].intent_text,"B2");
  assert.equal(calls.at(-1),"POST r2");
  assert.ok(local().includes("B1"),"后续自动保存不能清掉旧冲突版本");

  // 浏览历史只能更新列表，不能擅自将本地画板绑定到另一个窗口的新基线。
  append("A2");
  await menu.click();
  assert.match(latest().textContent,/^#4/);
  edit("B3");
  await debounce();
  assert.equal(status(),"冲突");
  assert.equal(db[0].intent_text,"A2");
  assert.ok(calls.includes("POST r3"));
  append("A3");
  await t.nodes["draft-save-copy"].click();
  await tick();
  assert.equal(calls.filter(c=>c.startsWith("COPY")).length,1);
  assert.equal(db[0].intent_text,"B3");
  assert.equal(db[1].intent_text,"A3");
  assert.equal(status(),"已保存");

  // Escape 在捕获阶段处理，防止冒泡到工作台的清选逻辑。
  const key = t.handlers.keydown, pointer = t.handlers.pointerdown;
  assert.ok(key.capture && pointer.capture);
  const canvas = t.nodes["studio-canvas"] = fakeElement();
  const evt = { key:"Escape", target:canvas, preventDefault() {this.prevented=true;},
    stopImmediatePropagation(){this.stopped=true;}, stopPropagation(){this.stopped=true;} };
  key.fn(evt);
  assert.ok(evt.stopped && evt.prevented);
  assert.equal(menu["aria-expanded"],"false");
  await menu.click();
  const click = {...evt,prevented:false,stopped:false};
  pointer.fn(click);
  assert.ok(click.prevented && click.stopped);
  const nextClick = {...evt,prevented:false,stopped:false};
  pointer.fn(nextClick);
  assert.ok(!nextClick.stopped);

  // 挂起的历史 GET 比下一笔 POST 更晚返回时，不得把列表倒退。
  hold = true;
  const slow = menu.click();
  edit("B4");
  await debounce();
  heldResponse();
  await slow;
  assert.match(latest().textContent,/^#7/);
  assert.equal(status(),"已保存");

  // 断网时保留本机副本。服务恢复后自动补存一次，版本过期仍需用户处理。
  chat.setApi(async () => ({ok:true,data:{ok:true}}));
  fail = true;
  edit("离线");
  await debounce();
  assert.equal(status(),"暂存");
  fail = false;
  const n = calls.length;
  await chat.checkReconnect();
  await tick();
  await chat.checkReconnect();
  await tick();
  assert.equal(calls.length,n+1);
  assert.equal(db[0].intent_text,"离线");
  assert.equal(status(),"已保存");
  fail = true;
  edit("离线冲突");
  await debounce();
  append("在线修改");
  fail = false;
  await chat.checkReconnect();
  await tick();
  assert.equal(status(),"冲突");
  assert.equal(db[0].intent_text,"在线修改");
  assert.ok(local().includes("离线冲突"));
  const after = calls.length;
  await t.session.onReconnect();
  assert.equal(calls.length,after);
  latest().click();

  // 不到 900ms 就切换样例，然后重新打开页面，仍能恢复旧画板。
  studio.sampleSketches = [{id:"empty",title:"空场景",primitives:[]}];
  studio.sketch.primitives = [{...box,id:"unsaved"}];
  hooks.markSketchChanged(false);
  assert.ok(hooks.loadSampleSketch("empty"));
  assert.equal(studio.sketch.primitives.length,0);
  await debounce();
  const archived = entries();
  assert.ok(archived.some(x=>x.sketch.primitives[0]?.id==="unsaved"));
  const reopened = boot(server,{},init);
  hooks.setDraftSession(reopened.session);
  await tick();
  const recovery = reopened.nodes["draft-list"].children.find(el =>
    el.textContent.startsWith("浏览器暂存") && el.textContent.endsWith("1 个图元"));
  assert.ok(recovery);
  recovery.click();
  await tick();
  assert.equal(studio.sketch.primitives[0].id,"unsaved");
  assert.equal(db[0].sketch.primitives[0].id,"unsaved");
  assert.ok(!entries().some(entry => entry.sketch.primitives[0]?.id === "unsaved"));

  // 存储空间耗尽时阻止覆盖尚未落盘的画板。
  const write = localStorage.setItem;
  localStorage.setItem = () => { throw new Error("quota"); };
  studio.intentText = "暂无空间";
  reopened.session.changed();
  assert.equal(hooks.loadSampleSketch("empty"),false);
  assert.equal(studio.sketch.primitives[0].id,"unsaved");
  localStorage.setItem = write;

  // 冲突态下从 #draft-named 显式载入命名预设：保留原冲突暂存、解除冲突并恢复自动保存。
  studio.presets = [{
    id: "named_p1", name: "测试堡垒A", recipe_id: "sketch_blockout",
    params: { prefix: "Arena" }, enabled_block_ids: [], block_order: [],
    intent_text: "预设起点", sketch: { ...studio.sketch, primitives: [{ ...box, id: "preset_box" }] },
  }];
  studio.sketch.primitives = [{ ...box, id: "conflict_src" }];
  studio.intentText = "冲突前修改";
  reopened.session.changed();
  append("他窗新版本");
  await debounce();
  assert.equal(reopened.nodes["btn-draft-save"].textContent, "冲突");
  reopened.nodes["draft-named"].value = "named_p1";
  reopened.nodes["draft-named"].change();
  await tick();
  assert.equal(reopened.nodes["btn-draft-save"].textContent, "已保存");
  assert.equal(studio.sketch.primitives[0].id, "preset_box");
  assert.equal(db[0].sketch.primitives[0].id, "preset_box");
  assert.ok(entries().some(entry => entry.sketch.primitives[0]?.id === "conflict_src"));
  studio.intentText = "预设后继续编辑";
  reopened.session.changed();
  await debounce();
  assert.equal(db[0].intent_text, "预设后继续编辑");

  // 共享同一 localStorage 的两个窗口。A 离线，B 连续切换示例，A 的编辑不能被当成历史淘汰。
  const other = { sketch:{primitives:[],floors:[]}, intent_text:"初始" };
  const otherTab = boot(api, other);
  await tick();
  other.intent_text = "A 窗口未保存";
  otherTab.session.changed();
  online = false;
  await debounce();
  assert.equal(otherTab.nodes["btn-draft-save"].textContent, "暂存");
  const otherKey = [...storage.keys()].find(k => storage.get(k).includes("A 窗口未保存"));
  assert.ok(otherKey);
  DraftClock.stamp += 10000;
  online = true;
  const previous = { sketch:{primitives:[],floors:[]}, intent_text:"旧版草稿" };
  const legacyKey = "ueh:studio:v1:" + workspace + ":1600000000000-old";
  storage.set(legacyKey, JSON.stringify(previous));
  const foreignKey = "ueh:studio:v2:other:1600000000000-first";
  const foreign = JSON.stringify({state:"archive",at:1600000000000,entry:{...previous,intent_text:"另一工作区"}});
  storage.set(foreignKey, foreign);
  for (let i = 0; i < 14; i++) {
    studio.sketch.primitives = [{ ...box, id: "burst_" + i }];
    studio.intentText = "burst_" + i;
    hooks.markSketchChanged(false);
    assert.ok(hooks.loadSampleSketch("empty"));
  }
  assert.equal(storage.get(legacyKey), JSON.stringify(previous), "不能自动清理旧版未知状态草稿");
  assert.equal(storage.get(foreignKey), foreign, "不能清理另一工作区的历史");
  assert.ok(storage.has(otherKey), "不能清理另一个窗口尚未保存的草稿");
  const wsPrefix = "ueh:studio:v2:" + workspace + ":";
  const records = () => [...storage.keys()].filter(k => k.startsWith(wsPrefix)).map(k => JSON.parse(storage.get(k)));
  const archiveNames = () => records().filter(r => r.state === "archive")
    .sort((a,b) => a.at-b.at).map(r => r.entry.intent_text);
  const expected = Array.from({length:10}, (_,i) => "burst_" + (i+4));
  assert.deepEqual(archiveNames(), expected, "必须恰好保留最近十份历史，顺序按归档时间");
  assert.equal(records().filter(r => r.state === "pending").length, 2, "两窗各有一个在编槽");

  // 模拟 A 未完成写入就退出，重开后通过菜单恢复，且不影响 B 的暂存。
  const recovered = { sketch:{primitives:[]}, intent_text:"空白" };
  const afterCrash = boot(server, recovered);
  await tick();
  const recoverRow = title => afterCrash.nodes["draft-list"].children.find(el => el.title === title);
  assert.ok(!recoverRow("另一工作区"));
  assert.ok(recoverRow(previous.intent_text), "旧版草稿仍可在菜单中找到");
  recoverRow(other.intent_text).click();
  await tick();
  assert.equal(recovered.intent_text, other.intent_text);
  assert.equal(db[0].intent_text, other.intent_text);
  assert.ok(!storage.has(otherKey));
  assert.equal(records().filter(r => r.state === "pending").length, 1);
  assert.deepEqual(archiveNames(), expected);
  recoverRow(previous.intent_text).click();
  await tick();
  assert.equal(recovered.intent_text, previous.intent_text);
  assert.equal(db[0].intent_text, previous.intent_text);
  assert.ok(!storage.has(legacyKey), "显式恢复并成功保存后可移除对应旧版副本");

  // 已成功暂存，但切换时无法写入归档标记。保留原副本，也不能提前淘汰历史。
  recovered.intent_text = "归档失败仍可恢复";
  afterCrash.session.changed();
  try {
    localStorage.setItem = () => { throw new Error("quota"); };
    assert.ok(afterCrash.session.beforeReplace());
  } finally {
    localStorage.setItem = write;
  }
  assert.ok(recoverRow(recovered.intent_text));
  assert.ok(records().some(r => r.state === "pending" && r.entry.intent_text === recovered.intent_text));
  assert.deepEqual(archiveNames(), expected);

  hooks.setDraftSession(null);

  // 半宽、换行、靠右和常规布局的弹层边缘都留出 12px。
  const fit = context.window.UE5WorkbenchBridge.fitTopbarPopover;
  for (const [width, x, top] of [[860,-226,90],[950,-205,94],[1100,870,50],[1440,450,48]]) {
    context.document.documentElement = { clientWidth:width };
    context.window.innerHeight=700;
    const panel = {...fakeElement(),style:{},getBoundingClientRect:()=>({left:x,top,width:350})};
    fit(panel);
    const left = x-parseFloat(panel.style.right);
    assert.ok(left>=12 && left+350<=width-12);
    assert.equal(parseFloat(panel.style.maxHeight),700-top-12);
  }
  // 409 错误码区分、全 noop 跳过 /apply、拖拽中 Esc/Ctrl+Z 回滚与非白模隐藏精修按钮。
  async function checkBatch3Hardening() {
    const planUrl = "/api/workbench/studio/incremental/plan";
    const applyUrl = "/api/workbench/studio/incremental/apply";
    const uid = "f449d119-7c7d-46b2-9a1b-25a5b22b4b99";
    const savedPrims = structuredClone(studio.sketch.primitives);
    const savedSel = studio.selectedItem ? structuredClone(studio.selectedItem) : null;
    studio.sketch.primitives = [{ id: "p_b3", kind: "pillar", floor_id: "F1", entity_uid: uid, x: 50, y: 60, height_cm: 360, radius_cm: 30 }];
    hooks.markSketchChanged(false);

    // 1. 全 noop 计划直接跳过 /apply，避免无变更空增版本
    const calls = [];
    hooks.setApi(async (url, opts) => {
      calls.push({ url, ...opts });
      return { ok: true, status: 200, data: { ok: true, plan_id: "p_noop", base_revision: 3, mode: "incremental",
        actions: [{ entity_uid: uid, action: "noop" }], conflicts: [], fallbacks: [], summary: { noop: 1 } } };
    }, { incremental: true });
    await hooks.executeRecipeToUe();
    assert.deepEqual(calls.map(c => c.url), [planUrl], "全 noop 计划不应再调用 /incremental/apply");
    assert.ok(!studio.ueDirty && !studio.executing);

    // 2. 409 按后端 code 给出准确中文提示，不再把 VERSION_HEAD_CONFLICT 误翻成计划过期
    for (const [code, expectWord] of [
      ["VERSION_HEAD_CONFLICT", "版本历史已更新"],
      ["TARGET_SCOPE_VIOLATION", "单实体局部同步"],
    ]) {
      hooks.setApi(async (url) => {
        if (url === planUrl) {
          return { ok: true, status: 200, data: { ok: true, plan_id: "p_409", base_revision: 3, mode: "incremental",
            actions: [{ entity_uid: uid, action: "update" }], conflicts: [], fallbacks: [], summary: { update: 1 } } };
        }
        return { ok: false, status: 409, data: { ok: false, code, error: code } };
      }, { incremental: true });
      await hooks.executeRecipeToUe();
      assert.ok(context.window.lastToast.message.includes(expectWord), code + " -> " + context.window.lastToast.message);
      assert.equal(studio.executing, false);
    }

    // 3. 拖拽中途按 Ctrl+Z / Esc 必须回滚原坐标，不得弹出上一笔已提交的历史
    const undoBefore = studio.undoStack.length;
    hooks.pushUndoSnapshot();
    studio.sketch.primitives[0].x = 123;
    studio.selectedItem = { group: "primitive", id: "p_b3" };
    studio.interaction = {
      type: "drag_item",
      origItem: { ...studio.sketch.primitives[0], x: 50, y: 60 },
      pushedUndo: true,
    };
    hooks.performUndo();
    assert.equal(studio.interaction, null);
    assert.equal(studio.sketch.primitives[0].x, 50, "拖拽中途按 Ctrl+Z 应回滚本次未提交拖拽");
    assert.equal(studio.undoStack.length, undoBefore, "不得误弹出更早的历史栈");

    // 4. 同步差异审查面板按 Esc 先关闭面板，不清空当前选中项
    studio.lastSyncPayload = { synced_sketch: studio.sketch, diff: { counts: { modified: 1 }, modified: [{ id: "p_b3" }] } };
    assert.equal(port.handleEscape(), true);
    assert.equal(studio.lastSyncPayload, null);
    assert.equal(studio.selectedItem?.id, "p_b3");

    // 5. 浮层 Esc 优先级：楼层弹层打开时按 Esc 先关弹层，绝不误弃 AI 提案
    const flBar = elements["studio-floor-bar"] = fakeElement();
    flBar.classList.add("is-popover-open");
    port.presentAiProposal({
      ops: [{ op: "add_primitive", primitive: { id: "prop_p1", kind: "pillar", floor_id: "F1", x: 10, y: 10, height_cm: 300, radius_cm: 20 } }],
      proposal: { groups: [{ group_id: "g1", title: "加柱", op_indices: [0] }], counts: { added: 1, modified: 0, removed: 0 }, blocked: [] },
    });
    assert.equal(port.hasActiveProposal(), true);
    assert.equal(port.handleEscape(), true);
    assert.equal(flBar.classList.contains("is-popover-open"), false, "应优先关闭楼层浮层");
    assert.equal(port.hasActiveProposal(), true, "不得误弃仍在预览的 AI 提案");
    assert.equal(port.handleEscape(), true);
    assert.equal(port.hasActiveProposal(), false, "再按一次 Esc 才放弃提案");
    delete elements["studio-floor-bar"];

    // 6. <dialog open> 打开期间全局快捷键不得删除底层选中图元
    elements["editor-dialog"] = { ...fakeElement(), open: true };
    const beforeDelCount = studio.sketch.primitives.length;
    if (typeof context.document.keydown === "function") {
      context.document.keydown({ key: "Delete", target: fakeElement(), preventDefault() {}, stopPropagation() {} });
    }
    assert.equal(studio.sketch.primitives.length, beforeDelCount, "模态 dialog 打开期间 Delete 不得穿透删图元");
    delete elements["editor-dialog"];

    studio.sketch.primitives = savedPrims;
    studio.selectedItem = savedSel;
    hooks.markSketchChanged(false);
  }

  await checkBatch3Hardening();
}

async function checkSculptGeometry() {
  const {camera, partMesh, comparisonScenes, validPreview, rasterizeMeshes} = await import(
    pathToFileURL(path.join(staticDir,"studio","sculpt_view.mjs")));
  const box = {shape:"box", location:[4,0,3], size:[6,4,2], rotation:[0,0,90], color:[.3,.6,.9]};
  const sphere = {...box,shape:"sphere",size:[6,6,6],rotation:[0,0,0],location:[0,0,7]};
  assert.ok(validPreview([box,sphere]));
  for (const bad of [{shape:"other"}, {size:[1,0,1]}, {color:[NaN,0,0]}, {rotation:null},
    {location:[0,Infinity,0]}]) assert.ok(!validPreview([{...box,...bad}]));
  assert.ok(!validPreview([]) && !validPreview(Array(513).fill(box)));
  const near = (a,b) => a.forEach((v,i) => assert.ok(Math.abs(v-b[i]) < 1e-6));
  // UE angles in the preview are roll, pitch, yaw. Rotation precedes translation.
  near(partMesh(box).worldCorners[0],[6,-3,2]);
  near(partMesh({...box,rotation:[0,90,0]}).worldCorners[0],[5,-2,0]);
  near(partMesh({...box,rotation:[90,0,0]}).worldCorners[0],[1,-1,5]);
  const pair = comparisonScenes([box],[sphere]);
  near(pair.lo,[-3,-3,2]);
  near(pair.hi,[6,3,10]);
  const view = camera(pair,400,380,-1,.45,1);
  assert.ok(view.scale>0 && view.distance>pair.span);
  near(view.origin,[1.5,0,6]);
  assert.equal(camera(pair,400,380,-1,.45,2).scale,2*view.scale);
  // Regression for a narrow lower cylinder poking through a wide lid on the
  // Canvas fallback. A depth test must be independent of submission order.
  const stem = {...box, shape:"cylinder", color:[1,0,0], size:[60,60,50], location:[0,0,25]};
  const lid = {...stem, color:[0,1,0], size:[100,100,10], location:[0,0,55]};
  const stack = comparisonScenes([stem,lid],[lid,stem]);
  const angled = camera(stack,180,180,-.96,.47,1);
  const render = (scene,cam) => {
    const image = {width:180,height:180,data:new Uint8ClampedArray(180*180*4)};
    rasterizeMeshes(image,scene,cam,null);
    return image.data;
  };
  const pixels=render(stack.scenes[0],angled);
  assert.deepEqual(pixels,render(stack.scenes[1],angled));
  assert.ok(pixels.some((v,i)=>v && i%4===0) && pixels.some((v,i)=>v && i%4===1));
  const overhead=render(stack.scenes[0],camera(stack,180,180,0,Math.PI/2,1));
  assert.ok(overhead.some((v,i)=>v && i%4===1));
  assert.ok(!overhead.some((v,i)=>v && i%4===0), "上方顶盖必须遮住下方窄柱");
  for (const shape of ["sphere","cylinder","cone"]) {
    const mesh = partMesh({...sphere,shape,size:[8,6,2]});
    assert.ok(mesh.worldNormals.every(n => Math.abs(Math.hypot(...n)-1)<1e-6));
    for (const face of mesh.worldFaces) {
      assert.ok(face.idx.every(i=>mesh.worldCorners[i]));
      assert.ok([face.nx,face.ny,face.nz].every(Number.isFinite));
    }
  }
}

async function checkSolidViewGuards() {
  const { drawSolidView } = await import(pathToFileURL(path.join(staticDir, "studio", "solid_view.mjs")));
  const fakeCtx = { canvas: { width: 0, height: 0 }, drawImage() {} };
  const dummyData = { bakedBoxes: [{}], bakedPolygons: [], span: 1000 };
  const dummyView = { width: 400, height: 300, distance: 2000, scale: 1 };
  assert.equal(drawSolidView(fakeCtx, dummyData, dummyView), false, "0 尺寸画布应安全退回 Canvas 2D");
  assert.equal(drawSolidView({ canvas: { width: 400, height: 300 } }, { ...dummyData, span: NaN }, dummyView), false, "NaN span 应安全退回");
  assert.equal(drawSolidView({ canvas: { width: 400, height: 300 } }, { ...dummyData, bakedPolygons: [{}] }, dummyView), false, "含自由多边形应保留 Canvas 2D 路径");
}

(async function () {
  await checkStateModule();
  await setup();
  checkUndo();
  await checkApproval();
  await checkSync();
  await checkManualSync();
  await checkExecScope();
  await checkIncremental();
  await checkViewport();
  await checkInteractions();
  await checkDrafts();
  checkPreviewSelection();
  await checkSolidViewGuards();
  await checkSculptGeometry();
  await import(pathToFileURL(path.join(__dirname, "kit_viewport_checks.mjs")));
  await import(pathToFileURL(path.join(__dirname, "kit_editor_checks.mjs")));
  await import(pathToFileURL(path.join(__dirname, "kit_gizmo_checks.mjs")));
  console.log("studio regression checks passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
