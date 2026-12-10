extends CanvasLayer

## 赛博金库 2D 战术 HUD 实时遥测刷新脚本（零裁切 / 零重叠四角布局）

const VAULT_CORE_POS := Vector3(0.0, 0.6, -5.0)

var _player: Node3D = null
var _status_label: Label = null
var _heading_label: Label = null
var _coords_label: Label = null


func _ready() -> void:
	_player = get_node_or_null("../Player") as Node3D
	_status_label = get_node_or_null("HUDRoot/TopLeftPanel/Margin/VBox/StatusLine") as Label
	_heading_label = get_node_or_null("HUDRoot/TopRightPanel/Margin/VBox/HeadingLabel") as Label
	_coords_label = get_node_or_null("HUDRoot/TopRightPanel/Margin/VBox/CoordsLabel") as Label
	_update_telemetry()


func _process(_delta: float) -> void:
	_update_telemetry()


func _update_telemetry() -> void:
	if _player == null:
		return

	var pos := _player.global_position
	var zone_name := "ENTRY BAY"
	if pos.z <= -3.0:
		zone_name = "VAULT ZONE"
	elif pos.z <= 3.6 and pos.z >= -0.8:
		zone_name = "CROSSFIRE ZONE"

	if _status_label != null:
		_status_label.text = "CLEARANCE: OMEGA  |  ZONE: %s" % zone_name

	# 计算相对正北(-Z)的罗盘方位角 (0°=N, 90°=E, 180°=S, 270°=W)
	var fwd := -_player.global_transform.basis.z
	var angle_rad := atan2(fwd.x, -fwd.z)
	var heading_deg := int(round(fposmod(rad_to_deg(angle_rad), 360.0))) % 360
	var cardinal := _cardinal_label(heading_deg)
	var core_dist := Vector2(pos.x - VAULT_CORE_POS.x, pos.z - VAULT_CORE_POS.z).length()

	if _heading_label != null:
		_heading_label.text = "HDG: %03d° %s  |  CORE: %.1fm" % [heading_deg, cardinal, core_dist]

	if _coords_label != null:
		_coords_label.text = "POS: X %+.1f  Z %+.1f" % [pos.x, pos.z]


func _cardinal_label(deg: int) -> String:
	if deg >= 338 or deg < 23:
		return "N"
	if deg < 68:
		return "NE"
	if deg < 113:
		return "E"
	if deg < 158:
		return "SE"
	if deg < 203:
		return "S"
	if deg < 248:
		return "SW"
	if deg < 293:
		return "W"
	return "NW"
