extends Node3D

## 庭院暮色光影微韵：灯笼暖焰呼吸感，不破坏首帧静帧构图

var _lantern_lights: Array[OmniLight3D] = []
var _base_energies: Array[float] = []
var _elapsed: float = 0.0


func _ready() -> void:
	var light_root := get_node_or_null("Lighting")
	if light_root == null:
		return
	for child in light_root.get_children():
		if child is OmniLight3D:
			var light := child as OmniLight3D
			_lantern_lights.append(light)
			_base_energies.append(light.light_energy)


func _process(delta: float) -> void:
	_elapsed += delta
	for i in range(_lantern_lights.size()):
		var phase := float(i) * 1.37
		var wave := 1.0 + 0.045 * sin(_elapsed * 2.1 + phase) + 0.025 * sin(_elapsed * 4.7 - phase)
		_lantern_lights[i].light_energy = _base_energies[i] * wave
