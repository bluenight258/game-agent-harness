extends CharacterBody3D
## 听雨轩 · 栖云小院 漫游角色控制器（Godot 4.6）

const MOVE_SPEED: float = 4.2
const SPRINT_SPEED: float = 6.6
const JUMP_VELOCITY: float = 4.4
const GRAVITY: float = 13.5
const MOUSE_SENSITIVITY: float = 0.0022
const HERO_PLAYER_POS: Vector3 = Vector3(0.0, 0.08, 7.25)
const HERO_LOOK_TARGET: Vector3 = Vector3(0.0, 2.35, -5.6)

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.0
var _mouse_captured: bool = false


func _ready() -> void:
	floor_max_angle = deg_to_rad(48.0)
	floor_snap_length = 0.25
	_apply_viewpoint(HERO_PLAYER_POS, HERO_LOOK_TARGET)


func _apply_viewpoint(pos: Vector3, target: Vector3) -> void:
	global_position = pos
	velocity = Vector3.ZERO
	rotation = Vector3.ZERO
	if camera == null:
		return
	var eye_world: Vector3 = global_position + camera.position
	var dir: Vector3 = (target - eye_world).normalized()
	_yaw = atan2(-dir.x, -dir.z)
	var horiz_len: float = maxf(Vector2(dir.x, dir.z).length(), 0.0001)
	_pitch = clampf(atan2(dir.y, horiz_len), deg_to_rad(-65.0), deg_to_rad(65.0))
	rotation.y = _yaw
	camera.rotation = Vector3(_pitch, 0.0, 0.0)


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb: InputEventMouseButton = event
		if mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed and not _mouse_captured:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
			_mouse_captured = true
	elif event is InputEventKey:
		var key_ev: InputEventKey = event
		if key_ev.pressed and not key_ev.echo:
			match key_ev.keycode:
				KEY_ESCAPE:
					if _mouse_captured:
						Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
						_mouse_captured = false
				KEY_1:
					_apply_viewpoint(HERO_PLAYER_POS, HERO_LOOK_TARGET)
				KEY_2:
					_apply_viewpoint(Vector3(0.45, 0.14, 0.7), Vector3(0.0, 2.8, -5.6))
				KEY_3:
					_apply_viewpoint(Vector3(6.8, 0.08, 2.2), Vector3(7.6, 1.55, -4.6))
				KEY_4:
					_apply_viewpoint(Vector3(-8.4, 0.26, 2.6), Vector3(0.8, 1.6, -2.0))
	elif event is InputEventMouseMotion and _mouse_captured:
		var mm: InputEventMouseMotion = event
		_yaw -= mm.relative.x * MOUSE_SENSITIVITY
		_pitch = clampf(_pitch - mm.relative.y * MOUSE_SENSITIVITY, deg_to_rad(-65.0), deg_to_rad(65.0))
		rotation.y = _yaw
		if camera != null:
			camera.rotation = Vector3(_pitch, 0.0, 0.0)


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= GRAVITY * delta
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

	var move_dir: Vector3 = (transform.basis * Vector3(input_vec.x, 0.0, input_vec.y))
	move_dir.y = 0.0
	if move_dir.length_squared() > 0.0001:
		move_dir = move_dir.normalized()

	var speed: float = SPRINT_SPEED if Input.is_key_pressed(KEY_SHIFT) else MOVE_SPEED
	if move_dir != Vector3.ZERO:
		velocity.x = lerpf(velocity.x, move_dir.x * speed, clampf(delta * 10.0, 0.0, 1.0))
		velocity.z = lerpf(velocity.z, move_dir.z * speed, clampf(delta * 10.0, 0.0, 1.0))
	else:
		velocity.x = lerpf(velocity.x, 0.0, clampf(delta * 10.0, 0.0, 1.0))
		velocity.z = lerpf(velocity.z, 0.0, clampf(delta * 10.0, 0.0, 1.0))

	move_and_slide()
	if global_position.y < -1.5:
		_apply_viewpoint(HERO_PLAYER_POS, HERO_LOOK_TARGET)
