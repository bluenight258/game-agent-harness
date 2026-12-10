extends CharacterBody3D
## 栖云小院第一人称游园漫步控制器（Godot 4.6.1）
## 保持出生点 (0.0, 0.08, 7.25) 与相机 (0.0, 1.65, 0.0) 朝向听雨轩 (0.0, 2.35, -5.6)

@export var walk_speed: float = 3.6
@export var brisk_speed: float = 5.8
@export var jump_velocity: float = 3.8
@export var mouse_sensitivity: float = 0.0024
@export var keyboard_turn_speed: float = 1.6

const SPAWN_POS := Vector3(0.0, 0.08, 7.25)
const INITIAL_LOOK_TARGET := Vector3(0.0, 2.35, -5.6)

var _yaw: float = 0.0
var _pitch: float = 0.04821
var _gravity: float = ProjectSettings.get_setting("physics/3d/default_gravity", 9.8)

@onready var _camera: Camera3D = $Camera3D

# 5 处庭院胜景快速视角（按 1-5 切换，按 R 回到初始正门视角）
const VIEWPOINTS := {
	KEY_1: {"pos": Vector3(0.0, 0.08, 7.25), "target": Vector3(0.0, 2.35, -5.6)},
	KEY_2: {"pos": Vector3(-0.35, 0.22, 2.55), "target": Vector3(0.2, 2.1, -5.6)},
	KEY_3: {"pos": Vector3(0.0, 0.72, -4.65), "target": Vector3(0.0, 1.8, 2.5)},
	KEY_4: {"pos": Vector3(-8.2, 0.32, 2.6), "target": Vector3(2.5, 2.0, -3.5)},
	KEY_5: {"pos": Vector3(6.6, 0.08, 1.6), "target": Vector3(7.45, 1.75, -5.2)},
}


func _ready() -> void:
	floor_snap_length = 0.35
	floor_max_angle = deg_to_rad(48.0)
	_apply_viewpoint(SPAWN_POS, INITIAL_LOOK_TARGET)
	if _camera:
		_camera.fov = 62.0
		_camera.current = true


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT:
		if Input.mouse_mode != Input.MOUSE_MODE_CAPTURED:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
	elif event is InputEventKey and event.pressed and not event.echo:
		if event.keycode == KEY_ESCAPE:
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
		elif event.keycode == KEY_R:
			_apply_viewpoint(SPAWN_POS, INITIAL_LOOK_TARGET)
		elif VIEWPOINTS.has(event.keycode):
			var vp: Dictionary = VIEWPOINTS[event.keycode]
			_apply_viewpoint(vp["pos"], vp["target"])
	elif event is InputEventMouseMotion and Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		_yaw -= event.relative.x * mouse_sensitivity
		_pitch = clamp(_pitch - event.relative.y * mouse_sensitivity, deg_to_rad(-65.0), deg_to_rad(65.0))
		rotation.y = _yaw
		if _camera:
			_camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	# 键盘 Q / E 平滑转向，便于无鼠标游览
	var turn_input := 0.0
	if Input.is_key_pressed(KEY_Q):
		turn_input += 1.0
	if Input.is_key_pressed(KEY_E):
		turn_input -= 1.0
	if turn_input != 0.0:
		_yaw += turn_input * keyboard_turn_speed * delta
		rotation.y = _yaw

	if not is_on_floor():
		velocity.y -= _gravity * delta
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

	var move_speed := brisk_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed
	var direction := (transform.basis * Vector3(input_vec.x, 0.0, input_vec.y))
	direction.y = 0.0
	if direction.length_squared() > 0.0001:
		direction = direction.normalized()
		velocity.x = direction.x * move_speed
		velocity.z = direction.z * move_speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, move_speed * 8.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, move_speed * 8.0 * delta)

	move_and_slide()

	# 防止越出庭院围墙边界
	global_position.x = clamp(global_position.x, -10.35, 10.35)
	global_position.z = clamp(global_position.z, -8.35, 8.35)
	if global_position.y < -0.25:
		_apply_viewpoint(SPAWN_POS, INITIAL_LOOK_TARGET)


func _apply_viewpoint(pos: Vector3, target: Vector3) -> void:
	global_position = pos
	velocity = Vector3.ZERO
	var eye_pos := pos + Vector3(0.0, 1.65, 0.0)
	var to_target := target - eye_pos
	var horiz_dist := Vector2(to_target.x, to_target.z).length()
	_yaw = atan2(-to_target.x, -to_target.z)
	_pitch = clamp(atan2(to_target.y, max(horiz_dist, 0.001)), deg_to_rad(-65.0), deg_to_rad(65.0))
	rotation = Vector3(0.0, _yaw, 0.0)
	if _camera:
		_camera.position = Vector3(0.0, 1.65, 0.0)
		_camera.rotation = Vector3(_pitch, 0.0, 0.0)


func get_courtyard_zone() -> String:
	var p := global_position
	if p.x >= -3.8 and p.x <= 3.8 and p.z <= -2.4 and p.z >= -8.3:
		return "听雨轩主亭"
	if p.x <= -6.8 and p.z >= -5.3 and p.z <= 6.5:
		return "西侧抄手游廊"
	if p.x >= 4.2 and p.z <= -1.8:
		return "竹林太湖石借景区"
	if p.x >= -1.4 and p.x <= 2.3 and p.z >= -2.1 and p.z <= 3.5:
		return "九曲青石桥"
	if p.x >= 4.2 and p.z > -1.8 and p.z <= 1.2:
		return "圆月洞门前"
	return "正门青石庭院"
