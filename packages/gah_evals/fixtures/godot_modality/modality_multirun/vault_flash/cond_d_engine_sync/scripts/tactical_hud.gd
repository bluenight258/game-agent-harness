extends CanvasLayer

## 赛博金库 2D 战术 HUD 遥测更新脚本（0 裁切 / 0 重叠安全边距布局）
@onready var coords_label: Label = get_node_or_null("TopRightTelemetry/Margin/VBox/CoordsLabel")
@onready var core_link_label: Label = get_node_or_null("BottomRightStatus/Margin/CoreLinkLabel")

var _player: Node3D = null


func _ready() -> void:
	_player = get_tree().get_first_node_in_group("player") as Node3D
	_update_telemetry()


func _process(_delta: float) -> void:
	_update_telemetry()


func _update_telemetry() -> void:
	if _player == null:
		_player = get_tree().get_first_node_in_group("player") as Node3D
	if _player == null:
		return

	var pos := _player.global_position
	var yaw_deg := fposmod(-rad_to_deg(_player.rotation.y), 360.0)
	var compass := _heading_to_cardinal(yaw_deg)

	if coords_label:
		coords_label.text = "POS: %.1f, %.1f  |  HDG: %s %03d°" % [pos.x, pos.z, compass, int(round(yaw_deg)) % 360]

	if core_link_label:
		var core_pos := Vector3(0.0, 1.35, -5.0)
		var dist := pos.distance_to(core_pos)
		var signal_pct := clampf(100.0 - dist * 0.45, 88.0, 99.9)
		core_link_label.text = "CORE DIST: %.1fM  //  LINK %.1f%%" % [dist, signal_pct]


func _heading_to_cardinal(deg: float) -> String:
	if deg >= 337.5 or deg < 22.5:
		return "N"
	elif deg < 67.5:
		return "NE"
	elif deg < 112.5:
		return "E"
	elif deg < 157.5:
		return "SE"
	elif deg < 202.5:
		return "S"
	elif deg < 247.5:
		return "SW"
	elif deg < 292.5:
		return "W"
	else:
		return "NW"
