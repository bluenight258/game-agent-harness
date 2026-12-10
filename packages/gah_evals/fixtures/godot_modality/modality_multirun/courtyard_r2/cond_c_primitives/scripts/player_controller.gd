extends CharacterBody3D
## 栖云小院第一人称漫游控制器（Godot 4.6.1）
## 保持初始镜头精确瞄准听雨轩（(0.0, 2.35, -5.6)），支持 WASD 漫步与鼠标环顾。

@export var walk_speed: float = 3.6
@export var sprint_speed: float = 5.6
@export var jump_velocity: float = 4.2
@export var mouse_sensitivity: float = 0.0022
@export var key_turn_speed: float = 1.65
@export var gravity_scale: float = 1.0

@onready var camera: Camera3D = $Camera3D

var _pitch: float = 0.0
var _mouse_captured: bool = false
var _gravity: float = ProjectSettings.get_setting("physics/3d/default_gravity", 9.8)


func _ready() -> void:
	if camera != null:
		_pitch = camera.rotation.x
		camera.current = true


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb: InputEventMouseButton = event
		if mb.pressed and mb.button_index == MOUSE_BUTTON_LEFT and not _mouse_captured:
			Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
			_mouse_captured = true
	elif event is InputEventKey:
		var ke: InputEventKey = event
		if ke.pressed and not ke.echo and ke.keycode == KEY_ESCAPE and _mouse_captured:
			Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
			_mouse_captured = false
	elif event is InputEventMouseMotion and _mouse_captured:
		var mm: InputEventMouseMotion = event
		rotate_y(-mm.relative.x * mouse_sensitivity)
		_pitch = clampf(_pitch - mm.relative.y * mouse_sensitivity, deg_to_rad(-65.0), deg_to_rad(65.0))
		if camera != null:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	var turn_input: float = 0.0
	if Input.is_key_pressed(KEY_Q):
		turn_input += 1.0
	if Input.is_key_pressed(KEY_E):
		turn_input -= 1.0
	if not is_zero_approx(turn_input):
		rotate_y(turn_input * key_turn_speed * delta)

	if not is_on_floor():
		velocity.y -= _gravity * gravity_scale * delta
	elif Input.is_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

	var input_vec: Vector2 = Vector2.ZERO
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		input_vec.y -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		input_vec.y += 1.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		input_vec.x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		input_vec.x += 1.0

	var target_speed: float = sprint_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed
	var move_dir: Vector3 = (transform.basis * Vector3(input_vec.x, 0.0, input_vec.y)).normalized()

	if move_dir.length_squared() > 0.0001:
		velocity.x = move_dir.x * target_speed
		velocity.z = move_dir.z * target_speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, walk_speed * 6.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, walk_speed * 6.0 * delta)

	move_and_slide()
