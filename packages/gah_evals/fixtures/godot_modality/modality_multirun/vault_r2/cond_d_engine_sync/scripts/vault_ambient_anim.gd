extends Node3D

## 赛博金库核心动态氛围与 2D 战术 HUD 遥测更新脚本（Godot 4.6 GDScript 2.0）
## 仅对非锁定视觉装饰子件与 HUD 文本做平滑动态更新，绝不改动任何锁定结构节点。

@onready var player: CharacterBody3D = get_node_or_null("Player")
@onready var core_crystal: MeshInstance3D = get_node_or_null("DecorDetails/VaultCoreAssembly/CoreCrystal")
@onready var core_ring_outer: MeshInstance3D = get_node_or_null("DecorDetails/VaultCoreAssembly/CoreRingOuter")
@onready var core_ring_inner: MeshInstance3D = get_node_or_null("DecorDetails/VaultCoreAssembly/CoreRingInner")
@onready var beacon_head_sw: MeshInstance3D = get_node_or_null("Props/Prop_SecurityBeacon_SW/BeaconHead")
@onready var beacon_head_se: MeshInstance3D = get_node_or_null("Props/Prop_SecurityBeacon_SE/BeaconHead")

@onready var dist_label: Label = get_node_or_null("TacticalHUD/HUDRoot/TopRightPanel/Margin/VBox/DistLabel")
@onready var bearing_label: Label = get_node_or_null("TacticalHUD/HUDRoot/TopRightPanel/Margin/VBox/BearingLabel")
@onready var compass_label: Label = get_node_or_null("TacticalHUD/HUDRoot/TopCenterCompass/Margin/CompassLabel")

const CORE_WORLD_POS := Vector3(0.0, 1.35, -5.0)

var _elapsed: float = 0.0
var _crystal_base_y: float = 0.58


func _ready() -> void:
	if core_crystal != null:
		_crystal_base_y = core_crystal.position.y
	_update_hud()


func _process(delta: float) -> void:
	_elapsed += delta

	if core_crystal != null:
		core_crystal.rotate_y(delta * 0.72)
		core_crystal.position.y = _crystal_base_y + sin(_elapsed * 1.8) * 0.055

	if core_ring_outer != null:
		core_ring_outer.rotate_y(-delta * 0.45)
		core_ring_outer.rotate_x(delta * 0.22)

	if core_ring_inner != null:
		core_ring_inner.rotate_y(delta * 0.85)
		core_ring_inner.rotate_z(-delta * 0.35)

	if beacon_head_sw != null:
		beacon_head_sw.rotate_y(delta * 1.4)
	if beacon_head_se != null:
		beacon_head_se.rotate_y(-delta * 1.4)

	_update_hud()


func _update_hud() -> void:
	if player == null:
		return

	var dist := Vector2(player.global_position.x - CORE_WORLD_POS.x, player.global_position.z - CORE_WORLD_POS.z).length()
	var yaw_deg := fposmod(-rad_to_deg(player.rotation.y), 360.0)
	var cardinal := _get_cardinal(yaw_deg)

	if dist_label != null:
		dist_label.text = "CORE DIST: %4.1f m" % dist
	if bearing_label != null:
		bearing_label.text = "HDG: %03d° %s  |  GRID OK" % [int(round(yaw_deg)) % 360, cardinal]
	if compass_label != null:
		compass_label.text = "[ W ]  ---  %s %03d°  ---  [ E ]" % [cardinal, int(round(yaw_deg)) % 360]


func _get_cardinal(deg: float) -> String:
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
