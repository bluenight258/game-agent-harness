extends CharacterBody3D
## 金库场景轻量第一人称战术漫游控制器（兼容 --headless 与 Forward Plus 实机）

const MOVE_SPEED: float = 5.4
const SPRINT_SPEED: float = 8.2
const JUMP_VELOCITY: float = 4.6
const GRAVITY: float = 14.0
const MOUSE_SENSITIVITY: float = 0.0024
const KEY_TURN_SPEED: float = 1.9

var _camera: Camera3D = null
var _pitch: float = 0.0
var _is_headless: bool = false


func _ready() -> void:
	if not is_in_group("player"):
		add_to_group("player")
	floor_max_angle = deg_to_rad(48.0)
	_is_headless = DisplayServer.get_name().to_lower() == "headless"
	_camera = get_node_or_null("Camera3D") as Camera3D
	if _camera != null:
		_pitch = _camera.rotation.x


func _unhandled_input(event: InputEvent) -> void:
	if _is_headless:
		return
	if event is InputEventMouseButton:
		var mouse_btn: InputEventMouseButton = event as InputEventMouseButton
		if mouse_btn.pressed and mouse_btn.button_index == MOUSE_BUTTON_LEFT:
			if Input.get_mouse_mode() != Input.MOUSE_MODE_CAPTURED:
				Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
	elif event is InputEventKey:
		var key_ev: InputEventKey = event as InputEventKey
		if key_ev.pressed and key_ev.keycode == KEY_ESCAPE:
			Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
	elif event is InputEventMouseMotion:
		if Input.get_mouse_mode() == Input.MOUSE_MODE_CAPTURED:
			var motion: InputEventMouseMotion = event as InputEventMouseMotion
			rotate_y(-motion.relative.x * MOUSE_SENSITIVITY)
			_pitch = clampf(_pitch - motion.relative.y * MOUSE_SENSITIVITY, deg_to_rad(-75.0), deg_to_rad(75.0))
			if _camera != null:
				_camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= GRAVITY * delta

	if _is_headless:
		move_and_slide()
		return

	# Q/E 辅助水平转向，方便纯键盘漫游检视
	var yaw_input: float = 0.0
	if Input.is_physical_key_pressed(KEY_Q):
		yaw_input += 1.0
	if Input.is_physical_key_pressed(KEY_E):
		yaw_input -= 1.0
	if yaw_input != 0.0:
		rotate_y(yaw_input * KEY_TURN_SPEED * delta)

	# 跳跃
	if is_on_floor() and Input.is_physical_key_pressed(KEY_SPACE):
		velocity.y = JUMP_VELOCITY

	# WASD / 方向键平面移动
	var input_vec: Vector2 = Vector2.ZERO
	if Input.is_physical_key_pressed(KEY_W) or Input.is_physical_key_pressed(KEY_UP):
		input_vec.y -= 1.0
	if Input.is_physical_key_pressed(KEY_S) or Input.is_physical_key_pressed(KEY_DOWN):
		input_vec.y += 1.0
	if Input.is_physical_key_pressed(KEY_A) or Input.is_physical_key_pressed(KEY_LEFT):
		input_vec.x -= 1.0
	if Input.is_physical_key_pressed(KEY_D) or Input.is_physical_key_pressed(KEY_RIGHT):
		input_vec.x += 1.0

	var dir: Vector3 = transform.basis * Vector3(input_vec.x, 0.0, input_vec.y)
	dir.y = 0.0
	if dir.length_squared() > 0.0001:
		dir = dir.normalized()

	var speed: float = SPRINT_SPEED if Input.is_physical_key_pressed(KEY_SHIFT) else MOVE_SPEED
	velocity.x = dir.x * speed
	velocity.z = dir.z * speed
	move_and_slide()


func get_zone_label() -> String:
	var z_pos: float = global_position.z
	if z_pos <= -3.0:
		return "VAULT CORE ZONE"
	if z_pos <= 3.6:
		return "CROSSFIRE COVER ZONE"
	return "SOUTH ENTRY AIRLOCK"
