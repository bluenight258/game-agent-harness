extends Node3D

## 金库中央全息能量核心微动效控制器
@export var spin_speed: float = 0.85
@export var bob_amplitude: float = 0.055
@export var bob_frequency: float = 1.8

@onready var core_crystal: MeshInstance3D = get_node_or_null("CoreCrystal")
@onready var ring_outer: MeshInstance3D = get_node_or_null("CoreRingOuter")
@onready var ring_inner: MeshInstance3D = get_node_or_null("CoreRingInner")

var _elapsed: float = 0.0
var _crystal_base_y: float = 0.68


func _ready() -> void:
	if core_crystal:
		_crystal_base_y = core_crystal.position.y


func _process(delta: float) -> void:
	_elapsed += delta
	if core_crystal:
		core_crystal.rotate_y(spin_speed * delta)
		core_crystal.position.y = _crystal_base_y + sin(_elapsed * bob_frequency) * bob_amplitude
	if ring_outer:
		ring_outer.rotate_y(-spin_speed * 0.6 * delta)
	if ring_inner:
		ring_inner.rotate_z(spin_speed * 0.9 * delta)
