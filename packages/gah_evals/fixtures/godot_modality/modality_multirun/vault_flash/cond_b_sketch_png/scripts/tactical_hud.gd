extends CanvasLayer
## 赛博高安金库 2D 战术 HUD 实时遥测更新脚本

@export var player_path: NodePath = ^"../Player"

@onready var _coord_label: Label = $TopLeftPanel/Margin/VBox/CoordLabel
@onready var _zone_label: Label = $TopLeftPanel/Margin/VBox/ZoneLabel
@onready var _stamina_bar: ColorRect = $BottomLeftPanel/Margin/VBox/StaminaTrack/StaminaFill
@onready var _obj_label: Label = $BottomRightPanel/Margin/VBox/ObjectiveDesc

var _player: CharacterBody3D


func _ready() -> void:
	_player = get_node_or_null(player_path) as CharacterBody3D


func _process(_delta: float) -> void:
	if not _player:
		return
	var p := _player.global_position
	if _coord_label:
		_coord_label.text = "POS  X:%+.1fm  Y:%.2fm  Z:%+.1fm" % [p.x, p.y, p.z]
	if _zone_label:
		if p.z <= -3.0:
			_zone_label.text = "ZONE: VAULT CORE DAIS"
		elif p.z <= 3.4:
			_zone_label.text = "ZONE: CROSSFIRE COVER"
		else:
			_zone_label.text = "ZONE: SOUTH ENTRY"
	if _stamina_bar and _player.has_method("get_stamina_ratio"):
		var ratio: float = clampf(_player.get_stamina_ratio(), 0.0, 1.0)
		_stamina_bar.anchor_right = ratio
	if _obj_label:
		var dist := Vector2(p.x, p.z - (-5.0)).length()
		_obj_label.text = "VAULT CORE DIST: %.1fm" % dist
