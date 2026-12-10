extends Node3D

## 金库能量核心轻微自转效果（纯视觉子网格旋转，不影响静态碰撞体）

const CRYSTAL_SPIN_SPEED: float = 0.65
const RING_A_SPIN_SPEED: float = 0.48
const RING_B_SPIN_SPEED: float = -0.36

var _crystal: Node3D = null
var _ring_a: Node3D = null
var _ring_b: Node3D = null


func _ready() -> void:
	_crystal = get_node_or_null("CoreCrystal") as Node3D
	_ring_a = get_node_or_null("CoreRingA") as Node3D
	_ring_b = get_node_or_null("CoreRingB") as Node3D


func _process(delta: float) -> void:
	if _crystal != null:
		_crystal.rotate_y(CRYSTAL_SPIN_SPEED * delta)
	if _ring_a != null:
		_ring_a.rotate_y(RING_A_SPIN_SPEED * delta)
	if _ring_b != null:
		_ring_b.rotate_y(RING_B_SPIN_SPEED * delta)
