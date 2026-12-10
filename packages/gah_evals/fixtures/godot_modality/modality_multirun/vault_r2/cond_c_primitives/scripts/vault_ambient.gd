extends Node3D

## 金库中央全息量子核心与能量环动态演出脚本（Godot 4.6.1）
@export var crystal_path: NodePath = NodePath("CoreCrystal")
@export var inner_core_path: NodePath = NodePath("InnerPlasmaCore")
@export var ring_outer_path: NodePath = NodePath("HoloRingOuter")
@export var ring_inner_path: NodePath = NodePath("HoloRingInner")
@export var core_light_path: NodePath = NodePath("../Lighting/Light_VaultCore_Hero")

var _crystal: Node3D
var _inner_core: Node3D
var _ring_outer: Node3D
var _ring_inner: Node3D
var _core_light: OmniLight3D
var _base_crystal_y: float = 2.66
var _base_light_energy: float = 3.0
var _elapsed: float = 0.0


func _ready() -> void:
	_crystal = get_node_or_null(crystal_path) as Node3D
	_inner_core = get_node_or_null(inner_core_path) as Node3D
	_ring_outer = get_node_or_null(ring_outer_path) as Node3D
	_ring_inner = get_node_or_null(ring_inner_path) as Node3D
	_core_light = get_node_or_null(core_light_path) as OmniLight3D
	if _crystal != null:
		_base_crystal_y = _crystal.position.y
	if _core_light != null:
		_base_light_energy = _core_light.light_energy


func _process(delta: float) -> void:
	_elapsed += delta
	var bob: float = sin(_elapsed * 1.8) * 0.055

	if _crystal != null:
		_crystal.rotate_y(delta * 0.72)
		_crystal.position.y = _base_crystal_y + bob
	if _inner_core != null:
		_inner_core.rotate_y(-delta * 1.15)
		_inner_core.position.y = _base_crystal_y + bob
	if _ring_outer != null:
		_ring_outer.rotate_y(delta * 0.55)
		_ring_outer.rotate_z(delta * 0.18)
	if _ring_inner != null:
		_ring_inner.rotate_y(-delta * 0.85)
		_ring_inner.rotate_x(delta * 0.24)
	if _core_light != null:
		_core_light.light_energy = _base_light_energy + sin(_elapsed * 2.4) * 0.25
