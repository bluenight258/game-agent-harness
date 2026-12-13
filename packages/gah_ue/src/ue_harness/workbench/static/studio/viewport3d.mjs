import { finiteNumberOr } from "./state.mjs";
import { drawSolidView } from "./solid_view.mjs";
import { rasterizeMeshes } from "./sculpt_view.mjs";
import { sceneKits, visibleParts, meshHit, prismMesh, localPoint, uePoint } from "./kit_scene.mjs";

// Invert the shader's perspective projection in CSS pixels. t = 0 is the
// camera, t = 1 is its target plane. Clip to the same depth range as WebGL.
function pickSolidBox(data, camera, x, y, stack, result) {
  if (!data?.bakedBoxes?.length || !camera) return null;
  const { origin, distance, eye, right, up, scale, cx, cy } = camera;
  if (!(Number.isFinite(distance) && distance > 0 && Number.isFinite(scale) && scale > 0 &&
        Number.isFinite(data.span) && data.span > 0)) {
    return null;
  }
  const start = origin.map((v, i) => v + distance * eye[i]);
  const ray = eye.map((v, i) => ((x - cx) * right[i] - (y - cy) * up[i]) / scale - distance * v);
  // 与 solid_view.mjs 透视裁剪区间 [0.08, 6.0] 严格同步，且对 distance <= span 永不产生负值
  const near = 0.08;
  const far = 6.0;
  let closest = far;
  const hits = [];
  let picked = null;
  function consider(box, hit) {
    if (!(hit >= near && hit < far)) return;
    if (stack) hits.push({hit, owner:box.owner});
    if (hit < closest - 1e-6 || (Math.abs(hit - closest) <= 1e-6 && box.owner && !picked)) {
      closest = hit;
      picked = box.owner;
      if (result) result.kitPart = box.kitPart;
    }
  }
  for (const box of data.bakedBoxes) {
    if (box.ghost) continue;
    if (box.bounds) {
      consider(box, meshHit(box,start,ray,near,far));
      continue;
    }
    // Intersect three pairs of parallel planes. Corners 0 and 6 are opposite
    // in the box's own coordinate system, including rotated and narrow walls.
    const a = box.worldCorners[0], b = box.worldCorners[6];
    let enter = -Infinity, exit = Infinity;
    for (const axis of [4, 3, 0]) {
      const { nx, ny, nz } = box.worldFaces[axis];
      const lo = (a[0]-start[0])*nx + (a[1]-start[1])*ny + (a[2]-start[2])*nz;
      const hi = (b[0]-start[0])*nx + (b[1]-start[1])*ny + (b[2]-start[2])*nz;
      const d = ray[0]*nx + ray[1]*ny + ray[2]*nz;
      if (Math.abs(d) < 1e-8) {
        if (Math.min(lo, hi) > 0 || Math.max(lo, hi) < 0) { exit = -Infinity; break; }
        continue;
      }
      enter = Math.max(enter, Math.min(lo/d, hi/d));
      exit = Math.min(exit, Math.max(lo/d, hi/d));
      if (enter > exit) break;
    }
    const hit = enter < near ? exit : enter;
    if (enter <= exit) consider(box, hit);
  }
  if (stack) {
    // 共面命中时让可编辑物体排在 owner===null 的自动楼板之前，避免被楼板误截断
    for (const { owner } of hits.sort((a,b) =>
      Math.abs(a.hit - b.hit) < 1e-6 ? Number(!a.owner) - Number(!b.owner) : a.hit - b.hit
    )) {
      if (!owner) break;
      stack.add(owner);
    }
  }
  return picked;
}

function isSafeDataImageUrl(url) {
  return typeof url === "string" && /^data:image\/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+$/i.test(url.trim());
}

