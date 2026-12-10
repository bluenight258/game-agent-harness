extends Node3D
## 庭院暮色灯火摇曳与微风竹韵动态氛围脚本

var _lanterns: Array[OmniLight3D] = []
var _base_energies: Array[float] = []
var _bamboo_groups: Array[Node3D] = []
var _time: float = 0.0


func _ready() -> void:
	_collect_nodes(self)


func _collect_nodes(node: Node) -> void:
	if node is OmniLight3D and node.name.begins_with("Lantern_"):
		var light := node as OmniLight3D
		_lanterns.append(light)
		_base_energies.append(light.light_energy)
	elif node is Node3D and node.name.begins_with("BambooGrove_"):
		_bamboo_groups.append(node as Node3D)
	for child in node.get_children():
		_collect_nodes(child)


func _process(delta: float) -> void:
	_time += delta
	for i in range(_lanterns.size()):
		var light := _lanterns[i]
		var base_e := _base_energies[i]
		var phase := float(i) * 1.37
		var shimmer := 1.0 + 0.045 * sin(_time * 2.4 + phase) + 0.025 * cos(_time * 4.1 + phase * 1.7)
		light.light_energy = base_e * shimmer

	for j in range(_bamboo_groups.size()):
		var grove := _bamboo_groups[j]
		var phase_b := float(j) * 0.95
		grove.rotation.z = deg_to_rad(0.75 * sin(_time * 0.9 + phase_b))
		grove.rotation.x = deg_to_rad(0.45 * cos(_time * 0.65 + phase_b * 1.3))
