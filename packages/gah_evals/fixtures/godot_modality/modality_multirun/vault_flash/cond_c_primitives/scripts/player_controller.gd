extends CharacterBody3D

## 第一人称战术金库漫游控制器（Godot 4.6.1）
## 首帧保持 Camera3D 严格正北 (-Z) 水平俯仰为 0，确保出生视点与构图稳定。

@export var move_speed: float = 5.4
@export var sprint_speed: float = 8.2
@export var jump_velocity: float = 4.6
@export var mouse_sensitivity: float = 0.0022
@export var gravity_scale: float = 1.0

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.0
var _mouse_captured: bool = false


func _ready() -> void:
	floor_max_angle = deg_to_rad(46.0)
	floor_snap_length = 0.25
	if camera:
		camera.fov = 70.0
		camera.current = true
		camera.position = Vector3(0.0, 1.65, 0.0)
		camera.rotation = Vector3.ZERO


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT:
		if not _mouse_captured:
			Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
			_mouse_captured = true
	elif event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE:
		_mouse_captured = not _mouse_captured
		Input.set_mouse_mode(
			Input.MOUSE_MODE_CAPTURED if _mouse_captured else Input.MOUSE_MODE_VISIBLE
		)
	elif event is InputEventMouseMotion and _mouse_captured:
		_yaw -= event.relative.x * mouse_sensitivity
		_pitch = clamp(_pitch - event.relative.y * mouse_sensitivity, deg_to_rad(-80.0), deg_to_rad(80.0))
		rotation.y = _yaw
		if camera:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	var gravity: float = float(ProjectSettings.get_setting("physics/3d/default_gravity", 9.8)) * gravity_scale
	if not is_on_floor():
		velocity.y -= gravity * delta
	elif Input.is_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

	var forward_input: float = 0.0
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		forward_input += 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		forward_input -= 1.0

	var strafe_input: float = 0.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		strafe_input += 1.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		strafe_input -= 1.0

	var input_vec := Vector2(strafe_input, -forward_input)
	if input_vec.length() > 1.0:
		input_vec = input_vec.normalized()

	var speed: float = sprint_speed if Input.is_key_pressed(KEY_SHIFT) else move_speed
	var direction: Vector3 = (transform.basis * Vector3(input_vec.x, 0.0, input_vec.y)).normalized()
	if direction.length() > 0.001:
		velocity.x = direction.x * speed
		velocity.z = direction.z * speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * delta * 10.0)
		velocity.z = move_toward(velocity.z, 0.0, speed * delta * 10.0)

	move_and_slide()
