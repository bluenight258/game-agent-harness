extends CanvasLayer

## 赛博金库 2D 战术 HUD 实时遥测更新脚本
## 动态刷新玩家坐标、航向角及与中央核心的距离状态

const CORE_TARGET_POS := Vector3(0.0, 1.82, -5.2)

@onready var _player: Node3D = get_node_or_null("../Player")
@onready var _coord_label: Label = get_node_or_null("HUDRoot/TelemetryPanel/Margin/VBox/CoordLabel")
@onready var _heading_label: Label = get_node_or_null("HUDRoot/TelemetryPanel/Margin/VBox/HeadingLabel")
@onready var _obj_hint: Label = get_node_or_null("HUDRoot/ObjectivePanel/Margin/VBox/ObjHint")


func _ready() -> void:
	_update_telemetry()


func _process(_delta: float) -> void:
	_update_telemetry()


func _update_telemetry() -> void:
	if _player == null:
		return

	var pos := _player.global_position
	if _coord_label:
		_coord_label.text = "POS  X %+05.1f   Y %04.1f   Z %+05.1f" % [pos.x, pos.y, pos.z]

	var forward := -_player.global_transform.basis.z
	var heading_rad := atan2(forward.x, -forward.z)
	var heading_deg := fposmod(rad_to_deg(heading_rad), 360.0)
	var cardinal := _to_cardinal(heading_deg)
	var dist_to_core := Vector2(pos.x - CORE_TARGET_POS.x, pos.z - CORE_TARGET_POS.z).length()

	if _heading_label:
		_heading_label.text = "HDG  %03d DEG %s  |  CORE %04.1fM" % [int(round(heading_deg)) % 360, cardinal, dist_to_core]

	if _obj_hint:
		if dist_to_core <= 2.8:
			_obj_hint.text = "STATUS: AT VAULT CORE  [READY]"
		elif pos.z <= 0.0:
			_obj_hint.text = "STATUS: INNER DEFENSE ZONE"
		elif pos.z > 7.2:
			_obj_hint.text = "STATUS: SOUTH AIRLOCK VESTIBULE"
		else:
			_obj_hint.text = "APPROACH NORTH DAIS  [CLEAR LINE]"


func _to_cardinal(deg: float) -> String:
	var dirs := ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
	var idx := int(floor((deg + 22.5) / 45.0)) % 8
	return dirs[idx]
