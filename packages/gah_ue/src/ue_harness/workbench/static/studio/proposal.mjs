import { deepClone } from "./state.mjs";
import { createSculptReview } from "./sculpt_review.mjs";

function diffSketch(base, preview) {
  const addedIds = new Set(), modifiedItems = [], removedItems = [];
  const lines = [];
  for (const key of ["primitives", "zones", "labels"]) {
    const old = new Map(base[key].map(p => [p.id, p]));
    for (const p of preview[key]) {
      const before = old.get(p.id);
      old.delete(p.id);
      if (!before) {
        addedIds.add(p.id);
        lines.push([p, "#16c773", false]);
      } else if (JSON.stringify(before) !== JSON.stringify(p)) {
        modifiedItems.push({ before, after: p });
        lines.push([before, "#eab308", true], [p, "#eab308", false]);
      }
    }
    for (const p of old.values()) {
      removedItems.push(p);
      lines.push([p, "#f04455", true]);
    }
  }
  return { addedIds, modifiedItems, removedItems, lines };
}

// Share world-space outlines between the plan and orbit cameras.
export function drawProposalDiff(ctx, overlay, project, elevation, threeD = false) {
  if (!overlay) return;
  ctx.save();
  ctx.lineWidth = 3;
  for (const [p, color, dashed] of overlay.lines) {
    const wall = p.kind === "wall";
    const cx = wall ? (p.x1 + p.x2) / 2 : p.x + (p.w || 0)/2;
    const cy = wall ? (p.y1 + p.y2) / 2 : p.y + (p.h || 0)/2;
    // worldToScreen flips Y. Plan and elevation use opposite screen rotations.
    const angle = wall ? Math.atan2(p.y2-p.y1, p.x2-p.x1) : (elevation ? 1 : -1) * Number(p.angle_deg || 0) * Math.PI / 180;
    const c = Math.cos(angle), s = Math.sin(angle);
    const w = wall ? Math.hypot(p.x2-p.x1, p.y2-p.y1)/2 : p.w/2 || p.width_cm/2 || p.radius_cm || 28;
    const h = wall ? (p.thickness_cm || 30)/2 : p.h/2 || (elevation ? p.height_cm : p.depth_cm)/2 || p.radius_cm || 28;
    const corners = [[-w,-h],[w,-h],[w,h],[-w,h]];
    const ring = z => corners.map(([x,y]) => project(p, cx+x*c-y*s, cy+x*s+y*c, z));
    const base = ring(0);
    if (!base[0]) continue;
    ctx.strokeStyle = color;
    ctx.setLineDash(dashed ? [7, 5] : []);
    ctx.beginPath();
    function outline(points) {
      ctx.moveTo(points[0].sx, points[0].sy);
      for (const v of points.slice(1)) ctx.lineTo(v.sx, v.sy);
      ctx.closePath();
    }
    outline(base);
    if (threeD && !elevation && p.kind) {
      const top = ring(p.height_cm || (wall ? 300 : 100));
      outline(top);
      base.forEach((v, i) => {
        ctx.moveTo(v.sx, v.sy);
        ctx.lineTo(top[i].sx, top[i].sy);
      });
    }
    ctx.stroke();
  }
  ctx.restore();
}

