extends CanvasLayer

## 宋韵墨金 2D HUD：动态显示当前园林分区，支持 H 键隐藏/显示提示栏

@export var player_path: NodePath = NodePath("../Player")

@onready var _zone_label: Label = $TopRightBadge/Margin/ZoneLabel
@onready var _root_controls: Array[Control] = [
	$TopLeftCard,
	$TopRightBadge,
	$BottomHintBar
]

var _player: Node3D
var _hud_visible: bool = true


func _ready() -> void:
	_player = get_node_or_null(player_path) as Node3D
	_update_zone_label()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey and event.pressed and not event.echo and event.keycode == KEY_H:
		_hud_visible = not _hud_visible
		for ctrl in _root_controls:
			if ctrl != null:
				ctrl.visible = _hud_visible


func _process(_delta: float) -> void:
	_update_zone_label()


func _update_zone_label() -> void:
	if _player == null or _zone_label == null:
		return
	var p := _player.global_position
	var zone_text := "栖云庭坪"
	if p.x > 7.4:
		zone_text = "月洞借景"
	elif p.x > 5.0 and absf(p.z + 1.35) < 3.0:
		zone_text = "月洞门前"
	elif p.x < -6.8:
		zone_text = "抄手游廊"
	elif p.z < -2.6 and absf(p.x) < 4.2:
		zone_text = "听雨轩内"
	elif absf(p.x) < 2.2 and p.z >= -1.2 and p.z <= 4.4:
		zone_text = "九曲石桥"
	elif p.z > 4.4:
		zone_text = "南坪望轩"
	_zone_label.text = "所在 · " + zone_text
