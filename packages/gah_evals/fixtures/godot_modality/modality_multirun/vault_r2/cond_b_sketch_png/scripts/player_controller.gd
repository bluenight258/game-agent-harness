extends CharacterBody3D

@export var move_speed: float = 4.8
@export var sprint_speed: float = 7.2
@export var gravity: float = 18.0
@export var mouse_sensitivity: float = 0.0022
@export var initial_look_target: Vector3 = Vector3(0.0, 1.65, -5.0)

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.0


func _ready() -> void:
	floor_max_angle = deg_to_rad(46.0)
	floor_snap_length = 0.25
	if camera != null:
		camera.current = true
		camera.fov = 70.0
		_aim_at_target(initial_look_target)


func _aim_at_target(target: Vector3) -> void:
	var eye_pos: Vector3 = global_position + camera.position
	var delta: Vector3 = target - eye_pos
	var flat_dist: float = maxf(Vector2(delta.x, delta.z).length(), 0.001)
	_yaw = atan2(-delta.x, -delta.z)
	_pitch = clampf(atan2(delta.y, flat_dist), deg_to_rad(-80.0), deg_to_rad(80.0))
	rotation = Vector3(0.0, _yaw, 0.0)
	camera.rotation = Vector3(_pitch, 0.0, 0.0)


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT:
		if Input.mouse_mode != Input.MOUSE_MODE_CAPTURED:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
	elif event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE:
		if Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
	elif event is InputEventMouseMotion and Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		_yaw -= event.relative.x * mouse_sensitivity
		_pitch = clampf(_pitch - event.relative.y * mouse_sensitivity, deg_to_rad(-80.0), deg_to_rad(80.0))
		rotation.y = _yaw
		if camera != null:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	var input_x: float = 0.0
	var input_z: float = 0.0

	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		input_x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		input_x += 1.0
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		input_z -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		input_z += 1.0

	var move_dir: Vector3 = (global_transform.basis * Vector3(input_x, 0.0, input_z))
	move_dir.y = 0.0
	if move_dir.length_squared() > 0.0001:
		move_dir = move_dir.normalized()

	var speed: float = sprint_speed if Input.is_key_pressed(KEY_SHIFT) else move_speed
	velocity.x = move_dir.x * speed
	velocity.z = move_dir.z * speed

	if not is_on_floor():
		velocity.y -= gravity * delta
	elif velocity.y < 0.0:
		velocity.y = 0.0

	move_and_slide()


func get_tactical_zone() -> String:
	var p: Vector3 = global_position
	if p.z <= -3.0 and absf(p.x) <= 6.5:
		return "VAULT CORE ZONE"
	if p.z >= -0.8 and p.z <= 3.6 and absf(p.x) <= 6.2:
		return "CROSSFIRE COVER ZONE"
	if p.z > 3.6:
		return "SOUTH ENTRY CORRIDOR"
	return "PERIMETER FLANK"


func get_heading_degrees() -> int:
	var deg: float = fposmod(-rad_to_deg(_yaw), 360.0)
	return int(round(deg)) % 360
