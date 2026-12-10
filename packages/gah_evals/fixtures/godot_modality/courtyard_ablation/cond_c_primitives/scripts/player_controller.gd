extends CharacterBody3D
## 听雨轩 · 栖云小院 第一人称漫游控制器（Godot 4.6.1）

const WALK_SPEED: float = 3.8
const SPRINT_SPEED: float = 6.2
const JUMP_VELOCITY: float = 4.2
const MOUSE_SENSITIVITY: float = 0.0022
const KEY_TURN_SPEED: float = 1.65

const INITIAL_PLAYER_POS: Vector3 = Vector3(0.0, 0.08, 7.25)
const INITIAL_LOOK_TARGET: Vector3 = Vector3(0.0, 2.35, -5.6)

@onready var camera: Camera3D = $Camera3D

var _gravity: float = 9.8
var _yaw: float = 0.0
var _pitch: float = 0.04821


func _ready() -> void:
	_gravity = float(ProjectSettings.get_setting("physics/3d/default_gravity", 9.8))
	floor_max_angle = deg_to_rad(48.0)
	floor_snap_length = 0.25
	_apply_initial_view()


func _apply_initial_view() -> void:
	global_position = INITIAL_PLAYER_POS
	velocity = Vector3.ZERO
	rotation = Vector3.ZERO
	_yaw = 0.0
	if camera != null:
		camera.position = Vector3(0.0, 1.65, 0.0)
		camera.fov = 62.0
		camera.current = true
		camera.look_at(INITIAL_LOOK_TARGET, Vector3.UP)
		_pitch = camera.rotation.x


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb: InputEventMouseButton = event
		if mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed:
			if Input.mouse_mode != Input.MOUSE_MODE_CAPTURED:
				Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
	elif event is InputEventKey:
		var key_ev: InputEventKey = event
		if key_ev.pressed and not key_ev.echo:
			if key_ev.keycode == KEY_ESCAPE:
				Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
			elif key_ev.keycode == KEY_R:
				_apply_initial_view()
	elif event is InputEventMouseMotion:
		if Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
			var mm: InputEventMouseMotion = event
			_yaw -= mm.relative.x * MOUSE_SENSITIVITY
			_pitch = clampf(_pitch - mm.relative.y * MOUSE_SENSITIVITY, deg_to_rad(-65.0), deg_to_rad(65.0))
			rotation.y = _yaw
			if camera != null:
				camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	# 支持 Q/E 键盘微调水平朝向
	var turn_axis: float = 0.0
	if Input.is_key_pressed(KEY_Q):
		turn_axis += 1.0
	if Input.is_key_pressed(KEY_E):
		turn_axis -= 1.0
	if not is_zero_approx(turn_axis):
		_yaw += turn_axis * KEY_TURN_SPEED * delta
		rotation.y = _yaw

	if not is_on_floor():
		velocity.y -= _gravity * delta
	elif Input.is_key_pressed(KEY_SPACE):
		velocity.y = JUMP_VELOCITY

	var input_vec: Vector2 = Vector2.ZERO
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		input_vec.y -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		input_vec.y += 1.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		input_vec.x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		input_vec.x += 1.0

	var move_dir: Vector3 = (transform.basis * Vector3(input_vec.x, 0.0, input_vec.y)).normalized()
	var speed: float = SPRINT_SPEED if Input.is_key_pressed(KEY_SHIFT) else WALK_SPEED

	if move_dir.length_squared() > 0.001:
		velocity.x = move_dir.x * speed
		velocity.z = move_dir.z * speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * 10.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, speed * 10.0 * delta)

	move_and_slide()
