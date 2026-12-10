extends CanvasLayer
## 宋韵墨金 2D HUD 控制器（1280x720 零裁切零重叠）

@onready var zone_label: Label = $LocationCard/LocationMargin/LocationVBox/ZoneLabel
@onready var compass_label: Label = $LocationCard/LocationMargin/LocationVBox/CompassLabel
@onready var controls_bar: PanelContainer = $ControlsBar

var _player: Node = null


func _ready() -> void:
	_player = get_parent().get_node_or_null("Player")
	_refresh_labels()


func _process(_delta: float) -> void:
	_refresh_labels()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey:
		var key := event as InputEventKey
		if key.pressed and not key.echo and key.keycode == KEY_H and controls_bar != null:
			controls_bar.visible = not controls_bar.visible


func _refresh_labels() -> void:
	if _player == null:
		return
	if zone_label != null and _player.has_method("get_zone_name"):
		zone_label.text = "当前景致：" + str(_player.call("get_zone_name"))
	if compass_label != null and _player.has_method("get_compass_text"):
		compass_label.text = "朝向：" + str(_player.call("get_compass_text"))
