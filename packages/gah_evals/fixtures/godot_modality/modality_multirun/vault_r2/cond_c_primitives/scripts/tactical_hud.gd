extends CanvasLayer

## 赛博金库 2D 战术遥测 HUD 更新脚本（0 裁切 / 0 重叠）
@export var player_path: NodePath = NodePath("../Player")
@export var core_target: Vector3 = Vector3(0.0, 1.35, -5.0)

var _player: Node3D
var _coords_label: Label
var _core_dist_label: Label


func _ready() -> void:
	_player = get_node_or_null(player_path) as Node3D
	_coords_label = get_node_or_null("HUDRoot/TopLeftPanel/Margin/VBox/CoordsLabel") as Label
	_core_dist_label = get_node_or_null("HUDRoot/TopRightPanel/Margin/VBox/CoreDistLabel") as Label
	_refresh_telemetry()


func _process(_delta: float) -> void:
	_refresh_telemetry()


func _refresh_telemetry() -> void:
	if _player == null:
		return
	var p: Vector3 = _player.global_position
	var yaw_deg: float = fposmod(-rad_to_deg(_player.rotation.y), 360.0)
	var cardinal: String = _heading_cardinal(yaw_deg)
	if _coords_label != null:
		_coords_label.text = "POS: %4.1f, %3.1f, %4.1f | HDG: %03d %s" % [p.x, p.y, p.z, int(round(yaw_deg)) % 360, cardinal]
	if _core_dist_label != null:
		var dist: float = Vector2(p.x - core_target.x, p.z - core_target.z).length()
		_core_dist_label.text = "CORE RANGE: %4.1f M [LOCKED]" % dist


func _heading_cardinal(deg: float) -> String:
	if deg >= 315.0 or deg < 45.0:
		return "N"
	elif deg < 135.0:
		return "E"
	elif deg < 225.0:
		return "S"
	return "W"
