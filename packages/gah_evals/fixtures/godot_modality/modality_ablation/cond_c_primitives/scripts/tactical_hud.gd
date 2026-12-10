extends CanvasLayer

## 赛博金库轻量战术 HUD：顶部区域状态条 + 左下角键位提示（1280x720 零裁切零重叠）

var _zone_label: Label = null
var _core_label: Label = null
var _controls_label: Label = null
var _player: Node3D = null
var _is_headless: bool = false


func _ready() -> void:
	_is_headless = DisplayServer.get_name() == "headless"
	_zone_label = get_node_or_null("HUDRoot/TopStatusBar/Margin/HBox/ZoneLabel") as Label
	_core_label = get_node_or_null("HUDRoot/TopStatusBar/Margin/HBox/CoreLabel") as Label
	_controls_label = get_node_or_null("HUDRoot/ControlsHintPanel/Margin/ControlsLabel") as Label
	_resolve_player()
	_refresh_hud()


func _process(_delta: float) -> void:
	if _is_headless:
		return
	if _player == null or not is_instance_valid(_player):
		_resolve_player()
	_refresh_hud()


func _resolve_player() -> void:
	var players: Array[Node] = get_tree().get_nodes_in_group("player")
	if players.size() > 0 and players[0] is Node3D:
		_player = players[0] as Node3D


func _refresh_hud() -> void:
	if _zone_label == null or _core_label == null:
		return

	var zone_text: String = "ZONE: ENTRANCE"
	var core_text: String = "CORE: STANDBY"

	if _player != null:
		var p: Vector3 = _player.global_position
		if p.z <= -3.1 and absf(p.x) <= 3.4:
			zone_text = "ZONE: VAULT DAIS"
		elif p.z <= 3.2 and absf(p.x) <= 5.2:
			zone_text = "ZONE: TACTICAL ARENA"
		elif absf(p.x) > 5.2:
			zone_text = "ZONE: FLANK CORRIDOR"
		else:
			zone_text = "ZONE: ENTRANCE"

		var dist_to_core: float = p.distance_to(Vector3(0.0, 0.6, -5.0))
		if dist_to_core <= 3.2:
			core_text = "CORE: PROXIMITY"
		else:
			core_text = "CORE: %.1fM" % dist_to_core

	_zone_label.text = zone_text
	_core_label.text = core_text

	if _controls_label != null and not _is_headless:
		if Input.get_mouse_mode() == Input.MOUSE_MODE_CAPTURED:
			_controls_label.text = "[WASD] MOVE  |  [SHIFT] SPRINT  |  [SPACE] JUMP  |  [ESC] CURSOR"
		else:
			_controls_label.text = "[WASD] MOVE  |  [SHIFT] SPRINT  |  [LMB] LOOK  |  [ESC] CURSOR"
