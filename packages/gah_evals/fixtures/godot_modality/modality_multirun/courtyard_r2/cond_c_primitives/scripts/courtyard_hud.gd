extends CanvasLayer
## 宋韵墨金 2D HUD 控制脚本
## 动态展示当前所在园林景致，支持按 H 键切换显隐。

@onready var root_control: Control = $HUDRoot
@onready var zone_label: Label = $HUDRoot/ZonePanel/ZoneMargin/ZoneVBox/ZoneLabel
@onready var time_label: Label = $HUDRoot/ZonePanel/ZoneMargin/ZoneVBox/TimeLabel

var _current_zone: String = "栖云前庭"


func _ready() -> void:
	set_zone(_current_zone)


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey:
		var ke: InputEventKey = event
		if ke.pressed and not ke.echo and ke.keycode == KEY_H:
			if root_control != null:
				root_control.visible = not root_control.visible


func set_zone(zone_name: String) -> void:
	_current_zone = zone_name
	if zone_label != null:
		zone_label.text = "当前景致：" + zone_name


func set_time_hint(text_value: String) -> void:
	if time_label != null:
		time_label.text = text_value
