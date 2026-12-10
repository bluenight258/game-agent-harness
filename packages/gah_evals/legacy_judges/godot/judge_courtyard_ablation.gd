extends SceneTree

var _mode: String = "judge"
var _out_png: String = ""

func _initialize() -> void:
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--mode="):
			_mode = arg.substr(7)
		elif arg.begins_with("--out-png="):
			_out_png = arg.substr(10)
	call_deferred("_run")

func _wait_frames(n: int) -> void:
	for _i in range(n):
		await process_frame

func _vec3_arr(v: Vector3) -> Array:
	return [snappedf(v.x, 0.0001), snappedf(v.y, 0.0001), snappedf(v.z, 0.0001)]

func _shape_world_aabb(cs: CollisionShape3D) -> AABB:
	var sh := cs.shape
	if sh == null:
		return AABB()
	var local_sz := Vector3.ZERO
	if sh is BoxShape3D:
		local_sz = sh.size
	elif sh is CylinderShape3D:
		local_sz = Vector3(sh.radius * 2.0, sh.height, sh.radius * 2.0)
	elif sh is CapsuleShape3D:
		local_sz = Vector3(sh.radius * 2.0, sh.height, sh.radius * 2.0)
	elif sh is SphereShape3D:
		local_sz = Vector3(sh.radius * 2.0, sh.radius * 2.0, sh.radius * 2.0)
	else:
		return AABB()
	var half := local_sz * 0.5
	var xf := cs.global_transform
	var first := true
	var out := AABB()
	for sx in [-1.0, 1.0]:
		for sy in [-1.0, 1.0]:
			for sz in [-1.0, 1.0]:
				var wp := xf * Vector3(half.x * sx, half.y * sy, half.z * sz)
				if first:
					out = AABB(wp, Vector3.ZERO)
					first = false
				else:
					out = out.expand(wp)
	return out

func _mesh_world_aabb(mi: MeshInstance3D) -> AABB:
	if mi.mesh == null:
		return AABB()
	var lb := mi.mesh.get_aabb()
	var xf := mi.global_transform
	var first := true
	var out := AABB()
	for i in range(8):
		var wp := xf * lb.get_endpoint(i)
		if first:
			out = AABB(wp, Vector3.ZERO)
			first = false
		else:
			out = out.expand(wp)
	return out

func _node_world_bounds(n: Node3D) -> Dictionary:
	# 优先取直接子 CollisionShape3D 的合并世界 AABB（最精确对应静态物理几何，消除枢轴原点差异），其次取 MeshInstance3D
	var col_boxes: Array[AABB] = []
	var mesh_boxes: Array[AABB] = []
	if n is CollisionShape3D:
		var ab := _shape_world_aabb(n)
		if ab.size.length() > 0.001:
			col_boxes.append(ab)
	elif n is MeshInstance3D:
		var ab := _mesh_world_aabb(n)
		if ab.size.length() > 0.001:
			mesh_boxes.append(ab)
	elif n is CSGBox3D:
		var sz: Vector3 = n.size
		var xf := n.global_transform
		var half := sz * 0.5
		var first := true
		var ab := AABB()
		for sx in [-1.0, 1.0]:
			for sy in [-1.0, 1.0]:
				for sz_i in [-1.0, 1.0]:
					var wp := xf * Vector3(half.x * sx, half.y * sy, half.z * sz_i)
					if first:
						ab = AABB(wp, Vector3.ZERO)
						first = false
					else:
						ab = ab.expand(wp)
		col_boxes.append(ab)
	else:
		for c in n.get_children():
			if c is CollisionShape3D:
				var ab := _shape_world_aabb(c)
				if ab.size.length() > 0.001:
					col_boxes.append(ab)
			elif c is MeshInstance3D:
				var ab := _mesh_world_aabb(c)
				if ab.size.length() > 0.001:
					mesh_boxes.append(ab)

	var boxes := col_boxes if col_boxes.size() > 0 else mesh_boxes
	if boxes.size() == 0:
		return {"has_bounds": false, "pos": n.global_position, "size": null}
	var merged: AABB = boxes[0]
	for i in range(1, boxes.size()):
		merged = merged.merge(boxes[i])
	return {"has_bounds": true, "pos": merged.get_center(), "size": merged.size}

func _infer_role(n: Node) -> String:
	if n.has_meta("harness_role"):
		var mr := String(n.get_meta("harness_role")).to_lower()
		if mr != "":
			return mr
	var low := n.name.to_lower()
	if "pond" in low and ("bed" in low or "basin" in low or "floor" in low):
		return "pond"
	if ("pavilion" in low or "pav" in low) and ("terrace" in low or "dais" in low or "base" in low or "platform" in low):
		return "dais"
	if "terrace" in low and not ("edge" in low or "curb" in low or "rail" in low or "step" in low):
		return "dais"
	if ("pav" in low or "pavilion" in low) and ("pillar" in low or "col" in low or "post" in low):
		return "pillar"
	if "pillar" in low and not ("corr" in low or "corridor" in low or "trim" in low or "plinth" in low or "base" in low):
		return "pillar"
	if "bridge" in low and not ("post" in low or "cap" in low or "rail" in low or "lantern" in low):
		return "bridge"
	if ("corridor" in low or "corr" in low) and ("deck" in low or "base" in low or "floor" in low or "platform" in low):
		return "corridor"
	if "wall" in low or "floor" in low or "courtfloor" in low:
		return "structure"
	return ""

