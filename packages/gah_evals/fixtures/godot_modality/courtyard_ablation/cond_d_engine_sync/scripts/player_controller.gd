extends CharacterBody3D

## 听雨轩第一人称中式园林漫游控制器（Godot 4.6）
## 保持出生点首帧精准瞄准主亭中心 (0.0, 2.35, -5.6)，支持键盘漫游与鼠标环顾。

@export var walk_speed: float = 3.8
@export var sprint_speed: float = 6.2
@export var jump_velocity: float = 4.6
@export var mouse_sensitivity: float = 0.0024
@export var key_turn_speed: float = 1.6
@export var initial_look_target: Vector3 = Vector3(0.0, 2.35, -5.6)

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.0
var _spawn_position: Vector3 = Vector3(0.0, 0.08, 7.25)
var _gravity: float = 12.0


func _ready() -> void:
	_spawn_position = global_position
	floor_max_angle = deg_to_rad(46.0)
	floor_snap_length = 0.22
	_align_view_to_target(initial_look_target)


func _align_view_to_target(target: Vector3) -> void:
	if camera == null:
		return
	var eye_pos: Vector3 = camera.global_position
	var delta: Vector3 = target - eye_pos
	var flat_dist: float = max(0.001, Vector2(delta.x, delta.z).length())
	_yaw = atan2(-delta.x, -delta.z)
	_pitch = clamp(atan2(delta.y, flat_dist), deg_to_rad(-75.0), deg_to_rad(75.0))
	rotation = Vector3(0.0, _yaw, 0.0)
	camera.rotation = Vector3(_pitch, 0.0, 0.0)


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed:
			if Input.mouse_mode != Input.MOUSE_MODE_CAPTURED:
				Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
	elif event is InputEventKey:
		var ke := event as InputEventKey
		if ke.pressed and not ke.echo:
			if ke.physical_keycode == KEY_ESCAPE:
				Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
			elif ke.physical_keycode == KEY_R:
				global_position = _spawn_position
				velocity = Vector3.ZERO
				_align_view_to_target(initial_look_target)
	elif event is InputEventMouseMotion:
		if Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
			var mm := event as InputEventMouseMotion
			_yaw -= mm.relative.x * mouse_sensitivity
			_pitch = clamp(_pitch - mm.relative.y * mouse_sensitivity, deg_to_rad(-75.0), deg_to_rad(75.0))
			rotation = Vector3(0.0, _yaw, 0.0)
			if camera != null:
				camera.rotation = Vector3(_pitch, 0.0, 0.0)


func _physics_process(delta: float) -> void:
	var turn_input: float = 0.0
	if Input.is_physical_key_pressed(KEY_Q):
		turn_input += 1.0
	if Input.is_physical_key_pressed(KEY_E):
		turn_input -= 1.0
	if absf(turn_input) > 0.001:
		_yaw += turn_input * key_turn_speed * delta
		rotation = Vector3(0.0, _yaw, 0.0)

	if not is_on_floor():
		velocity.y -= _gravity * delta
	elif Input.is_physical_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

	var input_vec := Vector2.ZERO
	if Input.is_physical_key_pressed(KEY_W) or Input.is_physical_key_pressed(KEY_UP):
		input_vec.y -= 1.0
	if Input.is_physical_key_pressed(KEY_S) or Input.is_physical_key_pressed(KEY_DOWN):
		input_vec.y += 1.0
	if Input.is_physical_key_pressed(KEY_A) or Input.is_physical_key_pressed(KEY_LEFT):
		input_vec.x -= 1.0
	if Input.is_physical_key_pressed(KEY_D) or Input.is_physical_key_pressed(KEY_RIGHT):
		input_vec.x += 1.0

	var move_speed: float = sprint_speed if Input.is_physical_key_pressed(KEY_SHIFT) else walk_speed
	if input_vec.length_squared() > 0.0:
		input_vec = input_vec.normalized()
		var move_dir: Vector3 = (global_transform.basis * Vector3(input_vec.x, 0.0, input_vec.y)).normalized()
		velocity.x = move_dir.x * move_speed
		velocity.z = move_dir.z * move_speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, move_speed * 6.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, move_speed * 6.0 * delta)

	move_and_slide()
