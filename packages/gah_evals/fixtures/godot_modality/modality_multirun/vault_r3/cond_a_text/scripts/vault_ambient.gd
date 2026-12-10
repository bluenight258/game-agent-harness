extends Node3D

## 赛博金库动态氛围驱动脚本
## 负责驱动中央金库核心晶体悬浮旋转、双约束环反向运转及核心/信标微脉冲

@export var crystal_spin_speed: float = 0.55
@export var outer_ring_speed: float = 0.72
@export var inner_ring_speed: float = -1.05
@export var core_bob_amplitude: float = 0.055
@export var core_bob_frequency: float = 1.6

var _elapsed: float = 0.0
var _crystal_base_y: float = 1.38
var _base_core_energy: float = 2.8

@onready var _core_crystal: Node3D = get_node_or_null("VaultDais/VaultCorePedestal/CoreCrystal")
@onready var _outer_ring: Node3D = get_node_or_null("VaultDais/VaultCorePedestal/CoreRing_Outer")
@onready var _inner_ring: Node3D = get_node_or_null("VaultDais/VaultCorePedestal/CoreRing_Inner")
@onready var _core_light: OmniLight3D = get_node_or_null("Lighting/Light_CoreHero")


func _ready() -> void:
	if _core_crystal:
		_crystal_base_y = _core_crystal.position.y
	if _core_light:
		_base_core_energy = _core_light.light_energy


func _process(delta: float) -> void:
	_elapsed += delta

	if _core_crystal:
		_core_crystal.rotate_y(crystal_spin_speed * delta)
		_core_crystal.position.y = _crystal_base_y + sin(_elapsed * core_bob_frequency) * core_bob_amplitude

	if _outer_ring:
		_outer_ring.rotate_y(outer_ring_speed * delta)
		_outer_ring.rotate_z(outer_ring_speed * 0.35 * delta)

	if _inner_ring:
		_inner_ring.rotate_y(inner_ring_speed * delta)
		_inner_ring.rotate_x(inner_ring_speed * 0.42 * delta)

	if _core_light:
		_core_light.light_energy = _base_core_energy + sin(_elapsed * 2.2) * 0.25