export function createViewport3D({
  studio, $, apiJson, invalidateCanvasRectCache, scheduleRenderCanvas, getActiveParams,
  sanitizeHexColor, getSortedFloors, getFallbackFloorId, getActiveFloor, belongsToFloor,
  simplifyPoints2D, computePointsBounds, getCanvasPalette, roundRectPath, renderCanvas,
  executeRecipeToUe, proposal, drawProposalDiff, pointInPolygon2D, findSelectedRecord, selectPreviewItem, notify, visibility,
  getSceneKits, getSelectedPart, forceLocalParts, focusKitUid, kitGizmo,
}) {
  // The legacy and docked canvases can show the same model through different cameras.
  const frames = new WeakMap();
  let focus = null, showingParts = false;
  let gizmoCanvas = null, gizmoPointer = null;
  function clearGizmo() {
    gizmoCanvas = null;
    kitGizmo?.clear();
  }

  function endGizmo(ev) {
    if (!gizmoPointer || gizmoPointer.id !== ev.pointerId) return false;
    const {canvas,stage,id} = gizmoPointer;
    // Clear ownership before releasePointerCapture can emit lostpointercapture.
    gizmoPointer = null;
    try {
      kitGizmo.pointerEnd(ev,canvas);
    } finally {
      if (stage.hasPointerCapture?.(id)) stage.releasePointerCapture(id);
    }
    return true;
  }

  function localParts() {
    if (!forceLocalParts?.()) return false;
    const cache = studio.cache3dData;
    return cache && cache.sketch === studio.sketch ? cache.hasKits : Boolean(getSceneKits?.(studio.sketch)?.length);
  }

  function keepPartsVisible() {
    if (!localParts()) {
      showingParts = false;
      return false;
    }
    const vp = studio.liveVp;
    if (showingParts && !vp.ueFrameFresh && !vp.pendingQuality && !vp.hdRefineTimer) return true;
    showingParts = true;
    if (vp.inFlight || vp.ueFrameFresh || vp.pendingQuality || vp.hdRefineTimer) invalidateViewportRequests();
    $("ue-live-vp-img")?.classList.add("hidden");
    $("ue-live-vp-empty-level-banner")?.classList.add("hidden");
    updateLiveViewportStatusBar("本地 3D · 点击选择精修部件", "connected");
    return true;
  }

  function invalidate3dCache() {
    studio.cache3dKey = "";
    studio.cache3dData = null;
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

  function renderSceneStatus() {
    const frameStale = studio.vpFrameStale;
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

  const VIEW3D_FLOOR_WALL_COLORS = [
    [196, 210, 217],
    [215, 222, 226],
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

    // Keep the source record on every part, including every tread and wall segment.
    // Generated slabs occlude geometry but have no editable source.
    const pushBox = function (owner, cx, cy, cz, sx, sy, sz, yawDeg, rgb, alpha, strokeCss, slab = false) {
      if (sx <= 1 || sy <= 1 || sz <= 1) return;
      boxes.push({
        owner,
        cx: cx,
        cy: cy,
        cz: cz,
        sx: sx,
        sy: sy,
        sz: sz,
        yawRad: (Number(yawDeg || 0) * Math.PI) / 180,
        rgb: rgb,
        slab,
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
        pushBox(null, (eMinX + eMaxX) * 0.5, 0, -10, Math.max(400, eMaxX - eMinX + 240), 420, 20, 0, useSem ? [48, 58, 76] : [100, 116, 139], 0.86);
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
            pushBox(p,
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
          pushBox(p, p.x, 0, yBase + h * 0.5, d, d, h, 0, useSem ? [124, 138, 162] : [164, 174, 190], 0.95);
        } else if (p.kind === "cover") {
          pushBox(p, p.x, 0, yBase, Number(p.width_cm || 180), Number(p.depth_cm || 60), Number(p.height_cm || 115), 0, useSem ? [34, 160, 134] : [126, 146, 166], 0.94);
        } else if (p.kind === "door" || p.kind === "window") {
          const oh = Number(p.height_cm || (p.kind === "window" ? 140 : 260));
          pushBox(p, p.x, 0, yBase + oh * 0.5, Number(p.width_cm || 180), 60, oh, 0, p.kind === "window" ? [56, 189, 248] : [251, 146, 60], 0.42);
        } else if (p.kind === "custom") {
          const ch = Math.max(25, Number(p.height_cm || 120));
          const cRgb = useSem ? hexToRgb255(p.color_hex, [232, 154, 42]) : [168, 158, 138];
          pushBox(p, p.x, 0, yBase + ch * 0.5, Number(p.width_cm || 120), Number(p.depth_cm || 120), ch, 0, cRgb, 0.94);
          labels3d.push({ owner: p, x: p.x, y: 0, z: yBase + ch + 28, text: p.name || p.id, color: sanitizeHexColor(p.color_hex, "#f59e0b") });
        } else if (p.kind === "light") {
          lights3d.push({ owner: p, x: p.x, y: 0, z: yBase, color: sanitizeHexColor(p.color_hex, "#38bdf8") });
        }
      });
      return { boxes, polygons, labels3d, lights3d, visibleFloors };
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
      const slabRgb = useSem ? [130, 148, 159] : [100, 116, 139];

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
        pushBox(null,
          (minX + maxX) * 0.5,
          (minY + maxY) * 0.5,
          flZ - 10,
          spanX,
          spanY,
          20,
          0,
          slabRgb,
          0.86,
          "rgba(138, 177, 187, 0.45)",
          true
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
          pushBox(w, (w.x1 + w.x2) * 0.5, (w.y1 + w.y2) * 0.5, flZ + wH * 0.5, wLen, wThick, wH, yawDeg, wallRgb, 0.94);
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
            pushBox(w, w.x1 + ux * sm, w.y1 + uy * sm, flZ + wH * 0.5, s0 - cursor, wThick, wH, yawDeg, wallRgb, 0.94);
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
                pushBox(w, mx, my, flZ + sillH * 0.5, span, wThick, sillH, yawDeg, wallRgb, 0.94);
              }
              const topZ = sillH + winH;
              if (wH - topZ > 8) {
                pushBox(w, mx, my, flZ + topZ + (wH - topZ) * 0.5, span, wThick, wH - topZ, yawDeg, wallRgb, 0.94);
              }
              // 半透明天蓝玻璃层
              pushBox(op, mx, my, flZ + sillH + winH * 0.5, span - 6, Math.max(6, wThick * 0.25), winH - 6, yawDeg, [56, 189, 248], 0.34, "rgba(56, 189, 248, 0.85)");
            } else {
              const doorH = Math.max(40, Math.min(wH, Number(op.height_cm || 260)));
              if (wH - doorH > 8) {
                pushBox(op, mx, my, flZ + doorH + (wH - doorH) * 0.5, span, wThick, wH - doorH, yawDeg, wallRgb, 0.94);
              }
              // 圆拱门两侧拱肩近似台阶（视觉立即可辨圆拱）
              if (op.style === "arch" && doorH > span * 0.52) {
                const ar = span * 0.5;
                const spZ = doorH - ar;
                const spSlice = span * 0.18;
                const spH = ar * 0.42;
                [-1, 1].forEach(function (sgn) {
                  const sxOff = sm + sgn * (ar - spSlice * 0.5);
                  pushBox(op, w.x1 + ux * sxOff, w.y1 + uy * sxOff, flZ + spZ + ar - spH * 0.5, spSlice, wThick, spH, yawDeg, wallRgb, 0.94);
                });
              }
            }
          }
          cursor = Math.max(cursor, s1);
        });
        if (wLen - cursor > 6) {
          const sm = (cursor + wLen) * 0.5;
          pushBox(w, w.x1 + ux * sm, w.y1 + uy * sm, flZ + wH * 0.5, wLen - cursor, wThick, wH, yawDeg, wallRgb, 0.94);
        }
      });

      // 孤立门/窗框
      orphanOpenings.forEach(function (op) {
        const ow = Number(op.width_cm || 180);
        const oh = Number(op.height_cm || 140);
        const od = Math.max(18, Number(op.depth_cm || defaultWallT));
        const z0 = op.kind === "window" ? Number(op.sill_height_cm || 100) : 0;
        pushBox(op, op.x, op.y, flZ + z0 + oh * 0.5, ow, od, oh, -Number(op.angle_deg || 0), op.kind === "window" ? [56, 189, 248] : [251, 146, 60], 0.45);
      });

      // 其余结构图元
      flPrims.forEach(function (p) {
        if (p.kind === "wall" || p.kind === "door" || p.kind === "window") return;
        if (p.kind === "pillar") {
          const d = Math.max(20, Number(p.radius_cm || 45) * 2);
          const h = Math.max(40, Number(p.height_cm || flH));
          pushBox(p, p.x, p.y, flZ + h * 0.5, d, d, h, 0, useSem ? [124, 138, 162] : [164, 174, 190], 0.95);
        } else if (p.kind === "cover") {
          const h = Math.max(15, Number(p.height_cm || 115));
          const lzCov = Number(p.z_cm || 0);
          const covRgb = useSem ? hexToRgb255(p.color_hex, [34, 160, 134]) : [126, 146, 166];
          const covHex = sanitizeHexColor(p.color_hex, "#10b981");
          if (p.shape_mode === "polygon" && Array.isArray(p.points) && p.points.length >= 3) {
            const simp = simplifyPoints2D(p.points, 12, 24);
            if (simp.length >= 3) {
              polygons.push({ owner: p, pts: simp, z0: flZ + lzCov, z1: flZ + lzCov + h, rgb: covRgb, alpha: 0.94, stroke: "rgba(15, 23, 42, 0.55)" });
            }
          } else if (p.shape_mode === "polyline" && Array.isArray(p.points) && p.points.length >= 2) {
            const simp = simplifyPoints2D(p.points, 12, 18);
            const cThick = Math.max(12, Number(p.thickness_cm || 50));
            for (let si = 0; si < simp.length - 1; si += 1) {
              const p0 = simp[si], p1 = simp[si + 1];
              const segLen = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
              if (segLen < 8) continue;
              const yawDeg = (Math.atan2(p1[1] - p0[1], p1[0] - p0[0]) * 180) / Math.PI;
              pushBox(p, (p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5, flZ + lzCov + h * 0.5, segLen + cThick * 0.25, cThick, h, yawDeg, covRgb, 0.94);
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
            polygons.push({ owner: p, pts: cPts, z0: flZ + lzCov, z1: flZ + lzCov + h, rgb: covRgb, alpha: 0.94, stroke: "rgba(15, 23, 42, 0.55)" });
          } else {
            pushBox(p, p.x, p.y, flZ + lzCov + h * 0.5, Number(p.width_cm || 180), Number(p.depth_cm || 50), h, -Number(p.angle_deg || 0), covRgb, 0.94);
          }
          if (p.name) {
            labels3d.push({ owner: p, x: p.x, y: p.y, z: flZ + lzCov + h + 24, text: p.name, color: covHex });
          }
        } else if (p.kind === "stair") {
          const stSteps = Math.max(3, Math.min(16, Math.round(Number(p.steps || 8))));
          const sw = Number(p.width_cm || 150);
          const sd = Number(p.depth_cm || 300);
          const sh = Number(p.height_cm || flH);
          const lz = Number(p.z_cm || 0);
          const ang = -Number(p.angle_deg || 0);
          const rad = (ang * Math.PI) / 180;
          const stRgb = useSem ? [240, 174, 100] : [182, 164, 134];
          if (p.style === "spiral") {
            const radius = Math.max(45, Math.min(sw, sd) * 0.45);
            const dir = p.clockwise !== false ? 1 : -1;
            const riser = sh / stSteps;
            for (let i = 0; i < stSteps; i += 1) {
              const th = rad - dir * ((i / stSteps) * Math.PI * 1.5);
              const sx = p.x + Math.cos(th) * radius * 0.58;
              const sy = p.y + Math.sin(th) * radius * 0.58;
              pushBox(p, sx, sy, flZ + lz + (i + 0.5) * riser, radius * 0.85, Math.max(32, radius * 0.42), Math.max(14, riser * 0.72), (th * 180) / Math.PI, stRgb, 0.95);
            }
          } else {
            const riser = sh / stSteps;
            const run = sd / stSteps;
            for (let i = 0; i < stSteps; i += 1) {
              const localY = -sd * 0.5 + (i + 0.5) * run;
              const rx = -localY * Math.sin(rad);
              const ry = localY * Math.cos(rad);
              pushBox(p, p.x + rx, p.y + ry, flZ + lz + (i + 0.5) * riser, sw, run + 4, Math.max(14, riser), ang, stRgb, 0.95);
            }
          }
        } else if (p.kind === "opening") {
          const ow = Number(p.width_cm || 220);
          const od = Number(p.depth_cm || 260);
          // 标出深色洞口边界与低矮护栏
          pushBox(p, p.x, p.y, flZ + 2, ow, od, 8, -Number(p.angle_deg || 0), [12, 18, 32], 0.88, "rgba(245, 158, 11, 0.9)");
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
              pushBox(p, p.x + rx, p.y + ry, flZ + railH * 0.5, sd[3], sd[4], railH, ang, railRgb, 0.85);
            });
          }
        } else if (p.kind === "custom") {
          const ch = Math.max(15, Number(p.height_cm || 120));
          const lz = Number(p.z_cm || 0);
          const cRgb = useSem ? hexToRgb255(p.color_hex, [232, 154, 42]) : [168, 158, 138];
          if (p.shape_mode === "polygon" && Array.isArray(p.points) && p.points.length >= 3) {
            const simp = simplifyPoints2D(p.points, 12, 24);
            if (simp.length >= 3) {
              polygons.push({ owner: p, pts: simp, z0: flZ + lz, z1: flZ + lz + ch, rgb: cRgb, alpha: 0.94, stroke: "rgba(255,255,255,0.45)" });
            }
          } else if (p.shape_mode === "polyline" && Array.isArray(p.points) && p.points.length >= 2) {
            const simp = simplifyPoints2D(p.points, 12, 18);
            const cThick = Math.max(12, Number(p.thickness_cm || 50));
            for (let si = 0; si < simp.length - 1; si += 1) {
              const p0 = simp[si], p1 = simp[si + 1];
              const segLen = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
              if (segLen < 8) continue;
              const yawDeg = (Math.atan2(p1[1] - p0[1], p1[0] - p0[0]) * 180) / Math.PI;
              pushBox(p, (p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5, flZ + lz + ch * 0.5, segLen + cThick * 0.25, cThick, ch, yawDeg, cRgb, 0.94, "rgba(255,255,255,0.45)");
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
            polygons.push({ owner: p, pts: cPts, z0: flZ + lz, z1: flZ + lz + ch, rgb: cRgb, alpha: 0.94, stroke: "rgba(255,255,255,0.45)" });
          } else {
            pushBox(p, p.x, p.y, flZ + lz + ch * 0.5, Number(p.width_cm || 120), Number(p.depth_cm || 120), ch, -Number(p.angle_deg || 0), cRgb, 0.94, "rgba(255,255,255,0.45)");
          }
          labels3d.push({ owner: p, x: p.x, y: p.y, z: flZ + lz + ch + 28, text: p.name || p.id, color: sanitizeHexColor(p.color_hex, "#f59e0b") });
        } else if (p.kind === "light") {
          lights3d.push({ owner: p, x: p.x, y: p.y, z: flZ + Number(p.z_cm ?? 320), color: sanitizeHexColor(p.color_hex, "#38bdf8") });
        } else if (p.kind === "spawn") {
          pushBox(p, p.x, p.y, flZ + Number(p.z_cm ?? 100), 56, 56, 180, -Number(p.yaw_deg || 0), [16, 185, 129], 0.9);
        } else if (p.kind === "target") {
          const td = Math.max(30, Number(p.radius_cm || 45) * 2);
          pushBox(p, p.x, p.y, flZ + Number(p.z_cm ?? 150), td, 22, td, 0, [239, 68, 68], 0.94);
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
              polygons.push({ owner: st, pts: simp, z0: flZ, z1: flZ + cH, rgb: cRgb, alpha: 0.9, stroke: "rgba(15, 23, 42, 0.55)" });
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
              pushBox(st, (p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5, flZ + cH * 0.5, segLen + cThick * 0.25, cThick, cH, yawDeg, cRgb, 0.92);
            }
          }
        }
        if (st.label) {
          const sb = computePointsBounds(pts);
          labels3d.push({ owner: st, x: sb.cx, y: sb.cy, z: flZ + (canExtrude ? cH : 90) + 22, text: st.label, color: sanitizeHexColor(st.color_hex, "#22d3ee") });
        }
      });
    });

    return { boxes, polygons, labels3d, lights3d, visibleFloors };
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
      visibility.revision,
      sk.mode,
      ...(sk.origin_cm || []),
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
      p.spawn_custom_placeholders === false ? 0 : 1,
    ].join("|");
    if (studio.cache3dData?.sketch === sk && studio.cache3dKey === key) {
      return studio.cache3dData;
    }

    const raw = build3dPreviewBoxes(sk);
    const kits = sceneKits(sk, getSceneKits?.(sk), owner => sk.mode === "elevation_xz" ||
      raw.visibleFloors.some(fl => belongsToFloor(owner,fl.id,getFallbackFloorId(sk))));
    if (kits.replaced.size) {
      for (const key of ["boxes","polygons","labels3d","lights3d"]) {
        raw[key] = raw[key].filter(b => !kits.replaced.has(b.owner));
      }
    }
    const boxes = raw.boxes;
    const rawPolys = raw.polygons || [];
    let minX = -700, maxX = 700, minY = -500, maxY = 500, minZ = 0, maxZ = 360;
    if (boxes.length > 0 || rawPolys.length > 0 || kits.meshes.length) {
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
        owner: b.owner,
        rgb: b.rgb,
        slab: b.slab,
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
        owner: poly.owner,
        rgb: poly.rgb,
        botPts: botPts,
        topPts: topPts,
        sides: sides,
        topFill: shadeRgb(poly.rgb, 1.08),
        botFill: shadeRgb(poly.rgb, 0.56),
        alpha: poly.alpha,
        stroke: poly.stroke,
      });
    }

    // Radius bounds are conservative for rotation, but bias the pivot towards
    // long walls. Use actual corners to keep asymmetric plans centered.
    let left = Infinity, right = -Infinity, front = Infinity, back = -Infinity;
    function include([x, y]) {
      left = Math.min(left, x);
      right = Math.max(right, x);
      front = Math.min(front, y);
      back = Math.max(back, y);
    }
    for (const b of bakedBoxes) b.worldCorners.forEach(include);
    for (const p of bakedPolygons) p.botPts.forEach(include);
    for (const {bounds:{lo,hi}} of kits.meshes) {
      include(lo);
      include(hi);
      minX=Math.min(minX,lo[0]); maxX=Math.max(maxX,hi[0]);
      minY=Math.min(minY,lo[1]); maxY=Math.max(maxY,hi[1]);
      minZ=Math.min(minZ,lo[2]); maxZ=Math.max(maxZ,hi[2]);
    }
    const bcx = Number.isFinite(left) ? (left + right) * .5 : 0;
    const bcy = Number.isFinite(front) ? (front + back) * .5 : 0;
    const bcz = Number.isFinite(minZ) && Number.isFinite(maxZ) ? (minZ + maxZ) * 0.5 : 0;
    const rawSpan = Math.hypot(maxX - minX, maxY - minY, maxZ - minZ);
    const span = Number.isFinite(rawSpan) ? Math.max(600, rawSpan) : 600;
    const rawGrid = Math.ceil(Math.max(maxX - minX, maxY - minY) / 400) * 200;
    const gridSpan = Number.isFinite(rawGrid) ? Math.max(800, rawGrid) : 800;
    const gridStep = gridSpan > 1600 ? 400 : 200;

    const cached = {
      sketch: sk,
      hasKits: kits.replaced.size > 0,
      kitBounds: kits.entities,
      revision: studio.sketchRevision,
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
    // section() assumes vertical box edges. Clip rotated and curved parts separately.
    const scene = visibility.section(cached);
    if (kits.meshes.length) {
      scene.bakedBoxes.push(...visibleParts(kits.meshes, visibility));
      const paths = [];
      for (const poly of scene.bakedPolygons) {
        const prism = prismMesh(poly);
        if (prism) scene.bakedBoxes.push(prism);
        else paths.push(poly);
      }
      scene.bakedPolygons = paths;
    }
    studio.cache3dData = scene;
    studio.cache3dData.viewRevision = visibility.revision;
    return studio.cache3dData;
  }

  function drawPreview3DScene(ctx, width, height, sk, opts) {
    const pal = getCanvasPalette(false);
    ctx.save();
    const editor = Boolean(opts?.docked3d && document.body?.dataset?.layout === "studio" && !document.body.classList.contains("dev-mode"));
    const radius = Math.max(width, height) * .77;
    if (editor) {
      const bg = ctx.createRadialGradient(width*.5, height*.44, 0, width*.5, height*.44, radius);
      bg.addColorStop(0, "#2c343b");
      bg.addColorStop(.66, "#1b2026");
      bg.addColorStop(1, "#14181d");
      ctx.fillStyle = bg;
    } else ctx.fillStyle = pal.bgTop;
    ctx.fillRect(0, 0, width, height);

    const data = getCached3dPreviewData(sk);
    // 停靠视口的观察中心是 UE 世界坐标，画板使用相对原点的 (Y, X, Z)。
    const view = (opts && opts.view) || studio.view3d;
    const target = view.target ? localPoint(sk, view.target) : [data.bcx,data.bcy,data.bcz];
    const uid = opts?.docked3d ? focusKitUid?.() : null;
    const detail = uid && data.kitBounds.get(uid);
    if (opts?.docked3d) {
      if (!detail) focus = null;
      else if (focus?.uid !== uid || focus.sketch !== sk) {
        // Edits change both the Kit bounds and the whole scene's extents.
        // Frame once on entry, then only user pan, zoom and orbit move the eye.
        focus = {uid, sketch:sk, bounds:detail, target:null, span:data.span,
          minZ:data.minZ, gridStep:data.gridStep, gridSpan:data.gridSpan};
      }
      if (focus) {
        if (!view.target) focus.target = null;
        else if (!focus.target) focus.target = target.slice();
        for (let i=0; i<3; i++) {
          const pan = focus.target ? target[i]-focus.target[i] : 0;
          target[i] = focus.bounds.center[i] + pan;
        }
      }
    }
    const dragCamera = opts?.docked3d && gizmoPointer && kitGizmo?.dragging() ? gizmoPointer.camera : null;
    const [bcx,bcy,bcz] = dragCamera?.origin || target;
    const framing = detail ? focus : data;
    const {minZ,span,gridStep} = framing;

    const yawRad = (view.yawDeg * Math.PI) / 180;
    const pitchRad = (view.pitchDeg * Math.PI) / 180;
    const cy = Math.cos(yawRad), sy = Math.sin(yawRad);
    const cp = Math.cos(pitchRad), sp = Math.sin(pitchRad);
    const camDist = dragCamera?.distance ?? span * 2.4;
    const scaleFactor = opts && opts.docked3d ? 1.28 : 0.96;
    const frame = editor ? Math.min(width * 1.54, Math.max(100, height - 64) * 2.05) : Math.min(width, height) * scaleFactor;
    // Keep the whole scene inside the near/far planes during a close-up.
    const baseScale = dragCamera?.scale ?? (detail
      ? Math.min(width*.82,height*.74) / Math.max(1,focus.bounds.span) * view.zoom
      : frame / span * view.zoom);
    const screenCx = width * 0.5 + view.panX;
    const screenCy = (editor ? (height - 54) * .46 : height * .56) + view.panY;

    // 严格右手正交投影基（行列式 +1，彻底杜绝镜像）：
    // X=东, Y=北, Z=上；yaw=0, pitch=90° 正顶视时 +X 朝右、+Y 朝上，与 2D 画板完全同手性
    const rightVec = [cy, -sy, 0];
    const upVec = [sy * sp, cy * sp, cp];
    const viewDirWorld = [-sy * cp, -cy * cp, sp];
    const r0 = rightVec[0], r1 = rightVec[1];
    const u0 = upVec[0], u1 = upVec[1], u2 = upVec[2];
    const v0 = viewDirWorld[0], v1 = viewDirWorld[1], v2 = viewDirWorld[2];

    const nearDist = Math.max(12, camDist * 0.08);
    const projectPt = function (x, y, z) {
      const dx = x - bcx;
      const dy = y - bcy;
      const dz = z - bcz;
      const rx = dx * r0 + dy * r1;
      const ryUp = dx * u0 + dy * u1 + dz * u2;
      const rz = dx * v0 + dy * v1 + dz * v2;
      const dist = camDist - rz;
      const clipped = dist <= nearDist;
      const persp = camDist / Math.max(nearDist, dist);
      return {
        sx: screenCx + rx * baseScale * persp,
        sy: screenCy - ryUp * baseScale * persp,
        depth: rz,
        clipped,
      };
    };

    // 地面参考网格线（合批为 1 次 beginPath + stroke）
    if (editor) {
      const grid = ctx.createRadialGradient(screenCx, screenCy, 0, screenCx, screenCy, radius);
      grid.addColorStop(0, "#8495a63a");
      grid.addColorStop(.69, "#8495a619");
      grid.addColorStop(1, "#8495a600");
      ctx.strokeStyle = grid;
      // UE X points north and Y points east on the drawing plane.
      const axisEl = $("orbit-axis");
      const arms = axisEl?.children;
      if (arms && arms.length >= 3) {
        const axes = sk.mode === "elevation_xz" ? [0,1,2] : [1,0,2];
        for (const [i, axis] of axes.entries()) {
          const [line, dot, label] = arms[i].children || [];
          if (!line || !dot || !label) continue;
          const x = rightVec[axis]*32, y = -upVec[axis]*32;
          line.setAttribute("x2", x);
          line.setAttribute("y2", y);
          dot.setAttribute("cx", x);
          dot.setAttribute("cy", y);
          label.setAttribute("x", x);
          label.setAttribute("y", y);
        }
      }
    } else ctx.strokeStyle = pal.gridMinor;
    ctx.lineWidth = 1;
    const gridSpan = editor ? Math.ceil(span * 1.24 / gridStep) * gridStep : framing.gridSpan;
    ctx.beginPath();
    for (let g = -gridSpan; g <= gridSpan; g += gridStep) {
      const a1 = projectPt(bcx + g, bcy - gridSpan, minZ);
      const b1 = projectPt(bcx + g, bcy + gridSpan, minZ);
      if (!a1.clipped && !b1.clipped) {
        ctx.moveTo(a1.sx, a1.sy);
        ctx.lineTo(b1.sx, b1.sy);
      }
      const a2 = projectPt(bcx - gridSpan, bcy + g, minZ);
      const b2 = projectPt(bcx + gridSpan, bcy + g, minZ);
      if (!a2.clipped && !b2.clipped) {
        ctx.moveTo(a2.sx, a2.sy);
        ctx.lineTo(b2.sx, b2.sy);
      }
    }
    ctx.stroke();

    const selected = proposal.hasActiveProposal() ? null : findSelectedRecord();
    const part = !proposal.hasActiveProposal() && data.hasKits && getSelectedPart?.();
    const selectedMesh = part && data.bakedBoxes.find(b => b.kitPart?.entity_uid === part.entity_uid &&
      b.kitPart?.part_id === part.part_id);
    const highlight = selectedMesh?.kitPart || selected;
    const camera = {
      width, height, right: rightVec, up: upVec, eye: viewDirWorld, origin: [bcx,bcy,bcz],
      scale: baseScale, distance: camDist, cx: screenCx, cy: screenCy,
    };
    let solid = (editor || data.hasKits) && drawSolidView(ctx, data, camera, highlight);
    if (!solid && data.hasKits && !data.bakedPolygons.length && ctx.canvas && ctx.getImageData && ctx.putImageData) {
      const image = ctx.getImageData(0,0,ctx.canvas.width,ctx.canvas.height);
      rasterizeMeshes(image,data,camera,highlight);
      ctx.putImageData(image,0,0);
      solid = true;
    }
    const faces = solid ? null : drawCanvasFaces(ctx, data, projectPt, viewDirWorld, highlight);
    const markers = drawAnnotations(ctx, data, sk, projectPt, opts, width, height, pal, selected);
    if (visibility.peek && !proposal.hasActiveProposal()) {
      // X-ray outline for occluded or ghosted rows in the object list.
      const line = pts => {
        const projected = pts.map(xyz => projectPt(...xyz));
        if (projected.some(pt => pt.clipped)) return;
        ctx.beginPath();
        projected.forEach((pt,i) => {
          if (!i) ctx.moveTo(pt.sx,pt.sy);
          else ctx.lineTo(pt.sx,pt.sy);
        });
        ctx.closePath();
        ctx.stroke();
      };
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#77ffdc";
      for (const b of [...data.bakedBoxes, ...data.bakedPolygons]) {
        if (b.owner !== visibility.peek) continue;
        if (b.bounds) {
          const {lo,hi} = b.bounds;
          const ring = z => [[lo[0],lo[1],z],[hi[0],lo[1],z],[hi[0],hi[1],z],[lo[0],hi[1],z]];
          const bot = ring(lo[2]), top = ring(hi[2]);
          line(bot); line(top);
          bot.forEach((p,i) => line([p,top[i]]));
          continue;
        }
        const bot = b.botPts || b.worldCorners.slice(0,4), top = b.topPts || b.worldCorners.slice(4);
        line(bot);
        line(top);
        bot.forEach((p,i) => line([p,top[i]]));
      }
    }
    if (opts?.docked3d && kitGizmo) {
      if (selectedMesh && selectedMesh.owner === selected && !selectedMesh.ghost &&
          sk === studio.sketch && !studio.liveVp.ueFrameFresh && !studio.executing &&
          !studio.syncApplying && !studio.interaction && !visibility.mode(selected) &&
          !sk.primitives.some(p => p.entity_uid === part.entity_uid && p.lock === "locked")) {
        // The context already has the DPR transform. Keep both drawing and hit
        // tests in camera CSS pixels, with no second device-pixel scaling.
        gizmoCanvas = ctx.canvas;
        kitGizmo.draw(ctx,camera,sk);
      } else clearGizmo();
    }
    if (ctx.canvas) frames.set(ctx.canvas, { data, camera, faces, markers });
    ctx.restore();
  }

  function drawCanvasFaces(ctx, data, projectPt, [v0, v1, v2], selected) {
    const { minZ, span } = data;
    // 投影预烘焙世界顶点并收集可见面（按深度画家排序）
    const faces = [];
    const bakedBoxes = data.bakedBoxes;
    for (let i = 0; i < bakedBoxes.length; i += 1) {
      const b = bakedBoxes[i];
      const wc = b.worldCorners;
      const projCorners = new Array(wc.length);
      for (let cIdx = 0; cIdx < wc.length; cIdx += 1) {
        const pt = wc[cIdx];
        projCorners[cIdx] = projectPt(pt[0], pt[1], pt[2]);
      }
      const wf = b.worldFaces;
      for (let fIdx = 0; fIdx < wf.length; fIdx += 1) {
        const fd = wf[fIdx];
        const ndotv = fd.nx * v0 + fd.ny * v1 + fd.nz * v2;
        if (ndotv <= -0.05) continue;
        const pts = fd.idx.map(i => projCorners[i]);
        const fill = fd.fill || shadeRgb(b.rgb,.68 + .12*fd.nz + .43*Math.max(0,-.43*fd.nx-.32*fd.ny+.84*fd.nz));
        faces.push({
          owner: b.owner, ghost: b.ghost, kitPart:b.kitPart,
          pts,
          depth: pts.reduce((sum,p) => sum+p.depth,0) / pts.length - (v2 >= 0 && b.slab && b.worldCorners[0][2] === minZ ? span : 0),
          fill,
          alpha: b.alpha,
          stroke: b.stroke || fill,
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
        faces.push({ owner: bp.owner, ghost: bp.ghost, pts: pTop, depth: sumTopD / n, fill: bp.topFill, alpha: bp.alpha, stroke: bp.stroke });
      }
      if (-v2 > -0.05) {
        faces.push({ owner: bp.owner, ghost: bp.ghost, pts: pBot, depth: sumBotD / n, fill: bp.botFill, alpha: bp.alpha, stroke: bp.stroke });
      }
      for (let si = 0; si < bp.sides.length; si += 1) {
        const sd = bp.sides[si];
        const ndotv = sd.nx * v0 + sd.ny * v1;
        if (ndotv <= -0.05) continue;
        const q0 = pBot[sd.i], q1 = pBot[sd.j], q2 = pTop[sd.j], q3 = pTop[sd.i];
        faces.push({
          owner: bp.owner, ghost: bp.ghost,
          pts: [q0, q1, q2, q3],
          depth: (q0.depth + q1.depth + q2.depth + q3.depth) * 0.25,
          fill: sd.fill,
          alpha: bp.alpha,
          stroke: bp.stroke,
        });
      }
    }

    faces.sort(function (a, b) { return a.depth - b.depth; });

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
      const active = selected && (selected === f.owner || selected === f.kitPart);
      if (active && !f.kitPart) {
        ctx.fillStyle = "#ffcc56";
        ctx.globalAlpha = .24;
        ctx.fill();
      }
      ctx.globalAlpha = active ? 1 : Math.min(1, f.alpha + 0.05);
      ctx.lineWidth = active ? 2.5 : .9;
      ctx.strokeStyle = active ? "#ffda70" : f.stroke;
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    return faces;
  }

  function drawAnnotations(ctx, data, sk, projectPt, opts, width, height, pal, selected) {
    const markers = [];
    if (proposal.hasActiveProposal()) {
      const elevation = sk.mode === "elevation_xz";
      const floors = getSortedFloors(sk), active = getActiveFloor(sk);
      const filter = studio.view3d.floorFilter;
      drawProposalDiff(ctx, proposal.getOverlayData(), (p, x, y, z) => {
        if (elevation) {
          const pt = projectPt(x, 0, y);
          return pt.clipped ? null : pt;
        }
        const floor = floors.find(fl => fl.id === (p.floor_id || getFallbackFloorId(sk)));
        if (!floor || (filter === "active" ? floor.id !== active.id :
          filter === "cutaway" ? floor.elevation_cm > active.elevation_cm : floor.visible === false)) return null;
        const baseZ = typeof visibility?.base === "function"
          ? visibility.base(p)
          : Number(floor.elevation_cm || 0) + Number(p.z_cm || 0);
        const pt = projectPt(x, y, baseZ + z);
        return pt.clipped ? null : pt;
      }, elevation, true);
    }

    // 灯光球体标记
    data.lights3d.forEach(function (lt) {
      const pt = projectPt(lt.x, lt.y, lt.z);
      if (pt.clipped) return;
      markers.push({ owner: lt.owner, x: pt.sx, y: pt.sy, radius: 11 });
      ctx.beginPath();
      ctx.arc(pt.sx, pt.sy, 10, 0, Math.PI * 2);
      ctx.fillStyle = lt.color;
      ctx.globalAlpha = 0.25;
      ctx.fill();
      ctx.globalAlpha = 1;
      if (selected === lt.owner) {
        ctx.strokeStyle = "#ffda70";
        ctx.lineWidth = 2;
        ctx.stroke();
      }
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
      if (pt.clipped) return;
      let ly = pt.sy;
      placedLabelYs.forEach(function (prevY) {
        if (Math.abs(ly - prevY) < 20) {
          ly = prevY - 21;
        }
      });
      placedLabelYs.push(ly);
      const tw = ctx.measureText(lb.text).width + 10;
      markers.push({ owner: lb.owner, x: pt.sx, y: ly, width: tw });
      ctx.fillStyle = "rgba(8, 13, 24, 0.86)";
      roundRectPath(ctx, pt.sx - tw * 0.5, ly - 9, tw, 18, 4);
      ctx.fill();
      ctx.strokeStyle = selected === lb.owner ? "#ffda70" : lb.color;
      ctx.lineWidth = selected === lb.owner ? 2 : 1;
      ctx.stroke();
      ctx.fillStyle = "#f8fafc";
      ctx.fillText(lb.text, pt.sx, ly + 3.5);
    });
    ctx.textAlign = "left";

    // 右下角操作提示（停靠 3D 视口自带精简底部胶囊提示时跳过，彻底杜绝双层文字重叠）
    if (!opts || !opts.hideBottomHint) {
      const hint = "单击选择 · 左键拖转 · 右键平移 · 滚轮缩放 · 双击重置视角";
      ctx.font = "11px 'Microsoft YaHei UI', sans-serif";
      const hw = ctx.measureText(hint).width + 16;
      ctx.fillStyle = pal.hudBg;
      roundRectPath(ctx, width - hw - 12, height - 30, hw, 22, 6);
      ctx.fill();
      ctx.fillStyle = pal.hudText;
      ctx.fillText(hint, width - hw - 4, height - 15);
    }

    update3dHudBadge();
    return markers;
  }

  function pickPreviewAt(canvas, clientX, clientY, altKey = false) {
    if (proposal.hasActiveProposal()) {
      notify("请先接受或放弃 AI 提案，再编辑场景。", "info");
      return;
    }
    const frame = frames.get(canvas);
    // Compilation can evict the mesh immediately after a valid frame is drawn.
    if (!frame || frame.data.sketch !== studio.sketch || frame.data.revision !== studio.sketchRevision ||
        frame.data.viewRevision !== visibility.revision) return;
    const stack = new Set();
    const { data, camera, faces, markers } = frame;
    const rect = canvas.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return;
    const x = (clientX - rect.left) * camera.width / rect.width;
    const y = (clientY - rect.top) * camera.height / rect.height;
    // Labels and lights are painted on top, including collision-adjusted text.
    for (let i = markers.length - 1; i >= 0; i--) {
      const m = markers[i], dx = x - m.x, dy = y - m.y;
      if (m.radius ? Math.hypot(dx, dy) <= m.radius : Math.abs(dx) <= m.width / 2 && Math.abs(dy) <= 9) {
        stack.add(m.owner);
      }
    }
    const result = {};
    const useRay = !faces || (data.hasKits && !data.bakedPolygons.length);
    if (useRay) pickSolidBox(data, camera, x, y, stack, stack.size ? null : result);
    // Canvas uses painter order for freehand shapes. Test the final painted
    // polygons in reverse, including concave tops and unselectable floor slabs.
    for (let i = useRay ? -1 : faces.length - 1; i >= 0; i--) {
      const f = faces[i];
      if (f.ghost || !pointInPolygon2D(x, y, f.pts.map(pt => [pt.sx, pt.sy]))) continue;
      if (!f.owner) break;
      if (!stack.size) result.kitPart = f.kitPart;
      stack.add(f.owner);
    }
    const items = [...stack];
    const event = { clientX, clientY, altKey, canvas };
    if (!altKey && items.length && result.kitPart) event.kitPart = { ...result.kitPart };
    selectPreviewItem(items[0] || null, items, event);
  }

  function renderDocked3dPreviewCanvas() {
    const vp = studio.liveVp;
    if (!vp || !vp.open) return clearGizmo();
    keepPartsVisible();
    const canvas = $("studio-live-3d-canvas");
    if (!canvas) return clearGizmo();
    const rect = canvas.getBoundingClientRect();
    if (!rect || rect.width < 20 || rect.height < 20) return clearGizmo();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const tw = Math.round(rect.width * dpr);
    const th = Math.round(rect.height * dpr);
    if (canvas.width !== tw || canvas.height !== th) {
      canvas.width = tw;
      canvas.height = th;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return clearGizmo();
    const orbit = vp.orbit;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    drawPreview3DScene(ctx, rect.width, rect.height, proposal.getPreviewSketch() || studio.sketch, {
      hideBottomHint: true,
      docked3d: true,
      view: {
        yawDeg: finiteNumberOr(orbit.yaw_deg, 43),
        pitchDeg: vp.mode === "preset" && vp.preset === "iso_overview" ? 31 : -finiteNumberOr(orbit.pitch_deg, -24),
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
      if (vp.preset === "iso_overview") vp.orbit.pitch_deg = -31;
      const center = getCached3dPreviewData(proposal.getPreviewSketch() || studio.sketch);
      const pivot = [center.bcx,center.bcy,center.bcz];
      vp.orbit.target = uePoint(center.sketch,pivot);
      if (focus?.sketch === center.sketch) focus.target = pivot;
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
        studio.backendMode === "ue5_live" && studio.rcOnline && studio.liveVp.ueFrameFresh && !proposal.hasActiveProposal()
          ? (studio.ueDirty ? "UE5 局部实景" : "UE5 实景")
          : "本地 3D";
    }
  }

  async function requestLiveViewportFrame(quality, overrideOpts) {
    if (keepPartsVisible()) {
      renderDocked3dPreviewCanvas();
      return;
    }
    if (proposal.hasActiveProposal() || visibility.active()) return;
    const vp = studio.liveVp;
    if (!vp.open) return;
    const opts = overrideOpts || {};
    // Sim 离线、UE5 尚未就绪、或实景帧落后于草图且非强制刷新时，均保持 60fps 本地实时 3D 预览，绝不拿旧 UE5 画面“诈尸覆盖”
    if (studio.backendMode !== "ue5_live" || !studio.rcOnline || (studio.vpFrameStale && !opts.forceFetch)) {
      vp.ueFrameFresh = false;
      const imgEl = $("ue-live-vp-img");
      if (imgEl) imgEl.classList.add("hidden");
      const emptyBanner = $("ue-live-vp-empty-level-banner");
      if (emptyBanner) emptyBanner.classList.add("hidden");
      renderDocked3dPreviewCanvas();
      const tailHint = !studio.rcOnline && studio.backendMode === "ue5_live"
        ? "等待 UE5 启动中 · 当前为 60fps 本地实时 3D"
        : studio.vpFrameStale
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
      // 若请求在途期间用户发起了新拖拽/滚轮/预设切换、打开了 AI 提案或修改了画布，直接丢弃过期帧，绝不弹回旧视角
      if (mySeq !== vp.frameSeq || !vp.open || vp.orbitDrag || proposal.hasActiveProposal() || visibility.active() || keepPartsVisible() ||
          studio.backendMode !== "ue5_live" || !studio.rcOnline || (studio.vpFrameStale && !opts.forceFetch)) {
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
        if (!isSafeDataImageUrl(data.data_url)) {
          updateLiveViewportStatusBar("已拦截非位图格式的实景帧数据（保持本地 3D 预览）", "error");
          return;
        }
        imgEl.src = data.data_url;
        vp.ueFrameFresh = true;
        clearGizmo();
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
    if (localParts()) return;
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
    if (!studio.liveVp.open) {
      if (gizmoPointer) endGizmo({type:"pointercancel", pointerId:gizmoPointer.id});
      clearGizmo();
      invalidateViewportRequests();
    }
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

  function bindViewportEvents() {
    const openBtn = $("btn-studio-live-viewport");
    const toggle3dBtn = $("btn-toggle-3d-pane");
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
          if (!studio.vpFrameStale) {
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
        if (!proposal.hasActiveProposal()) executeRecipeToUe();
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

    // 镜头移动时用本地预览，松手后按帧状态刷新，局部直出仍禁止自动合并。
    if (stage) {
      const overControls = ev => ev.target?.closest?.("button, a, input, select, #ue-live-vp-dirty-banner");
      function consume(ev) {
        ev.preventDefault?.();
        ev.stopPropagation?.();
      }
      stage.addEventListener("contextmenu", function (ev) {
        ev.preventDefault();
      });
      stage.addEventListener("pointerdown", function (ev) {
        if (kitGizmo?.dragging()) return consume(ev);
        // Esc or a window blur can cancel the editor drag before pointerup.
        // Its release must never fall through to a click on the underlying mesh.
        if (gizmoPointer) endGizmo({type:"pointercancel",pointerId:gizmoPointer.id});
        if (studio.liveVp.orbitDrag || (ev.button !== 0 && ev.button !== 2)) return;
        // 点击舞台内覆盖层按钮（如待同步横幅中的「⚡ 同步到 UE5」）时严禁被 3D 拖转接管吞掉 click
        if (overControls(ev)) return;
        ev.preventDefault();
        stage.focus({ preventScroll: true });
        // Shift snaps the handle if hit, otherwise it still pans. Alt always
        // reaches the overlap picker, even directly under an axis.
        const canvas = gizmoCanvas;
        if (canvas && !studio.liveVp.ueFrameFresh && ev.button === 0 && !ev.altKey &&
            kitGizmo.pointerDown(ev,canvas)) {
          gizmoPointer = {stage,canvas,id:ev.pointerId,camera:frames.get(canvas)?.camera};
          invalidateViewportRequests();
          ev.stopPropagation?.();
          try { stage.setPointerCapture(ev.pointerId); }
          catch { endGizmo({type:"pointercancel",pointerId:ev.pointerId}); }
          return;
        }
        kitGizmo?.leave();
        // A click must keep the preset, camera and last rendered frame intact.
        studio.liveVp.orbitDrag = {
          pointerId: ev.pointerId,
          mode: ev.button === 2 || ev.shiftKey ? "pan" : "rotate",
          startX: ev.clientX,
          startY: ev.clientY,
          dragging: false,
        };
        try { stage.setPointerCapture(ev.pointerId); } catch (_e) { /* 忽略 */ }
      });
      stage.addEventListener("pointermove", function (ev) {
        // A blurred window may never receive the matching pointerup. Restore
        // hover on return without treating that abandoned gesture as a click.
        if (gizmoPointer && !kitGizmo.dragging() && !ev.buttons) {
          endGizmo({type:"pointercancel",pointerId:gizmoPointer.id});
        }
        if (gizmoPointer) {
          if (gizmoPointer.id === ev.pointerId && kitGizmo.dragging()) {
            kitGizmo.pointerMove(ev,gizmoPointer.canvas);
          }
          return consume(ev);
        }
        const od = studio.liveVp.orbitDrag;
        if (!od) {
          if (gizmoCanvas && !studio.liveVp.ueFrameFresh) {
            if (ev.altKey || overControls(ev)) kitGizmo.leave();
            else if (kitGizmo.pointerMove(ev,gizmoCanvas)) consume(ev);
          }
          return;
        }
        if (od.pointerId !== ev.pointerId) return;
        const dx = ev.clientX - od.startX;
        const dy = ev.clientY - od.startY;
        if (!od.dragging) {
          if (Math.hypot(dx, dy) < 5) return;
          od.dragging = true;
          invalidateViewportRequests();
          beginOrbit();
          updateLiveViewportPresetButtons();
          od.origYaw = studio.liveVp.orbit.yaw_deg;
          od.origPitch = studio.liveVp.orbit.pitch_deg;
          od.origTarget = studio.liveVp.orbit.target.slice(0, 3);
          stage.classList.add("is-dragging");
        }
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
          const north = studio.sketch.mode === "elevation_xz" ? 1 : 0;
          studio.liveVp.orbit.target[north] = od.origTarget[north] + panScale * (ground * Math.cos(yawRad) - dx * rightX);
          studio.liveVp.orbit.target[1-north] = od.origTarget[1-north] + panScale * (ground * Math.sin(yawRad) - dx * rightY);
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
            (studio.vpFrameStale || !studio.rcOnline || studio.backendMode !== "ue5_live" || localParts()
              ? "°（本地实时预览）" : "°（松手刷新 UE5 实景）"),
          "connected"
        );
      });
      const settleOrbit = function (delay) {
        const live = !studio.vpFrameStale && !proposal.hasActiveProposal() && !visibility.active() && !localParts() &&
          studio.backendMode === "ue5_live" && studio.rcOnline;
        updateLiveViewportStatusBar(live ? "正在刷新 UE5 实景…" : "本地 3D 预览", "connected");
        if (live) scheduleLiveViewportHdRefine(delay);
      };
      const finishOrbitDrag = function (ev) {
        if (endGizmo(ev) || kitGizmo?.dragging()) return consume(ev);
        const od = studio.liveVp.orbitDrag;
        if (!od || od.pointerId !== ev.pointerId) return;
        studio.liveVp.orbitDrag = null;
        stage.classList.remove("is-dragging");
        if (od.dragging) return settleOrbit(180);
        if (ev.type !== "pointerup" || od.mode !== "rotate" ||
            Math.hypot(ev.clientX - od.startX, ev.clientY - od.startY) >= 5) return;
        // A UE still has no depth/ID buffer and may have a different camera.
        // Switch back explicitly instead of guessing an object behind the photo.
        const wasLive = studio.liveVp.ueFrameFresh;
        invalidateViewportRequests();
        if (wasLive) {
          renderDocked3dPreviewCanvas();
          notify("已切回本地 3D，请点击要编辑的物块。", "info");
          return;
        }
        pickPreviewAt($("studio-live-3d-canvas"), ev.clientX, ev.clientY, ev.altKey);
      };
      stage.addEventListener("pointerup", finishOrbitDrag);
      stage.addEventListener("pointercancel", finishOrbitDrag);
      stage.addEventListener("lostpointercapture", finishOrbitDrag);
      stage.addEventListener("pointerleave", () => kitGizmo?.leave());

      stage.addEventListener(
        "wheel",
        function (ev) {
          if (kitGizmo?.dragging()) return consume(ev);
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
  }

  return {
    invalidate3dCache, invalidateViewportRequests, renderSceneStatus, drawPreview3DScene, pickPreviewAt,
    renderDocked3dPreviewCanvas, updateLiveViewportPresetButtons, updateLiveViewportStatusBar,
    requestLiveViewportFrame, triggerLiveViewportAutoRefresh, setDocked3dVisible,
    bindViewportEvents, beginOrbit,
  };
}
