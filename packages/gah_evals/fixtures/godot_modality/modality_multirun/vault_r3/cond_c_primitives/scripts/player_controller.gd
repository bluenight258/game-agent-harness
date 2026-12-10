extends CharacterBody3D
## 第一人称赛博金库战术移动与视角控制器（Godot 4.6）

@export var walk_speed: float = 4.6
@export var sprint_speed: float = 7.2
@export var jump_velocity: float = 4.2
@export var mouse_sensitivity: float = 0.0022

var _gravity: float = ProjectSettings.get_setting("physics/3d/default_gravity", 9.8)
var _pitch: float = 0.0

@onready var _camera: Camera3D = $Camera3D


func _ready() -> void:
	# 保持初始出生姿态严格朝向正北 (-Z)，直视北侧高台核心与铭牌
	if _camera != null:
		_camera.current = true
		_pitch = _camera.rotation.x


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed:
		if event.button_index == MOUSE_BUTTON_LEFT and Input.mouse_mode != Input.MOUSE_MODE_CAPTURED:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
	elif event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE:
		if Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
	elif event is InputEventMouseMotion and Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		rotate_y(-event.relative.x * mouse_sensitivity)
		_pitch = clamp(_pitch - event.relative.y * mouse_sensitivity, deg_to_rad(-75.0), deg_to_rad(75.0))
		if _camera != null:
			_camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= _gravity * delta

	if is_on_floor() and Input.is_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

	var move_x := 0.0
	var move_z := 0.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		move_x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		move_x += 1.0
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		move_z -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		move_z += 1.0

	var input_dir := Vector3(move_x, 0.0, move_z)
	if input_dir.length_squared() > 0.0001:
		input_dir = input_dir.normalized()

	var speed := sprint_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed
	var world_dir := (transform.basis * input_dir)
	world_dir.y = 0.0
	if world_dir.length_squared() > 0.0001:
		world_dir = world_dir.normalized()
		velocity.x = world_dir.x * speed
		velocity.z = world_dir.z * speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * 8.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, speed * 8.0 * delta)

	move_and_slide()
