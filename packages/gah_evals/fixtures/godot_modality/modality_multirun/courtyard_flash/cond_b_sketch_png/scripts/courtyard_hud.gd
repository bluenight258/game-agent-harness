extends CanvasLayer

## 宋韵墨金古典园林 HUD（适配 1280x720，零裁切、零遮挡）
## 动态显示当前所在园林景区与朝向，支持 H 键隐藏/显示提示栏

@export var player_path: NodePath = NodePath("../Player")

@onready var title_card: PanelContainer = $RootControl/TitleCard
@onready var zone_card: PanelContainer = $RootControl/ZoneCard
@onready var zone_label: Label = $RootControl/ZoneCard/ZoneMargin/ZoneVBox/ZoneName
@onready var compass_label: Label = $RootControl/ZoneCard/ZoneMargin/ZoneVBox/CompassInfo
@onready var hint_card: PanelContainer = $RootControl/HintCard

var _player: Node3D = null
var _hud_visible: bool = true


func _ready() -> void:
	if has_node(player_path):
		_player = get_node(player_path) as Node3D


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey:
		var key := event as InputEventKey
		if key.pressed and not key.echo and key.keycode == KEY_H:
			_hud_visible = not _hud_visible
			title_card.visible = _hud_visible
			zone_card.visible = _hud_visible
			hint_card.visible = _hud_visible


func _process(_delta: float) -> void:
	if _player == null or not _hud_visible:
		return
	var p := _player.global_position
	zone_label.text = _resolve_zone_name(p)
	compass_label.text = "朝向：%s  ·  坐标 (%.1f, %.1f)" % [_resolve_cardinal(_player.rotation.y), p.x, p.z]


func _resolve_zone_name(p: Vector3) -> String:
	if p.x >= -3.8 and p.x <= 3.8 and p.z <= -3.0 and p.z >= -8.2:
		return "听雨轩 · 重檐主亭"
	if p.x <= -6.9 and p.z >= -5.4 and p.z <= 6.5:
		return "西侧抄手游廊"
	if p.x >= 4.1 and p.z <= -1.9:
		return "月洞门 · 竹石借景区"
	if p.x >= -4.1 and p.x <= 4.1 and p.z >= -2.1 and p.z <= 3.5:
		return "九曲青石桥 · 翡翠荷池"
	return "栖云小院 · 正门前庭"


func _resolve_cardinal(yaw: float) -> String:
	var deg := fposmod(rad_to_deg(-yaw), 360.0)
	if deg < 22.5 or deg >= 337.5:
		return "正北"
	elif deg < 67.5:
		return "东北"
	elif deg < 112.5:
		return "正东"
	elif deg < 157.5:
		return "东南"
	elif deg < 202.5:
		return "正南"
	elif deg < 247.5:
		return "西南"
	elif deg < 292.5:
		return "正西"
	return "西北"
