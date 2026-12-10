extends CanvasLayer

## 赛博金库 2D 战术 HUD 控制器
## 实时更新玩家与金库核心的距离、朝向方位角与防卫态提示，保证 0 裁切、0 重叠。

@export var player_path: NodePath = NodePath("../Player")
@export var core_path: NodePath = NodePath("../VaultDais/VaultCorePedestal")

@onready var telemetry_label: Label = $HUDRoot/Panel_SectorStatus/Margin/VBox/Label_Telemetry
@onready var objective_label: Label = $HUDRoot/Panel_Objective/Margin/VBox/Label_ObjDetail
@onready var rig_bar: ProgressBar = $HUDRoot/Panel_Vitals/Margin/VBox/Bar_Rig
@onready var shield_bar: ProgressBar = $HUDRoot/Panel_Vitals/Margin/VBox/Bar_Shield

var _player: Node3D = null
var _core: Node3D = null
var _elapsed: float = 0.0


func _ready() -> void:
	_player = get_node_or_null(player_path) as Node3D
	_core = get_node_or_null(core_path) as Node3D
	_refresh_hud()


func _process(delta: float) -> void:
	_elapsed += delta
	_refresh_hud()


func _refresh_hud() -> void:
	if _player == null or _core == null:
		return

	var dist: float = _player.global_position.distance_to(_core.global_position)
	var heading_deg: float = 0.0
	if _player.has_method("get_heading_degrees"):
		heading_deg = float(_player.call("get_heading_degrees"))
	else:
		heading_deg = fposmod(-rad_to_deg(_player.rotation.y), 360.0)

	var cardinal: String = _heading_to_cardinal(heading_deg)
	if telemetry_label != null:
		telemetry_label.text = "CORE DIST: %4.1fM  |  HDG: %03d %s" % [dist, int(round(heading_deg)) % 360, cardinal]

	if objective_label != null:
		if dist <= 3.2:
			objective_label.text = "OBJ: CORE RANGE REACHED"
		else:
			objective_label.text = "OBJ: APPROACH CENTRAL CORE"

	if rig_bar != null:
		rig_bar.value = 100.0
	if shield_bar != null:
		shield_bar.value = 96.0 + 4.0 * sin(_elapsed * 1.4)


func _heading_to_cardinal(deg: float) -> String:
	var d: float = fposmod(deg, 360.0)
	if d < 22.5 or d >= 337.5:
		return "N"
	if d < 67.5:
		return "NE"
	if d < 112.5:
		return "E"
	if d < 157.5:
		return "SE"
	if d < 202.5:
		return "S"
	if d < 247.5:
		return "SW"
	if d < 292.5:
		return "W"
	return "NW"
