extends CharacterBody3D
## 栖云小院第一人称漫游控制器（Godot 4.6.1 Forward+）
## 支持 WASD/方向键漫游、Shift 疾行、鼠标环顾、台阶平滑登阶与 R 键复位。

@export var walk_speed: float = 4.2
@export var sprint_speed: float = 6.8
@export var jump_velocity: float = 4.4
@export var mouse_sensitivity: float = 0.0024
@export var min_pitch_deg: float = -68.0
@export var max_pitch_deg: float = 72.0

@onready var camera: Camera3D = $Camera3D

var _spawn_position: Vector3 = Vector3(0.0, 0.08, 7.25)
var _spawn_yaw: float = 0.0
var _spawn_pitch: float = 0.0482
var _gravity: float = 9.8
var _mouse_captured: bool = false


func _ready() -> void:
	_spawn_position = global_position
	_spawn_yaw = rotation.y
	if camera != null:
		_spawn_pitch = camera.rotation.x
		camera.current = true
	_gravity = float(ProjectSettings.get_setting("physics/3d/default_gravity", 9.8))
	floor_max_angle = deg_to_rad(52.0)
	floor_snap_length = 0.28


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.pressed and mb.button_index == MOUSE_BUTTON_LEFT:
			_set_mouse_captured(true)
	elif event is InputEventMouseMotion and _mouse_captured:
		var mm := event as InputEventMouseMotion
		rotate_y(-mm.relative.x * mouse_sensitivity)
		if camera != null:
			var next_pitch := clampf(
				camera.rotation.x - mm.relative.y * mouse_sensitivity,
				deg_to_rad(min_pitch_deg),
				deg_to_rad(max_pitch_deg)
			)
			camera.rotation.x = next_pitch
	elif event is InputEventKey:
		var ke := event as InputEventKey
		if ke.pressed and not ke.echo:
			if ke.keycode == KEY_ESCAPE:
				_set_mouse_captured(false)
			elif ke.keycode == KEY_R:
				reset_to_spawn()


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= _gravity * delta
	elif Input.is_physical_key_pressed(KEY_SPACE):
		velocity.y = jump_velocity

	var input_x := 0.0
	var input_z := 0.0
	if Input.is_physical_key_pressed(KEY_D) or Input.is_physical_key_pressed(KEY_RIGHT):
		input_x += 1.0
	if Input.is_physical_key_pressed(KEY_A) or Input.is_physical_key_pressed(KEY_LEFT):
		input_x -= 1.0
	if Input.is_physical_key_pressed(KEY_S) or Input.is_physical_key_pressed(KEY_DOWN):
		input_z += 1.0
	if Input.is_physical_key_pressed(KEY_W) or Input.is_physical_key_pressed(KEY_UP):
		input_z -= 1.0

	var input_dir := Vector2(input_x, input_z)
	if input_dir.length_squared() > 1.0:
		input_dir = input_dir.normalized()

	var move_speed := sprint_speed if Input.is_physical_key_pressed(KEY_SHIFT) else walk_speed
	var direction := (transform.basis * Vector3(input_dir.x, 0.0, input_dir.y)).normalized()
	if direction.length_squared() > 0.0001:
		velocity.x = direction.x * move_speed
		velocity.z = direction.z * move_speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, move_speed * 10.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, move_speed * 10.0 * delta)

	move_and_slide()


func reset_to_spawn() -> void:
	global_position = _spawn_position
	rotation = Vector3(0.0, _spawn_yaw, 0.0)
	velocity = Vector3.ZERO
	if camera != null:
		camera.rotation = Vector3(_spawn_pitch, 0.0, 0.0)


func get_zone_label() -> String:
	var p := global_position
	if p.x >= -3.8 and p.x <= 3.8 and p.z >= -8.2 and p.z <= -3.0:
		return "听雨轩 · 主亭"
	if p.x <= -6.8 and p.z >= -5.2 and p.z <= 6.4:
		return "西侧抄手游廊"
	if p.x >= 4.2 and p.z <= -1.9:
		return "竹林太湖石借景园"
	if p.x >= 4.0 and p.z >= -2.3 and p.z <= -0.8:
		return "东侧圆月洞门"
	if p.x >= -4.1 and p.x <= 4.1 and p.z >= -2.1 and p.z <= 3.5:
		return "九曲青石桥 · 荷花池"
	return "南庭青石径"


func get_compass_text() -> String:
	var forward := -global_transform.basis.z
	var angle_deg := rad_to_deg(atan2(forward.x, -forward.z))
	if angle_deg < 0.0:
		angle_deg += 360.0
	if angle_deg >= 337.5 or angle_deg < 22.5:
		return "正北 · 听雨轩"
	if angle_deg < 67.5:
		return "东北 · 月洞门竹园"
	if angle_deg < 112.5:
		return "正东 · 粉墙花窗"
	if angle_deg < 157.5:
		return "东南 · 青石前庭"
	if angle_deg < 202.5:
		return "正南 · 栖云宅门"
	if angle_deg < 247.5:
		return "西南 · 游廊南端"
	if angle_deg < 292.5:
		return "正西 · 抄手游廊"
	return "西北 · 古松黛瓦"


func _set_mouse_captured(captured: bool) -> void:
	_mouse_captured = captured
	Input.mouse_mode = Input.MOUSE_MODE_CAPTURED if captured else Input.MOUSE_MODE_VISIBLE
