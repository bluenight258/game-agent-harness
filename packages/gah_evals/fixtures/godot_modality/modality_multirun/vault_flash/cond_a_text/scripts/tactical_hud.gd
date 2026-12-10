extends CanvasLayer
## 赛博金库 2D 战术 HUD 实时遥测更新脚本

@export var player_path: NodePath
@export var core_path: NodePath

@onready var telemetry_label: Label = $TopRightPanel/MarginContainer/VBoxContainer/TelemetryLabel
@onready var status_label: Label = $TopLeftPanel/MarginContainer/VBoxContainer/StatusLabel
@onready var integrity_bar: ProgressBar = $BottomRightPanel/MarginContainer/VBoxContainer/IntegrityBar

var _player: Node3D
var _core: Node3D
var _scan_cooldown: float = 0.0


func _ready() -> void:
	if not player_path.is_empty():
		_player = get_node_or_null(player_path) as Node3D
	if not core_path.is_empty():
		_core = get_node_or_null(core_path) as Node3D
	if integrity_bar:
		integrity_bar.value = 100.0
	_update_telemetry()


func _process(delta: float) -> void:
	if _scan_cooldown > 0.0:
		_scan_cooldown = maxf(0.0, _scan_cooldown - delta)
		if _scan_cooldown == 0.0 and status_label:
			status_label.text = "SECURITY: ARMED  |  CORE: ONLINE"

	if Input.is_physical_key_pressed(KEY_E) and _scan_cooldown <= 0.0:
		_scan_cooldown = 1.5
		if status_label:
			status_label.text = "SECURITY: SCANNING  |  CORE: SYNC"
		if _core and _core.has_method("trigger_scan_pulse"):
			_core.call("trigger_scan_pulse")

	_update_telemetry()


func _update_telemetry() -> void:
	if not telemetry_label or not _player:
		return

	var pos: Vector3 = _player.global_position
	var yaw_deg: float = fposmod(-rad_to_deg(_player.rotation.y), 360.0)
	var dist_text: String = "--"
	if _core:
		var dist: float = pos.distance_to(_core.global_position)
		dist_text = "%.1fm" % dist

	telemetry_label.text = "HDG %03d° | CORE %s\nPOS (%.1f, %.1f, %.1f)" % [
		int(round(yaw_deg)) % 360,
		dist_text,
		pos.x,
		pos.y,
		pos.z
	]
