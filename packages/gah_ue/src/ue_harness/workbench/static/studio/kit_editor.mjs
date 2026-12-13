// Only the blueprint is persisted. The mesh cache and any tentative edit are
// scoped to the current drawing, never added to the draft or undo stack.
const replaceKit = (kits, kit) => [...kits.filter(k => k.entity_uid !== kit.entity_uid), kit];
const hex = rgb => "#" + rgb.slice(0, 3).map(c =>
  Math.round(Math.max(0, Math.min(1, c)) * 255).toString(16).padStart(2, "0")).join("");
const issues = {
  KIT_OUT_OF_BOUNDS: "超出原物体范围，请减小尺寸或移回边界内。",
  KIT_INTERSECTION: "与其他部件重叠过多，请调整尺寸或位置。",
  KIT_FLOATING: "有部件失去支撑，请检查高度和位置。",
  TARGET_LOCKED: "请先解锁所属物体。",
};
const tools = [
  ["location", "move", "移动", "W", "相对物体底部中心 · UE 世界轴"],
  ["rotation", "rotate", "旋转", "E", "绕部件中心旋转 · X 横滚 / Y 俯仰 / Z 偏航"],
  ["size", "scale", "缩放", "R", "沿部件局部轴缩放 · 中心位置不变"],
];
const pretty = n => String(Number(n.toFixed(4)));

