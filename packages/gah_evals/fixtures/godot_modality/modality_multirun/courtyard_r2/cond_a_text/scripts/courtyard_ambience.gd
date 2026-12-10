extends Node3D
## 庭院暮色氛围微动脚本：红灯笼暖光呼吸、荷叶柔波轻曳、翠竹微风晃动

var _time: float = 0.0
var _lantern_lights: Array[Dictionary] = []
var _lotus_nodes: Array[Dictionary] = []
var _bamboo_clusters: Array[Dictionary] = []


func _ready() -> void:
	_collect_animated_nodes(self)


func _collect_animated_nodes(node: Node) -> void:
	if node is OmniLight3D and node.name.begins_with("Lantern_"):
		_lantern_lights.append({
			"light": node,
			"base_energy": node.light_energy,
			"phase": float(_lantern_lights.size()) * 1.17,
		})
	elif node is Node3D and node.name.begins_with("LotusPad_"):
		_lotus_nodes.append({
			"node": node,
			"base_y": node.position.y,
			"phase": float(_lotus_nodes.size()) * 0.73,
		})
	elif node is Node3D and node.name.begins_with("BambooClump_"):
		_bamboo_clusters.append({
			"node": node,
			"base_rot_z": node.rotation.z,
			"phase": float(_bamboo_clusters.size()) * 0.91,
		})

	for child in node.get_children():
		_collect_animated_nodes(child)


func _process(delta: float) -> void:
	_time += delta

	for item in _lantern_lights:
		var light: OmniLight3D = item["light"]
		var base_e: float = item["base_energy"]
		var phase: float = item["phase"]
		var flicker: float = 1.0 + 0.045 * sin(_time * 2.1 + phase) + 0.025 * sin(_time * 4.7 + phase * 1.7)
		light.light_energy = base_e * flicker

	for item in _lotus_nodes:
		var pad: Node3D = item["node"]
		var base_y: float = item["base_y"]
		var phase: float = item["phase"]
		pad.position.y = base_y + 0.007 * sin(_time * 1.35 + phase)

	for item in _bamboo_clusters:
		var clump: Node3D = item["node"]
		var base_rz: float = item["base_rot_z"]
		var phase: float = item["phase"]
		clump.rotation.z = base_rz + 0.016 * sin(_time * 0.95 + phase)
