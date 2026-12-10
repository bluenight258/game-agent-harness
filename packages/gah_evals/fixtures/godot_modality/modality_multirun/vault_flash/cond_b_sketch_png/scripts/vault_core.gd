extends Node3D
## 金库中央核心能量环与信标动态动画脚本

@export var ring_inner_path: NodePath = ^"CoreRing_Inner"
@export var ring_outer_path: NodePath = ^"CoreRing_Outer"
@export var core_light_path: NodePath = ^"CorePulseLight"

var _t: float = 0.0
var _ring_inner: Node3D
var _ring_outer: Node3D
var _core_light: OmniLight3D
var _base_energy: float = 2.0


func _ready() -> void:
	_ring_inner = get_node_or_null(ring_inner_path) as Node3D
	_ring_outer = get_node_or_null(ring_outer_path) as Node3D
	_core_light = get_node_or_null(core_light_path) as OmniLight3D
	if _core_light:
		_base_energy = _core_light.light_energy


func _process(delta: float) -> void:
	_t += delta
	if _ring_inner:
		_ring_inner.rotate_y(0.85 * delta)
		_ring_inner.position.y = 1.65 + sin(_t * 1.8) * 0.05
	if _ring_outer:
		_ring_outer.rotate_y(-0.55 * delta)
		_ring_outer.position.y = 2.15 + cos(_t * 1.4) * 0.05
	if _core_light:
		_core_light.light_energy = _base_energy + sin(_t * 2.6) * 0.28
