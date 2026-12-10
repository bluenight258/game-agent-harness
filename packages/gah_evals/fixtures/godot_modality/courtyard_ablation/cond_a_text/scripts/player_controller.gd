extends CharacterBody3D
## 听雨轩 · 栖云小院 第一人称漫游控制器（Godot 4.6.1）

const WALK_SPEED: float = 3.8
const SPRINT_SPEED: float = 6.0
const JUMP_VELOCITY: float = 3.6
const GRAVITY: float = 9.8
const MOUSE_SENSITIVITY: float = 0.0022
const KEY_TURN_SPEED: float = 1.65
const MAX_PITCH: float = deg_to_rad(68.0)
const MIN_PITCH: float = deg_to_rad(-55.0)
const INITIAL_LOOK_TARGET: Vector3 = Vector3(0.0, 2.35, -5.6)

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.0
var _mouse_captured: bool = false


func _ready() -> void:
	if camera != null:
		camera.current = true
		camera.look_at(INITIAL_LOOK_TARGET, Vector3.UP)
		_yaw = rotation.y
		_pitch = clampf(camera.rotation.x, MIN_PITCH, MAX_PITCH)


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed and not _mouse_captured:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
			_mouse_captured = true
	elif event is InputEventKey:
		var key := event as InputEventKey
		if key.pressed and not key.echo and key.keycode == KEY_ESCAPE:
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
			_mouse_captured = false
	elif event is InputEventMouseMotion and _mouse_captured:
		var mm := event as InputEventMouseMotion
		_yaw -= mm.relative.x * MOUSE_SENSITIVITY
		_pitch = clampf(_pitch - mm.relative.y * MOUSE_SENSITIVITY, MIN_PITCH, MAX_PITCH)
		_apply_look_angles()


func _physics_process(delta: float) -> void:
	# 支持 Q / E 键盘柔和平滑转向，无需捕获鼠标亦可自由观景
	var turn_input: float = 0.0
	if Input.is_key_pressed(KEY_Q):
		turn_input += 1.0
	if Input.is_key_pressed(KEY_E):
		turn_input -= 1.0
	if not is_zero_approx(turn_input):
		_yaw += turn_input * KEY_TURN_SPEED * delta
		_apply_look_angles()

	if not is_on_floor():
		velocity.y -= GRAVITY * delta
	elif Input.is_key_pressed(KEY_SPACE):
		velocity.y = JUMP_VELOCITY

	var move_x: float = 0.0
	var move_z: float = 0.0
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		move_z -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		move_z += 1.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		move_x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		move_x += 1.0

	var input_vec := Vector3(move_x, 0.0, move_z)
	if input_vec.length_squared() > 0.0001:
		input_vec = input_vec.normalized()
		var direction: Vector3 = (global_transform.basis * input_vec)
		direction.y = 0.0
		direction = direction.normalized()
		var speed: float = SPRINT_SPEED if Input.is_key_pressed(KEY_SHIFT) else WALK_SPEED
		velocity.x = lerpf(velocity.x, direction.x * speed, clampf(12.0 * delta, 0.0, 1.0))
		velocity.z = lerpf(velocity.z, direction.z * speed, clampf(12.0 * delta, 0.0, 1.0))
	else:
		velocity.x = lerpf(velocity.x, 0.0, clampf(14.0 * delta, 0.0, 1.0))
		velocity.z = lerpf(velocity.z, 0.0, clampf(14.0 * delta, 0.0, 1.0))

	move_and_slide()


func _apply_look_angles() -> void:
	rotation.y = _yaw
	if camera != null:
		camera.rotation.x = _pitch
		camera.rotation.y = 0.0
		camera.rotation.z = 0.0


func get_zone_name() -> String:
	var p := global_position
	if p.x >= -4.0 and p.x <= 4.0 and p.z <= -2.4 and p.z >= -8.2:
		return "听雨轩"
	if p.x <= -7.6 and p.z >= -6.6 and p.z <= 6.0:
		return "西厢抄手游廊"
	if p.x >= 4.4 and p.z <= -2.2:
		return "东小院 · 借景竹石"
	if p.x >= 4.4 and p.z > -2.2 and p.z <= 1.2:
		return "月洞门前坪"
	if p.x >= -4.8 and p.x <= 4.8 and p.z >= -1.2 and p.z <= 4.8:
		return "九曲青石桥"
	if p.z > 4.8:
		return "南坪望亭"
	return "清池畔 · 栖云小院"


func get_compass_text() -> String:
	var forward: Vector3 = -global_transform.basis.z
	var deg: float = rad_to_deg(atan2(forward.x, -forward.z))
	if deg < 0.0:
		deg += 360.0
	if deg < 22.5 or deg >= 337.5:
		return "正北 · 望听雨轩"
	if deg < 67.5:
		return "东北 · 望月洞门"
	if deg < 112.5:
		return "正东 · 东院竹石"
	if deg < 157.5:
		return "东南 · 疏竹石径"
	if deg < 202.5:
		return "正南 · 南院青石"
	if deg < 247.5:
		return "西南 · 晚照斜影"
	if deg < 292.5:
		return "正西 · 抄手游廊"
	return "西北 · 古松飞檐"
