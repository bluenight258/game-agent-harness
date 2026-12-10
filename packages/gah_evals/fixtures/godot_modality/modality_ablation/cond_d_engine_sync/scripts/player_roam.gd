extends CharacterBody3D
## 赛博金库轻量漫游控制器（兼容 Godot 4.6.1 Headless 与 Forward Plus）

const WALK_SPEED: float = 4.6
const SPRINT_SPEED: float = 7.4
const JUMP_VELOCITY: float = 4.5
const MOUSE_SENSITIVITY: float = 0.0022
const GRAVITY_ACCEL: float = 9.8

var _camera: Camera3D = null
var _spawn_transform: Transform3D = Transform3D.IDENTITY
var _pitch: float = 0.0
var _mouse_captured: bool = false


func _ready() -> void:
	_spawn_transform = global_transform
	_camera = get_node_or_null("Camera3D") as Camera3D
	if _camera != null:
		_pitch = _camera.rotation.x
		_camera.current = true


func _is_headless_runtime() -> bool:
	return DisplayServer.get_name() == "headless" or OS.has_feature("headless")


func is_mouse_captured() -> bool:
	return _mouse_captured


func _unhandled_input(event: InputEvent) -> void:
	if _is_headless_runtime():
		return

	if event is InputEventMouseButton:
		var mb: InputEventMouseButton = event as InputEventMouseButton
		if mb != null and mb.pressed and mb.button_index == MOUSE_BUTTON_LEFT and not _mouse_captured:
			Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
			_mouse_captured = true
			return

	if event is InputEventKey:
		var key_ev: InputEventKey = event as InputEventKey
		if key_ev != null and key_ev.pressed and not key_ev.echo:
			if key_ev.keycode == KEY_ESCAPE and _mouse_captured:
				Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
				_mouse_captured = false
				return
			if key_ev.keycode == KEY_R:
				_reset_to_spawn()
				return

	if event is InputEventMouseMotion and _mouse_captured:
		var mm: InputEventMouseMotion = event as InputEventMouseMotion
		if mm != null:
			rotate_y(-mm.relative.x * MOUSE_SENSITIVITY)
			_pitch = clampf(_pitch - mm.relative.y * MOUSE_SENSITIVITY, deg_to_rad(-80.0), deg_to_rad(80.0))
			if _camera != null:
				_camera.rotation.x = _pitch


func _reset_to_spawn() -> void:
	global_transform = _spawn_transform
	velocity = Vector3.ZERO
	_pitch = 0.0
	if _camera != null:
		_camera.rotation = Vector3.ZERO


func _physics_process(delta: float) -> void:
	if _is_headless_runtime():
		return

	var input_x: float = 0.0
	var input_z: float = 0.0
	if Input.is_physical_key_pressed(KEY_D):
		input_x += 1.0
	if Input.is_physical_key_pressed(KEY_A):
		input_x -= 1.0
	if Input.is_physical_key_pressed(KEY_S):
		input_z += 1.0
	if Input.is_physical_key_pressed(KEY_W):
		input_z -= 1.0

	var move_dir: Vector3 = transform.basis * Vector3(input_x, 0.0, input_z)
	move_dir.y = 0.0
	if move_dir.length_squared() > 0.0001:
		move_dir = move_dir.normalized()

	var speed: float = SPRINT_SPEED if Input.is_physical_key_pressed(KEY_SHIFT) else WALK_SPEED
	velocity.x = move_dir.x * speed
	velocity.z = move_dir.z * speed

	if is_on_floor():
		if Input.is_physical_key_pressed(KEY_SPACE):
			velocity.y = JUMP_VELOCITY
		else:
			velocity.y = 0.0
	else:
		velocity.y -= GRAVITY_ACCEL * delta

	move_and_slide()