func _walk_nodes(node: Node, out_all: Array[Node]) -> void:
	out_all.append(node)
	for c in node.get_children():
		_walk_nodes(c, out_all)

func _run() -> void:
	var packed := load("res://scenes/chinese_courtyard.tscn")
	if packed == null:
		print("JUDGE_JSON:" + JSON.stringify({"ok": false, "error": "Cannot load res://scenes/chinese_courtyard.tscn"}))
		quit(1)
		return
	var scene: Node = packed.instantiate()
	root.add_child(scene)
	await _wait_frames(10)

	if _mode == "render":
		var img := root.get_viewport().get_texture().get_image()
		var saved := false
		var w := 0
		var h := 0
		var lmean := 0.0
		var lstd := 0.0
		var non_black := 0.0
		if img != null:
			saved = img.save_png(_out_png) == OK
			w = img.get_width()
			h = img.get_height()
			var s1 := 0.0
			var s2 := 0.0
			var nb := 0
			var cnt := 0
			for y in range(0, h, 8):
				for x in range(0, w, 8):
					var c := img.get_pixel(x, y)
					var l := (0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b) * 255.0
					s1 += l
					s2 += l * l
					if l > 3.0:
						nb += 1
					cnt += 1
			lmean = s1 / maxf(1.0, float(cnt))
			lstd = sqrt(maxf(0.0, s2 / maxf(1.0, float(cnt)) - lmean * lmean))
			non_black = 100.0 * float(nb) / maxf(1.0, float(cnt))

		# HUD 像素审计
		var vp := root.get_viewport().get_visible_rect().size
		var hud_panels: Array = []
		var hud_clipped: Array = []
		var hud_overlaps: Array = []
		var all_n: Array[Node] = []
		_walk_nodes(scene, all_n)
		for n in all_n:
			if n is CanvasLayer:
				for c in n.get_children():
					if c is Control and c.visible:
						var r: Rect2 = c.get_global_rect()
						if r.size.x > 4.0 and r.size.y > 4.0:
							hud_panels.append({"name": c.name, "x": r.position.x, "y": r.position.y, "w": r.size.x, "h": r.size.y})
							if r.position.x < -1.0 or r.position.y < -1.0 or r.end.x > vp.x + 1.0 or r.end.y > vp.y + 1.0:
								hud_clipped.append(c.name)
		for i in range(hud_panels.size()):
			for j in range(i + 1, hud_panels.size()):
				var a: Dictionary = hud_panels[i]
				var b: Dictionary = hud_panels[j]
				if Rect2(a["x"], a["y"], a["w"], a["h"]).intersects(Rect2(b["x"], b["y"], b["w"], b["h"])):
					hud_overlaps.append([a["name"], b["name"]])

		print("RENDER_JSON:" + JSON.stringify({
			"ok": saved,
			"image": {"saved": saved, "width": w, "height": h, "luma_mean": snappedf(lmean, 0.01), "luma_std": snappedf(lstd, 0.01), "non_black_pct": snappedf(non_black, 0.01)},
			"hud": {"panels": hud_panels.size(), "clipped": hud_clipped, "overlaps": hud_overlaps},
		}))
		quit(0)
		return

	# Headless 几何、锁定结构、视线、月洞门通透与精修指标裁判
	var all_nodes: Array[Node] = []
	_walk_nodes(scene, all_nodes)

	var structural_nodes: Array = []
	var landmark_elements: Array = []
	var col_count := 0
	var light_count := 0
	var csg_moon_gate_found := false
	var plaque_found := false
	var player_found := false
	var eye_pos := Vector3(0.0, 1.72, 7.25)
	var ambient_energy := -1.0
	var glow_enabled := false
	var sky_enabled := false
	var wall_xs: Array[float] = []
	var wall_zs: Array[float] = []
	var wall_heights: Array[float] = []

	for n in all_nodes:
		if n is CollisionShape3D:
			col_count += 1
		elif n is CSGShape3D and n.use_collision:
			col_count += 1
		if n is Light3D:
			light_count += 1
		if n is CSGCombiner3D or ("moon" in n.name.to_lower() and n is CSGShape3D):
			csg_moon_gate_found = true
		if n is Label3D and ("听" in n.text or "轩" in n.text or "庭" in n.text):
			plaque_found = true
		if n is WorldEnvironment and n.environment != null:
			ambient_energy = n.environment.ambient_light_energy
			glow_enabled = n.environment.glow_enabled
			sky_enabled = n.environment.background_mode == Environment.BG_SKY
		if n is CharacterBody3D:
			player_found = true
			var cam: Node = n.get_node_or_null("Camera3D")
			if cam is Camera3D:
				eye_pos = cam.global_position

		if n is StaticBody3D or n is CSGBox3D:
			var bnd := _node_world_bounds(n)
			if not bnd["has_bounds"]:
				continue
			var pos: Vector3 = bnd["pos"]
			var sz: Vector3 = bnd["size"]
			var role := _infer_role(n)
			var lock_str := String(n.get_meta("harness_lock")) if n.has_meta("harness_lock") else "editable"
			var hid := String(n.get_meta("harness_id")) if n.has_meta("harness_id") else ""

			structural_nodes.append({
				"name": n.name,
				"node_type": n.get_class(),
				"lock": lock_str,
				"harness_id": hid,
				"role": role,
				"pos": _vec3_arr(pos),
				"size": _vec3_arr(sz),
			})

			if role in ["pond", "dais", "pillar", "bridge", "corridor"]:
				# 排除明显只是细小饰件的误匹配
				var valid_lm := true
				if role == "pillar" and sz.y < 1.8:
					valid_lm = false
				if role == "dais" and (sz.x < 3.0 or sz.z < 2.0):
					valid_lm = false
				if role == "pond" and (sz.x < 3.0 or sz.z < 2.0):
					valid_lm = false
				if valid_lm:
					landmark_elements.append({
						"name": n.name,
						"role": role,
						"pos": _vec3_arr(pos),
						"size": _vec3_arr(sz),
					})

			# 估算外围围墙净尺寸
			var low_n: String = String(n.name).to_lower()
			if "wall" in low_n and not ("moon" in low_n or "screen" in low_n):
				if sz.z > 10.0 and abs(pos.x) > 6.0:
					wall_xs.append(pos.x - signf(pos.x) * sz.x * 0.5)
					wall_heights.append(sz.y)
				elif sz.x > 12.0 and abs(pos.z) > 5.0:
					wall_zs.append(pos.z - signf(pos.z) * sz.z * 0.5)
					wall_heights.append(sz.y)

	var est_w := 22.0
	var est_l := 18.0
	var est_h := 3.7
	if wall_xs.size() >= 2:
		wall_xs.sort()
		est_w = abs(wall_xs[wall_xs.size() - 1] - wall_xs[0])
	if wall_zs.size() >= 2:
		wall_zs.sort()
		est_l = abs(wall_zs[wall_zs.size() - 1] - wall_zs[0])
	if wall_heights.size() > 0:
		var hs := 0.0
		for hv in wall_heights:
			hs += hv
		est_h = hs / float(wall_heights.size())

	# 物理射线检验：主视线望向主亭无遮挡 + 月洞门圆洞通透
	await physics_frame
	var space := root.get_world_3d().direct_space_state
	var q_pav := PhysicsRayQueryParameters3D.create(eye_pos, Vector3(0.0, 2.35, -3.5))
	var hit_pav := space.intersect_ray(q_pav)
	var sightline_clear := hit_pav.is_empty()

	var q_mg := PhysicsRayQueryParameters3D.create(Vector3(7.45, 1.48, -0.8), Vector3(7.45, 1.48, -2.8))
	var hit_mg := space.intersect_ray(q_mg)
	var moon_gate_open := hit_mg.is_empty()

	# 粗略统计新增非基线园林道具节点（竹林/松树/太湖石/灯笼/茶桌/抱鼓石/荷花等）
	var prop_groups := 0
	for n in all_nodes:
		var ln: String = String(n.name).to_lower()
		if n is Node3D and ("bamboo" in ln or "pine" in ln or "taihu" in ln or "rock" in ln or "lotus" in ln or "lantern" in ln or "tea" in ln or "table" in ln or "drum" in ln or "koi" in ln):
			prop_groups += 1

	print("JUDGE_JSON:" + JSON.stringify({
		"ok": true,
		"godot_version": Engine.get_version_info().get("string", ""),
		"room_size_m": [snappedf(est_w, 0.02), snappedf(est_h, 0.02), snappedf(est_l, 0.02)],
		"structural_nodes": structural_nodes,
		"elements": landmark_elements,
		"metrics": {
			"total_nodes": all_nodes.size(),
			"collision_shape_count": col_count,
			"light_count": light_count,
			"ambient_light_energy": snappedf(ambient_energy, 0.001),
			"glow_enabled": glow_enabled,
			"sky_enabled": sky_enabled,
			"csg_moon_gate_found": csg_moon_gate_found,
			"plaque_found": plaque_found,
			"prop_groups": prop_groups,
		},
		"checks": {
			"player_exists": player_found,
			"sightline_to_pavilion_clear": sightline_clear,
			"moon_gate_open": moon_gate_open,
		},
	}))
	quit(0)
