extends Node3D
## 金库核心动态悬浮与安全扫描响应脚本

@export var rotation_speed: float = 0.75
@export var bob_amplitude: float = 0.08
@export var bob_frequency: float = 1.8

@onready var core_crystal: MeshInstance3D = $Core_Crystal
@onready var core_halo: MeshInstance3D = $Core_Halo
@onready var core_light: OmniLight3D = get_node_or_null("Core_PulseLight")

var _elapsed: float = 0.0
var _crystal_base_y: float = 2.05
var _halo_base_y: float = 2.05
var _scan_boost: float = 0.0


func _ready() -> void:
	if core_crystal:
		_crystal_base_y = core_crystal.position.y
	if core_halo:
		_halo_base_y = core_halo.position.y


func _process(delta: float) -> void:
	_elapsed += delta
	if _scan_boost > 0.0:
		_scan_boost = maxf(0.0, _scan_boost - delta * 1.4)

	var bob_offset: float = sin(_elapsed * bob_frequency) * bob_amplitude
	var speed_mult: float = 1.0 + _scan_boost * 2.5

	if core_crystal:
		core_crystal.position.y = _crystal_base_y + bob_offset
		core_crystal.rotate_y(rotation_speed * speed_mult * delta)
		core_crystal.rotate_x(rotation_speed * 0.35 * delta)

	if core_halo:
		core_halo.position.y = _halo_base_y + bob_offset
		core_halo.rotate_y(-rotation_speed * 1.3 * speed_mult * delta)

	if core_light:
		core_light.light_energy = 2.2 + sin(_elapsed * 3.0) * 0.25 + _scan_boost * 1.5


func trigger_scan_pulse() -> void:
	_scan_boost = 1.0
