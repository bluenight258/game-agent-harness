extends Node3D

## 庭院微动态氛围：红灯笼暖光微颤、竹影轻摇、荷叶浮波

var _time: float = 0.0
var _lantern_lights: Array[OmniLight3D] = []
var _base_energies: Array[float] = []
var _bamboo_groups: Array[Node3D] = []


func _ready() -> void:
	_collect_nodes(self)


func _collect_nodes(node: Node) -> void:
	for child in node.get_children():
		if child is OmniLight3D and child.name.begins_with("Lantern_"):
			_lantern_lights.append(child)
			_base_energies.append(child.light_energy)
		elif child is Node3D and child.name.begins_with("BambooClump_"):
			_bamboo_groups.append(child)
		_collect_nodes(child)


func _process(delta: float) -> void:
	_time += delta
	for i in range(_lantern_lights.size()):
		var light := _lantern_lights[i]
		if is_instance_valid(light):
			var flicker := 1.0 + 0.035 * sin(_time * 2.7 + float(i) * 1.3) + 0.02 * cos(_time * 4.9 + float(i) * 2.1)
			light.light_energy = _base_energies[i] * flicker

	for j in range(_bamboo_groups.size()):
		var clump := _bamboo_groups[j]
		if is_instance_valid(clump):
			clump.rotation.z = 0.014 * sin(_time * 1.15 + float(j) * 0.9)
			clump.rotation.x = 0.008 * cos(_time * 0.85 + float(j) * 1.4)
