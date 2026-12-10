extends CanvasLayer
## 宋韵墨金 2D HUD 控制器（1280x720 零裁切、零重叠）

@export var player_path: NodePath = NodePath("../Player")

@onready var root_control: Control = $HUDRoot
@onready var zone_label: Label = $HUDRoot/ZoneCard/ZoneVBox/ZoneValue
@onready var compass_label: Label = $HUDRoot/ZoneCard/ZoneVBox/CompassValue

var _player: Node = null


func _ready() -> void:
	_player = get_node_or_null(player_path)
	_refresh_status()


func _process(_delta: float) -> void:
	_refresh_status()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey:
		var ke := event as InputEventKey
		if ke.pressed and not ke.echo and ke.keycode == KEY_H:
			if root_control != null:
				root_control.visible = not root_control.visible


func _refresh_status() -> void:
	if _player == null:
		return
	if zone_label != null and _player.has_method("get_zone_label"):
		zone_label.text = str(_player.call("get_zone_label"))
	if compass_label != null and _player.has_method("get_compass_text"):
		compass_label.text = "朝向：" + str(_player.call("get_compass_text"))