function appendSculptDetails(list, parts, generation) {
  if (!generation || !parts?.length) return;
  const names = {box:"长方体", cylinder:"圆柱", sphere:"球体", cone:"圆锥", pipe:"管", ring:"环", arch:"拱", frame:"框"};
  const details = document.createElement("details");
  details.className = "sculpt-details";
  const title = document.createElement("summary");
  const model = generation.generator === "model" ? generation.model : "本地模板";
  const retry = generation.attempts > 1 ? " · 已纠错" : "";
  title.textContent = model + retry + " · 查看 " + parts.length + " 个部件";
  details.append(title);
  const items = document.createElement("ul");
  for (const part of parts) {
    const row = document.createElement("li");
    const chip = document.createElement("span");
    const rgb = part.material?.color;
    const color = Array.isArray(rgb)
      ? "#" + rgb.map(v => Math.round(v * 255).toString(16).padStart(2, "0")).join("")
      : rgb || "#b3b3b3";
    chip.style.backgroundColor = color;
    chip.title = color;
    const label = document.createElement("span");
    const size = part.size?.map(v => Number(v.toFixed(1))).join(" × ");
    label.textContent = [part.role || part.part_id, names[part.shape], size && size + " cm",
      part.light && "带灯", part.array && "阵列 × " + part.array.count, part.mirror && "镜像"]
      .filter(Boolean).join(" · ");
    row.append(chip, label);
    items.append(row);
  }
  details.append(items);
  list.append(details);
}

