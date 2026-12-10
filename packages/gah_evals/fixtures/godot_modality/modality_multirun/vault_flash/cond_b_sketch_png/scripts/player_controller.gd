extends CharacterBody3D
## 第一人称战术漫游控制器（Godot 4.6）

@export var move_speed: float = 5.2
@export var sprint_speed: float = 8.0
@export var jump_velocity: float = 4.6
@export var mouse_sensitivity: float = 0.0022
@export var gravity_scale: float = 1.0

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.0
var _stamina: float = 100.0
var _gravity: float = ProjectSettings.get_setting("physics/3d/default_gravity") as float


func _ready() -> void:
	if camera:
		camera.current = true
		camera.fov = 70.0
	rotation = Vector3.ZERO
	_yaw = rotation.y
	if camera:
		_pitch = camera.rotation.x


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT:
		if Input.mouse_mode != Input.MOUSE_MODE_CAPTURED:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
	elif event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE:
		Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
	elif event is InputEventMouseMotion and Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		_yaw -= event.relative.x * mouse_sensitivity
		_pitch = clampf(_pitch - event.relative.y * mouse_sensitivity, deg_to_rad(-82.0), deg_to_rad(82.0))
		rotation.y = _yaw
		if camera:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= _gravity * gravity_scale * delta
	elif Input.is_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

	var input_vec := Vector2.ZERO
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		input_vec.y -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		input_vec.y += 1.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		input_vec.x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		input_vec.x += 1.0

	var wants_sprint := Input.is_key_pressed(KEY_SHIFT) and input_vec.length_squared() > 0.0 and _stamina > 5.0
	var target_speed := sprint_speed if wants_sprint else move_speed
	if wants_sprint:
		_stamina = maxf(0.0, _stamina - 28.0 * delta)
	else:
		_stamina = minf(100.0, _stamina + 18.0 * delta)

	var dir := (transform.basis * Vector3(input_vec.x, 0.0, input_vec.y)).normalized()
	if dir.length_squared() > 0.0:
		velocity.x = lerpf(velocity.x, dir.x * target_speed, clampf(12.0 * delta, 0.0, 1.0))
		velocity.z = lerpf(velocity.z, dir.z * target_speed, clampf(12.0 * delta, 0.0, 1.0))
	else:
		velocity.x = lerpf(velocity.x, 0.0, clampf(10.0 * delta, 0.0, 1.0))
		velocity.z = lerpf(velocity.z, 0.0, clampf(10.0 * delta, 0.0, 1.0))

	move_and_slide()


func get_stamina_ratio() -> float:
	return _stamina / 100.0
