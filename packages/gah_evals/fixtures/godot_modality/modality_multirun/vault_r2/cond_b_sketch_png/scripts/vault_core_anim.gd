extends Node3D

@export var ring_spin_speed: float = 0.65
@export var pulse_speed: float = 2.1

@onready var ring_lower: MeshInstance3D = get_node_or_null("Ring_Lower")
@onready var ring_mid: MeshInstance3D = get_node_or_null("Ring_Mid")
@onready var ring_upper: MeshInstance3D = get_node_or_null("Ring_Upper")
@onready var core_crystal: MeshInstance3D = get_node_or_null("CoreCrystal")
@onready var core_light: OmniLight3D = get_node_or_null("CoreOmniLight")

var _elapsed: float = 0.0
var _base_energy: float = 3.2


func _ready() -> void:
	if core_light != null:
		_base_energy = core_light.light_energy


func _process(delta: float) -> void:
	_elapsed += delta
	if ring_lower != null:
		ring_lower.rotate_y(ring_spin_speed * delta)
	if ring_mid != null:
		ring_mid.rotate_y(-ring_spin_speed * 1.35 * delta)
	if ring_upper != null:
		ring_upper.rotate_y(ring_spin_speed * 0.9 * delta)
	if core_crystal != null:
		core_crystal.rotate_y(ring_spin_speed * 0.5 * delta)
	if core_light != null:
		core_light.light_energy = _base_energy + sin(_elapsed * pulse_speed) * 0.25
