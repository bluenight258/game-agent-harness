extends SceneTree

# 4 路输入模态消融实验统一真机 Godot 4.6.1 裁判脚本（零偏袒，基于真实场景树与物理射线）

var _out_path := ""
var _report: Dictionary = {
	"godot_version": "",
	"load_ok": false,
	"room_size_m": [0.0, 0.0, 0.0],
	"elements": [],
	"all_structural_nodes": [],
	"metrics": {},
	"checks": {},
}


func _init() -> void:
	call_deferred("_run")


func _get_arg(flag: String, fallback: String = "") -> String:
	var args := OS.get_cmdline_user_args()
	for i in range(args.size()):
		if str(args[i]) == flag and i + 1 < args.size():
			return str(args[i + 1])
	return fallback


func _infer_role(node: Node) -> String:
	if node.has_meta("harness_role"):
		var r := str(node.get_meta("harness_role")).strip_edges().to_lower()
		if not r.is_empty():
			return r
	var n := str(node.name).to_lower()
	if "pillar" in n or "column" in n or "col_" in n:
		return "pillar"
	if "cover" in n or "barricade" in n or "bunker" in n:
		return "cover"
	if "core" in n or "pedestal" in n or "vaultcore" in n:
		return "core"
	if "dais" in n or "platform" in n or "stage" in n:
		return "dais"
	if "spawn" in n:
		return "spawn"
	if "wall" in n or "floor" in n or "ceiling" in n or "lintel" in n:
		return "structure"
	return ""


func _node_world_bounds(node: Node3D) -> Dictionary:
	# 优先基于碰撞体或主几何网格计算真实的 3D 世界中心与尺寸，消除“脚底原点 y=0 vs 几何中心 y=h/2”写法差异导致的假 RMSE
	var candidates: Array[Node] = [node]
	for c in node.get_children():
		candidates.append(c)
	for cand in candidates:
		if cand is CSGBox3D:
			var b := cand as CSGBox3D
			var sz := Vector3(absf(b.size.x * b.global_basis.x.length()), absf(b.size.y * b.global_basis.y.length()), absf(b.size.z * b.global_basis.z.length()))
			return {"center": b.global_position, "size": sz}
		if cand is CSGCylinder3D:
			var cy := cand as CSGCylinder3D
			var sz := Vector3(cy.radius * 2.0 * cy.global_basis.x.length(), cy.height * cy.global_basis.y.length(), cy.radius * 2.0 * cy.global_basis.z.length())
			return {"center": cy.global_position, "size": sz}
		if cand is CollisionShape3D and (cand as CollisionShape3D).shape != null:
			var col := cand as CollisionShape3D
			var sh := col.shape
			var sx := col.global_basis.x.length()
			var sy := col.global_basis.y.length()
			var sz_len := col.global_basis.z.length()
			if sh is BoxShape3D:
				var bs := (sh as BoxShape3D).size
				return {"center": col.global_position, "size": Vector3(absf(bs.x * sx), absf(bs.y * sy), absf(bs.z * sz_len))}
			if sh is CylinderShape3D:
				var cs := sh as CylinderShape3D
				return {"center": col.global_position, "size": Vector3(cs.radius * 2.0 * sx, cs.height * sy, cs.radius * 2.0 * sz_len)}
		if cand is MeshInstance3D and (cand as MeshInstance3D).mesh != null:
			var mi := cand as MeshInstance3D
			var aabb := mi.mesh.get_aabb()
			var sz := Vector3(absf(aabb.size.x * mi.global_basis.x.length()), absf(aabb.size.y * mi.global_basis.y.length()), absf(aabb.size.z * mi.global_basis.z.length()))
			var local_center := aabb.position + aabb.size * 0.5
			return {"center": mi.to_global(local_center), "size": sz}
	return {"center": node.global_position, "size": Vector3.ZERO}


func _collect_tree(node: Node, out_all: Array[Node]) -> void:
	if node == null:
		return
	out_all.append(node)
	for c in node.get_children():
		_collect_tree(c, out_all)


func _xz_edge_gap(pa: Vector3, sa: Vector3, pb: Vector3, sb: Vector3) -> float:
	var dx := maxf(0.0, absf(pa.x - pb.x) - (sa.x + sb.x) * 0.5)
	var dz := maxf(0.0, absf(pa.z - pb.z) - (sa.z + sb.z) * 0.5)
	return sqrt(dx * dx + dz * dz)


