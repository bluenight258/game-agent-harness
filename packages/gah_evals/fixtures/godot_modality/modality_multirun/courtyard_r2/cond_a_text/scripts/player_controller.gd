extends CharacterBody3D
class_name CourtyardPlayer
## 江南古典庭院「听雨轩 · 栖云小院」第一人称漫游控制器（Godot 4.6 Forward+）

@export var walk_speed: float = 3.6
@export var sprint_speed: float = 6.0
@export var jump_velocity: float = 4.6
@export var gravity: float = 12.5
@export var mouse_sensitivity: float = 0.0024
@export var keyboard_turn_speed: float = 1.65

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.048211
var _mouse_captured: bool = false


func _ready() -> void:
	# 与场景预设相机俯仰角保持完全一致，确保首帧精准看向听雨轩 (0.0, 2.35, -5.6)
	_yaw = rotation.y
	if camera != null:
		_pitch = camera.rotation.x
		camera.current = true


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT:
		if not _mouse_captured:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
			_mouse_captured = true
	elif event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE:
		if _mouse_captured:
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
			_mouse_captured = false
	elif event is InputEventMouseMotion and _mouse_captured:
		_yaw -= event.relative.x * mouse_sensitivity
		_pitch = clamp(_pitch - event.relative.y * mouse_sensitivity, deg_to_rad(-72.0), deg_to_rad(75.0))
		rotation.y = _yaw
		if camera != null:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	# 支持 Q / E 键微调水平视角，方便无鼠标捕获环境下游览
	var turn_axis: float = 0.0
	if Input.is_key_pressed(KEY_Q):
		turn_axis += 1.0
	if Input.is_key_pressed(KEY_E):
		turn_axis -= 1.0
	if absf(turn_axis) > 0.001:
		_yaw += turn_axis * keyboard_turn_speed * delta
		rotation.y = _yaw

	if not is_on_floor():
		velocity.y -= gravity * delta
	elif Input.is_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

	var move_x: float = 0.0
	var move_z: float = 0.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		move_x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		move_x += 1.0
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		move_z -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		move_z += 1.0

	var input_vec := Vector3(move_x, 0.0, move_z)
	if input_vec.length_squared() > 1.0:
		input_vec = input_vec.normalized()

	var move_dir: Vector3 = (global_transform.basis * input_vec)
	move_dir.y = 0.0
	if move_dir.length_squared() > 0.0001:
		move_dir = move_dir.normalized()

	var speed: float = sprint_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed
	if move_dir.length_squared() > 0.0001:
		velocity.x = move_dir.x * speed
		velocity.z = move_dir.z * speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * 8.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, speed * 8.0 * delta)

	move_and_slide()

	# 兜底安全高度约束，防止意外跌出院外
	if global_position.y < -1.5:
		global_position = Vector3(0.0, 0.25, 7.25)
		velocity = Vector3.ZERO


func get_zone_label() -> String:
	var p: Vector3 = global_position
	if p.x < -7.2 and p.z > -6.5 and p.z < 5.8:
		return "暮色江南 · 西抄手游廊"
	if p.x > 4.6 and p.z < -2.4:
		return "暮色江南 · 东小院借景"
	if p.x > 4.2 and p.z >= -2.4 and p.z < 1.5:
		return "暮色江南 · 月洞门花墙"
	if absf(p.x) < 4.4 and p.z < -1.8:
		return "暮色江南 · 听雨轩台基"
	if absf(p.x) < 3.2 and p.z >= -1.4 and p.z <= 4.7:
		return "暮色江南 · 九曲荷花桥"
	return "暮色江南 · 南坪步入"


func get_compass_label() -> String:
	var forward: Vector3 = -global_transform.basis.z
	var angle_deg: float = fposmod(rad_to_deg(atan2(forward.x, -forward.z)), 360.0)
	if angle_deg >= 337.5 or angle_deg < 22.5:
		return "朝向 · 正北"
	if angle_deg < 67.5:
		return "朝向 · 东北"
	if angle_deg < 112.5:
		return "朝向 · 正东"
	if angle_deg < 157.5:
		return "朝向 · 东南"
	if angle_deg < 202.5:
		return "朝向 · 正南"
	if angle_deg < 247.5:
		return "朝向 · 西南"
	if angle_deg < 292.5:
		return "朝向 · 正西"
	return "朝向 · 西北"
