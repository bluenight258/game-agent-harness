extends CharacterBody3D

## 赛博金库第一人称战术漫游控制器（Godot 4.6 GDScript 2.0）
## 保持初始朝向严格正北（-Z），支持 WASD/方向键移动、Shift 冲刺、Space 跳跃与鼠标视角。

@export var walk_speed: float = 5.2
@export var sprint_speed: float = 8.2
@export var jump_velocity: float = 4.6
@export var gravity: float = 12.0
@export var mouse_sensitivity: float = 0.0022

@onready var camera_3d: Camera3D = $Camera3D

var _pitch: float = 0.0
var _mouse_captured: bool = false


func _ready() -> void:
	floor_max_angle = deg_to_rad(46.0)
	floor_snap_length = 0.25
	if camera_3d != null:
		camera_3d.current = true


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT:
		if not _mouse_captured:
			Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
			_mouse_captured = true
	elif event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE:
		if _mouse_captured:
			Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
			_mouse_captured = false
	elif event is InputEventMouseMotion and _mouse_captured:
		rotate_y(-event.relative.x * mouse_sensitivity)
		_pitch = clampf(_pitch - event.relative.y * mouse_sensitivity, deg_to_rad(-78.0), deg_to_rad(78.0))
		if camera_3d != null:
			camera_3d.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= gravity * delta

	var jump_pressed := Input.is_physical_key_pressed(KEY_SPACE) or Input.is_action_just_pressed("ui_accept")
	if jump_pressed and is_on_floor():
		velocity.y = jump_velocity

	var input_vec := Vector2.ZERO
	if Input.is_physical_key_pressed(KEY_A) or Input.is_physical_key_pressed(KEY_LEFT):
		input_vec.x -= 1.0
	if Input.is_physical_key_pressed(KEY_D) or Input.is_physical_key_pressed(KEY_RIGHT):
		input_vec.x += 1.0
	if Input.is_physical_key_pressed(KEY_W) or Input.is_physical_key_pressed(KEY_UP):
		input_vec.y -= 1.0
	if Input.is_physical_key_pressed(KEY_S) or Input.is_physical_key_pressed(KEY_DOWN):
		input_vec.y += 1.0

	if input_vec.length() > 1.0:
		input_vec = input_vec.normalized()

	var move_dir := (transform.basis * Vector3(input_vec.x, 0.0, input_vec.y)).normalized()
	var is_sprinting := Input.is_physical_key_pressed(KEY_SHIFT)
	var target_speed := sprint_speed if is_sprinting else walk_speed

	if move_dir.length() > 0.01:
		velocity.x = move_dir.x * target_speed
		velocity.z = move_dir.z * target_speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, target_speed * 10.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, target_speed * 10.0 * delta)

	move_and_slide()
