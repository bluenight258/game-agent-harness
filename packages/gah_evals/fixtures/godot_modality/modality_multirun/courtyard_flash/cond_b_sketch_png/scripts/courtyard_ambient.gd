extends Node

## 园林微动态氛围脚本：灯笼微晃与暖光呼吸、荷叶轻微随波起伏

@export var lantern_sway_group: String = "swaying_lanterns"
@export var lotus_bob_group: String = "floating_lotus"

var _time: float = 0.0
var _lantern_nodes: Array[Node3D] = []
var _lantern_lights: Array[OmniLight3D] = []
var _lantern_base_energies: Array[float] = []
var _lotus_nodes: Array[Node3D] = []
var _lotus_base_y: Array[float] = []


func _ready() -> void:
	for node in get_tree().get_nodes_in_group(lantern_sway_group):
		if node is Node3D:
			_lantern_nodes.append(node as Node3D)
			var light: OmniLight3D = null
			for child in node.get_children():
				if child is OmniLight3D:
					light = child as OmniLight3D
					break
			if light != null:
				_lantern_lights.append(light)
				_lantern_base_energies.append(light.light_energy)
			else:
				_lantern_lights.append(null)
				_lantern_base_energies.append(0.0)

	for node in get_tree().get_nodes_in_group(lotus_bob_group):
		if node is Node3D:
			var n3 := node as Node3D
			_lotus_nodes.append(n3)
			_lotus_base_y.append(n3.position.y)


func _process(delta: float) -> void:
	_time += delta
	for i in range(_lantern_nodes.size()):
		var phase := float(i) * 1.37
		var n := _lantern_nodes[i]
		n.rotation.z = sin(_time * 1.15 + phase) * 0.028
		n.rotation.x = cos(_time * 0.85 + phase) * 0.016
		var omni := _lantern_lights[i]
		if omni != null:
			omni.light_energy = _lantern_base_energies[i] * (0.94 + 0.08 * sin(_time * 2.6 + phase * 1.9))

	for j in range(_lotus_nodes.size()):
		var phase_l := float(j) * 0.91
		var lotus := _lotus_nodes[j]
		lotus.position.y = _lotus_base_y[j] + sin(_time * 1.4 + phase_l) * 0.008
