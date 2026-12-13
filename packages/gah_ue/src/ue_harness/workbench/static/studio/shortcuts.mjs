import { deepClone, makeUid } from "./state.mjs";

export function createShortcuts({
  proposal, entityTools, cancelIncremental,
  studio, $, notify, getDraftSession, setFxInteractiveBusy, scheduleRenderCanvas,
  cancelPendingPolyClick, commitFreeformEntity, markSketchChanged, deleteSketchEntity,
  findSelectedRecord, renderSelectionBar, closeInlineLabelEditor, setActiveTool, closeFloorPopover,
  closeDockSubpop, focusUeCameraNow, pushUndoSnapshot, performUndo, performRedo,
}) {
  let consumedEscape = false;

  function consumeIncrementalEscape(ev) {
    if (ev.key !== "Escape" || ev.defaultPrevented || ev.isComposing || ev.keyCode === 229) return false;
    if (!entityTools.isOpen() && !studio.incrementalPlan && !(consumedEscape && ev.repeat)) return false;
    const ws = $("view-workspace");
    if ((ws && !ws.classList.contains("active")) || document.querySelector?.(".modal:not(.hidden)")) return false;
    ev.preventDefault();
    ev.stopImmediatePropagation?.();
    ev.stopPropagation?.();
    if (!ev.repeat || !consumedEscape) handleEscape();
    consumedEscape = true;
    return true;
  }

  function shortcutsBlocked(ev, scope) {
    if (ev.defaultPrevented || ev.isComposing || ev.keyCode === 229 || studio.pendingLabelWorld !== null) return true;
    const ws = $("view-workspace");
    if (ws ? !ws.classList.contains("active") : scope !== "canvas") return true;
    if (document.querySelector?.(".modal:not(.hidden)")) return true;
    return Boolean(ev.target?.closest?.('input, textarea, select, [contenteditable="true"], [contenteditable=""]'));
  }

  function bindCanvasShortcuts(canvas) {
    canvas.addEventListener("keydown", function (ev) {
      if (consumeIncrementalEscape(ev)) return;
      if (shortcutsBlocked(ev, "canvas")) return;
      if (ev.key === "Escape" && proposal.hasActiveProposal()) {
        ev.preventDefault();
        ev.stopPropagation?.();
        handleEscape();
        return;
      }
      if (ev.key === "Escape" && studio.interaction && studio.interaction.type === "draw_poly_click") {
        ev.preventDefault();
        ev.stopPropagation?.();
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
            delete dup.entity_uid;
            delete dup.entity_primary;
            if (dup.kind === "custom" || dup.kind === "cover") {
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
  }

  function bindGlobalShortcuts() {
    // 全局键盘守卫（支持无焦点依赖的 Ctrl+Z/Ctrl+Y/Delete 以及 Figma 单键 V/W/R/P/M/T/E/F，严格排除弹窗/输入法/折线中）
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      // Capture first, including when a conflict dropdown has focus.
      document.addEventListener("keydown", consumeIncrementalEscape, true);
      document.addEventListener("keyup", function (ev) {
        if (ev.key === "Escape") consumedEscape = false;
      }, true);
      document.addEventListener("keydown", function (ev) {
        if (shortcutsBlocked(ev, "global")) return;

        const lowKey = String(ev.key || "").toLowerCase();
        if ((ev.ctrlKey || ev.metaKey) && !ev.altKey) {
          if (lowKey === "s" && !ev.shiftKey && getDraftSession()) {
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

        if (ev.key === "Delete" || ev.key === "Backspace") {
          if (studio.interaction) {
            ev.preventDefault();
            return;
          }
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
  }

  function handleEscape() {
    if (entityTools.close()) return true;
    if (studio.incrementalPlan) {
      cancelIncremental();
      return true;
    }
    if (proposal.hasActiveProposal()) return proposal.discardProposal();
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
  }

  return { bindCanvasShortcuts, bindGlobalShortcuts, handleEscape };
}
