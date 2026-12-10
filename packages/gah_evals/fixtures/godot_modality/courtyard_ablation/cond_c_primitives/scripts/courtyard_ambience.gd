extends Node3D
## 听雨轩 · 栖云小院 暮色灯火呼吸与荷池锦鲤微动态

var _elapsed: float = 0.0
var _lantern_lights: Array[OmniLight3D] = []
var _base_energies: Array[float] = []
var _koi_nodes: Array[Node3D] = []
var _koi_centers: Array[Vector3] = []
var _koi_radii: Array[float] = []
var _koi_speeds: Array[float] = []
var _koi_phases: Array[float] = []


func _ready() -> void:
	var lights_group: Node = get_node_or_null("Lighting")
	if lights_group != null:
		for child in lights_group.get_children():
			if child is OmniLight3D:
				var omni: OmniLight3D = child
				_lantern_lights.append(omni)
				_base_energies.append(omni.light_energy)

	var pond_group: Node = get_node_or_null("LotusPondDetails")
	if pond_group != null:
		var idx: int = 0
		for child in pond_group.get_children():
			if child is Node3D and child.name.begins_with("Koi_"):
				var koi: Node3D = child
				_koi_nodes.append(koi)
				_koi_centers.append(koi.position)
				_koi_radii.append(0.32 + float(idx % 3) * 0.14)
				_koi_speeds.append(0.42 + float(idx % 4) * 0.11)
				_koi_phases.append(float(idx) * 1.45)
				idx += 1


func _process(delta: float) -> void:
	_elapsed += delta
	for i in range(_lantern_lights.size()):
		var phase: float = float(i) * 1.37
		var flicker: float = 1.0 + 0.045 * sin(_elapsed * 2.4 + phase) + 0.025 * cos(_elapsed * 5.1 + phase * 1.7)
		_lantern_lights[i].light_energy = _base_energies[i] * flicker

	for i in range(_koi_nodes.size()):
		var angle: float = _elapsed * _koi_speeds[i] + _koi_phases[i]
		var r: float = _koi_radii[i]
		var center: Vector3 = _koi_centers[i]
		var nx: float = center.x + cos(angle) * r
		var nz: float = center.z + sin(angle) * (r * 0.65)
		var koi: Node3D = _koi_nodes[i]
		koi.position = Vector3(nx, center.y, nz)
		var dx: float = -sin(angle) * r
		var dz: float = cos(angle) * (r * 0.65)
		koi.rotation.y = atan2(dx, dz)
