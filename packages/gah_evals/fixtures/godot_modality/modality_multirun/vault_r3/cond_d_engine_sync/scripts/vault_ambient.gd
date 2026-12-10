extends Node3D
## 赛博金库环境动效脚本（Godot 4.6）
## 驱动中央能量核心悬浮旋转、双约束环反向运转与冷青主光源呼吸微调。

var _elapsed: float = 0.0
var _crystal: Node3D = null
var _ring_outer: Node3D = null
var _ring_inner: Node3D = null
var _core_light: OmniLight3D = null
var _crystal_base_y: float = 2.70


func _ready() -> void:
	_crystal = get_node_or_null("CoreAssembly/CoreEnergyCrystal") as Node3D
	_ring_outer = get_node_or_null("CoreAssembly/CoreRing_Outer") as Node3D
	_ring_inner = get_node_or_null("CoreAssembly/CoreRing_Inner") as Node3D
	_core_light = get_node_or_null("Lights/Light_VaultCoreHalo") as OmniLight3D
	if _crystal != null:
		_crystal_base_y = _crystal.position.y


func _process(delta: float) -> void:
	_elapsed += delta
	if _crystal != null:
		_crystal.rotate_y(0.65 * delta)
		_crystal.position.y = _crystal_base_y + sin(_elapsed * 1.8) * 0.045
	if _ring_outer != null:
		_ring_outer.rotate_y(-0.48 * delta)
		_ring_outer.rotate_z(0.18 * delta)
	if _ring_inner != null:
		_ring_inner.rotate_y(0.75 * delta)
		_ring_inner.rotate_x(-0.24 * delta)
	if _core_light != null:
		_core_light.light_energy = 3.2 + sin(_elapsed * 2.2) * 0.25
