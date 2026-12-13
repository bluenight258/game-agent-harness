// Local starting points use the same editable primitives as the engine catalog.
// The upper gallery sits along the north wall. The stairs reach its open edge.
function gallery() {
  const primitives = [];
  let floor_id = "F1";
  function add(kind, fields) {
    primitives.push({ id: "atrium_" + primitives.length, kind, floor_id, ...fields });
  }
  function wall(x1, y1, x2, y2, height_cm = 360, thickness_cm = 36) {
    add("wall", { x1, y1, x2, y2, height_cm, thickness_cm });
  }
  function block(x, y, width_cm, depth_cm, height_cm, color_hex, z_cm = 0) {
    add("cover", { x, y, width_cm, depth_cm, height_cm, color_hex, z_cm, angle_deg: 0 });
  }
  const jade = "#42b8a2", sand = "#efa961", stone = "#c1cdd2", ink = "#485866";
  wall(-900, 650, 900, 650);
  wall(900, -650, 900, 650);
  wall(-900, -650, -900, 650, 65);
  wall(-900, -650, -340, -650, 65);
  wall(110, -650, 900, -650, 65);
  for (const x of [-600, -150, 300]) {
    add("window", { x, y: 650, width_cm: 310, height_cm: 190, sill_height_cm: 90, angle_deg: 0 });
  }
  add("door", { x: 900, y: -180, angle_deg: 90, width_cm: 210, height_cm: 280 });
  for (const x of [-812, -395, 50, 445, 810]) {
    add("pillar", { x, y: 260, radius_cm: 32, height_cm: 340, shape: "cube" });
  }
  add("stair", { x: 650, y: -160, width_cm: 260, depth_cm: 680,
    height_cm: 360, angle_deg: 0, steps: 14, style: "straight", has_railing: false });
  block(810, -140, 48, 720, 360, stone);
  block(810, -140, 50, 720, 18, jade, 360);
  // The low islands leave a clear lane between the entrance and the gallery.
  for (const x of [-565, 365]) {
    block(x, -190, 264, 204, 76, ink);
    block(x, -190, 272, 212, 24, stone, 76);
    block(x, -190, 204, 144, 64, jade, 100);
  }
  block(-655, -482, 330, 62, 48, sand);
  block(215, -482, 250, 62, 48, sand);
  block(-678, 28, 72, 118, 186, sand);
  block(-480, 28, 72, 118, 126, sand);
  floor_id = "F2";
  wall(-900, 650, 900, 650, 310);
  wall(900, 200, 900, 650, 310);
  wall(-900, 200, -900, 650, 100);
  for (const x of [-624, -155, 314]) {
    add("window", { x, y: 650, width_cm: 366, height_cm: 208, sill_height_cm: 55, angle_deg: 0 });
  }
  block(-196, 207, 1360, 36, 76, stone);
  block(-196, 207, 1360, 40, 18, jade, 76);
  for (const x of [-852, 850]) {
    block(x, 411, 62, 410, 36, ink, 296);
  }
  block(-1, 232, 1766, 80, 42, ink, 292);
  block(-1, 190, 1730, 8, 12, jade, 305);
  return {
    id: "gallery", title: "光庭回廊", mode: "topdown_xy", grid_cm: 50,
    world_width_cm: 2200, world_depth_cm: 1700, active_floor_id: "F1",
    floors: [
      { id: "F1", name: "中庭", height_cm: 360, elevation_cm: 0 },
      { id: "F2", name: "回廊", height_cm: 340, elevation_cm: 360 },
    ],
    primitives,
  };
}

export function editorSamples(catalog) {
  return [gallery(), { id: "empty", title: "新建空白场景", mode: "topdown_xy" }, ...catalog];
}
