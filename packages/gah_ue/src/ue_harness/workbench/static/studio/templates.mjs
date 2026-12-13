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
  function block(x, y, width_cm, depth_cm, height_cm, color_hex, z_cm = 0, name = "") {
    const fields = { x, y, width_cm, depth_cm, height_cm, color_hex, z_cm, angle_deg: 0 };
    // 使用 editor_name 供物体管理器展示语义名称，避免 2D/3D 视口被 18 个悬浮黑底标签糊满
    if (name) fields.editor_name = name;
    add("cover", fields);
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
  // 楼梯西侧护壁与青玉压顶（让出东大门通行流线，且严格齐平 F2 楼板底面 Z=340、止于 Y=180 零穿模）
  block(496, -160, 48, 680, 340, stone, 0, "楼梯侧墙");
  block(496, -160, 50, 680, 18, jade, 340, "楼梯压顶");
  // The low islands leave a clear lane between the entrance and the gallery.
  for (const x of [-565, 365]) {
    block(x, -190, 264, 204, 76, ink, 0, "中庭展台底座");
    block(x, -190, 272, 212, 24, stone, 76, "中庭展台台面");
    block(x, -190, 204, 144, 64, jade, 100, "中庭展台核心");
  }
  block(-655, -482, 330, 62, 48, sand, 0, "南侧休憩长凳");
  block(215, -482, 250, 62, 48, sand, 0, "东侧休憩长凳");
  block(-678, 28, 72, 118, 186, sand, 0, "西侧信息立柱");
  block(-480, 28, 72, 118, 126, sand, 0, "西侧导览台");
  floor_id = "F2";
  wall(-900, 650, 900, 650, 310);
  wall(900, 200, 900, 650, 310);
  wall(-900, 200, -900, 650, 100);
  for (const x of [-624, -155, 314]) {
    add("window", { x, y: 650, width_cm: 366, height_cm: 208, sill_height_cm: 55, angle_deg: 0 });
  }
  // F2 回廊护栏右端收到 X=520 衔接楼梯西缘且不挡上口
  block(-178, 207, 1396, 36, 76, stone, 0, "二层回廊护栏");
  block(-178, 207, 1396, 40, 18, jade, 76, "回廊护栏扶手");
  // F2 西南角补承重方柱托起屋顶西梁，告别悬空；纵梁与南大梁严丝合缝对齐墙顶 Z=310 零穿模
  add("pillar", { x: -852, y: 232, radius_cm: 30, height_cm: 268, shape: "cube" });
  for (const x of [-852, 850]) {
    block(x, 452, 62, 360, 36, ink, 274, "屋顶纵梁");
  }
  block(-1, 232, 1766, 80, 42, ink, 268, "屋顶南大梁");
  block(-1, 188, 1730, 8, 16, jade, 294, "檐口青玉饰条");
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