export function createProposal({ $, currentScope, getSketch, simulate, commit, refresh, notify, isBusy, onBeforePresent }) {
  let active = null;
  const getPreviewSketch = () => active?.previewSketch || null;
  const getOverlayData = () => active?.overlay || null;
  const hasActiveProposal = () => !!active;

  function selectedOps(all) {
    const groups = Array.isArray(active?.proposal?.groups) ? active.proposal.groups : [];
    const indices = new Set(groups.filter(g => all || active.selectedGroupIds.has(g.group_id))
      .flatMap(g => g.op_indices || []));
    return (active?.ops || []).filter((_, index) => indices.has(index));
  }

  function recompute() {
    const ops = selectedOps(false);
    const sk = deepClone(active.base);
    simulate(sk, ops);
    active.previewSketch = sk;
    active.overlay = diffSketch(active.base, sk);
    const button = $("btn-proposal-accept-selected");
    if (button) button.disabled = !ops.length;
    if (active.reviewButton) active.reviewButton.disabled = !ops.length;
    refresh();
  }

  function renderPanel() {
    const panel = $("studio-proposal");
    if (!panel) return;
    const counts = active.proposal?.counts || {};
    const groups = Array.isArray(active.proposal?.groups) ? active.proposal.groups : [];
    const blocked = Array.isArray(active.proposal?.blocked) ? active.proposal.blocked : [];
    const badges = $("proposal-counts");
    if (badges) {
      badges.replaceChildren();
      for (const [label, count] of [["新增", counts.added], ["修改", counts.modified],
        ["删除", counts.removed], ["已拦截", counts.blocked]]) {
        if (!count) continue;
        const badge = document.createElement("span");
        badge.textContent = label + " " + count;
        badges.append(badge);
      }
    }
    const list = $("proposal-groups");
    if (list) {
      list.replaceChildren();
      const owner = active;
      for (const [index, group] of groups.entries()) {
        const row = document.createElement("label");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = true;
        input.onchange = () => {
          if (owner !== active || invalidateIfStale()) return;
          if (input.checked) active.selectedGroupIds.add(group.group_id);
          else active.selectedGroupIds.delete(group.group_id);
          recompute();
        };
        const title = String(group.label || group.summary || group.group_id || "").replace(/ · ai_\w+$/, "");
        const op = active.ops[(group.op_indices || [])[0]];
        const target = op?.primitive || active.base.primitives.find(p => p.id === op?.id);
        const pos = Number.isFinite(target?.x) && Number.isFinite(target?.y)
          ? " (" + Math.round(target.x) + ", " + Math.round(target.y) + ")" : "";
        row.title = group.summary || group.label || "";
        row.append(input, (index + 1) + ". " + title + pos);
        list.append(row);
      }
      appendSculptDetails(list, active.ops[0]?.fields?.kit_blueprint?.parts, active.generation);
      if (active.review) {
        const open = document.createElement("button");
        open.type = "button";
        open.className = "btn btn-secondary btn-xs";
        open.textContent = "3D 对比";
        open.onclick = () => {
          if (owner===active && !invalidateIfStale() && selectedOps(false).length) owner.review.open();
        };
        list.append(open);
        active.reviewButton = open;
      }
      if (blocked.length) {
        const title = document.createElement("strong");
        title.textContent = "🔒 已拦截的锁定对象";
        list.append(title);
        for (const item of blocked) {
          const row = document.createElement("div");
          row.textContent = (item.label || item.target_id) + " · " + item.reason;
          list.append(row);
        }
      }
    }
    const acceptAllBtn = $("btn-proposal-accept-all");
    if (acceptAllBtn) {
      acceptAllBtn.disabled = !selectedOps(true).length;
      acceptAllBtn.onclick = () => acceptProposal("all");
    }
    const acceptSelBtn = $("btn-proposal-accept-selected");
    if (acceptSelBtn) acceptSelBtn.onclick = () => acceptProposal("selected");
    const discardBtn = $("btn-proposal-discard");
    if (discardBtn) discardBtn.onclick = () => discardProposal();
    panel.hidden = false;
  }

  function presentProposal(patch, meta = {}) {
    onBeforePresent?.();
    if (active) discardProposal("已由新提案替换");
    const { ops, proposal, generation, preview_geometry, member_ids } = deepClone(patch);
    active = { baseScope: currentScope(), base: deepClone(getSketch()), ops, proposal, generation, meta,
      selectedGroupIds: new Set(proposal.groups.map(g => g.group_id)) };
    const owner = active;
    if (preview_geometry && generation && ops.length===1 && proposal.groups.length===1 &&
        ops[0]?.fields?.kit_blueprint && selectedOps(false).length) {
      const host = owner.base.primitives.find(p => p.id===ops[0].id);
      if (host && Array.isArray(patch.anchor) && Array.isArray(preview_geometry.after)) {
        owner.kit = {host_id:host.id, member_ids:member_ids || [host.id],
          entity_uid:patch.target_entity_uid, anchor:patch.anchor, envelope:patch.envelope,
          parts:preview_geometry.after};
      }
      const revise = () => {
        if (owner!==active || invalidateIfStale() || isBusy?.()) return;
        discardProposal("已返回精修设置");
        meta.onRevise();
      };
      owner.review = createSculptReview({
        geometry:preview_geometry, generation, memberIds:member_ids || [ops[0].id],
        name:host?.name || ops[0].id,
        onAccept:() => { if (owner===active) acceptProposal("selected"); },
        onDiscard:() => { if (owner===active) discardProposal(); },
        onRevise:meta.onRevise && revise,
      });
    }
    renderPanel();
    recompute();
    if (owner===active) owner.review?.open();
  }

  function clear() {
    active?.review?.dispose();
    active = null;
    const panel = $("studio-proposal");
    if (panel) {
      panel.hidden = true;
      $("proposal-groups").replaceChildren();
    }
    refresh();
  }

  function discardProposal(reason = "已放弃修改") {
    if (!active) return false;
    const { meta } = active;
    clear();
    meta.onFinish?.({ applied: 0 }, reason);
    return true;
  }

  function invalidateIfStale() {
    if (!active || active.baseScope === currentScope()) return false;
    const message = "画板已变化，旧提案已失效。";
    discardProposal(message);
    notify(message, "info");
    return true;
  }

  function acceptProposal(mode) {
    if (!active || invalidateIfStale()) return;
    if (isBusy?.()) {
      notify("当前正在绘制或同步场景，请稍后再应用提案。", "info");
      return;
    }
    const ops = selectedOps(mode === "all");
    if (!ops.length) return;
    const { meta, kit } = active;
    clear();
    const result = commit(ops, meta, kit);
    meta.onFinish?.(result, "已接受 " + result.applied + " 项画板改动");
    return result;
  }

  return { presentProposal, getPreviewSketch, getOverlayData, hasActiveProposal,
    getPreviewKit: () => active?.kit && selectedOps(false).length ? active.kit : null,
    acceptProposal, discardProposal, invalidateIfStale };
}
