extends CharacterBody3D

## 江南古典庭院第一人称漫游控制器（Godot 4.6.1）
## 初始出生点位于南院正中 (0.0, 0.08, 7.25)，视线指向主亭「听雨轩」(0.0, 2.35, -5.6)

@export var walk_speed: float = 3.8
@export var sprint_speed: float = 6.2
@export var mouse_sensitivity: float = 0.0024
@export var gravity: float = 12.0
@export var step_assist_height: float = 0.22

const SPAWN_POS: Vector3 = Vector3(0.0, 0.08, 7.25)
const INITIAL_LOOK_TARGET: Vector3 = Vector3(0.0, 2.35, -5.6)

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.0482
var _mouse_captured: bool = false


func _ready() -> void:
	floor_max_angle = deg_to_rad(48.0)
	floor_snap_length = 0.24
	_reset_view()


func _reset_view() -> void:
	global_position = SPAWN_POS
	velocity = Vector3.ZERO
	_yaw = 0.0
	rotation = Vector3.ZERO
	if camera != null:
		camera.position = Vector3(0.0, 1.65, 0.0)
		var eye_world: Vector3 = SPAWN_POS + camera.position
		var to_target: Vector3 = (INITIAL_LOOK_TARGET - eye_world).normalized()
		_pitch = asin(clampf(to_target.y, -0.95, 0.95))
		camera.rotation = Vector3(_pitch, 0.0, 0.0)


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed and not _mouse_captured:
			_mouse_captured = true
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
	elif event is InputEventKey:
		var ke := event as InputEventKey
		if ke.pressed and not ke.echo:
			if ke.keycode == KEY_ESCAPE and _mouse_captured:
				_mouse_captured = false
				Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
			elif ke.keycode == KEY_R:
				_reset_view()
	elif event is InputEventMouseMotion and _mouse_captured:
		var mm := event as InputEventMouseMotion
		_yaw -= mm.relative.x * mouse_sensitivity
		_pitch = clampf(_pitch - mm.relative.y * mouse_sensitivity, deg_to_rad(-65.0), deg_to_rad(65.0))
		rotation.y = _yaw
		if camera != null:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	var input_vec := Vector2.ZERO
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		input_vec.y -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		input_vec.y += 1.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		input_vec.x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		input_vec.x += 1.0

	var move_dir := Vector3.ZERO
	if input_vec.length_squared() > 0.001:
		input_vec = input_vec.normalized()
		move_dir = (transform.basis * Vector3(input_vec.x, 0.0, input_vec.y)).normalized()

	var speed := sprint_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed
	velocity.x = move_dir.x * speed
	velocity.z = move_dir.z * speed

	if not is_on_floor():
		velocity.y -= gravity * delta
	elif velocity.y < 0.0:
		velocity.y = 0.0

	# 遇到低石阶或桥面边缘时平滑抬步，保证踏跺台阶与九曲桥顺畅通行
	if is_on_floor() and move_dir.length_squared() > 0.01:
		var test_motion := move_dir * (speed * delta + 0.08)
		if test_move(global_transform, test_motion):
			var lifted := global_transform.translated(Vector3(0.0, step_assist_height, 0.0))
			if not test_move(lifted, test_motion):
				global_position.y += step_assist_height

	move_and_slide()

	# 院落安全边界兜底，防止异常坠落
	if global_position.y < -1.5:
		_reset_view()


func get_cardinal_label() -> String:
	var deg := fposmod(rad_to_deg(_yaw), 360.0)
	if deg < 22.5 or deg >= 337.5:
		return "正北"
	if deg < 67.5:
		return "西北"
	if deg < 112.5:
		return "正西"
	if deg < 157.5:
		return "西南"
	if deg < 202.5:
		return "正南"
	if deg < 247.5:
		return "东南"
	if deg < 292.5:
		return "正东"
	return "东北"


func is_mouse_captured() -> bool:
	return _mouse_captured
