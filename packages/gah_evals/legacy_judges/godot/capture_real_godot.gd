extends SceneTree

# 真实 Godot 4.6.1 GPU 实机渲染截屏 + 3D 构图与 2D HUD 视口边界客观审计脚本

func _init() -> void:
	call_deferred("_capture")


func _get_user_arg(flag: String, default_val: String = "") -> String:
	var args := OS.get_cmdline_user_args()
	for i in range(args.size()):
		if str(args[i]) == flag and i + 1 < args.size():
			return str(args[i + 1])
	return default_val


func _find_by_class(node: Node, cls_name: String, out: Array[Node]) -> void:
	if node == null:
		return
	if node.is_class(cls_name):
		out.append(node)
	for c in node.get_children():
		_find_by_class(c, cls_name, out)


func _collect_top_hud_panels(node: Node, out: Array[Control], inside_panel: bool = false) -> void:
	if node == null:
		return
	if node is Control:
		var ctrl := node as Control
		if not ctrl.visible:
			return
		var is_panel := (ctrl is PanelContainer or ctrl is Panel)
		if is_panel and not inside_panel:
			var r := ctrl.get_global_rect()
			if r.size.x >= 40.0 and r.size.y >= 20.0:
				out.append(ctrl)
				return
	for c in node.get_children():
		_collect_top_hud_panels(c, out, inside_panel)


func _capture() -> void:
	var out_png := _get_user_arg("--out-png", "")
	var out_layout := _get_user_arg("--out-layout", "")
	var main_scene := str(ProjectSettings.get_setting("application/run/main_scene", "res://scenes/neon_range.tscn"))
	var inst: Node = null
	if ResourceLoader.exists(main_scene):
		var packed := ResourceLoader.load(main_scene) as PackedScene
		if packed != null:
			inst = packed.instantiate()
			if inst != null:
				root.add_child(inst)
				current_scene = inst

	for _i in range(18):
		await process_frame

	var vp := root.get_viewport()
	var vp_rect := Rect2(Vector2.ZERO, Vector2(1280.0, 720.0))
	if vp != null:
		vp_rect = vp.get_visible_rect()

	# 实机非 headless 音频通道 + 3D 构图投影 + 2D HUD 裁切/重叠客观测量
	var layout_report: Dictionary = {
		"viewport_size": [vp_rect.size.x, vp_rect.size.y],
		"gpu_audio_players": 0,
		"scoreboard_blocked_by_target": false,
		"scoreboard_blocker_detail": "",
		"ready_targets_screen_positions": [],
		"min_target_screen_sep_px": 9999.0,
		"hud_panels": [],
		"hud_clipped_panels": [],
		"hud_overlapping_pairs": [],
	}

	if inst != null:
		var aps: Array[Node] = []
		_find_by_class(inst, "AudioStreamPlayer", aps)
		layout_report["gpu_audio_players"] = aps.size()

		var cams: Array[Node] = []
		_find_by_class(inst, "Camera3D", cams)
		var cam: Camera3D = cams[0] as Camera3D if cams.size() > 0 else null

		var labels3d: Array[Node] = []
		_find_by_class(inst, "Label3D", labels3d)
		var sb_node: Label3D = null
		for lb in labels3d:
			var t := str((lb as Label3D).text).to_upper()
			if "NEON RANGE" in t or "SHOOT" in t:
				sb_node = lb as Label3D
				break

		var targets := get_nodes_in_group("targets")
		if cam != null:
			var pts: Array[Vector2] = []
			var sb_screen := cam.unproject_position(sb_node.global_position) if sb_node != null else Vector2(-9999, -9999)
			for t in targets:
				if t is Node3D:
					var pos3 := (t as Node3D).global_position
					if not cam.is_position_behind(pos3):
						var p2 := cam.unproject_position(pos3)
						var edge_p2 := cam.unproject_position(pos3 + Vector3(0.55, 0.0, 0.0))
						var rad_px := absf(edge_p2.x - p2.x)
						pts.append(p2)
						layout_report["ready_targets_screen_positions"].append({
							"name": str(t.name),
							"type": str(t.get("target_type")),
							"x": round(p2.x * 10.0) / 10.0,
							"y": round(p2.y * 10.0) / 10.0,
							"radius_px": round(rad_px * 10.0) / 10.0,
						})
						if sb_node != null:
							# 判断靶标投影圆是否侵入 3D 记分牌文字水平条（宽 ~260px，高 ~36px）
							var sb_box := Rect2(sb_screen - Vector2(130.0, 18.0), Vector2(260.0, 36.0))
							var t_box := Rect2(p2 - Vector2(rad_px, rad_px), Vector2(rad_px * 2.0, rad_px * 2.0))
							if sb_box.intersects(t_box):
								layout_report["scoreboard_blocked_by_target"] = true
								layout_report["scoreboard_blocker_detail"] = "%s (%s) at (%.0f,%.0f) r=%.0f overlaps scoreboard at (%.0f,%.0f)" % [str(t.name), str(t.get("target_type")), p2.x, p2.y, rad_px, sb_screen.x, sb_screen.y]
			var min_sep := 9999.0
			for i in range(pts.size()):
				for j in range(i + 1, pts.size()):
					min_sep = minf(min_sep, pts[i].distance_to(pts[j]))
			layout_report["min_target_screen_sep_px"] = round(min_sep * 10.0) / 10.0

		var huds: Array[Node] = []
		_find_by_class(inst, "CanvasLayer", huds)
		var panels: Array[Control] = []
		for h in huds:
			_collect_top_hud_panels(h, panels)
		for p in panels:
			var r := p.get_global_rect()
			var ov_l := maxf(0.0, -r.position.x)
			var ov_t := maxf(0.0, -r.position.y)
			var ov_r := maxf(0.0, r.end.x - vp_rect.size.x)
			var ov_b := maxf(0.0, r.end.y - vp_rect.size.y)
			var max_ov := maxf(maxf(ov_l, ov_r), maxf(ov_t, ov_b))
			var entry := {
				"name": str(p.name),
				"x": round(r.position.x * 10.0) / 10.0,
				"y": round(r.position.y * 10.0) / 10.0,
				"w": round(r.size.x * 10.0) / 10.0,
				"h": round(r.size.y * 10.0) / 10.0,
				"overflow_px": round(max_ov * 10.0) / 10.0,
			}
			layout_report["hud_panels"].append(entry)
			if max_ov > 2.0:
				layout_report["hud_clipped_panels"].append(entry)

		for i in range(panels.size()):
			for j in range(i + 1, panels.size()):
				var ri := panels[i].get_global_rect()
				var rj := panels[j].get_global_rect()
				var inter := ri.intersection(rj)
				if inter.size.x > 2.0 and inter.size.y > 2.0:
					layout_report["hud_overlapping_pairs"].append({
						"a": str(panels[i].name),
						"b": str(panels[j].name),
						"overlap_w": round(inter.size.x * 10.0) / 10.0,
						"overlap_h": round(inter.size.y * 10.0) / 10.0,
					})

	if not out_layout.is_empty():
		var fa := FileAccess.open(out_layout, FileAccess.WRITE)
		if fa != null:
			fa.store_string(JSON.stringify(layout_report, "  "))
			fa.close()

	if vp != null and vp.get_texture() != null:
		var img := vp.get_texture().get_image()
		if img != null and not out_png.is_empty():
			var err := img.save_png(out_png)
			print("CAPTURE_SAVED:%s err=%d size=%dx%d" % [out_png, int(err), img.get_width(), img.get_height()])
	quit(0)
