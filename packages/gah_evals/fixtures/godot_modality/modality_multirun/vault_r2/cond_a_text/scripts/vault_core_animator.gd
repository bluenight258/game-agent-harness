extends Node3D

## 金库中央发光核心与约束环动态微调脚本
## 驱动能源晶核轻缓悬浮自转与双约束环反向旋转，增强赛博高安氛围。

@export var crystal_spin_speed: float = 0.65
@export var outer_ring_speed: float = 0.45
@export var inner_ring_speed: float = -0.82
@export var hover_amplitude: float = 0.045
@export var hover_frequency: float = 1.8

@onready var crystal: MeshInstance3D = get_node_or_null("Core_EnergyCrystal")
@onready var outer_ring: MeshInstance3D = get_node_or_null("Core_ContainmentRing_Outer")
@onready var inner_ring: MeshInstance3D = get_node_or_null("Core_ContainmentRing_Inner")
@onready var core_light: OmniLight3D = get_node_or_null("Light_VaultCore")

var _time: float = 0.0
var _base_crystal_y: float = 1.32
var _base_light_energy: float = 3.0


func _ready() -> void:
	if crystal != null:
		_base_crystal_y = crystal.position.y
	if core_light != null:
		_base_light_energy = core_light.light_energy


func _process(delta: float) -> void:
	_time += delta
	if crystal != null:
		crystal.rotate_y(crystal_spin_speed * delta)
		crystal.position.y = _base_crystal_y + sin(_time * hover_frequency) * hover_amplitude
	if outer_ring != null:
		outer_ring.rotate_y(outer_ring_speed * delta)
		outer_ring.rotate_x(outer_ring_speed * 0.35 * delta)
	if inner_ring != null:
		inner_ring.rotate_y(inner_ring_speed * delta)
		inner_ring.rotate_z(inner_ring_speed * 0.4 * delta)
	if core_light != null:
		core_light.light_energy = _base_light_energy + 0.35 * sin(_time * 2.4)
