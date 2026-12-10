extends CharacterBody3D

## 听雨轩中式古典园林漫游控制器（Godot 4.6.1）
## 支持 WASD 漫步、Shift 缓步、左键捕获鼠标环顾、ESC 释放鼠标、H 键隐显宋韵墨栏。

@export var walk_speed: float = 3.6
@export var stroll_speed: float = 1.8
@export var mouse_sensitivity: float = 0.0022
@export var gravity_strength: float = 18.0

@onready var camera: Camera3D = $Camera3D
@onready var hud_canvas: CanvasLayer = get_node_or_null("../HUD")
@onready var location_label: Label = get_node_or_null("../HUD/HUDRoot/CompassCard/Margin/VBox/LocationLabel")

var _yaw: float = 0.0
var _pitch: float = 0.0
var _mouse_captured: bool = false


func _ready() -> void:
	_yaw = rotation.y
	if camera != null:
		_pitch = camera.rotation.x
	_update_compass_text()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb: InputEventMouseButton = event
		if mb.pressed and mb.button_index == MOUSE_BUTTON_LEFT and not _mouse_captured:
			Input.set_mouse_mode(Input.MOUSE_MODE_CAPTURED)
			_mouse_captured = true
	elif event is InputEventKey:
		var ke: InputEventKey = event
		if ke.pressed and not ke.echo:
			if ke.keycode == KEY_ESCAPE and _mouse_captured:
				Input.set_mouse_mode(Input.MOUSE_MODE_VISIBLE)
				_mouse_captured = false
			elif ke.keycode == KEY_H and hud_canvas != null:
				hud_canvas.visible = not hud_canvas.visible
	elif event is InputEventMouseMotion and _mouse_captured:
		var mm: InputEventMouseMotion = event
		_yaw -= mm.relative.x * mouse_sensitivity
		_pitch = clamp(_pitch - mm.relative.y * mouse_sensitivity, deg_to_rad(-65.0), deg_to_rad(70.0))
		rotation.y = _yaw
		if camera != null:
			camera.rotation.x = _pitch
		_update_compass_text()


func _physics_process(delta: float) -> void:
	var input_dir: Vector2 = Vector2.ZERO
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		input_dir.y -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		input_dir.y += 1.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		input_dir.x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		input_dir.x += 1.0

	if input_dir.length_squared() > 0.001:
		input_dir = input_dir.normalized()

	var move_dir: Vector3 = (transform.basis * Vector3(input_dir.x, 0.0, input_dir.y)).normalized()
	var current_speed: float = stroll_speed if Input.is_key_pressed(KEY_SHIFT) else walk_speed

	if move_dir.length_squared() > 0.001:
		velocity.x = move_dir.x * current_speed
		velocity.z = move_dir.z * current_speed
	else:
		velocity.x = move_toward(velocity.x, 0.0, current_speed * 8.0 * delta)
		velocity.z = move_toward(velocity.z, 0.0, current_speed * 8.0 * delta)

	if not is_on_floor():
		velocity.y -= gravity_strength * delta
	else:
		velocity.y = 0.0

	move_and_slide()


func _update_compass_text() -> void:
	if location_label == null:
		return
	var deg: float = fposmod(rad_to_deg(-_yaw), 360.0)
	if deg < 45.0 or deg >= 315.0:
		location_label.text = "方位：正北 · 望听雨轩"
	elif deg < 135.0:
		location_label.text = "方位：正东 · 赏月洞竹影"
	elif deg < 225.0:
		location_label.text = "方位：正南 · 观南院青石"
	else:
		location_label.text = "方位：正西 · 临朱漆游廊"
