extends CharacterBody3D
## 赛博金库第一人称战术漫游控制器（Godot 4.6）
## 支持 WASD 移动、Shift 冲刺、Space 跳跃、左键捕获鼠标环视与 ESC 释放鼠标。

@export var walk_speed: float = 4.8
@export var sprint_speed: float = 7.4
@export var jump_velocity: float = 4.6
@export var mouse_sensitivity: float = 0.0024

@onready var camera_3d: Camera3D = $Camera3D
var _gravity: float = 9.8
var _pitch: float = 0.0
var _hud_dist_label: Label = null
var _hud_coords_label: Label = null
var _core_pos: Vector3 = Vector3(0.0, 1.35, -5.0)


func _ready() -> void:
	_gravity = float(ProjectSettings.get_setting("physics/3d/default_gravity", 9.8))
	if camera_3d != null:
		camera_3d.current = true
		camera_3d.fov = 70.0
		_pitch = camera_3d.rotation.x
	var root := get_parent()
	if root != null:
		_hud_dist_label = root.get_node_or_null("TacticalHUD/HUDRoot/StatusPanel/DistLabel") as Label
		_hud_coords_label = root.get_node_or_null("TacticalHUD/HUDRoot/TacticalPanel/CoordsLabel") as Label
	_update_hud_telemetry()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed:
			Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
	elif event is InputEventKey:
		var ke := event as InputEventKey
		if ke.keycode == KEY_ESCAPE and ke.pressed:
			Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
	elif event is InputEventMouseMotion and Input.get_mouse_mode() == Input.MOUSE_MODE_CAPTURED:
		var mm := event as InputEventMouseMotion
		rotate_y(-mm.relative.x * mouse_sensitivity)
		_pitch = clamp(_pitch - mm.relative.y * mouse_sensitivity, deg_to_rad(-75.0), deg_to_rad(75.0))
		if camera_3d != null:
			camera_3d.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= _gravity * delta
	elif Input.is_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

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

	var move_dir := (transform.basis * Vector3(input_x, 0.0, input_z))
	move_dir.y = 0.0
	if move_dir.length_squared() > 0.001:
		move_dir = move_dir.normalized()

	var target_speed := sprint_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed
	if move_dir.length_squared() > 0.001:
		velocity.x = move_dir.x * target_speed
		velocity.z = move_dir.z * target_speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, walk_speed * 6.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, walk_speed * 6.0 * delta)

	move_and_slide()
	_update_hud_telemetry()


func _update_hud_telemetry() -> void:
	if _hud_dist_label != null:
		var dist := Vector2(global_position.x - _core_pos.x, global_position.z - _core_pos.z).length()
		_hud_dist_label.text = "CORE DIST: %.1f M" % dist
	if _hud_coords_label != null:
		var yaw_deg := fposmod(-rad_to_deg(rotation.y), 360.0)
		var cardinal := _heading_to_cardinal(yaw_deg)
		_hud_coords_label.text = "POS %.1f, %.1f | HDG %03d %s" % [global_position.x, global_position.z, int(round(yaw_deg)) % 360, cardinal]


func _heading_to_cardinal(deg: float) -> String:
	if deg >= 315.0 or deg < 45.0:
		return "N"
	if deg < 135.0:
		return "E"
	if deg < 225.0:
		return "S"
	return "W"
