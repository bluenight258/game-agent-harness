extends CharacterBody3D

## 赛博金库第一人称战术漫游控制器（Godot 4.6.1）
## 支持 WASD/方向键移动、Shift 冲刺、Space 跳跃、鼠标环视与阶梯平滑攀爬。

@export var walk_speed: float = 4.6
@export var sprint_speed: float = 7.2
@export var jump_velocity: float = 4.6
@export var acceleration: float = 12.0
@export var mouse_sensitivity: float = 0.0022
@export var min_pitch_deg: float = -78.0
@export var max_pitch_deg: float = 78.0

@onready var camera: Camera3D = $Camera3D

var _pitch_rad: float = 0.0
var _gravity: float = 9.8
var _mouse_captured: bool = false


func _ready() -> void:
	_gravity = float(ProjectSettings.get_setting("physics/3d/default_gravity", 9.8))
	floor_max_angle = deg_to_rad(46.0)
	floor_snap_length = 0.25
	if camera != null:
		camera.current = true
		_pitch_rad = camera.rotation.x


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed:
		var mb: InputEventMouseButton = event
		if mb.button_index == MOUSE_BUTTON_LEFT and not _mouse_captured:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
			_mouse_captured = true
			get_viewport().set_input_as_handled()
	elif event is InputEventKey and event.pressed:
		var key_ev: InputEventKey = event
		if key_ev.keycode == KEY_ESCAPE and _mouse_captured:
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
			_mouse_captured = false
			get_viewport().set_input_as_handled()
	elif event is InputEventMouseMotion and _mouse_captured:
		var motion: InputEventMouseMotion = event
		rotate_y(-motion.relative.x * mouse_sensitivity)
		_pitch_rad = clampf(
			_pitch_rad - motion.relative.y * mouse_sensitivity,
			deg_to_rad(min_pitch_deg),
			deg_to_rad(max_pitch_deg)
		)
		if camera != null:
			camera.rotation.x = _pitch_rad


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= _gravity * delta

	var input_vec: Vector2 = _read_move_input()
	var move_dir: Vector3 = (transform.basis * Vector3(input_vec.x, 0.0, input_vec.y)).normalized()
	var is_sprinting: bool = Input.is_physical_key_pressed(KEY_SHIFT)
	var target_speed: float = sprint_speed if is_sprinting else walk_speed

	if move_dir.length_squared() > 0.0001:
		velocity.x = lerpf(velocity.x, move_dir.x * target_speed, clampf(acceleration * delta, 0.0, 1.0))
		velocity.z = lerpf(velocity.z, move_dir.z * target_speed, clampf(acceleration * delta, 0.0, 1.0))
	else:
		velocity.x = lerpf(velocity.x, 0.0, clampf(acceleration * delta, 0.0, 1.0))
		velocity.z = lerpf(velocity.z, 0.0, clampf(acceleration * delta, 0.0, 1.0))

	if is_on_floor() and (Input.is_action_just_pressed("ui_accept") or Input.is_physical_key_pressed(KEY_SPACE)):
		velocity.y = jump_velocity

	move_and_slide()


func _read_move_input() -> Vector2:
	var x: float = 0.0
	var y: float = 0.0
	if Input.is_physical_key_pressed(KEY_D) or Input.is_action_pressed("ui_right"):
		x += 1.0
	if Input.is_physical_key_pressed(KEY_A) or Input.is_action_pressed("ui_left"):
		x -= 1.0
	if Input.is_physical_key_pressed(KEY_S) or Input.is_action_pressed("ui_down"):
		y += 1.0
	if Input.is_physical_key_pressed(KEY_W) or Input.is_action_pressed("ui_up"):
		y -= 1.0
	var vec := Vector2(x, y)
	if vec.length_squared() > 1.0:
		vec = vec.normalized()
	return vec


func get_heading_degrees() -> float:
	# 正北 (-Z) 为 0 度，顺时针增加（东=90，南=180，西=270）
	var raw_deg: float = fposmod(-rad_to_deg(rotation.y), 360.0)
	return raw_deg
