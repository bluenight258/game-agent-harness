extends Node3D
## 庭院黄昏光影微澜：给红灯笼与石灯笼赋予克制自然的暖烛呼吸感

var _lantern_lights: Array[OmniLight3D] = []
var _base_energies: PackedFloat32Array = PackedFloat32Array()
var _phases: PackedFloat32Array = PackedFloat32Array()
var _time: float = 0.0


func _ready() -> void:
	var lights_root: Node = get_node_or_null("Lighting")
	if lights_root == null:
		return
	var idx: int = 0
	for child in lights_root.get_children():
		if child is OmniLight3D:
			var omni: OmniLight3D = child
			_lantern_lights.append(omni)
			_base_energies.append(omni.light_energy)
			_phases.append(float(idx) * 1.37)
			idx += 1


func _process(delta: float) -> void:
	_time += delta
	for i in range(_lantern_lights.size()):
		var pulse: float = sin(_time * 2.1 + _phases[i]) * 0.045 + sin(_time * 4.7 + _phases[i] * 1.7) * 0.02
		_lantern_lights[i].light_energy = _base_energies[i] * (1.0 + pulse)
