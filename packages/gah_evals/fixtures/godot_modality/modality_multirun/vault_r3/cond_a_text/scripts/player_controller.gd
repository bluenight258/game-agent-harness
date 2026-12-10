extends CharacterBody3D

## 赛博金库第一人称战术漫游控制器（Godot 4.6）
## 支持 WASD/方向键移动、Shift 冲刺、Space 跳跃、左键捕获鼠标观察、R 键重置出生点

@export var walk_speed: float = 4.6
@export var sprint_speed: float = 7.2
@export var jump_velocity: float = 4.6
@export var mouse_sensitivity: float = 0.0022
@export var max_step_height: float = 0.28

const SPAWN_POSITION := Vector3(0.0, 0.08, 5.4)

var _pitch: float = 0.0
var _gravity: float = 9.8

@onready var _camera: Camera3D = $Camera3D


func _ready() -> void:
	_gravity = float(ProjectSettings.get_setting("physics/3d/default_gravity", 9.8))
	floor_max_angle = deg_to_rad(46.0)
	floor_snap_length = 0.2
	if _camera:
		_camera.fov = 70.0
		_camera.current = true


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.pressed and mb.button_index == MOUSE_BUTTON_LEFT:
			if Input.mouse_mode != Input.MOUSE_MODE_CAPTURED:
				Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
	elif event is InputEventKey:
		var ke := event as InputEventKey
		if ke.pressed and not ke.echo:
			if ke.keycode == KEY_ESCAPE:
				Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
			elif ke.keycode == KEY_R:
				_reset_to_spawn()
	elif event is InputEventMouseMotion and Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		var mm := event as InputEventMouseMotion
		rotate_y(-mm.relative.x * mouse_sensitivity)
		_pitch = clampf(_pitch - mm.relative.y * mouse_sensitivity, deg_to_rad(-82.0), deg_to_rad(82.0))
		if _camera:
			_camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= _gravity * delta
	elif Input.is_physical_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

	var input_dir := Vector2.ZERO
	if Input.is_physical_key_pressed(KEY_W) or Input.is_physical_key_pressed(KEY_UP):
		input_dir.y -= 1.0
	if Input.is_physical_key_pressed(KEY_S) or Input.is_physical_key_pressed(KEY_DOWN):
		input_dir.y += 1.0
	if Input.is_physical_key_pressed(KEY_A) or Input.is_physical_key_pressed(KEY_LEFT):
		input_dir.x -= 1.0
	if Input.is_physical_key_pressed(KEY_D) or Input.is_physical_key_pressed(KEY_RIGHT):
		input_dir.x += 1.0

	var move_speed := sprint_speed if Input.is_physical_key_pressed(KEY_SHIFT) else walk_speed
	var direction := (transform.basis * Vector3(input_dir.x, 0.0, input_dir.y)).normalized()

	if direction != Vector3.ZERO:
		velocity.x = direction.x * move_speed
		velocity.z = direction.z * move_speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, move_speed * delta * 10.0)
		velocity.z = move_toward(velocity.z, 0.0, move_speed * delta * 10.0)

	# 针对双阶高台（0.22m 踏步）提供平滑自动抬步辅助
	var was_on_floor := is_on_floor()
	var horizontal_motion := Vector3(velocity.x, 0.0, velocity.z) * delta
	if was_on_floor and horizontal_motion.length_squared() > 0.00001:
		if test_move(global_transform, horizontal_motion):
			var lifted_xform := global_transform
			lifted_xform.origin.y += max_step_height
			if not test_move(lifted_xform, horizontal_motion):
				global_position.y += max_step_height

	move_and_slide()


func _reset_to_spawn() -> void:
	global_position = SPAWN_POSITION
	rotation = Vector3.ZERO
	_pitch = 0.0
	velocity = Vector3.ZERO
	if _camera:
		_camera.rotation = Vector3.ZERO