export function createKitEditor({
  studio, $, el, apiJson, notify, visibility, proposal, buildCompilePayload, canvasExecutionScope,
  redraw, renderSelectionBar, selectPreviewItem, compileNow, beforeEdit, applyOps, syncEntity, onReset,
}) {
  let kits = [], active = null, local = true, mode = "location";
  const frames = new WeakMap();
  // An edit outside the kit should not flash the old placeholder while
  // waiting for the next full compile. Track only inputs to its world frame.
  function frameKey(kit) {
    const sk = studio.sketch;
    return JSON.stringify([sk.canvas_id, sk.mode, sk.origin_cm, sk.floors,
      sk.primitives.filter(p => p.entity_uid === kit.entity_uid)]);
  }
  const busy = () => studio.interaction || studio.executing || studio.syncApplying || proposal.hasActiveProposal();
  const hostFor = kit => studio.sketch.primitives.find(p =>
    p.id === kit.host_id && p.entity_uid === kit.entity_uid && p.kit_blueprint);
  const available = kit => {
    const host = hostFor(kit);
    const members = studio.sketch.primitives.filter(p => p.entity_uid === kit.entity_uid);
    return host && !visibility.mode(host) && members.length === kit.member_ids.length &&
      members.every(p => kit.member_ids.includes(p.id) && p.lock !== "locked");
  };
  function current(s) {
    return active === s && studio.selectedItem?.id === s.kit.host_id &&
      s.scope === canvasExecutionScope() && available(s.kit);
  }
  function getSceneKits(sketch) {
    const preview = sketch === proposal.getPreviewSketch() ? proposal.getPreviewKit() :
      sketch === studio.sketch ? active?.live || active?.preview?.kit : null;
    return preview ? replaceKit(kits, preview) : kits;
  }
  function updateMode() {
    const button = $("btn-kit-mode");
    if (!button) return;
    button.hidden = !kits.length || studio.backendMode !== "ue5_live";
    button.setAttribute("aria-pressed", String(local));
    button.textContent = local ? "查看 UE" : "编辑部件";
    button.title = local ? "切换到 UE 实时画面，未应用的预览将丢弃" : "切回本地 3D，点选精修部件";
  }
  function compiled(next) {
    const previous = kits;
    kits = Array.isArray(next) ? next : [];
    if (!previous.length && !kits.length) return;
    for (const kit of kits) frames.set(kit, frameKey(kit));
    if (!previous.length) local = true;
    updateMode();
    redraw();
  }
  function reset() {
    if (!active) return false;
    clearTimeout(active.timer);
    active = null;
    onReset?.();
    redraw();
    return true;
  }
  function close() {
    if (!reset()) return false;
    renderSelectionBar();
    return true;
  }
  function changed() {
    const hadParts = kits.length;
    kits = kits.filter(k => frames.get(k) === frameKey(k));
    if (hadParts) updateMode();
    if (reset()) renderSelectionBar();
  }
  function commit(ops, meta, kit) {
    // markSketchChanged will invalidate all meshes. A validated, single-host
    // patch can be drawn immediately, until the complete compile returns.
    const previous = kits;
    const result = applyOps(ops, meta);
    if (result.applied && kit && hostFor(kit)) {
      local = true;
      compiled(replaceKit(previous, kit));
    }
    return result;
  }
  function select(ref, focus = false) {
    if (!ref) return reset();
    const kit = kits.find(k => k.entity_uid === ref.entity_uid);
    const part = kit?.parts.find(p => p.part_id === ref.part_id);
    if (!part || !available(kit) || busy()) {
      reset();
      notify("请确认物体未锁定并等待场景更新。", "info");
      return false;
    }
    if (active && active.kit.entity_uid === kit.entity_uid && current(active) &&
        (active.part.part_id === part.part_id || active.preview?.patch.edited_part_id === part.part_id)) return true;
    const focused = focus || (active?.focused && active.kit.entity_uid === ref.entity_uid);
    reset();
    beforeEdit();
    active = {kit, part, ref, scope:canvasExecutionScope(), seq:0, focused};
    local = true;
    updateMode();
    redraw();
    return true;
  }
  async function open(rec) {
    const scope = canvasExecutionScope();
    const uid = rec.entity_uid;
    if (!kits.some(k => k.entity_uid === uid)) await compileNow();
    if (scope !== canvasExecutionScope() || studio.selectedItem?.id !== rec.id || busy()) return;
    const kit = kits.find(k => k.entity_uid === uid);
    if (!kit?.parts.length || !available(kit)) return notify("请检查编译结果和整组锁定状态。", "info");
    if (!studio.liveVp.open) document.querySelector('[data-view-mode="orbit"]')?.click();
    selectPreviewItem(hostFor(kit), null, {
      kitPart:{entity_uid:uid, part_id:kit.parts[0].part_id}, focusKit:true,
    });
  }

  function getTransform() {
    const s = active;
    if (!s?.panel || !local || busy() || !current(s)) return null;
    const part = s.live?.parts.find(p => p.part_id === s.part.part_id) ||
      s.preview?.kit.parts.find(p => p.part_id === s.preview.patch.edited_part_id) || s.part;
    return {part, anchor:s.kit.anchor, mode, ref:s.ref};
  }
  function setMode(next) {
    if (!active || active.drag || !tools.some(([key]) => key === next)) return;
    mode = next;
    active.showMode();
    redraw();
  }
  function endTransform(cancelled = false) {
    const s = active;
    if (!s?.drag) return false;
    const drag = s.drag;
    s.drag = null;
    if (!current(s)) return close();
    s.lockInputs(false);
    if (cancelled || !drag.moved || busy()) s.rollback(drag);
    else s.validate(drag);
    return true;
  }

  function render(bar, rec) {
    if (active && (rec?.id !== active.kit.host_id || !current(active))) reset();
    const s = active;
    bar.classList.toggle("kit-editing", Boolean(s));
    if (!s) return false;
    if (s.panel?.parentNode === bar) return true;
    const {kit, part} = s;
    const panel = s.panel = el("div", "kit-inspector");
    const heads = el("div", "kit-group");
    const actions = el("div", "kit-group kit-actions");
    const message = el("span", "kit-hint");
    message.id = "kit-edit-status";
    message.setAttribute("role", "status");
    function status(text, error = false) {
      message.classList.toggle("is-error", error);
      message.title = text;
      message.textContent = text;
    }
    function button(id, label, click) {
      const b = el("button", "btn btn-xs", label);
      b.id = "btn-kit-" + id;
      b.type = "button";
      b.onclick = click;
      return b;
    }
    const picker = el("select", "text-input");
    picker.id = "kit-part";
    picker.setAttribute("aria-label", "选择部件");
    kit.parts.forEach((p, i) => {
      const option = el("option", "", (i + 1) + " · " + (p.role || p.shape) + " / " + p.part_id);
      option.value = p.part_id;
      picker.append(option);
    });
    picker.value = part.part_id;
    picker.onchange = () => {
      if (!current(s)) return;
      select({entity_uid:kit.entity_uid, part_id:picker.value});
      renderSelectionBar();
    };
    const color = el("input", "studio-custom-color");
    color.type = "color";
    color.id = "kit-color";
    color.title = "部件颜色";
    color.setAttribute("aria-label", color.title);
    const focus = button("focus", "", () => {
      s.focused = !s.focused;
      updateFocus();
      redraw();
    });
    function updateFocus() {
      focus.textContent = s.focused ? "全景" : "聚焦";
      focus.setAttribute("aria-pressed", String(Boolean(s.focused)));
    }
    updateFocus();
    heads.append(el("b", "kit-tag", "部件"), picker, color, focus);
    panel.append(heads);
    const fields = {}, switches = {}, groups = {};
    const modes = el("div", "kit-group kit-modes");
    modes.setAttribute("role", "group");
    modes.setAttribute("aria-label", "三轴操纵器");
    const metrics = el("div", "kit-metrics");
    panel.append(modes);
    for (const [key, id, title, shortcut, description] of tools) {
      const toggle = switches[key] = button(id, title, () => setMode(key));
      toggle.title = description + "（" + shortcut + "）";
      toggle.setAttribute("aria-keyshortcuts", shortcut);
      toggle.append(el("kbd", "", shortcut));
      modes.append(toggle);
      const label = key === "location" ? "位置" : key === "size" ? "尺寸" : "旋转";
      const group = groups[key] = el("div", "kit-group kit-values");
      group.append(el("span", "kit-unit", label + (key === "rotation" ? " °" : " cm")));
      group.title = description;
      fields[key] = ["X", "Y", "Z"].map(axis => {
        const item = el("label", "kit-axis axis-" + axis.toLowerCase(), axis);
        const input = el("input", "text-input studio-sel-num");
        input.type = "number";
        input.id = "kit-" + key + "-" + axis.toLowerCase();
        input.setAttribute("aria-label", "部件" + label + " " + axis + (key === "rotation" ? "（度）" : "（厘米）"));
        input.addEventListener("focus", () => setMode(key));
        input.step = "any";
        if (key === "size") input.min = "0.1";
        item.append(input);
        group.append(item);
        return input;
      });
      metrics.append(group);
    }
    s.showMode = () => {
      for (const key of Object.keys(fields)) {
        switches[key].setAttribute("aria-pressed", String(key === mode));
        groups[key].classList.toggle("is-current", key === mode);
      }
    };
    s.showMode();
    const revert = button("reset", "还原", () => restore());
    const apply = button("apply", "应用到画板", () => {
      if (busy() || !current(s) || !s.preview || s.drag) return;
      const {patch, kit:next} = s.preview;
      const focused = s.focused;
      const result = commit(patch.ops, {summary:"部件已更新，可撤销。", skipAutoExec:true}, next);
      if (!result.applied) return;
      select({entity_uid:next.entity_uid, part_id:patch.edited_part_id}, focused);
      renderSelectionBar();
      active?.status?.("已应用到画板 · Ctrl+Z 撤销");
    });
    apply.classList.add("sel-primary-action");
    const sync = button("sync", "同步此物体", () => {
      if (!busy() && current(s) && !s.dirty && !s.drag) syncEntity(kit.entity_uid);
    });
    sync.hidden = studio.backendMode !== "ue5_live";
    const exit = button("exit", "返回整体", close);
    exit.title = "退出部件编辑，舍弃未应用的预览（Esc）";
    actions.append(revert, apply, sync, exit);
    s.status = status;
    metrics.append(message);
    panel.append(actions, metrics);

    function invalidate(keepLive = false) {
      clearTimeout(s.timer);
      s.seq++;
      apply.disabled = true;
      const redrawMesh = s.preview || s.live;
      s.preview = null;
      if (!keepLive) s.live = null;
      if (redrawMesh) redraw();
    }
    function restore() {
      if (s.drag) return;
      invalidate();
      for (const key of Object.keys(fields)) fields[key].forEach((input,i) => {
        input.value = pretty(part[key][i]);
        input.defaultValue = input.value;
      });
      color.value = hex(part.color);
      s.dirty = sync.disabled = false;
      revert.disabled = true;
      status("拖动彩轴 · Shift 吸附");
      s.valid = snapshot();
    }
    const inputs = Object.values(fields).flat();
    function snapshot() {
      return {values:inputs.map(node => node.value), color:color.value, preview:s.preview,
        live:s.live, text:message.textContent, dirty:s.dirty};
    }
    s.lockInputs = locked => {
      for (const el of [...inputs, ...Object.values(switches), picker, color, focus, revert]) el.disabled = locked;
    };
    s.begin = () => {
      const target = getTransform();
      if (!target || s.drag) return false;
      // Snapshot the uncommitted inspector too. Escape must preserve earlier
      // changes even when another request was still in flight at pointerdown.
      s.drag = {...snapshot(), start:target.part, moved:false};
      s.lockInputs(true);
      if (s.preview) {
        const currentPart = {...target.part, part_id:part.part_id};
        s.live = {...kit, parts:kit.parts.map(p => p === part ? currentPart : p)};
      }
      invalidate(true);
      s.dirty = sync.disabled = true;
      return true;
    };
    s.move = (key, xyz) => {
      const drag = s.drag;
      if (!drag || key !== mode || !current(s) || busy() || xyz.length !== 3 ||
          !xyz.every(n => Number.isFinite(n) && (key !== "size" || n >= 0.1))) return false;
      drag.moved = xyz.some((v,i) => v !== drag.start[key][i]);
      fields[key].forEach((input,i) => {
        if (xyz[i] !== drag.start[key][i]) input.value = pretty(xyz[i]);
        else input.value = drag.values[inputs.indexOf(input)];
      });
      // Keep the source part ID until validation resolves any procedural
      // split. This provisional mesh is never included in a compile payload.
      const tentative = {...drag.start, part_id:part.part_id, [key]:xyz.slice()};
      s.live = {...kit, parts:kit.parts.map(p => p === part ? tentative : p)};
      status("松开校验 · Esc 取消拖动");
      redraw();
      return true;
    };
    s.rollback = drag => {
      inputs.forEach((node,i) => { node.value = drag.values[i]; });
      color.value = drag.color;
      s.live = drag.live;
      s.preview = drag.preview;
      s.dirty = sync.disabled = drag.dirty;
      revert.disabled = !s.dirty;
      apply.disabled = !s.preview;
      status(drag.text);
      redraw();
      if (s.dirty && !s.preview) inputChanged(drag.live ? drag : null);
    };
    function inputChanged(drag = null) {
      if (!current(s) || s.drag) return;
      invalidate(Boolean(drag));
      s.dirty = sync.disabled = true;
      revert.disabled = false;
      function reject(reason) {
        if (drag) s.rollback(s.valid);
        status(drag ? "已回退。" + reason : reason, true);
      }
      const changes = {};
      for (const [key, inputs] of Object.entries(fields)) {
        // Retain full compiler precision on axes that were not touched.
        const values = inputs.map((input, i) => input.value === input.defaultValue ? part[key][i] : input.valueAsNumber);
        if (values.some(v => !Number.isFinite(v) || (key === "size" && v < 0.1))) {
          return reject("请输入完整数值，尺寸至少为 0.1 cm。");
        }
        if (values.some((v,i) => v !== part[key][i])) changes[key] = values;
      }
      if (color.value !== hex(part.color)) changes.color = color.value;
      if (!Object.keys(changes).length) return restore();
      const seq = s.seq;
      status("正在校验部件…");
      s.timer = setTimeout(async () => {
        if (!current(s) || seq !== s.seq) return;
        try {
          const {ok, data} = await apiJson("/api/workbench/studio/kit/edit", {method:"POST",
            body:{...buildCompilePayload(), entity_uid:kit.entity_uid, part_id:part.part_id, changes}});
          if (!current(s) || seq !== s.seq) return;
          if (!ok || !data?.ok) return reject(issues[data?.code] || data?.error || "未能预览，请检查修改。");
          const patch = data.studio_patch, next = data.scene_kits?.[0], op = patch?.ops?.[0];
          if (patch?.target_entity_uid !== kit.entity_uid || op?.id !== kit.host_id ||
              (!patch.expanded_parts && patch.edited_part_id !== part.part_id) ||
              patch.ops.length !== 1 || op.op !== "update_primitive" ||
              Object.keys(op.fields || {}).length !== 1 ||
              op.fields?.kit_blueprint?.entity_uid !== kit.entity_uid ||
              next?.entity_uid !== kit.entity_uid || next.host_id !== kit.host_id || !available(next) ||
              !next.parts.some(p => p.part_id === patch.edited_part_id)) {
            return reject("预览与当前物体不匹配，请重新选择。");
          }
          s.live = null;
          s.preview = {kit:next, patch};
          apply.disabled = false;
          status(patch.expanded_parts ? "预览中 · 应用后关联结构将拆为独立部件" : "预览中 · 尚未应用到画板");
          s.valid = snapshot();
          redraw();
        } catch (err) {
          if (current(s) && seq === s.seq) reject("预览失败：" + err.message);
        }
      }, drag ? 0 : 150);
    }
    s.validate = inputChanged;
    panel.addEventListener("input", ev => { if (ev.target !== picker) inputChanged(); });
    restore();
    bar.replaceChildren(panel);
    bar.classList.remove("hidden");
    return true;
  }
  function bind() {
    function switchMode(value) {
      if (!kits.length || studio.backendMode !== "ue5_live") return;
      local = value;
      if (!value) close();
      updateMode();
      redraw();
    }
    $("btn-kit-mode")?.addEventListener("click", () => {
      switchMode(!local);
      if (!local) $("btn-ue-vp-refresh")?.click();
    });
    for (const id of ["btn-ue-vp-refresh", "btn-ue-vp-reset"]) {
      $(id)?.addEventListener("click", () => switchMode(id === "btn-ue-vp-reset"), true);
    }
    document.querySelector?.('[data-ue-vp-preset="current"]')?.addEventListener("click", () => switchMode(false), true);
    document.querySelector?.('[data-view-mode="plan"]')?.addEventListener("click", close);
  }
  return {getSceneKits, compiled, changed, commit, open, select, render, close, bind,
    getTransform, setMode, beginTransform:() => active?.begin?.() || false,
    updateTransform:(key,xyz) => active?.move?.(key,xyz) || false, endTransform,
    cancelTransform:() => endTransform(true),
    isOpen:() => Boolean(active), isDirty:() => Boolean(active?.dirty), forceLocalParts:() => local,
    focusKitUid:() => active?.focused ? active.kit.entity_uid : null,
    getSelectedPart:() => active?.preview && !active.live ?
      {entity_uid:active.kit.entity_uid, part_id:active.preview.patch.edited_part_id} : active?.ref || null};
}
