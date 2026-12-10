extends CanvasLayer

## 轻量赛博金库战术 HUD：动态刷新当前所处战术分区与朝向，1280x720 下零裁切零重叠

const ZONE_PATH: NodePath = NodePath("HUDRoot/TopStatusPanel/TopMargin/TopHBox/ZoneValueLabel")
const HEADING_PATH: NodePath = NodePath("HUDRoot/TopStatusPanel/TopMargin/TopHBox/HeadingValueLabel")

var _zone_label: Label = null
var _heading_label: Label = null
var _player: Node3D = null


func _ready() -> void:
	_zone_label = get_node_or_null(ZONE_PATH) as Label
	_heading_label = get_node_or_null(HEADING_PATH) as Label
	_resolve_player()
	_refresh_status()


func _process(_delta: float) -> void:
	if _player == null or not is_instance_valid(_player):
		_resolve_player()
	_refresh_status()


func _resolve_player() -> void:
	var players: Array[Node] = get_tree().get_nodes_in_group("player")
	if players.size() > 0 and players[0] is Node3D:
		_player = players[0] as Node3D


func _refresh_status() -> void:
	if _zone_label == null or _heading_label == null:
		return
	if _player == null:
		_zone_label.text = "ZONE: SOUTH ENTRY"
		_heading_label.text = "HDG 000 N"
		return

	var pos: Vector3 = _player.global_position
	if pos.z <= -2.6:
		_zone_label.text = "ZONE: VAULT DAIS"
	elif pos.z <= 3.2:
		_zone_label.text = "ZONE: COVER ATRIUM"
	else:
		_zone_label.text = "ZONE: SOUTH ENTRY"

	# 玩家初始面向 -Z（正北 = 000°）
	var yaw_deg: float = fposmod(-rad_to_deg(_player.rotation.y), 360.0)
	var heading_int: int = int(roundf(yaw_deg)) % 360
	var cardinal: String = _cardinal_from_deg(heading_int)
	_heading_label.text = "HDG %03d %s" % [heading_int, cardinal]


func _cardinal_from_deg(deg: int) -> String:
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
