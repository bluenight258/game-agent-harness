import { deepClone } from "./state.mjs";

export function createSync({
  studio, $, el, notify, apiJson, canvasExecutionScope, getActiveParams, normalizeClientSketch,
  pushUndoSnapshot, updateHistoryButtons, preserveSelectionIfExists, markSketchChanged,
  scheduleRenderCanvas, triggerLiveViewportAutoRefresh, renderFloorBar, syncModeControls,
  renderSelectionBar, updateCursorStatus, updateExecuteMeta, updateCollabSummaryPill,
  isPanelBusy,
}) {
  function countSelectedSyncItems(payload) {
    const diff = (payload && payload.diff) || {};
    const items = []
      .concat(diff.modified || [])
      .concat(diff.added || [])
      .concat(diff.removed || []);
    return items.filter(function (item) {
      return studio.syncSelectedIds[item.id] !== false;
    }).length;
  }

  function clearSyncDiff() {
    if (!studio.lastSyncPayload) return false;
    studio.lastSyncPayload = null;
    renderSyncDiffPanel();
    return true;
  }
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
      panel.appendChild(el("div", "muted-note", diff.summary || "未发现可合并的差异。"));
    } else {
      const list = el("div", "studio-sync-diff-list");
      allItems.forEach(function (item) {
        const row = el("label", "studio-sync-item");
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = studio.syncSelectedIds[item.id] !== false;
        chk.addEventListener("change", function () {
          studio.syncSelectedIds[item.id] = Boolean(chk.checked);
          const mBtn = $("btn-studio-sync-merge");
          if (mBtn) mBtn.disabled = countSelectedSyncItems(studio.lastSyncPayload) === 0;
        });
        row.appendChild(chk);

        const safeType = item.change_type === "added" ? "added" : item.change_type === "removed" ? "removed" : "modified";
        const badgeTxt = safeType === "added" ? "新增" : safeType === "removed" ? "删除" : "修改";
        row.appendChild(el("span", "studio-sync-item-badge " + safeType, badgeTxt));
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
    mergeBtn.disabled = allItems.length === 0 || countSelectedSyncItems(payload) === 0;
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
    if (studio.syncApplying || studio.incrementalPlan) return;
    if (isPanelBusy?.()) {
      notify("请先关闭当前精修/提案面板，再应用同步。", "info");
      return;
    }
    const payload = studio.lastSyncPayload;
    if (!payload || !payload.synced_sketch) return;
    const stale = function () {
      if (payload === studio.lastSyncPayload && payload.scope === syncScope() &&
          !studio.interaction && !studio.executing && !studio.incrementalPlan && !payload.truncated) return false;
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
      studio.sketch = normalizeSyncedSketch(res.data.merged_sketch);
      studio.selectedItem = null;
      studio.lastSyncPayload = null;
      renderSyncDiffPanel();
      renderFloorBar();
      syncModeControls();
      const sum = res.data.applied_summary || {};
      const counts = diff.counts || {};
      const complete = mergeMode === "replace" || ["added", "modified", "removed"].every(function (kind) {
        return (sum["applied_" + kind] || 0) === (counts[kind] || 0);
      });
      resetSyncScope();
      markSketchChanged(false, { keepUeFresh: complete });
      renderSelectionBar();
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
    } catch (err) {
      notify("应用同步异常：" + (err && err.message ? err.message : String(err)), "error");
    } finally {
      studio.syncApplying = false;
      if (mergeBtn) mergeBtn.disabled = !studio.lastSyncPayload || countSelectedSyncItems(studio.lastSyncPayload) === 0;
      if (replaceBtn) replaceBtn.disabled = !studio.lastSyncPayload?.synced_sketch;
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
    const connOpenBtn = $("btn-conn-open-ue");
    const connSplitBtn = $("btn-conn-split-ue");
    if (openBtn) openBtn.disabled = true;
    if (splitBtn) splitBtn.disabled = true;
    if (connOpenBtn) connOpenBtn.disabled = true;
    if (connSplitBtn) connSplitBtn.disabled = true;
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
      if (connOpenBtn) connOpenBtn.disabled = false;
      if (connSplitBtn) connSplitBtn.disabled = false;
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
      studio.incrementalPlan?.plan?.plan_id || Boolean(studio.incrementalPlan),
    ]);
  }

  function normalizeSyncedSketch(sketch) {
    // A UE readback describes geometry, not a new local canvas.
    const canvasId = studio.sketch.canvas_id;
    const normalized = normalizeClientSketch(sketch);
    if (canvasId) normalized.canvas_id = canvasId;
    return normalized;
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
    // 标签页不可见、工作台非激活、用户正在拖拽交互、面板打开或执行直出期间自动避让，防止冲突与浪费资源
    const ws = $("view-workspace");
    if (
      (typeof document !== "undefined" && document.hidden) ||
      (ws && !ws.classList.contains("active")) ||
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
          floor_scope: params.floor_scope || "all",
          spawn_custom_placeholders: params.spawn_custom_placeholders !== false,
          last_fingerprint: studio.liveSyncFingerprint || "",
          include_untagged: Boolean(studio.syncIncludeUntagged),
          auto_merge: !studio.ueDirty && !studio.incrementalPlan && !isPanelBusy?.(),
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
      if (data.truncated || studio.ueDirty || studio.incrementalPlan || isPanelBusy?.()) {
        const reason = data.truncated
          ? (data.warnings || [])[0] || "场景回传不完整，暂停自动合并"
          : isPanelBusy?.() ? "提案或实体面板已打开，自动合并已暂停"
          : studio.incrementalPlan ? "增量计划待确认，自动合并已暂停"
          : studio.vpFrameStale ? "画板有未同步修改，生成到 UE5 或手动回读后继续合并"
          : "已部分同步，视口继续刷新，自动合并已暂停";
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
        studio.sketch = normalizeSyncedSketch(nextSketch);
        studio.selectedItem = preserveSelectionIfExists(studio.selectedItem);

        const expireTs = Date.now() + 2000;
        const cids = Array.isArray(data.changed_ids) ? data.changed_ids : [];
        cids.forEach(function (id) {
          studio.ueHighlightIds[id] = expireTs;
        });

        renderFloorBar();
        markSketchChanged(true, { keepUeFresh: true });
        renderSelectionBar();
        updateExecuteMeta();
        updateHistoryButtons();
        updateCursorStatus();
        updateCollabSummaryPill();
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

  async function syncFromUE() {
    if (studio.syncLoading || studio.syncApplying) return;
    if (studio.incrementalPlan) {
      notify("请先应用或取消增量计划，再从 UE 同步。", "info");
      return;
    }
    if (isPanelBusy?.()) {
      notify("请先关闭当前精修/提案面板，再从 UE 同步。", "info");
      return;
    }
    if (studio.sketch && studio.sketch.mode === "elevation_xz") {
      notify("UE5 双向同步仅支持俯视 XY 关卡平面模式，请先切换至「俯视 XY · 关卡白盒」后再同步。", "info");
      return;
    }
    const scope = syncScope();
    studio.syncLoading = true;
    studio.lastSyncPayload = null;
    renderSyncDiffPanel();
    const btn = $("btn-studio-sync-ue");
    const vpBtn = $("btn-ue-vp-sync");
    const wasDisabled = vpBtn?.disabled;
    if (vpBtn) vpBtn.disabled = true;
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
          floor_scope: params.floor_scope || "all",
          spawn_custom_placeholders: params.spawn_custom_placeholders !== false,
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
    } catch (err) {
      notify("UE 场景同步异常：" + (err && err.message ? err.message : String(err)), "error");
    } finally {
      studio.syncLoading = false;
      if (vpBtn) vpBtn.disabled = wasDisabled;
      if (btn) {
        btn.disabled = false;
        btn.textContent = origText || "从 UE 同步";
      }
    }
  }

  return {
    controlUeWindow, scheduleAutoFocusUeCamera, focusUeCameraNow, resetSyncScope, clearSyncDiff,
    stopUeLiveSyncLoop, pollUeLiveSyncOnce, startUeLiveSyncLoop, syncFromUE, applySyncToCanvas,
  };
}
