extends CharacterBody3D

## 第一人称赛博金库漫游控制器（WASD/方向键移动 + Shift 疾跑 + 空格跳跃 + 鼠标视角）
@export var walk_speed: float = 5.4
@export var sprint_speed: float = 8.2
@export var jump_velocity: float = 5.6
@export var mouse_sensitivity: float = 0.0022
@export var gravity_multiplier: float = 2.2

@onready var camera: Camera3D = $Camera3D

var _pitch_rad: float = 0.0
var _gravity: float = ProjectSettings.get_setting("physics/3d/default_gravity") as float


func _ready() -> void:
	# 保持出生朝向正北（-Z），点击视口时再锁定鼠标以便兼顾自动化截图与交互体验
	if camera:
		camera.current = true
		_pitch_rad = camera.rotation.x


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT:
		if Input.mouse_mode != Input.MOUSE_MODE_CAPTURED:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
	elif event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE:
		if Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
	elif event is InputEventMouseMotion and Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		rotate_y(-event.relative.x * mouse_sensitivity)
		if camera:
			_pitch_rad = clampf(_pitch_rad - event.relative.y * mouse_sensitivity, deg_to_rad(-75.0), deg_to_rad(75.0))
			camera.rotation.x = _pitch_rad


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= _gravity * gravity_multiplier * delta
	elif Input.is_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

	var forward_input := 0.0
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		forward_input -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		forward_input += 1.0

	var strafe_input := 0.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		strafe_input -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		strafe_input += 1.0

	var input_dir := Vector3(strafe_input, 0.0, forward_input)
	if input_dir.length_squared() > 1.0:
		input_dir = input_dir.normalized()

	var move_dir := (global_transform.basis * input_dir)
	move_dir.y = 0.0
	if move_dir.length_squared() > 0.0001:
		move_dir = move_dir.normalized()

	var speed := sprint_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed
	if move_dir.length_squared() > 0.0001:
		velocity.x = move_dir.x * speed
		velocity.z = move_dir.z * speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * 10.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, speed * 10.0 * delta)

	move_and_slide()
