// Keep the preview bound to its originating canvas. Only the server generates UE scripts.
const reasons = {
  generation_params: "生成参数或配色改变",
  layout: "楼层高度或布局改变",
  slab_bbox: "自动楼板边界改变",
  structural_geometry: "墙体、门窗或楼板需要联动",
  linked_floors: "楼梯或洞口影响相邻楼层",
  fusion_membership: "融合块成员或跨层关联改变",
};
const choices = [
  ["canvas_wins", "保留画板覆盖 UE5"],
  ["ue_wins", "保留 UE5 同步回画板"],
  ["skip", "跳过"],
];
const count = values => Array.isArray(values) ? values.length : Number(values) || 0;

export function createIncremental({
  studio, $, el, notify, apiJson, canvasExecutionScope, getActiveParams, buildCompilePayload,
  pushUndoSnapshot, normalizeClientSketch, preserveSelectionIfExists, markSketchChanged,
  syncModeControls, renderSelectionBar, scheduleRenderCanvas, triggerLiveViewportAutoRefresh, cancelPendingAutoExec,
  executeRecipeToUe, resetSyncScope, renderSceneStatus, updateExecuteMeta, updateCollabSummaryPill,
  updateHandoffBanner, invalidateViewportRequests, scheduleAiExec, focusUeCameraNow, captureViewportNow, bridge,
  proposal,
}) {
  const scope = () => JSON.stringify([canvasExecutionScope(), studio.sketch]);
  const panel = () => $("studio-incremental-panel");

  function cancel() {
    if (!studio.incrementalPlan) return false;
    studio.incrementalPlan = null;
    const node = panel();
    if (node) {
      node.classList.add("hidden");
      node.hidden = true;
      node.replaceChildren();
    }
    return true;
  }

  function invalidate() {
    if (studio.incrementalPlan && studio.incrementalPlan.scope !== scope()) {
      cancel();
      notify("画板或生成范围已变更，原计划已取消。请重新生成。", "info");
    }
  }

  function status(message, failed = false) {
    const box = $("studio-exec-status");
    if (box) {
      box.classList.remove("hidden", "pass", "fail");
      box.classList.add(failed ? "fail" : "pass");
      box.textContent = message;
    }
    notify(message, failed ? "error" : "success");
  }

  async function request(step, body) {
    const url = step === "plan" ? "/api/workbench/studio/incremental/plan" : "/api/workbench/studio/incremental/apply";
    const res = await apiJson(url, { method: "POST", body });
    const data = res.data || {};
    if (!res.ok || !data.ok) {
      if (data.code === "VERSION_HEAD_CONFLICT") {
        throw new Error("版本历史已更新，请重新打开版本面板后再恢复。");
      }
      if (data.code === "TARGET_SCOPE_VIOLATION") {
        throw new Error("当前修改会影响相邻或关联对象，无法单实体局部同步，请执行全量同步。");
      }
      if (data.code === "FALLBACK_CONFIRMATION_REQUIRED") {
        throw new Error("本次同步需要重建关联结构，请先勾选确认后再执行。");
      }
      if (data.code === "STALE_PLAN") {
        throw new Error("计划已过期，画板或场景可能已变更。请重新生成。");
      }
      if (res.status === 409) {
        throw new Error(data.error || "场景状态存在冲突，请重新检查后再同步。");
      }
      if (data.code === "INCOMPLETE_PROBE" || res.status === 422) {
        throw new Error("场景回读不完整，已暂停同步。请检查连接或缩小生成范围后重试。");
      }
      throw new Error(data.error || "服务器未确认增量同步。");
    }
    return data;
  }

  function showPreview(plan, startScope, options) {
    const node = panel();
    if (!node) throw new Error("找不到增量确认面板，已暂停执行。");
    const pending = { options, plan, scope: startScope, selects: new Map(), confirm: null };
    studio.incrementalPlan = pending;
    node.replaceChildren();
    node.appendChild(el("h3", "", "确认增量生成"));
    if (plan.conflicts.length) {
      node.appendChild(el("p", "", "以下对象在画板与 UE5 中均有改动。默认跳过，不覆盖任一侧。"));
    }
    for (const conflict of plan.conflicts) {
      const uid = conflict.entity_uid;
      const members = studio.sketch.primitives.filter(p => p.entity_uid === uid);
      const first = members[0];
      const name = first ? [first.floor_id, first.name || first.kind, first.id].filter(Boolean).join(" · ")
        : conflict.name || conflict.label || uid;
      const row = el("label", "inc-conflict");
      row.appendChild(el("span", "", name + (members.length > 1 ? "（共 " + members.length + " 个图元）" : "")));
      const select = el("select");
      select.dataset.uid = uid;
      for (const [value, label] of choices) {
        const option = el("option", "", label);
        option.value = value;
        select.appendChild(option);
      }
      select.value = "skip";
      pending.selects.set(uid, select);
      row.appendChild(select);
      node.appendChild(row);
    }
    const submit = el("button", "btn btn-primary btn-xs", "确认执行");
    submit.id = "btn-inc-apply";
    submit.type = "button";
    if (plan.fallbacks.length) {
      const affected = new Set();
      for (const fallback of plan.fallbacks) {
        const uids = fallback.affected_uids || [];
        uids.forEach(uid => affected.add(uid));
        const reason = reasons[fallback.reason] || fallback.reason || "关联几何需要重建";
        node.appendChild(el("p", "inc-reason", reason + "，影响 " + uids.length + " 个对象。"));
      }
      const row = el("label", "inc-confirm");
      const checkbox = el("input");
      checkbox.type = "checkbox";
      checkbox.id = "inc-confirm-fallback";
      checkbox.checked = false;
      pending.confirm = checkbox;
      submit.disabled = true;
      checkbox.addEventListener("change", () => { submit.disabled = !checkbox.checked; });
      row.appendChild(checkbox);
      row.appendChild(el("span", "", "确认重建受影响范围（共 " + affected.size + " 个对象，保留上述决议）"));
      node.appendChild(row);
    }
    const dismiss = el("button", "btn btn-secondary btn-xs", "取消");
    dismiss.id = "btn-inc-cancel";
    dismiss.type = "button";
    dismiss.addEventListener("click", () => { if (studio.incrementalPlan === pending) cancel(); });
    submit.addEventListener("click", () => { if (studio.incrementalPlan === pending) return applyPending(); });
    const actions = el("div", "inc-actions");
    actions.appendChild(submit);
    actions.appendChild(dismiss);
    node.appendChild(actions);
    node.hidden = false;
    node.classList.remove("hidden");
    (pending.selects.values().next().value || pending.confirm)?.focus?.({ preventScroll: true });
    node.scrollIntoView?.({ block: "nearest" });
  }

  function mergePatch(patch) {
    if (!patch) return;
    const edits = new Map((patch.upsert || []).map(p => [p.id, p]));
    const removed = new Set([...(patch.delete_uids || []), ...(patch.delete || []).map(
      item => typeof item === "string" ? item : item.entity_uid || item.id
    )]);
    if (!edits.size && !removed.size) return;
    // Multiple fused members share a UID. Upsert by primitive ID, delete the complete UID group.
    const primitives = [];
    for (const p of studio.sketch.primitives) {
      if (removed.has(p.entity_uid) || removed.has(p.id)) continue;
      const edit = edits.get(p.id);
      primitives.push(edit ? { ...p, ...edit } : p);
      edits.delete(p.id);
    }
    primitives.push(...edits.values());
    const next = normalizeClientSketch({ ...studio.sketch, primitives });
    pushUndoSnapshot();
    studio.sketch = next;
    studio.selectedItem = preserveSelectionIfExists(studio.selectedItem);
    syncModeControls();
    markSketchChanged(false, { keepUeFresh: true });
    renderSelectionBar();
  }

  async function apply(plan, startScope, resolutions, confirm, { targetUid, restoreMeta }) {
    const result = await request("apply", {
      plan_id: plan.plan_id, base_revision: plan.base_revision,
      ...(restoreMeta && { restore_meta: restoreMeta }),
      resolutions, confirm_fallback: confirm,
    });
    studio.execSeq++;
    resetSyncScope();
    invalidateViewportRequests();
    if (scope() !== startScope || studio.interaction) {
      studio.markLocalEdit();
      renderSceneStatus();
      notify("执行期间画板已变化，已保留当前编辑。请重新生成。", "info");
      return;
    }
    mergePatch(result.canvas_patch);
    studio.acceptGeneration(getActiveParams());
    const skipped = count(result.skipped);
    const preserved = count(result.preserved);
    const hasUnmerged = (plan.actions || []).some(a => a.action === "preserve_ue");
    if (targetUid || result.partial || skipped || hasUnmerged) studio.markPartial();
    studio.lastHandoff = null;
    studio.includeHandoff = false;
    updateHandoffBanner();
    renderSceneStatus();
    updateExecuteMeta();
    updateCollabSummaryPill();
    status("增量同步完成：更新 " + count(result.applied) + " 项 · 保留 UE 精修 " + preserved +
      " 项" + (skipped ? " · 跳过 " + skipped + " 项" : "") + (studio.ueDirty ? " · 已暂停自动合并" : ""));
    triggerLiveViewportAutoRefresh();
    if (studio.cameraFollowEnabled) focusUeCameraNow({ silent: true, focusWhole: true });
    return "post_sync";
  }

  async function execute(task) {
    if (!studio.beginExecution()) return;
    cancelPendingAutoExec();
    const buttons = [$("btn-studio-execute"), $("btn-top-sync-ue")].filter(Boolean);
    const label = $("btn-top-sync-ue-label");
    buttons.forEach(b => { b.disabled = true; });
    if (label) label.textContent = "正在同步…";
    let outcome = false;
    try {
      outcome = await task();
    } catch (err) {
      cancel();
      status("增量同步未完成：" + err.message, true);
    } finally {
      studio.endExecution();
      // Frames drawn during the write suppress the handles. Repaint when
      // the editor becomes interactive, including after a failed request.
      scheduleRenderCanvas?.();
      if (label) label.textContent = "⚡ 生成到 UE5";
      buttons.forEach(b => { b.disabled = false; });
      if (studio.pendingAutoExec) {
        const next = studio.pendingAutoExec;
        studio.pendingAutoExec = null;
        scheduleAiExec(next, 120);
      }
    }
    if (outcome === "post_sync") {
      if (studio.autoCaptureAfterExec) {
        Promise.resolve().then(() => captureViewportNow(true, true)).catch(() => {});
      }
      Promise.resolve().then(() => bridge()?.refreshTelemetry?.()).catch(() => {});
    }
    if (outcome === true) return executeRecipeToUe();
  }

  function applyPending() {
    if (proposal?.hasActiveProposal?.()) {
      notify("请先应用或放弃当前 AI 提案。", "info");
      return;
    }
    invalidate();
    const pending = studio.incrementalPlan;
    if (!pending || studio.executing || studio.interaction || (pending.confirm && !pending.confirm.checked)) return;
    const resolutions = Object.fromEntries(Array.from(pending.selects, ([uid, sel]) => [uid, sel.value]));
    cancel();
    return execute(() => apply(pending.plan, pending.scope, resolutions, !!pending.confirm?.checked, pending.options));
  }

  function runIncrementalExecute({ targetUid, restoreMeta } = {}) {
    const options = { targetUid, restoreMeta };
    if (studio.executing || studio.interaction || studio.syncApplying || studio.syncLoading) return;
    if (proposal?.hasActiveProposal?.()) {
      notify("请先应用或放弃 AI 提案后再同步。", "info");
      return;
    }
    invalidate();
    if (studio.incrementalPlan) {
      panel()?.scrollIntoView?.({ block: "nearest" });
      return;
    }
    return execute(async () => {
      const { recipe_id, params, sketch, canvas_id } = buildCompilePayload();
      const startScope = scope();
      resetSyncScope();
      const plan = await request("plan", { recipe_id, params, sketch, canvas_id,
        ...(targetUid && { target_uid: targetUid }), ...(restoreMeta && { restore_meta: restoreMeta }) });
      if (scope() !== startScope || studio.interaction) {
        notify("画板已变化，请重新生成。", "info");
        return;
      }
      if (plan.base_revision === 0) {
        if (!targetUid) return true;
        notify("画板已更新，首次同步请手动生成完整场景。", "info");
        return;
      }
      if (!plan.plan_id || !Number.isInteger(plan.base_revision) || plan.base_revision < 1 ||
          !Array.isArray(plan.conflicts) || !Array.isArray(plan.fallbacks)) {
        throw new Error("计划信息不完整，请重新生成。");
      }
      if (plan.conflicts.length || plan.fallbacks.length) showPreview(plan, startScope, options);
      else if (!restoreMeta && Array.isArray(plan.actions) && plan.actions.length > 0 &&
               plan.actions.every(a => a.action === "noop")) {
        studio.acceptGeneration(getActiveParams());
        renderSceneStatus();
        updateExecuteMeta();
        status("增量同步完成：画板与场景完全一致，无变更已跳过。");
        return "post_sync";
      } else return await apply(plan, startScope, {}, false, options);
    });
  }

  return { runIncrementalExecute, applyPending, cancel, invalidate };
}
