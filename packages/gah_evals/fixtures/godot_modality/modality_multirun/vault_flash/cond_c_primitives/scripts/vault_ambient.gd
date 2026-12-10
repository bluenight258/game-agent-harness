extends Node3D

## 金库环境动态控制器（Godot 4.6.1）
## 驱动中央量子核心棱镜悬浮自转、能量环反向旋转以及核心光强脉冲。

@onready var _core_crystal: MeshInstance3D = get_node_or_null("Props/VaultCoreFX/CoreCrystal") as MeshInstance3D
@onready var _ring_inner: MeshInstance3D = get_node_or_null("Props/VaultCoreFX/EnergyRingInner") as MeshInstance3D
@onready var _ring_outer: MeshInstance3D = get_node_or_null("Props/VaultCoreFX/EnergyRingOuter") as MeshInstance3D
@onready var _core_light: OmniLight3D = get_node_or_null("Lighting/Light_CoreAccent") as OmniLight3D

var _elapsed: float = 0.0
var _base_crystal_y: float = 2.55
var _base_light_energy: float = 2.8


func _ready() -> void:
	if _core_crystal:
		_base_crystal_y = _core_crystal.position.y
	if _core_light:
		_base_light_energy = _core_light.light_energy


func _process(delta: float) -> void:
	_elapsed += delta
	if _core_crystal:
		_core_crystal.rotation.y += delta * 0.95
		_core_crystal.position.y = _base_crystal_y + sin(_elapsed * 2.2) * 0.06
	if _ring_inner:
		_ring_inner.rotation.y -= delta * 1.35
		_ring_inner.rotation.x = sin(_elapsed * 1.1) * 0.28
	if _ring_outer:
		_ring_outer.rotation.y += delta * 0.72
		_ring_outer.rotation.z = cos(_elapsed * 0.85) * 0.22
	if _core_light:
		_core_light.light_energy = _base_light_energy + sin(_elapsed * 2.6) * 0.32
