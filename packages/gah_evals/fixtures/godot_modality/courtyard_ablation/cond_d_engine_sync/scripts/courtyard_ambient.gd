extends Node3D

## 听雨轩庭院微动效控制器（Godot 4.6）
## 驱动翡翠池内锦鲤巡游、宫灯微风轻晃与暖光呼吸、翠竹微拂。

var _time: float = 0.0
var _koi_entries: Array[Dictionary] = []
var _lantern_sway_nodes: Array[Dictionary] = []
var _lantern_lights: Array[Dictionary] = []
var _bamboo_sway_nodes: Array[Dictionary] = []


func _ready() -> void:
	_collect_koi()
	_collect_lanterns()
	_collect_bamboo()


func _collect_koi() -> void:
	var koi_root := get_node_or_null("PondDetail/KoiGroup")
	if koi_root == null:
		return
	var configs := [
		{"center": Vector3(-2.55, -0.23, 0.75), "rx": 0.95, "rz": 1.35, "speed": 0.42, "phase": 0.2},
		{"center": Vector3(-2.30, -0.25, 0.45), "rx": 0.72, "rz": 1.05, "speed": -0.36, "phase": 2.4},
		{"center": Vector3(2.85, -0.23, 0.80), "rx": 0.78, "rz": 1.25, "speed": 0.39, "phase": 1.1},
		{"center": Vector3(2.65, -0.25, 1.35), "rx": 0.65, "rz": 0.95, "speed": -0.45, "phase": 4.0},
	]
	for i in range(min(koi_root.get_child_count(), configs.size())):
		var node := koi_root.get_child(i) as Node3D
		if node != null:
			var cfg: Dictionary = configs[i].duplicate()
			cfg["node"] = node
			_koi_entries.append(cfg)


func _collect_lanterns() -> void:
	var lights_root := get_node_or_null("Lighting")
	if lights_root != null:
		var idx: int = 0
		for child in lights_root.get_children():
			if child is OmniLight3D and child.name.begins_with("Lantern_"):
				var l := child as OmniLight3D
				_lantern_lights.append({
					"light": l,
					"base_energy": l.light_energy,
					"phase": float(idx) * 1.17,
				})
				idx += 1

	var sway_paths := [
		"PavilionDetail/HangingLantern_L",
		"PavilionDetail/HangingLantern_R",
		"WestCorridorDetail/CorridorLantern_N",
		"WestCorridorDetail/CorridorLantern_S",
		"EastGarden/MoonGateLantern",
	]
	for i in range(sway_paths.size()):
		var n := get_node_or_null(sway_paths[i]) as Node3D
		if n != null:
			_lantern_sway_nodes.append({
				"node": n,
				"base_rot": n.rotation,
				"phase": float(i) * 1.35,
			})


func _collect_bamboo() -> void:
	var bamboo_root := get_node_or_null("EastGarden/BambooGrove")
	if bamboo_root == null:
		return
	var idx: int = 0
	for child in bamboo_root.get_children():
		if child is Node3D:
			var n := child as Node3D
			_bamboo_sway_nodes.append({
				"node": n,
				"base_rot": n.rotation,
				"phase": float(idx) * 0.83,
			})
			idx += 1


func _process(delta: float) -> void:
	_time += delta

	for entry in _koi_entries:
		var node: Node3D = entry["node"]
		var center: Vector3 = entry["center"]
		var rx: float = entry["rx"]
		var rz: float = entry["rz"]
		var speed: float = entry["speed"]
		var angle: float = _time * speed + float(entry["phase"])
		var pos := Vector3(center.x + cos(angle) * rx, center.y, center.z + sin(angle) * rz)
		var vel := Vector3(-sin(angle) * rx * speed, 0.0, cos(angle) * rz * speed)
		node.position = pos
		if vel.length_squared() > 0.0001:
			var yaw: float = atan2(vel.x, vel.z) + sin(_time * 7.5 + float(entry["phase"])) * 0.08
			node.rotation = Vector3(0.0, yaw, 0.0)

	for item in _lantern_sway_nodes:
		var n: Node3D = item["node"]
		var base_rot: Vector3 = item["base_rot"]
		var ph: float = item["phase"]
		n.rotation = Vector3(
			base_rot.x + sin(_time * 1.15 + ph) * 0.028,
			base_rot.y,
			base_rot.z + cos(_time * 0.92 + ph) * 0.032
		)

	for litem in _lantern_lights:
		var l: OmniLight3D = litem["light"]
		var base_e: float = litem["base_energy"]
		var ph: float = litem["phase"]
		l.light_energy = base_e * (1.0 + 0.045 * sin(_time * 2.3 + ph) + 0.025 * cos(_time * 4.1 + ph * 1.7))

	for bitem in _bamboo_sway_nodes:
		var b: Node3D = bitem["node"]
		var base_rot: Vector3 = bitem["base_rot"]
		var ph: float = bitem["phase"]
		b.rotation = Vector3(
			base_rot.x + sin(_time * 0.85 + ph) * 0.014,
			base_rot.y,
			base_rot.z + cos(_time * 0.72 + ph) * 0.018
		)
