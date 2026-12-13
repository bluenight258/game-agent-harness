import { deepClone, finiteNumberOr } from "./state.mjs";

export function createHistory({
  studio, $, notify, cancelPendingAutoExec, cancelPendingPolyClick, cancelActiveInteraction, getActiveParams, normalizeClientSketch,
  hideFloorDeleteConfirm, renderFloorBar, markSketchChanged, syncModeControls,
  loadWorkspaceEntry, renderSlidersPanel, renderSelectionBar, closeInlineLabelEditor,
  updateExecuteMeta, updateCollabSummaryPill,
}) {
  const MAX_HISTORY = 40;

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
    markSketchChanged(false);
    renderSelectionBar();
    updateExecuteMeta();
    updateHistoryButtons();
    updateCollabSummaryPill();
  }

  function performUndo() {
    if (studio.executing || studio.syncApplying) return;
    if (studio.interaction) {
      if (studio.interaction.type === "draw_poly_click") {
        cancelPendingPolyClick();
      } else {
        cancelActiveInteraction?.();
      }
      return;
    }
    restoreHistory(studio.undoStack, studio.redoStack);
  }

  function performRedo() {
    if (studio.executing || studio.syncApplying) return;
    if (studio.interaction) {
      if (studio.interaction.type === "draw_poly_click") {
        cancelPendingPolyClick();
      } else {
        return;
      }
    }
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

  return {
    pushUndoSnapshot, updateHistoryButtons, syncSingleFloorHeightSlider, preserveSelectionIfExists,
    performUndo, performRedo, bindUndoToken, undoIfCurrent, snapshotWorkspace, workspaceUndoEntry,
  };
}
