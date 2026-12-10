extends CanvasLayer
## 赛博金库 2D 战术 HUD 实时遥测刷新控制器（0 裁切 / 0 重叠）

@export var player_path: NodePath = NodePath("../Player")
@export var core_world_pos: Vector3 = Vector3(0.0, 1.35, -5.0)

@onready var _player: Node3D = get_node_or_null(player_path) as Node3D
@onready var _coord_label: Label = get_node_or_null("TopRightPanel/Margin/VBox/CoordLabel") as Label
@onready var _heading_label: Label = get_node_or_null("TopRightPanel/Margin/VBox/HeadingLabel") as Label
@onready var _alert_label: Label = get_node_or_null("TopRightPanel/Margin/VBox/AlertLabel") as Label


func _ready() -> void:
	_refresh_telemetry()


func _process(_delta: float) -> void:
	_refresh_telemetry()


func _refresh_telemetry() -> void:
	if _player == null:
		return
	var pos := _player.global_position
	var dist := Vector2(pos.x - core_world_pos.x, pos.z - core_world_pos.z).length()

	var yaw_deg := fposmod(-rad_to_deg(_player.rotation.y), 360.0)
	var cardinal := _heading_to_cardinal(yaw_deg)

	if _coord_label != null:
		_coord_label.text = "POS: X %+.1f  Z %+.1f" % [pos.x, pos.z]
	if _heading_label != null:
		_heading_label.text = "HDG: %03d° %s | CORE: %.1fM" % [int(round(yaw_deg)) % 360, cardinal, dist]
	if _alert_label != null:
		if dist < 3.6:
			_alert_label.text = "PERIMETER: CORE PROXIMITY"
		else:
			_alert_label.text = "PERIMETER: NOMINAL"


func _heading_to_cardinal(deg: float) -> String:
	var dirs := ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
	var idx := int(floor((deg + 22.5) / 45.0)) % 8
	return dirs[idx]
