extends CanvasLayer
## 宋韵墨金 2D HUD 控制器：动态更新所在景致区位、罗盘方位与界面显隐

@export var player_path: NodePath = NodePath("../Player")

@onready var root_control: Control = $HudRoot
@onready var zone_label: Label = $HudRoot/TopLeftCard/VBox/ZoneLabel
@onready var compass_label: Label = $HudRoot/TopRightCard/HBox/TextBox/CompassLabel

var _player: Node = null
var _hud_visible: bool = true


func _ready() -> void:
	if has_node(player_path):
		_player = get_node(player_path)
	_refresh_labels()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey and event.pressed and not event.echo and event.keycode == KEY_H:
		_hud_visible = not _hud_visible
		if root_control != null:
			root_control.visible = _hud_visible


func _process(_delta: float) -> void:
	_refresh_labels()


func _refresh_labels() -> void:
	if _player == null:
		return
	if zone_label != null and _player.has_method("get_zone_label"):
		zone_label.text = str(_player.call("get_zone_label"))
	if compass_label != null and _player.has_method("get_compass_label"):
		compass_label.text = str(_player.call("get_compass_label"))
