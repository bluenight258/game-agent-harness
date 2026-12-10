extends CanvasLayer
## 轻量赛博金库战术 HUD：动态更新当前所在防区与玩家平面坐标

var _zone_label: Label = null
var _coord_label: Label = null
var _player: Node3D = null


func _ready() -> void:
	_zone_label = get_node_or_null("HUDRoot/TopStatusBar/TopHBox/ZoneLabel") as Label
	_coord_label = get_node_or_null("HUDRoot/TopStatusBar/TopHBox/CoordLabel") as Label
	_find_player()
	_refresh_status()


func _process(_delta: float) -> void:
	if _player == null or not is_instance_valid(_player):
		_find_player()
	_refresh_status()


func _find_player() -> void:
	var nodes: Array[Node] = get_tree().get_nodes_in_group("player")
	if nodes.size() > 0 and nodes[0] is Node3D:
		_player = nodes[0] as Node3D


func _refresh_status() -> void:
	if _player == null:
		return
	if _zone_label != null and _player.has_method("get_zone_label"):
		var zone_text: String = str(_player.call("get_zone_label"))
		_zone_label.text = "ZONE: %s" % zone_text
	if _coord_label != null:
		var pos: Vector3 = _player.global_position
		_coord_label.text = "POS: %+.1f, %+.1f" % [pos.x, pos.z]
