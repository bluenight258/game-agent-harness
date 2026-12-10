extends CharacterBody3D
## 听雨轩漫步控制器：支持 WASD 移动、Shift 疾行与鼠标环顾，保留初始北向视角。

@export var walk_speed: float = 3.8
@export var sprint_speed: float = 6.2
@export var mouse_sensitivity: float = 0.0022
@export var gravity: float = 18.0

@onready var camera: Camera3D = $Camera3D
@onready var zone_label: Label = get_node_or_null("../CourtyardHUD/Root/TopRightPanel/Margin/VBox/ZoneTitle")

var _yaw: float = 0.0
var _pitch: float = 0.0
var _mouse_captured: bool = false


func _ready() -> void:
	_yaw = rotation.y
	if camera:
		_pitch = camera.rotation.x
	floor_snap_length = 0.25


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton and event.pressed and event.button_index == MOUSE_BUTTON_LEFT:
		if not _mouse_captured:
			Input.mouse_mode = Input.MOUSE_MODE_CAPTURED
			_mouse_captured = true
	elif event.is_action_pressed("ui_cancel"):
		if _mouse_captured:
			Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
			_mouse_captured = false
	elif event is InputEventMouseMotion and _mouse_captured:
		_yaw -= event.relative.x * mouse_sensitivity
		_pitch = clampf(_pitch - event.relative.y * mouse_sensitivity, -1.15, 1.15)
		rotation.y = _yaw
		if camera:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	if not is_on_floor():
		velocity.y -= gravity * delta
	else:
		velocity.y = 0.0

	var input_dir := Input.get_vector("ui_left", "ui_right", "ui_up", "ui_down")
	if input_dir == Vector2.ZERO:
		var raw_x := (1.0 if Input.is_key_pressed(KEY_D) else 0.0) - (1.0 if Input.is_key_pressed(KEY_A) else 0.0)
		var raw_z := (1.0 if Input.is_key_pressed(KEY_S) else 0.0) - (1.0 if Input.is_key_pressed(KEY_W) else 0.0)
		input_dir = Vector2(raw_x, raw_z).normalized()

	var speed := sprint_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed
	var direction := (transform.basis * Vector3(input_dir.x, 0.0, input_dir.y)).normalized()

	if direction != Vector3.ZERO:
		velocity.x = direction.x * speed
		velocity.z = direction.z * speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, speed * 8.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, speed * 8.0 * delta)

	move_and_slide()
	_update_zone_hud()


func _update_zone_hud() -> void:
	if not zone_label:
		return
	var p := global_position
	var place := "南庭青石坪"
	if p.z < -2.8 and absf(p.x) < 4.2:
		place = "听雨轩重檐亭"
	elif p.x < -6.8 and p.z > -5.5 and p.z < 6.5:
		place = "西侧朱漆游廊"
	elif p.x > 7.4:
		place = "东园竹石借景"
	elif p.z >= -2.2 and p.z <= 3.4 and absf(p.x) < 3.0:
		place = "翡翠荷池九曲桥"
	zone_label.text = "方位：%s  ·  雅境漫步" % place
