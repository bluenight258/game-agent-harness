extends CharacterBody3D

## 听雨轩庭院第一人称漫游控制器（Godot 4.6.1）

@export var walk_speed: float = 4.2
@export var sprint_speed: float = 7.0
@export var jump_velocity: float = 4.4
@export var mouse_sensitivity: float = 0.0024
@export var look_target: Vector3 = Vector3(0.0, 2.35, -5.6)

var _gravity: float = 9.8
var _pitch: float = 0.0
var _spawn_position: Vector3 = Vector3(0.0, 0.08, 7.25)

@onready var _camera: Camera3D = $Camera3D


func _ready() -> void:
	_gravity = float(ProjectSettings.get_setting("physics/3d/default_gravity", 9.8))
	_spawn_position = global_position
	if _camera:
		_camera.fov = 62.0
		_camera.current = true
		_reset_camera_look()


func _reset_camera_look() -> void:
	rotation = Vector3.ZERO
	if _camera:
		_camera.look_at(look_target, Vector3.UP)
		_pitch = _camera.rotation.x
		# 保证仅保留俯仰角，偏航角由玩家根节点承接
		_camera.rotation = Vector3(_pitch, 0.0, 0.0)


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed:
			Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
	elif event is InputEventKey:
		var key := event as InputEventKey
		if key.pressed and not key.echo:
			if key.keycode == KEY_ESCAPE:
				Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
			elif key.keycode == KEY_R:
				global_position = _spawn_position
				velocity = Vector3.ZERO
				_reset_camera_look()
			elif key.keycode == KEY_H:
				var hud := get_parent().get_node_or_null("CourtyardHUD/SafeArea") as Control
				if hud:
					hud.visible = not hud.visible
	elif event is InputEventMouseMotion:
		if Input.get_mouse_mode() == Input.MOUSE_MODE_CAPTURED and _camera:
			var motion := event as InputEventMouseMotion
			rotate_y(-motion.relative.x * mouse_sensitivity)
			_pitch = clampf(_pitch - motion.relative.y * mouse_sensitivity, deg_to_rad(-75.0), deg_to_rad(75.0))
			_camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= _gravity * delta

	if Input.is_key_pressed(KEY_SPACE) and is_on_floor():
		velocity.y = jump_velocity

	if Input.is_key_pressed(KEY_Q):
		rotate_y(1.6 * delta)
	if Input.is_key_pressed(KEY_E):
		rotate_y(-1.6 * delta)

	var input_dir := Vector2.ZERO
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		input_dir.y -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		input_dir.y += 1.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		input_dir.x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		input_dir.x += 1.0

	if input_dir.length_squared() > 0.0:
		input_dir = input_dir.normalized()

	var speed := sprint_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed
	var direction := (transform.basis * Vector3(input_dir.x, 0.0, input_dir.y)).normalized()

	if direction != Vector3.ZERO:
		velocity.x = move_toward(velocity.x, direction.x * speed, speed * 10.0 * delta)
		velocity.z = move_toward(velocity.z, direction.z * speed, speed * 10.0 * delta)
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * 12.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, speed * 12.0 * delta)

	move_and_slide()
