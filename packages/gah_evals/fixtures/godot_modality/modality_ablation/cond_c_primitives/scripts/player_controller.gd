extends CharacterBody3D

## 赛博金库轻量化第一人称漫游控制器（兼容 Godot 4.6 --headless 无头模式）

const WALK_SPEED: float = 4.6
const SPRINT_SPEED: float = 7.0
const JUMP_VELOCITY: float = 4.4
const MOUSE_SENSITIVITY: float = 0.0022
const MAX_STEP_HEIGHT: float = 0.34

var _camera: Camera3D = null
var _gravity: float = 9.8
var _pitch: float = 0.0
var _is_headless: bool = false


func _ready() -> void:
	_gravity = float(ProjectSettings.get_setting("physics/3d/default_gravity", 9.8))
	_is_headless = DisplayServer.get_name() == "headless"
	if not is_in_group("player"):
		add_to_group("player")
	_camera = get_node_or_null("Camera3D") as Camera3D
	if _camera != null:
		_camera.current = true
		_pitch = _camera.rotation.x


func _unhandled_input(event: InputEvent) -> void:
	if _is_headless:
		return

	if event is InputEventMouseButton:
		var mb: InputEventMouseButton = event as InputEventMouseButton
		if mb.pressed and mb.button_index == MOUSE_BUTTON_LEFT:
			if Input.get_mouse_mode() != Input.MOUSE_MODE_CAPTURED:
				Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
	elif event is InputEventKey:
		var key_ev: InputEventKey = event as InputEventKey
		if key_ev.pressed and not key_ev.echo and key_ev.physical_keycode == KEY_ESCAPE:
			if Input.get_mouse_mode() == Input.MOUSE_MODE_CAPTURED:
				Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
	elif event is InputEventMouseMotion:
		if Input.get_mouse_mode() == Input.MOUSE_MODE_CAPTURED:
			var mm: InputEventMouseMotion = event as InputEventMouseMotion
			rotate_y(-mm.relative.x * MOUSE_SENSITIVITY)
			_pitch = clampf(_pitch - mm.relative.y * MOUSE_SENSITIVITY, deg_to_rad(-82.0), deg_to_rad(82.0))
			if _camera != null:
				_camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if _is_headless:
		return

	if not is_on_floor():
		velocity.y -= _gravity * delta
	elif Input.is_physical_key_pressed(KEY_SPACE):
		velocity.y = JUMP_VELOCITY

	var input_x: float = 0.0
	var input_z: float = 0.0
	if Input.is_physical_key_pressed(KEY_D) or Input.is_physical_key_pressed(KEY_RIGHT):
		input_x += 1.0
	if Input.is_physical_key_pressed(KEY_A) or Input.is_physical_key_pressed(KEY_LEFT):
		input_x -= 1.0
	if Input.is_physical_key_pressed(KEY_S) or Input.is_physical_key_pressed(KEY_DOWN):
		input_z += 1.0
	if Input.is_physical_key_pressed(KEY_W) or Input.is_physical_key_pressed(KEY_UP):
		input_z -= 1.0

	var move_dir: Vector3 = global_transform.basis * Vector3(input_x, 0.0, input_z)
	move_dir.y = 0.0
	if move_dir.length_squared() > 0.0001:
		move_dir = move_dir.normalized()

	var speed: float = SPRINT_SPEED if Input.is_physical_key_pressed(KEY_SHIFT) else WALK_SPEED
	velocity.x = move_dir.x * speed
	velocity.z = move_dir.z * speed

	var horizontal_step: Vector3 = Vector3(velocity.x, 0.0, velocity.z) * delta
	if is_on_floor() and horizontal_step.length_squared() > 0.00001:
		_try_step_up(horizontal_step)

	move_and_slide()


func _try_step_up(horizontal_motion: Vector3) -> void:
	if not test_move(global_transform, horizontal_motion):
		return

	var up_offset: Vector3 = Vector3(0.0, MAX_STEP_HEIGHT, 0.0)
	if test_move(global_transform, up_offset):
		return

	var lifted_xform: Transform3D = global_transform
	lifted_xform.origin += up_offset
	if test_move(lifted_xform, horizontal_motion):
		return

	var stepped_xform: Transform3D = lifted_xform
	stepped_xform.origin += horizontal_motion
	var collision: KinematicCollision3D = KinematicCollision3D.new()
	if test_move(stepped_xform, -up_offset, collision):
		var remain_y: float = collision.get_travel().y
		var climb_y: float = MAX_STEP_HEIGHT + remain_y
		if climb_y > 0.02 and climb_y <= MAX_STEP_HEIGHT + 0.02:
			global_position.y += climb_y
