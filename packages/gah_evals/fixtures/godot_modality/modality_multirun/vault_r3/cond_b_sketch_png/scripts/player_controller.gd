extends CharacterBody3D

## 赛博金库第一人称战术漫游控制器（Godot 4.6.1）
## 初始位置 (0.0, 0.08, 5.4)，Camera3D 位于 (0.0, 1.65, 0.0)，面朝正北看向 (0.0, 1.65, -5.0)。

@export var walk_speed: float = 4.6
@export var sprint_speed: float = 7.2
@export var jump_velocity: float = 4.6
@export var mouse_sensitivity: float = 0.0022

var _gravity: float = 9.8
var _pitch: float = 0.0
var _camera: Camera3D = null


func _ready() -> void:
	_gravity = float(ProjectSettings.get_setting("physics/3d/default_gravity", 9.8))
	_camera = get_node_or_null("Camera3D") as Camera3D
	if _camera != null:
		_camera.fov = 70.0
		_camera.current = true
		_camera.look_at(Vector3(0.0, 1.65, -5.0), Vector3.UP)
		_pitch = _camera.rotation.x


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
	elif event is InputEventKey:
		var key_ev := event as InputEventKey
		if key_ev.pressed and key_ev.keycode == KEY_ESCAPE:
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
	elif event is InputEventMouseMotion and Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		var motion := event as InputEventMouseMotion
		rotate_y(-motion.relative.x * mouse_sensitivity)
		if _camera != null:
			_pitch = clampf(_pitch - motion.relative.y * mouse_sensitivity, deg_to_rad(-82.0), deg_to_rad(82.0))
			_camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= _gravity * delta
	elif Input.is_physical_key_pressed(KEY_SPACE) or Input.is_action_just_pressed("ui_accept"):
		velocity.y = jump_velocity

	var input_x := 0.0
	var input_z := 0.0
	if Input.is_physical_key_pressed(KEY_A) or Input.is_action_pressed("ui_left"):
		input_x -= 1.0
	if Input.is_physical_key_pressed(KEY_D) or Input.is_action_pressed("ui_right"):
		input_x += 1.0
	if Input.is_physical_key_pressed(KEY_W) or Input.is_action_pressed("ui_up"):
		input_z -= 1.0
	if Input.is_physical_key_pressed(KEY_S) or Input.is_action_pressed("ui_down"):
		input_z += 1.0

	var move_input := Vector2(input_x, input_z)
	if move_input.length() > 1.0:
		move_input = move_input.normalized()

	var speed := sprint_speed if Input.is_physical_key_pressed(KEY_SHIFT) else walk_speed
	var direction := (transform.basis * Vector3(move_input.x, 0.0, move_input.y)).normalized()

	if direction.length() > 0.001:
		velocity.x = direction.x * speed
		velocity.z = direction.z * speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * 10.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, speed * 10.0 * delta)

	move_and_slide()
