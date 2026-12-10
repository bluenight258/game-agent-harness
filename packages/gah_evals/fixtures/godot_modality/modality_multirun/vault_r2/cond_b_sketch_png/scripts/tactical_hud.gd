extends CanvasLayer

@export var player_path: NodePath = NodePath("../Player")

@onready var zone_label: Label = $HUDRoot/TopRightPanel/TopRightVBox/ZoneLabel
@onready var coord_label: Label = $HUDRoot/TopRightPanel/TopRightVBox/CoordLabel
@onready var objective_text: Label = $HUDRoot/BottomRightPanel/BottomRightVBox/ObjectiveText

var _player: CharacterBody3D = null


func _ready() -> void:
	_player = get_node_or_null(player_path) as CharacterBody3D
	_refresh_telemetry()


func _process(_delta: float) -> void:
	_refresh_telemetry()


func _refresh_telemetry() -> void:
	if _player == null:
		return
	var pos: Vector3 = _player.global_position
	var zone_name: String = "SOUTH ENTRY CORRIDOR"
	var hdg: int = 0
	if _player.has_method("get_tactical_zone"):
		zone_name = str(_player.call("get_tactical_zone"))
	if _player.has_method("get_heading_degrees"):
		hdg = int(_player.call("get_heading_degrees"))
	var cardinal: String = _cardinal_from_deg(hdg)
	if zone_label != null:
		zone_label.text = "ZONE: %s" % zone_name
	if coord_label != null:
		coord_label.text = "POS: X %+.1f  Z %+.1f | HDG %03d %s" % [pos.x, pos.z, hdg, cardinal]
	if objective_text != null:
		if zone_name == "VAULT CORE ZONE":
			objective_text.text = "VAULT CORE IN VISUAL RANGE"
		else:
			objective_text.text = "INSPECT VAULT CORE PEDESTAL"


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
