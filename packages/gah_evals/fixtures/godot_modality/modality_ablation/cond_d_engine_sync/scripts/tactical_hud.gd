extends CanvasLayer
## 轻量战术 HUD 遥测更新脚本（1280x720 零裁切零重叠，兼容 Headless）

var _telemetry_label: Label = null
var _status_label: Label = null
var _player: Node3D = null


func _ready() -> void:
	_telemetry_label = get_node_or_null("TopStatusBar/TopMargin/TopRow/TelemetryLabel") as Label
	_status_label = get_node_or_null("TopStatusBar/TopMargin/TopRow/StatusLabel") as Label
	_player = get_tree().get_first_node_in_group("player") as Node3D
	_refresh_telemetry()


func _process(_delta: float) -> void:
	if DisplayServer.get_name() == "headless" or OS.has_feature("headless"):
		return
	_refresh_telemetry()


func _refresh_telemetry() -> void:
	if _player == null or not is_instance_valid(_player):
		_player = get_tree().get_first_node_in_group("player") as Node3D
	if _player == null:
		return

	var pos: Vector3 = _player.global_position
	if _telemetry_label != null:
		_telemetry_label.text = "POS %.1f, %.1f" % [pos.x, pos.z]
	if _status_label != null:
		var in_vault_zone: bool = pos.z < -2.6 and absf(pos.x) < 3.4
		_status_label.text = "CORE: PROXIMITY" if in_vault_zone else "CORE: SECURED"
