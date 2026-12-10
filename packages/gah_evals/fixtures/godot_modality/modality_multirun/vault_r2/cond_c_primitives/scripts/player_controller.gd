extends CharacterBody3D

## 赛博金库第一人称战术移动控制器（Godot 4.6.1）
@export var walk_speed: float = 5.2
@export var sprint_speed: float = 8.0
@export var jump_velocity: float = 4.6
@export var mouse_sensitivity: float = 0.0022
@export var turn_speed: float = 1.8

@onready var camera: Camera3D = $Camera3D

var _pitch: float = 0.0
var _gravity: float = 9.8


func _ready() -> void:
	_gravity = float(ProjectSettings.get_setting("physics/3d/default_gravity", 9.8))
	if camera != null:
		camera.current = true
		_pitch = camera.rotation.x


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb: InputEventMouseButton = event
		if mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed:
			Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
	elif event is InputEventKey:
		var key_ev: InputEventKey = event
		if key_ev.pressed and key_ev.keycode == KEY_ESCAPE:
			Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
	elif event is InputEventMouseMotion and Input.get_mouse_mode() == Input.MOUSE_MODE_CAPTURED:
		var motion: InputEventMouseMotion = event
		rotate_y(-motion.relative.x * mouse_sensitivity)
		_pitch = clamp(_pitch - motion.relative.y * mouse_sensitivity, deg_to_rad(-75.0), deg_to_rad(75.0))
		if camera != null:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= _gravity * delta
	elif Input.is_physical_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

	# 键盘备选水平转向（Q/E）
	var yaw_input: float = 0.0
	if Input.is_physical_key_pressed(KEY_Q):
		yaw_input += 1.0
	if Input.is_physical_key_pressed(KEY_E):
		yaw_input -= 1.0
	if absf(yaw_input) > 0.001:
		rotate_y(yaw_input * turn_speed * delta)

	# 使用物理键位与内置 ui 动作，避免未配置自定义 InputMap 产生报错
	var move_x: float = 0.0
	var move_z: float = 0.0
	if Input.is_physical_key_pressed(KEY_A) or Input.is_action_pressed("ui_left"):
		move_x -= 1.0
	if Input.is_physical_key_pressed(KEY_D) or Input.is_action_pressed("ui_right"):
		move_x += 1.0
	if Input.is_physical_key_pressed(KEY_W) or Input.is_action_pressed("ui_up"):
		move_z -= 1.0
	if Input.is_physical_key_pressed(KEY_S) or Input.is_action_pressed("ui_down"):
		move_z += 1.0

	var input_vec: Vector2 = Vector2(move_x, move_z)
	if input_vec.length() > 1.0:
		input_vec = input_vec.normalized()

	var speed: float = sprint_speed if Input.is_physical_key_pressed(KEY_SHIFT) else walk_speed
	var direction: Vector3 = (transform.basis * Vector3(input_vec.x, 0.0, input_vec.y)).normalized()

	if direction.length() > 0.001:
		velocity.x = direction.x * speed
		velocity.z = direction.z * speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * 8.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, speed * 8.0 * delta)

	move_and_slide()
