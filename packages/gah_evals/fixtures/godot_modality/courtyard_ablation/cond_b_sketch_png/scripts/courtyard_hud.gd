extends CanvasLayer

## 宋韵墨金 2D HUD（专为 1280x720 零裁切、零重叠布局设计）

@onready var zone_label: Label = $Root/TopRightPanel/Margin/VBox/ZoneValue
@onready var heading_label: Label = $Root/TopRightPanel/Margin/VBox/HeadingValue
@onready var reticle: ColorRect = $Root/CenterReticle

var _player: Node3D = null


func _ready() -> void:
	_player = get_node_or_null("../Player") as Node3D
	_update_hud()


func _process(_delta: float) -> void:
	_update_hud()


func _update_hud() -> void:
	if _player == null:
		return
	var p: Vector3 = _player.global_position
	if zone_label != null:
		zone_label.text = _resolve_zone_name(p)
	if heading_label != null and _player.has_method("get_cardinal_label"):
		heading_label.text = "朝向 · %s" % str(_player.call("get_cardinal_label"))
	if reticle != null and _player.has_method("is_mouse_captured"):
		reticle.visible = bool(_player.call("is_mouse_captured"))


func _resolve_zone_name(p: Vector3) -> String:
	if p.x >= -3.8 and p.x <= 3.8 and p.z >= -8.2 and p.z <= -3.0:
		return "听雨轩 · 主亭"
	if p.x >= -10.9 and p.x <= -6.8 and p.z >= -5.2 and p.z <= 6.4:
		return "西侧 · 抄手游廊"
	if p.x >= 4.2 and p.x <= 10.9 and p.z >= -8.9 and p.z <= -1.9:
		return "东隅 · 竹石借景园"
	if p.x >= -1.3 and p.x <= 2.2 and p.z >= -2.1 and p.z <= 3.5:
		return "碧池 · 九曲青石桥"
	if p.x >= -4.2 and p.x <= 4.2 and p.z >= -2.0 and p.z <= 3.4:
		return "翡翠荷花池畔"
	if p.x >= 4.0 and p.z >= -2.6 and p.z <= 1.2:
		return "东厢 · 圆月洞门"
	return "栖云小院 · 南庭"
