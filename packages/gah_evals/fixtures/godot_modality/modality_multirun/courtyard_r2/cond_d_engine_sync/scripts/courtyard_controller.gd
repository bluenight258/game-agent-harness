extends CharacterBody3D

@export var move_speed: float = 4.2
@export var mouse_sensitivity: float = 0.0024
@export var gravity: float = 16.0

@onready var camera: Camera3D = $Camera3D

var _yaw: float = 0.0
var _pitch: float = 0.0
var _time: float = 0.0
var _mouse_captured: bool = false
var _lantern_lights: Array[OmniLight3D] = []
var _lantern_base_energies: Array[float] = []
var _location_label: Label = null


func _ready() -> void:
	_yaw = rotation.y
	if camera != null:
		_pitch = camera.rotation.x

	var root_node := get_parent()
	if root_node != null:
		var lights_root := root_node.get_node_or_null("Lighting")
		if lights_root != null:
			for child in lights_root.get_children():
				if child is OmniLight3D and child.name.begins_with("Lantern_"):
					_lantern_lights.append(child)
					_lantern_base_energies.append(child.light_energy)

		var hud_label := root_node.get_node_or_null(
			"CourtyardHUD/HUDRoot/AtmosphereCard/Margin/VBox/LocationLabel"
		)
		if hud_label is Label:
			_location_label = hud_label

	_update_location_label()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		if event.button_index == MOUSE_BUTTON_RIGHT and event.pressed:
			_mouse_captured = not _mouse_captured
			Input.mouse_mode = (
				Input.MOUSE_MODE_CAPTURED if _mouse_captured else Input.MOUSE_MODE_VISIBLE
			)
	elif event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE:
		_mouse_captured = false
		Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
	elif event is InputEventMouseMotion and _mouse_captured:
		_yaw -= event.relative.x * mouse_sensitivity
		_pitch = clamp(_pitch - event.relative.y * mouse_sensitivity, -1.15, 1.15)
		rotation.y = _yaw
		if camera != null:
			camera.rotation.x = _pitch


func _physics_process(delta: float) -> void:
	var input_vec := Vector2.ZERO
	if Input.is_key_pressed(KEY_W) or Input.is_key_pressed(KEY_UP):
		input_vec.y -= 1.0
	if Input.is_key_pressed(KEY_S) or Input.is_key_pressed(KEY_DOWN):
		input_vec.y += 1.0
	if Input.is_key_pressed(KEY_A) or Input.is_key_pressed(KEY_LEFT):
		input_vec.x -= 1.0
	if Input.is_key_pressed(KEY_D) or Input.is_key_pressed(KEY_RIGHT):
		input_vec.x += 1.0

	var move_dir := Vector3.ZERO
	if input_vec.length_squared() > 0.0001:
		input_vec = input_vec.normalized()
		move_dir = (transform.basis * Vector3(input_vec.x, 0.0, input_vec.y)).normalized()

	velocity.x = move_dir.x * move_speed
	velocity.z = move_dir.z * move_speed

	if not is_on_floor():
		velocity.y -= gravity * delta
	else:
		velocity.y = 0.0

	move_and_slide()
	_update_location_label()


func _process(delta: float) -> void:
	_time += delta
	for i in range(_lantern_lights.size()):
		var light := _lantern_lights[i]
		var base_e := _lantern_base_energies[i]
		var phase := float(i) * 1.37
		light.light_energy = base_e * (1.0 + 0.045 * sin(_time * 2.1 + phase))


func _update_location_label() -> void:
	if _location_label == null:
		return
	var p := global_position
	var zone := "当前：南庭青石坪（面向听雨轩）"
	if p.z < -3.0 and absf(p.x) < 4.0:
		zone = "当前：听雨轩（重檐水榭）"
	elif p.x < -6.8 and p.z > -5.5 and p.z < 6.6:
		zone = "当前：西侧抄手游廊"
	elif p.x > 4.2 and p.z < -2.1:
		zone = "当前：东园翠竹太湖石小院"
	elif p.x > 4.2 and p.z >= -2.1 and p.z < 0.8:
		zone = "当前：圆月洞门花墙前"
	elif absf(p.x) < 3.5 and p.z >= -2.1 and p.z <= 3.3:
		zone = "当前：九曲青石桥（翡翠荷池）"
	_location_label.text = zone
