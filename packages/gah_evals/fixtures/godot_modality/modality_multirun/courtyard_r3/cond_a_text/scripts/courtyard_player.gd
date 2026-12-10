extends CharacterBody3D

## 江南古典园林第一人称漫游控制器（Godot 4.6.1）
## 支持 WASD / 方向键漫步、鼠标或 Q/E 环顾、Shift 疾行、Space 轻跃、R 复位初始视角

@export var walk_speed: float = 3.8
@export var sprint_speed: float = 6.2
@export var jump_velocity: float = 3.6
@export var mouse_sensitivity: float = 0.0022
@export var key_turn_speed: float = 1.65
@export var spawn_position: Vector3 = Vector3(0.0, 0.08, 7.25)
@export var initial_look_target: Vector3 = Vector3(0.0, 2.35, -5.6)

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.0
var _gravity: float = ProjectSettings.get_setting("physics/3d/default_gravity", 9.8)


func _ready() -> void:
	floor_max_angle = deg_to_rad(46.0)
	floor_snap_length = 0.28
	_apply_initial_pose()


func _apply_initial_pose() -> void:
	global_position = spawn_position
	velocity = Vector3.ZERO
	rotation = Vector3.ZERO
	if camera != null:
		camera.position = Vector3(0.0, 1.65, 0.0)
		camera.fov = 62.0
		camera.current = true
		var eye_pos: Vector3 = global_position + camera.position
		var to_target: Vector3 = initial_look_target - eye_pos
		var horiz_dist: float = Vector2(to_target.x, to_target.z).length()
		_yaw = atan2(-to_target.x, -to_target.z)
		_pitch = clampf(atan2(to_target.y, maxf(horiz_dist, 0.001)), deg_to_rad(-72.0), deg_to_rad(72.0))
		rotation.y = _yaw
		camera.rotation = Vector3(_pitch, 0.0, 0.0)


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb: InputEventMouseButton = event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed:
			Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
	elif event is InputEventKey:
		var ke: InputEventKey = event as InputEventKey
		if ke.pressed and not ke.echo:
			if ke.keycode == KEY_ESCAPE:
				Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
			elif ke.keycode == KEY_R:
				_apply_initial_pose()
	elif event is InputEventMouseMotion and Input.get_mouse_mode() == Input.MOUSE_MODE_CAPTURED:
		var mm: InputEventMouseMotion = event as InputEventMouseMotion
		_yaw -= mm.relative.x * mouse_sensitivity
		_pitch = clampf(_pitch - mm.relative.y * mouse_sensitivity, deg_to_rad(-75.0), deg_to_rad(75.0))
		rotation.y = _yaw
		if camera != null:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	# 键盘 Q / E 辅助平滑转向，兼顾无鼠标捕获时的环顾操作
	var turn_axis: float = 0.0
	if Input.is_key_pressed(KEY_Q):
		turn_axis += 1.0
	if Input.is_key_pressed(KEY_E):
		turn_axis -= 1.0
	if absf(turn_axis) > 0.001:
		_yaw += turn_axis * key_turn_speed * delta
		rotation.y = _yaw

	if not is_on_floor():
		velocity.y -= _gravity * delta
	elif Input.is_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

	var input_dir: Vector2 = Vector2.ZERO
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		input_dir.y -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		input_dir.y += 1.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		input_dir.x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		input_dir.x += 1.0

	var speed: float = sprint_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed
	var direction: Vector3 = (transform.basis * Vector3(input_dir.x, 0.0, input_dir.y)).normalized()

	if direction != Vector3.ZERO:
		velocity.x = move_toward(velocity.x, direction.x * speed, speed * 9.0 * delta)
		velocity.z = move_toward(velocity.z, direction.z * speed, speed * 9.0 * delta)
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * 11.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, speed * 11.0 * delta)

	move_and_slide()
