extends Node3D
## 赛博金库量子核心动态悬浮旋转与氛围灯脉动脚本（Godot 4.6）

@export var core_light_path: NodePath = NodePath("../../Lighting/Light_VaultCoreGlow")
@export var crystal_spin_speed: float = 0.75
@export var outer_ring_speed: float = 0.55
@export var inner_ring_speed: float = -0.95
@export var bob_amplitude: float = 0.045
@export var bob_frequency: float = 1.6

var _elapsed: float = 0.0
var _crystal_base_y: float = 0.48
var _base_light_energy: float = 3.2

@onready var _crystal: Node3D = get_node_or_null("CoreCrystal")
@onready var _outer_ring: Node3D = get_node_or_null("CoreRingOuter")
@onready var _inner_ring: Node3D = get_node_or_null("CoreRingInner")
@onready var _core_light: OmniLight3D = get_node_or_null(core_light_path) as OmniLight3D


func _ready() -> void:
	if _crystal != null:
		_crystal_base_y = _crystal.position.y
	if _core_light != null:
		_base_light_energy = _core_light.light_energy


func _process(delta: float) -> void:
	_elapsed += delta
	if _crystal != null:
		_crystal.rotate_y(crystal_spin_speed * delta)
		_crystal.position.y = _crystal_base_y + sin(_elapsed * bob_frequency) * bob_amplitude
	if _outer_ring != null:
		_outer_ring.rotate_y(outer_ring_speed * delta)
		_outer_ring.rotate_x(outer_ring_speed * 0.35 * delta)
	if _inner_ring != null:
		_inner_ring.rotate_y(inner_ring_speed * delta)
		_inner_ring.rotate_z(inner_ring_speed * 0.4 * delta)
	if _core_light != null:
		_core_light.light_energy = _base_light_energy + sin(_elapsed * 2.4) * 0.25
