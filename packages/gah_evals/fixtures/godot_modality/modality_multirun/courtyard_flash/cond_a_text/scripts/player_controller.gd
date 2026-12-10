extends CharacterBody3D

## 第一人称古典园林漫游控制器（严格保留场景初始朝向与俯仰角）

@export var walk_speed: float = 3.8
@export var sprint_speed: float = 6.2
@export var jump_velocity: float = 4.2
@export var mouse_sensitivity: float = 0.0024
@export var gravity: float = 12.0

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.0
var _mouse_captured: bool = false
var _spawn_pos: Vector3
var _spawn_yaw: float
var _spawn_pitch: float


func _ready() -> void:
	_yaw = rotation.y
	if camera != null:
		_pitch = camera.rotation.x
	_spawn_pos = global_position
	_spawn_yaw = _yaw
	_spawn_pitch = _pitch


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT:
		if not _mouse_captured:
			Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
			_mouse_captured = true
	elif event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE:
		if _mouse_captured:
			Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
			_mouse_captured = false
	elif event is InputEventKey and event.pressed and event.keycode == KEY_R:
		_reset_view()
	elif event is InputEventMouseMotion and _mouse_captured:
		_yaw -= event.relative.x * mouse_sensitivity
		_pitch = clamp(_pitch - event.relative.y * mouse_sensitivity, -1.25, 1.25)
		rotation.y = _yaw
		if camera != null:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= gravity * delta
	elif Input.is_action_just_pressed("ui_accept") or Input.is_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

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

	var move_basis := Basis(Vector3.UP, _yaw)
	var direction := (move_basis * Vector3(input_dir.x, 0.0, input_dir.y)).normalized()
	var speed := sprint_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed

	if direction != Vector3.ZERO:
		velocity.x = direction.x * speed
		velocity.z = direction.z * speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * 8.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, speed * 8.0 * delta)

	move_and_slide()


func _reset_view() -> void:
	global_position = _spawn_pos
	velocity = Vector3.ZERO
	_yaw = _spawn_yaw
	_pitch = _spawn_pitch
	rotation.y = _yaw
	if camera != null:
		camera.rotation.x = _pitch
