// Editor-only visibility. Keys survive undo (which replaces record objects), but
// never become part of the sketch, generation payload, draft or exported plan.
export const collections = ["primitives", "strokes", "zones", "labels"];
export const records = sketch => collections.flatMap(name => sketch[name] || []);
export const groupOf = p => p.kind ? "primitive" : Array.isArray(p.points) ? "stroke" : "text" in p ? "label" : "zone";
export const keyOf = p => groupOf(p) + ":" + p.id;

export function createVisibility(studio) {
  const ghost = new Set(), hidden = new Set(), only = new Set();
  let cut = null, revision = 0;
  function base(p) {
    const sk = studio.sketch;
    if (sk.mode === "elevation_xz") return p.kind === "wall" ? Math.min(p.y1, p.y2) : Number(p.y || 0);
    const floor = sk.floors?.find(f => f.id === p.floor_id);
    const offset = p.kind === "window" ? p.sill_height_cm ?? 100 :
      p.z_cm ?? ({ light:320, spawn:100, target:150 }[p.kind] || 0);
    return Number(floor?.elevation_cm || 0) + Number(offset);
  }
  function range() {
    const top = [], bottom = [];
    for (const fl of studio.sketch.floors || []) {
      bottom.push(Number(fl.elevation_cm || 0));
      top.push(bottom.at(-1) + Number(fl.height_cm || 360));
    }
    for (const item of records(studio.sketch)) {
      const z = base(item);
      bottom.push(z);
      top.push(z + Number(item.height_cm || 1));
    }
    return [Math.floor(Math.min(0,...bottom)), Math.ceil(Math.max(100,...top))];
  }
  function active() { return Boolean(ghost.size || hidden.size || only.size || cut != null); }
  function mode(p) {
    if (!active()) return "";
    if (!p) return only.size ? "ghost" : "";
    const key = keyOf(p);
    if (hidden.has(key) || (cut != null && base(p) >= cut)) return "hidden";
    if (ghost.has(key) || (only.size && !only.has(key))) return "ghost";
    return "";
  }
  function reconcile() {
    if (!active()) return;
    const keys = new Set(records(studio.sketch).map(keyOf));
    for (const set of [ghost, hidden, only]) {
      for (const key of set) if (!keys.has(key)) { set.delete(key); revision++; }
    }
  }
  function reset() {
    only.clear();
    hidden.clear();
    ghost.clear();
    cut = null;
    revision++;
  }
  function apply(action, items = [], value) {
    if (action === "reset") return reset();
    if (action === "isolate") {
      only.clear();
      const visible = items.filter(p => !mode(p));
      for (const p of visible) only.add(keyOf(p));
    } else if (action === "cut") {
      cut = Number.isFinite(value) ? value : null;
    } else {
      for (const p of items) {
        const key = keyOf(p);
        ghost.delete(key);
        hidden.delete(key);
        if (action === "ghost") ghost.add(key);
        if (action === "hide") hidden.add(key);
        if (action !== "restore") only.delete(key);
      }
    }
    revision++;
  }
  // Apply the section plane to the actual local geometry, keeping the original
  // framing and pick coordinates. UE frames and source records are untouched.
  function section(data) {
    if (!active()) return data;
    function part(b) {
      const state = mode(b.owner);
      if (state === "hidden") return [];
      let visible = b;
      if (cut != null) {
        const bottom = b.worldCorners || b.botPts;
        if (bottom[0][2] >= cut) return [];
        const top = b.worldCorners ? bottom.slice(4) : b.topPts;
        if (top[0][2] > cut) {
          const capped = top.map(([x,y]) => [x,y,cut]);
          visible = b.worldCorners ? { ...b, worldCorners: bottom.slice(0,4).concat(capped) } : { ...b, topPts: capped };
        }
      }
      return state === "ghost" ? [{ ...visible, ghost:true, alpha:.15, stroke:"rgba(155,203,214,.7)" }] : [visible];
    }
    const inView = m => !mode(m.owner) && (cut == null || m.z <= cut);
    return { ...data, bakedBoxes:data.bakedBoxes.flatMap(part), bakedPolygons:data.bakedPolygons.flatMap(part),
      labels3d:data.labels3d.filter(inView), lights3d:data.lights3d.filter(inView) };
  }
  return { active, mode, base, range, ghost, hidden, only, apply, reset, reconcile, section,
    get cut() { return cut; }, get revision() { return revision; }, peek:null };
}
