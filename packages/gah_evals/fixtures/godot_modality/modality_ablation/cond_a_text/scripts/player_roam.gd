extends CharacterBody3D

## 轻量级赛博金库大厅第一人称漫游控制器（兼容 --headless 安全模式）

const WALK_SPEED: float = 5.2
const SPRINT_SPEED: float = 8.0
const ACCEL: float = 12.0
const MOUSE_SENSITIVITY: float = 0.0022
const KEY_TURN_SPEED: float = 1.8
const GRAVITY: float = 16.0

var _pitch: float = 0.0
var _is_headless: bool = false
var _mouse_captured: bool = false
var _spawn_position: Vector3 = Vector3(0.0, 0.0, 5.4)
var _spawn_yaw: float = 0.0
var _camera: Camera3D = null


func _ready() -> void:
	add_to_group("player")
	_is_headless = DisplayServer.get_name() == "headless"
	_spawn_position = global_position
	_spawn_yaw = rotation.y
	floor_max_angle = deg_to_rad(46.0)
	floor_snap_length = 0.25
	_camera = get_node_or_null("Camera3D") as Camera3D
	if _camera != null:
		_camera.current = true


func _unhandled_input(event: InputEvent) -> void:
	if _is_headless:
		return

	if event is InputEventMouseButton:
		var mb: InputEventMouseButton = event as InputEventMouseButton
		if mb != null and mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed and not _mouse_captured:
			Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
			_mouse_captured = true
			return

	if event is InputEventKey:
		var key_ev: InputEventKey = event as InputEventKey
		if key_ev != null and key_ev.pressed and not key_ev.echo:
			if key_ev.keycode == KEY_ESCAPE and _mouse_captured:
				Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
				_mouse_captured = false
			elif key_ev.keycode == KEY_R:
				_reset_to_spawn()

	if event is InputEventMouseMotion and _mouse_captured:
		var motion: InputEventMouseMotion = event as InputEventMouseMotion
		if motion != null:
			rotate_y(-motion.relative.x * MOUSE_SENSITIVITY)
			_pitch = clampf(_pitch - motion.relative.y * MOUSE_SENSITIVITY, deg_to_rad(-78.0), deg_to_rad(78.0))
			if _camera != null:
				_camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if _is_headless:
		return

	# 支持 Q/E 键盘微调朝向，方便未锁鼠标时巡检大厅
	var yaw_input: float = 0.0
	if Input.is_physical_key_pressed(KEY_Q):
		yaw_input += 1.0
	if Input.is_physical_key_pressed(KEY_E):
		yaw_input -= 1.0
	if not is_zero_approx(yaw_input):
		rotate_y(yaw_input * KEY_TURN_SPEED * delta)

	var move_x: float = 0.0
	var move_z: float = 0.0
	if Input.is_physical_key_pressed(KEY_D) or Input.is_physical_key_pressed(KEY_RIGHT):
		move_x += 1.0
	if Input.is_physical_key_pressed(KEY_A) or Input.is_physical_key_pressed(KEY_LEFT):
		move_x -= 1.0
	if Input.is_physical_key_pressed(KEY_S) or Input.is_physical_key_pressed(KEY_DOWN):
		move_z += 1.0
	if Input.is_physical_key_pressed(KEY_W) or Input.is_physical_key_pressed(KEY_UP):
		move_z -= 1.0

	var input_dir: Vector3 = transform.basis * Vector3(move_x, 0.0, move_z)
	input_dir.y = 0.0
	if input_dir.length_squared() > 0.001:
		input_dir = input_dir.normalized()

	var target_speed: float = SPRINT_SPEED if Input.is_physical_key_pressed(KEY_SHIFT) else WALK_SPEED
	var target_vel: Vector3 = input_dir * target_speed
	velocity.x = lerpf(velocity.x, target_vel.x, clampf(ACCEL * delta, 0.0, 1.0))
	velocity.z = lerpf(velocity.z, target_vel.z, clampf(ACCEL * delta, 0.0, 1.0))

	if not is_on_floor():
		velocity.y -= GRAVITY * delta
	elif velocity.y < 0.0:
		velocity.y = 0.0

	move_and_slide()


func _reset_to_spawn() -> void:
	global_position = _spawn_position
	rotation.y = _spawn_yaw
	_pitch = 0.0
	velocity = Vector3.ZERO
	if _camera != null:
		_camera.rotation.x = 0.0
