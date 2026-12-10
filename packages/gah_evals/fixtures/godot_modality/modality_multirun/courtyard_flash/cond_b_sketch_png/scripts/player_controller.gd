extends CharacterBody3D

## 第一人称园林漫步控制器（Godot 4.6.1）
## 支持 WASD / 方向键移动、Shift 疾行、Space 跳跃、鼠标环顾、R 复位出生点

@export var walk_speed: float = 4.2
@export var sprint_speed: float = 6.8
@export var jump_velocity: float = 4.2
@export var mouse_sensitivity: float = 0.0022
@export var spawn_position: Vector3 = Vector3(0.0, 0.08, 7.25)
@export var initial_look_target: Vector3 = Vector3(0.0, 2.35, -5.6)

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.0
var _mouse_captured: bool = false
var _gravity: float = ProjectSettings.get_setting("physics/3d/default_gravity") as float


func _ready() -> void:
	floor_max_angle = deg_to_rad(46.0)
	floor_snap_length = 0.25
	if camera != null:
		camera.current = true
		camera.fov = 62.0
		_yaw = rotation.y
		_pitch = camera.rotation.x


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.pressed and mb.button_index == MOUSE_BUTTON_LEFT and not _mouse_captured:
			_set_mouse_captured(true)
			get_viewport().set_input_as_handled()
	elif event.is_action_pressed("ui_cancel"):
		_set_mouse_captured(not _mouse_captured)
		get_viewport().set_input_as_handled()
	elif event is InputEventKey:
		var key := event as InputEventKey
		if key.pressed and not key.echo and key.keycode == KEY_R:
			_reset_to_spawn()
	elif event is InputEventMouseMotion and _mouse_captured:
		var mm := event as InputEventMouseMotion
		_yaw -= mm.relative.x * mouse_sensitivity
		_pitch = clampf(_pitch - mm.relative.y * mouse_sensitivity, deg_to_rad(-72.0), deg_to_rad(72.0))
		rotation.y = _yaw
		if camera != null:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= _gravity * delta
	elif Input.is_key_pressed(KEY_SPACE) or Input.is_action_just_pressed("ui_accept"):
		velocity.y = jump_velocity

	var input_dir := _read_move_input()
	var basis_yaw := Basis(Vector3.UP, rotation.y)
	var direction := (basis_yaw * Vector3(input_dir.x, 0.0, input_dir.y)).normalized()

	var speed := sprint_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed
	if direction.length_squared() > 0.0001:
		velocity.x = lerpf(velocity.x, direction.x * speed, clampf(delta * 12.0, 0.0, 1.0))
		velocity.z = lerpf(velocity.z, direction.z * speed, clampf(delta * 12.0, 0.0, 1.0))
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * 9.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, speed * 9.0 * delta)

	move_and_slide()


func _read_move_input() -> Vector2:
	var x := 0.0
	var y := 0.0
	if Input.is_key_pressed(KEY_A) or Input.is_action_pressed("ui_left"):
		x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_action_pressed("ui_right"):
		x += 1.0
	if Input.is_key_pressed(KEY_W) or Input.is_action_pressed("ui_up"):
		y -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_action_pressed("ui_down"):
		y += 1.0
	var v := Vector2(x, y)
	return v.normalized() if v.length() > 1.0 else v


func _set_mouse_captured(captured: bool) -> void:
	_mouse_captured = captured
	Input.mouse_mode = Input.MOUSE_MODE_CAPTURED if captured else Input.MOUSE_MODE_VISIBLE


func _reset_to_spawn() -> void:
	global_position = spawn_position
	velocity = Vector3.ZERO
	_yaw = 0.0
	rotation.y = 0.0
	if camera != null:
		camera.look_at(initial_look_target, Vector3.UP)
		_pitch = camera.rotation.x
