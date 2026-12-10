extends StaticBody3D

## 金库中央能量核心动态动画控制器（约束环慢速反向自转 + 核心辉光呼吸脉动）

@export var lower_ring_speed: float = 0.55
@export var upper_ring_speed: float = -0.82
@export var pulse_speed: float = 1.9
@export var base_light_energy: float = 3.2
@export var pulse_amplitude: float = 0.35

var _elapsed: float = 0.0
var _ring_lower: Node3D = null
var _ring_upper: Node3D = null
var _core_light: OmniLight3D = null


func _ready() -> void:
	_ring_lower = get_node_or_null("ContainmentRing_Lower") as Node3D
	_ring_upper = get_node_or_null("ContainmentRing_Upper") as Node3D
	_core_light = get_node_or_null("../../Lighting/Light_VaultCore_Key") as OmniLight3D


func _process(delta: float) -> void:
	_elapsed += delta
	if _ring_lower != null:
		_ring_lower.rotate_y(lower_ring_speed * delta)
	if _ring_upper != null:
		_ring_upper.rotate_y(upper_ring_speed * delta)
	if _core_light != null:
		_core_light.light_energy = base_light_energy + sin(_elapsed * pulse_speed) * pulse_amplitude
