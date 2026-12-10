extends CanvasLayer
## 宋韵墨金赏景 HUD（1280x720 零裁切零重叠）

@onready var root_control: Control = $HudRoot
@onready var zone_label: Label = $HudRoot/LocationCard/LocationVBox/ZoneLabel
@onready var compass_label: Label = $HudRoot/LocationCard/LocationVBox/CompassLabel

var _player: Node3D = null


func _ready() -> void:
	var parent_node: Node = get_parent()
	if parent_node != null:
		_player = parent_node.get_node_or_null("Player") as Node3D
	_update_status()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey:
		var key_ev: InputEventKey = event
		if key_ev.pressed and not key_ev.echo and key_ev.keycode == KEY_H:
			if root_control != null:
				root_control.visible = not root_control.visible


func _process(_delta: float) -> void:
	_update_status()


func _update_status() -> void:
	if _player == null or zone_label == null or compass_label == null:
		return
	var p: Vector3 = _player.global_position
	zone_label.text = _resolve_zone_name(p)
	compass_label.text = _resolve_heading_text(_player.rotation.y)


func _resolve_zone_name(pos: Vector3) -> String:
	if pos.z <= -3.0 and absf(pos.x) <= 4.0:
		return "雅境 · 听雨轩主亭"
	if pos.x <= -6.4 and pos.z >= -5.4 and pos.z <= 6.6:
		return "雅境 · 西侧抄手游廊"
	if pos.x >= 4.0 and pos.z <= -1.9:
		return "雅境 · 东隅竹石幽院"
	if pos.x >= 4.2 and pos.z > -1.9 and pos.z <= 2.2:
		return "雅境 · 圆月洞门花墙"
	if absf(pos.x) <= 3.6 and pos.z >= -2.1 and pos.z <= 3.4:
		return "雅境 · 九曲荷池石桥"
	return "雅境 · 栖云小院南庭"


func _resolve_heading_text(yaw_rad: float) -> String:
	var deg: float = fposmod(rad_to_deg(-yaw_rad), 360.0)
	if deg < 22.5 or deg >= 337.5:
		return "朝向：正北 · 望听雨轩"
	if deg < 67.5:
		return "朝向：东北 · 望月洞竹影"
	if deg < 112.5:
		return "朝向：正东 · 望花墙漏窗"
	if deg < 157.5:
		return "朝向：东南 · 望粉墙暮云"
	if deg < 202.5:
		return "朝向：正南 · 望小院青砖"
	if deg < 247.5:
		return "朝向：西南 · 望游廊红灯"
	if deg < 292.5:
		return "朝向：正西 · 望朱漆回廊"
	return "朝向：西北 · 望古松飞檐"
