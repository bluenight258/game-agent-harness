extends CanvasLayer
## 宋韵墨金 2D 赏景 HUD 控制器（1280x720 零裁切零重叠）

@export var player_path: NodePath = NodePath("../Player")

@onready var hud_root: Control = $HUDRoot
@onready var zone_label: Label = $HUDRoot/TopRightPanel/Margin/VBox/ZoneValue
@onready var facing_label: Label = $HUDRoot/TopRightPanel/Margin/VBox/FacingValue

var _player: Node3D = null


func _ready() -> void:
	_player = get_node_or_null(player_path) as Node3D
	_refresh_location_display()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey:
		var key_ev: InputEventKey = event
		if key_ev.pressed and not key_ev.echo and key_ev.keycode == KEY_H:
			if hud_root != null:
				hud_root.visible = not hud_root.visible


func _process(_delta: float) -> void:
	_refresh_location_display()


func _refresh_location_display() -> void:
	if _player == null or zone_label == null or facing_label == null:
		return
	var p: Vector3 = _player.global_position
	var zone_name: String = _resolve_zone_name(p)
	var compass: String = _resolve_compass(-_player.global_transform.basis.z)
	zone_label.text = zone_name
	facing_label.text = "方位：%s" % compass


func _resolve_zone_name(p: Vector3) -> String:
	if p.z < -2.6 and absf(p.x) <= 4.0:
		return "听雨轩 · 主亭台基"
	if p.x > 4.2 and p.z < -1.8:
		return "月洞竹石 · 借景雅园"
	if p.x < -6.6 and p.z >= -5.4 and p.z <= 6.5:
		return "西厢 · 抄手游廊"
	if absf(p.x) <= 4.1 and p.z >= -2.1 and p.z <= 3.4:
		return "翡翠荷池 · 九曲青石桥"
	if p.x > 4.0 and p.z >= -1.8 and p.z <= 3.5:
		return "花墙东岸 · 月洞前坪"
	return "南庭 · 青石花坪"


func _resolve_compass(forward: Vector3) -> String:
	var angle_deg: float = rad_to_deg(atan2(forward.x, -forward.z))
	if angle_deg < 0.0:
		angle_deg += 360.0
	var dirs: PackedStringArray = PackedStringArray(["正北", "东北", "正东", "东南", "正南", "西南", "正西", "西北"])
	var idx: int = int(floor((angle_deg + 22.5) / 45.0)) % 8
	return dirs[idx]
