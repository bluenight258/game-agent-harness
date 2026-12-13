import { deepClone, makeUid } from "./state.mjs";

export function createShortcuts({
  objectTools, visibility, kitEditor, kitGizmo, newEntityUid,
  proposal, entityTools, cancelIncremental, clearSyncDiff, cancelActiveInteraction,
  studio, $, notify, getDraftSession, setFxInteractiveBusy, scheduleRenderCanvas,
  cancelPendingPolyClick, commitFreeformEntity, markSketchChanged, deleteSketchEntity,
  findSelectedRecord, renderSelectionBar, closeInlineLabelEditor, setActiveTool, closeFloorPopover,
  closeDockSubpop, focusUeCameraNow, pushUndoSnapshot, performUndo, performRedo,
}) {
  let consumedEscape = false;

  function hasOpenTopbarPopover() {
    for (const id of ["studio-draft-menu", "ue-conn-popover", "appearance-popover"]) {
      const node = $(id);
      if (node && !node.classList?.contains?.("hidden")) return true;
    }
    const opts = $("view-options");
    if (opts && opts.hidden === false) return true;
    const flBar = $("studio-floor-bar");
    if (flBar && flBar.classList?.contains?.("is-popover-open")) return true;
    const dlg = $("editor-dialog");
    if (dlg && dlg.open) return true;
    return false;
  }

  function captureStudioKeydown(ev) {
    if (ev.defaultPrevented || ev.isComposing || ev.keyCode === 229) return false;
    const menuOpen = objectTools?.()?.isMenuOpen?.();
    if (ev.key !== "Escape") {
      const command = (ev.ctrlKey || ev.metaKey) && String(ev.key || "").toLowerCase();
      if (!menuOpen && kitGizmo?.dragging()) {
        if (["Shift", "Control", "Alt", "Meta"].includes(ev.key)) return false;
        ev.preventDefault();
        ev.stopImmediatePropagation?.();
        if (command === "z" && !ev.repeat) kitGizmo.cancel();
        return true;
      }
      // In part mode the underlying selection is a whole entity. Never route
      // destructive commands to it. Keep native field editing intact.
      if (!menuOpen && !(kitEditor?.isOpen() && (ev.key === "Delete" ||
          ev.key === "Backspace" || command === "d"))) return false;
      // Tab 可能移到输入框，仍需拦截保存、命令面板和视图切换，但应允许文本编辑。
      const appWide = command === "s" || command === "k" || (ev.altKey && ["1", "2", "3"].includes(ev.key));
      if (shortcutsBlocked(ev, "global", appWide)) return false;
      // 悬停只预览候选，不能让画布或全局快捷键作用于旧选中项。
      // 保留 Tab、Enter、空格等原生按钮操作，避免 Ctrl+D/S 等触发浏览器操作。
      if (ev.key === "Delete" || ev.key === "Backspace" || ["d", "k", "s", "y", "z"].includes(command)) {
        ev.preventDefault();
      }
      ev.stopImmediatePropagation?.();
      return true;
    }
    const hasBottomOrInteraction = Boolean(
      kitEditor?.isOpen() || entityTools.isOpen() || studio.incrementalPlan || studio.lastSyncPayload || studio.interaction
    );
    if (!menuOpen && !hasBottomOrInteraction && !(consumedEscape && ev.repeat)) return false;
    const ws = $("view-workspace");
    if ((ws && !ws.classList.contains("active")) ||
        document.querySelector?.(".modal:not(.hidden)") ||
        document.querySelector?.("dialog[open]") || $("editor-dialog")?.open) return false;
    if (hasOpenTopbarPopover() || studio.dockOpenGroup) return false;
    ev.preventDefault();
    ev.stopImmediatePropagation?.();
    ev.stopPropagation?.();
    if (!ev.repeat || !consumedEscape) handleEscape();
    consumedEscape = true;
    return true;
  }

  function shortcutsBlocked(ev, scope, includeInputs = false) {
    if (ev.defaultPrevented || ev.isComposing || ev.keyCode === 229 || studio.pendingLabelWorld !== null) return true;
    const ws = $("view-workspace");
    if (ws ? !ws.classList.contains("active") : scope !== "canvas") return true;
    if (document.querySelector?.(".modal:not(.hidden)")) return true;
    if (document.querySelector?.("dialog[open]") || $("editor-dialog")?.open) return true;
    return !includeInputs && Boolean(ev.target?.closest?.('input, textarea, select, [contenteditable="true"], [contenteditable=""]'));
  }

  function bindCanvasShortcuts(canvas) {
    canvas.addEventListener("keydown", function (ev) {
      if (captureStudioKeydown(ev)) return;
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
          if (src && !visibility.mode(src) && !visibility.only.size) {
            ev.preventDefault();
            const members = studio.sketch.primitives.filter(p => p.entity_uid === src.entity_uid);
            if (members.length > 1 && members.some(p => p.kit_blueprint)) {
              return notify("不能单独复制精修物体中的一个图元。", "info");
            }
            const step = Number(studio.sketch.grid_cm || 100);
            const dup = deepClone(src);
            dup.id = makeUid(String(src.kind || "p").slice(0, 2));
            delete dup.copied_from;
            delete dup.entity_uid;
            if (dup.kit_blueprint) dup.kit_blueprint.entity_uid = dup.entity_uid = newEntityUid();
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
            markSketchChanged(false);
            renderSelectionBar();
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
      document.addEventListener("keydown", captureStudioKeydown, true);
      document.addEventListener("keyup", function (ev) {
        if (ev.key === "Escape") consumedEscape = false;
      }, true);
      document.addEventListener("keydown", function (ev) {
        const lowKey = String(ev.key || "").toLowerCase();
        // 输入框内按 Ctrl+S 也直接触发保存草稿，避免触发浏览器“网页另存为”。
        if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && !ev.shiftKey && lowKey === "s") {
          if (ev.defaultPrevented || ev.isComposing || ev.keyCode === 229 || studio.pendingLabelWorld !== null) return;
          const ws = $("view-workspace");
          if (ws ? !ws.classList.contains("active") : true) return;
          if (document.querySelector?.(".modal:not(.hidden)") ||
              document.querySelector?.("dialog[open]") || $("editor-dialog")?.open) return;
          if (getDraftSession()) {
            ev.preventDefault();
            ev.stopPropagation?.();
            if (!studio.interaction && !ev.repeat) $("btn-draft-save")?.click?.();
            return;
          }
        }
        if (shortcutsBlocked(ev, "global")) return;
        if (hasOpenTopbarPopover()) return;
        if (!ev.ctrlKey && !ev.metaKey && !ev.altKey && !ev.shiftKey && kitEditor?.isOpen() &&
            ["w","e","r"].includes(lowKey)) {
          if (!ev.repeat) kitEditor.setMode({w:"location", e:"rotation", r:"size"}[lowKey]);
          ev.preventDefault();
          return;
        }

        if ((ev.ctrlKey || ev.metaKey) && !ev.altKey) {
          if (lowKey === "z") {
            ev.preventDefault();
            ev.stopPropagation?.();
            const selBar = $("studio-selection-bar");
            const activeInSelBar = Boolean(selBar && document.activeElement && selBar.contains?.(document.activeElement));
            if (ev.shiftKey) performRedo();
            else performUndo();
            if (activeInSelBar || (typeof document !== "undefined" && document.activeElement === document.body)) {
              $("studio-canvas")?.focus?.({ preventScroll: true });
            }
            return;
          }
          if (lowKey === "y") {
            ev.preventDefault();
            ev.stopPropagation?.();
            const selBar = $("studio-selection-bar");
            const activeInSelBar = Boolean(selBar && document.activeElement && selBar.contains?.(document.activeElement));
            performRedo();
            if (activeInSelBar || (typeof document !== "undefined" && document.activeElement === document.body)) {
              $("studio-canvas")?.focus?.({ preventScroll: true });
            }
            return;
          }
          return;
        }
        if (ev.altKey) return;
        if (!studio.interaction && !hasOpenTopbarPopover() && (lowKey === "h" || lowKey === "i")) {
          if (!ev.repeat && objectTools()?.shortcut(lowKey, ev.shiftKey)) ev.preventDefault();
          return;
        }

        if (ev.key === "Delete" || ev.key === "Backspace") {
          // A pending request disables its submit button and can leave focus on the page.
          // Keep deletion away from the selected source until review is closed.
          if (studio.interaction || entityTools.isOpen() || proposal.hasActiveProposal()) {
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
    if (kitGizmo?.cancel()) return true;
    // 严格按自顶向下视觉层级逐层关闭：先瞬态浮层与进行中的交互，再业务面板/提案，最后清空选中
    if (objectTools?.()?.isMenuOpen?.()) {
      objectTools().closeMenu();
      return true;
    }
    let closedPopover = false;
    const flBar = $("studio-floor-bar");
    if (flBar && flBar.classList.contains("is-popover-open")) {
      closeFloorPopover();
      closedPopover = true;
    }
    if (studio.dockOpenGroup) {
      closeDockSubpop();
      closedPopover = true;
    }
    if (closedPopover) return true;
    if (studio.pendingLabelWorld !== null) {
      closeInlineLabelEditor();
      return true;
    }
    if (studio.interaction) {
      if (studio.interaction.type === "draw_poly_click") {
        cancelPendingPolyClick();
      } else {
        cancelActiveInteraction?.();
      }
      return true;
    }
    if (kitEditor?.close()) return true;
    if (entityTools.close()) return true;
    if (studio.incrementalPlan) {
      cancelIncremental();
      return true;
    }
    if (proposal.hasActiveProposal()) return proposal.discardProposal();
    if (studio.lastSyncPayload && typeof clearSyncDiff === "function") {
      clearSyncDiff();
      return true;
    }
    if (objectTools()?.escape()) return true;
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