func _run() -> void:
	_out_path = _get_arg("--out", "")
	_report["godot_version"] = str(Engine.get_version_info().get("string", "unknown"))
	var main_scene := str(ProjectSettings.get_setting("application/run/main_scene", "res://scenes/cyber_vault.tscn"))
	if not ResourceLoader.exists(main_scene):
		_finish()
		return
	var packed := ResourceLoader.load(main_scene) as PackedScene
	if packed == null:
		_finish()
		return
	var inst := packed.instantiate()
	if inst == null:
		_finish()
		return
	root.add_child(inst)
	current_scene = inst
	_report["load_ok"] = true

	for _i in range(6):
		await process_frame
		await physics_frame

	var all_nodes: Array[Node] = []
	_collect_tree(inst, all_nodes)

	var col_count := 0
	var light_count := 0
	var glow_enabled := false
	var ambient_energy := -1.0
	var scoreboard_node: Label3D = null
	var cam: Camera3D = null
	var player: Node3D = null

	var floor_size := Vector3.ZERO
	var wall_xs: Array[float] = []
	var wall_zs: Array[float] = []
	var ceil_y := -1.0
	var covers: Array[Dictionary] = []
	var prop_count := 0
	var seen_element_bodies: Dictionary = {}

	for n in all_nodes:
		if n is CollisionShape3D:
			col_count += 1
		elif n is CSGShape3D and (n as CSGShape3D).use_collision:
			col_count += 1
		elif n is Light3D:
			light_count += 1
		elif n is WorldEnvironment:
			var we := n as WorldEnvironment
			if we.environment != null:
				glow_enabled = we.environment.glow_enabled
				ambient_energy = we.environment.ambient_light_energy
		elif n is Label3D:
			var lb := n as Label3D
			var txt_up := str(lb.text).to_upper()
			if "CYBER VAULT" in txt_up:
				if scoreboard_node == null or lb.global_position.z < scoreboard_node.global_position.z:
					scoreboard_node = lb
			elif scoreboard_node == null and ("VAULT" in txt_up or "SECTOR" in txt_up):
				scoreboard_node = lb
		elif n is Camera3D and cam == null:
			cam = n as Camera3D
		elif n is CharacterBody3D and (n.is_in_group("player") or player == null):
			player = n as Node3D

		if n is Node3D and n != inst:
			var n3 := n as Node3D
			var role := _infer_role(n)
			var nm_low := str(n.name).to_lower()
			var bnd := _node_world_bounds(n3)
			var wcenter: Vector3 = bnd["center"]
			var sz: Vector3 = bnd["size"]
			var lock_val := str(n.get_meta("harness_lock")) if n.has_meta("harness_lock") else "editable"
			var hid := str(n.get_meta("harness_id")) if n.has_meta("harness_id") else ""

			# 记录顶层物理/结构容器供不变量比对（位置使用真实世界中心）
			if n is StaticBody3D or n is CSGShape3D or n is Marker3D or n is Label3D or n.has_meta("harness_lock"):
				_report["all_structural_nodes"].append({
					"name": str(n.name),
					"node_type": n.get_class(),
					"role": role,
					"lock": lock_val,
					"harness_id": hid,
					"pos": [round(wcenter.x * 1000.0) / 1000.0, round(wcenter.y * 1000.0) / 1000.0, round(wcenter.z * 1000.0) / 1000.0],
					"size": [round(sz.x * 1000.0) / 1000.0, round(sz.y * 1000.0) / 1000.0, round(sz.z * 1000.0) / 1000.0] if sz != Vector3.ZERO else null,
				})

			# 估算房间主尺寸（从 Floor / Ceiling / 外墙提取）
			if "floor" in nm_low and sz.x > 6.0 and sz.z > 6.0 and sz.y < 1.2:
				if sz.x > floor_size.x:
					floor_size = sz
			if "ceiling" in nm_low and sz.x > 6.0 and sz.z > 6.0:
				ceil_y = wcenter.y - sz.y * 0.5
			if "wall_west" in nm_low or "leftwall" in nm_low or ("west" in nm_low and "wall" in nm_low):
				wall_xs.append(wcenter.x + sz.x * 0.5)
			elif "wall_east" in nm_low or "rightwall" in nm_low or ("east" in nm_low and "wall" in nm_low):
				wall_xs.append(wcenter.x - sz.x * 0.5)
			elif "wall_north" in nm_low or "northwall" in nm_low or "backwall" in nm_low:
				wall_zs.append(wcenter.z + sz.z * 0.5)
			elif "wall_south" in nm_low or "southwall" in nm_low or "frontwall" in nm_low:
				wall_zs.append(wcenter.z - sz.z * 0.5)

			# 提取关键意图实体（仅计入物理结构 StaticBody3D / CSGShape3D，过滤纯装饰灯条 MeshInstance3D）
			if role in ["dais", "core", "pillar", "cover"] and (n is StaticBody3D or n is CSGShape3D):
				var key := str(n.get_path())
				if not seen_element_bodies.has(key) and sz != Vector3.ZERO:
					seen_element_bodies[key] = true
					var rec := {
						"name": str(n.name),
						"role": role,
						"pos": [round(wcenter.x * 1000.0) / 1000.0, round(wcenter.y * 1000.0) / 1000.0, round(wcenter.z * 1000.0) / 1000.0],
						"size": [round(sz.x * 1000.0) / 1000.0, round(sz.y * 1000.0) / 1000.0, round(sz.z * 1000.0) / 1000.0],
					}
					_report["elements"].append(rec)
					if role == "cover":
						covers.append({"pos": wcenter, "size": sz})
			elif role == "prop" or "prop" in nm_low or "console" in nm_low or "terminal" in nm_low or "crate" in nm_low or "beacon" in nm_low or "pylon" in nm_low or "rack" in nm_low or "holo" in nm_low:
				if n is StaticBody3D or n is CSGShape3D or (n is Node3D and not (n is MeshInstance3D and n.get_parent() is StaticBody3D) and not (n is CollisionShape3D)):
					prop_count += 1

	# 计算室内净空长宽高
	var room_w := floor_size.x
	var room_l := floor_size.z
	var room_h := ceil_y if ceil_y > 1.0 else 5.0
	if wall_xs.size() >= 2:
		wall_xs.sort()
		var span_x := absf(wall_xs[wall_xs.size() - 1] - wall_xs[0])
		if span_x >= 4.0:
			room_w = span_x
	if wall_zs.size() >= 2:
		wall_zs.sort()
		var span_z := absf(wall_zs[wall_zs.size() - 1] - wall_zs[0])
		if span_z >= 4.0:
			room_l = span_z
	_report["room_size_m"] = [round(room_w * 100.0) / 100.0, round(room_h * 100.0) / 100.0, round(room_l * 100.0) / 100.0]

	# 物理射线验证：南门洞贯通 + 玩家眼位直视金库核心 + 玩家直视 3D 记分牌 + 侧通道可通行
	var space := root.get_world_3d().direct_space_state
	var exclude_rids: Array[RID] = []
	if player is CollisionObject3D:
		exclude_rids.append((player as CollisionObject3D).get_rid())

	# 1) 南墙门洞平面（z=6.70..7.25）是否真开洞（允许门洞外侧 z>=7.3 存在气密防爆封门防漏光）
	var q_door := PhysicsRayQueryParameters3D.create(Vector3(0.0, 1.5, 6.70), Vector3(0.0, 1.5, 7.25))
	q_door.exclude = exclude_rids
	var h_door := space.intersect_ray(q_door)
	var door_open := h_door.is_empty()

	# 2) 玩家眼位直视金库核心是否零遮挡
	var eye_pos := cam.global_position if cam != null else Vector3(0.0, 1.65, 5.4)
	var q_core := PhysicsRayQueryParameters3D.create(eye_pos, Vector3(0.0, 1.5, -4.1))
	q_core.exclude = exclude_rids
	var h_core := space.intersect_ray(q_core)
	var sight_core_clear := h_core.is_empty() or (h_core.get("collider") is Node and _infer_role(h_core["collider"] as Node) in ["core", "dais"])

	# 3) 玩家眼位直视 3D 记分牌是否零遮挡
	var sight_sb_clear := false
	if scoreboard_node != null:
		var q_sb := PhysicsRayQueryParameters3D.create(eye_pos, scoreboard_node.global_position + Vector3(0.0, 0.0, 0.25))
		q_sb.exclude = exclude_rids
		var h_sb := space.intersect_ray(q_sb)
		sight_sb_clear = h_sb.is_empty()

	# 4) 通道可通行检查：左右两侧中路走廊（x = ±2.0, y = 0.85, z = 4.8 -> -2.8）至少有一条完全畅通
	var lane_l := space.intersect_ray(PhysicsRayQueryParameters3D.create(Vector3(-2.0, 0.85, 4.8), Vector3(-2.0, 0.85, -2.8)))
	var lane_r := space.intersect_ray(PhysicsRayQueryParameters3D.create(Vector3(2.0, 0.85, 4.8), Vector3(2.0, 0.85, -2.8)))
	var nav_lane_clear := lane_l.is_empty() or lane_r.is_empty()

	# 5) 掩体最小边到边间距
	var min_cover_gap := 99.0
	for i in range(covers.size()):
		for j in range(i + 1, covers.size()):
			var gap := _xz_edge_gap(covers[i]["pos"], covers[i]["size"], covers[j]["pos"], covers[j]["size"])
			min_cover_gap = minf(min_cover_gap, gap)
	if covers.size() < 2:
		min_cover_gap = 0.0

	_report["metrics"] = {
		"total_nodes": all_nodes.size(),
		"collision_shape_count": col_count,
		"light_count": light_count,
		"glow_enabled": glow_enabled,
		"ambient_light_energy": round(ambient_energy * 1000.0) / 1000.0,
		"prop_nodes_added": prop_count,
		"cover_count": covers.size(),
		"min_cover_gap_m": round(min_cover_gap * 100.0) / 100.0,
		"eye_pos": [round(eye_pos.x * 100.0) / 100.0, round(eye_pos.y * 100.0) / 100.0, round(eye_pos.z * 100.0) / 100.0],
		"scoreboard_found": scoreboard_node != null,
	}
	_report["checks"] = {
		"south_door_open": door_open,
		"sightline_to_core_clear": sight_core_clear,
		"sightline_to_scoreboard_clear": sight_sb_clear,
		"nav_lane_clear": nav_lane_clear,
		"player_exists": player != null and cam != null,
	}
	_finish()


func _finish() -> void:
	if not _out_path.is_empty():
		var fa := FileAccess.open(_out_path, FileAccess.WRITE)
		if fa != null:
			fa.store_string(JSON.stringify(_report, "  "))
			fa.close()
	print("MODALITY_JUDGE_JSON:" + JSON.stringify(_report))
	quit(0)
