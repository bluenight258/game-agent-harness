extends CanvasLayer

## 赛博高安金库 2D 战术 HUD（Godot 4.6.1）
## 严格适配 1280x720 及更高分辨率，四象限间距充裕、零越界裁切、零面板重叠。

const COL_BG := Color(0.035, 0.055, 0.095, 0.78)
const COL_BORDER_CYAN := Color(0.22, 0.74, 0.97, 0.85)
const COL_BORDER_AMBER := Color(0.96, 0.62, 0.04, 0.88)
const COL_TEXT_MAIN := Color(0.88, 0.95, 1.0, 1.0)
const COL_TEXT_CYAN := Color(0.32, 0.82, 0.99, 1.0)
const COL_TEXT_AMBER := Color(0.98, 0.70, 0.16, 1.0)

var _compass_label: Label
var _distance_label: Label
var _player_node: Node3D


func _ready() -> void:
	layer = 10
	_player_node = get_tree().root.find_child("Player", true, false) as Node3D
	_build_hud()


func _make_panel_style(border_color: Color) -> StyleBoxFlat:
	var sb := StyleBoxFlat.new()
	sb.bg_color = COL_BG
	sb.border_color = border_color
	sb.set_border_width_all(2)
	sb.set_corner_radius_all(4)
	sb.content_margin_left = 14.0
	sb.content_margin_right = 14.0
	sb.content_margin_top = 10.0
	sb.content_margin_bottom = 10.0
	return sb


func _build_hud() -> void:
	# 1. 左上角任务状态面板 [20, 18] -> [330, 114] (310x96)
	var panel_mission := PanelContainer.new()
	panel_mission.name = "PanelMission"
	panel_mission.anchor_left = 0.0
	panel_mission.anchor_right = 0.0
	panel_mission.anchor_top = 0.0
	panel_mission.anchor_bottom = 0.0
	panel_mission.offset_left = 20.0
	panel_mission.offset_top = 18.0
	panel_mission.offset_right = 330.0
	panel_mission.offset_bottom = 114.0
	panel_mission.custom_minimum_size = Vector2(310.0, 96.0)
	panel_mission.add_theme_stylebox_override("panel", _make_panel_style(COL_BORDER_CYAN))
	add_child(panel_mission)

	var vbox_m := VBoxContainer.new()
	vbox_m.add_theme_constant_override("separation", 4)
	panel_mission.add_child(vbox_m)

	var lbl_m_title := Label.new()
	lbl_m_title.text = "SECTOR 04 // CYBER VAULT"
	lbl_m_title.add_theme_color_override("font_color", COL_TEXT_CYAN)
	lbl_m_title.add_theme_font_size_override("font_size", 15)
	vbox_m.add_child(lbl_m_title)

	var lbl_m_obj := Label.new()
	lbl_m_obj.text = "OBJ: SECURE QUANTUM CORE"
	lbl_m_obj.add_theme_color_override("font_color", COL_TEXT_MAIN)
	lbl_m_obj.add_theme_font_size_override("font_size", 14)
	vbox_m.add_child(lbl_m_obj)

	var lbl_m_sec := Label.new()
	lbl_m_sec.text = "PERIMETER LOCK: ACTIVE"
	lbl_m_sec.add_theme_color_override("font_color", COL_TEXT_AMBER)
	lbl_m_sec.add_theme_font_size_override("font_size", 12)
	vbox_m.add_child(lbl_m_sec)

	# 2. 顶部居中罗盘与空间校准条 [480, 18] -> [800, 66] (320x48)
	var panel_compass := PanelContainer.new()
	panel_compass.name = "PanelCompass"
	panel_compass.anchor_left = 0.5
	panel_compass.anchor_right = 0.5
	panel_compass.anchor_top = 0.0
	panel_compass.anchor_bottom = 0.0
	panel_compass.offset_left = -160.0
	panel_compass.offset_top = 18.0
	panel_compass.offset_right = 160.0
	panel_compass.offset_bottom = 66.0
	panel_compass.custom_minimum_size = Vector2(320.0, 48.0)
	panel_compass.add_theme_stylebox_override("panel", _make_panel_style(COL_BORDER_CYAN))
	add_child(panel_compass)

	_compass_label = Label.new()
	_compass_label.text = "HDG 000° N  |  CORE DIST 10.4M"
	_compass_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	_compass_label.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	_compass_label.add_theme_color_override("font_color", COL_TEXT_MAIN)
	_compass_label.add_theme_font_size_override("font_size", 14)
	panel_compass.add_child(_compass_label)

	# 3. 左下角生命与护盾读数面板 [20, 616] -> [290, 702] (270x86)
	var panel_vitals := PanelContainer.new()
	panel_vitals.name = "PanelVitals"
	panel_vitals.anchor_left = 0.0
	panel_vitals.anchor_right = 0.0
	panel_vitals.anchor_top = 1.0
	panel_vitals.anchor_bottom = 1.0
	panel_vitals.offset_left = 20.0
	panel_vitals.offset_top = -104.0
	panel_vitals.offset_right = 290.0
	panel_vitals.offset_bottom = -18.0
	panel_vitals.custom_minimum_size = Vector2(270.0, 86.0)
	panel_vitals.grow_vertical = Control.GROW_DIRECTION_BEGIN
	panel_vitals.add_theme_stylebox_override("panel", _make_panel_style(COL_BORDER_CYAN))
	add_child(panel_vitals)

	var vbox_v := VBoxContainer.new()
	vbox_v.add_theme_constant_override("separation", 6)
	panel_vitals.add_child(vbox_v)

	var lbl_shd := Label.new()
	lbl_shd.text = "SHD  100%   //   VIT  100"
	lbl_shd.add_theme_color_override("font_color", COL_TEXT_CYAN)
	lbl_shd.add_theme_font_size_override("font_size", 15)
	vbox_v.add_child(lbl_shd)

	var bar_bg := ColorRect.new()
	bar_bg.custom_minimum_size = Vector2(236.0, 10.0)
	bar_bg.color = Color(0.08, 0.14, 0.22, 0.95)
	vbox_v.add_child(bar_bg)

	var bar_fill := ColorRect.new()
	bar_fill.position = Vector2(2.0, 2.0)
	bar_fill.size = Vector2(232.0, 6.0)
	bar_fill.color = COL_BORDER_CYAN
	bar_bg.add_child(bar_fill)

	var lbl_suit := Label.new()
	lbl_suit.text = "EXOSUIT INTEGRITY NOMINAL"
	lbl_suit.add_theme_color_override("font_color", COL_TEXT_MAIN)
	lbl_suit.add_theme_font_size_override("font_size", 11)
	vbox_v.add_child(lbl_suit)

	# 4. 右下角战术装备与系统读数面板 [980, 616] -> [1260, 702] (280x86)
	var panel_tactical := PanelContainer.new()
	panel_tactical.name = "PanelTactical"
	panel_tactical.anchor_left = 1.0
	panel_tactical.anchor_right = 1.0
	panel_tactical.anchor_top = 1.0
	panel_tactical.anchor_bottom = 1.0
	panel_tactical.offset_left = -300.0
	panel_tactical.offset_top = -104.0
	panel_tactical.offset_right = -20.0
	panel_tactical.offset_bottom = -18.0
	panel_tactical.custom_minimum_size = Vector2(280.0, 86.0)
	panel_tactical.grow_horizontal = Control.GROW_DIRECTION_BEGIN
	panel_tactical.grow_vertical = Control.GROW_DIRECTION_BEGIN
	panel_tactical.add_theme_stylebox_override("panel", _make_panel_style(COL_BORDER_AMBER))
	add_child(panel_tactical)

	var vbox_t := VBoxContainer.new()
	vbox_t.add_theme_constant_override("separation", 4)
	panel_tactical.add_child(vbox_t)

	var lbl_wpn := Label.new()
	lbl_wpn.text = "TAC-SCANNER  [30 / 120]"
	lbl_wpn.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	lbl_wpn.add_theme_color_override("font_color", COL_TEXT_AMBER)
	lbl_wpn.add_theme_font_size_override("font_size", 15)
	vbox_t.add_child(lbl_wpn)

	_distance_label = Label.new()
	_distance_label.text = "VAULT LINK: ENCRYPTED"
	_distance_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	_distance_label.add_theme_color_override("font_color", COL_TEXT_MAIN)
	_distance_label.add_theme_font_size_override("font_size", 12)
	vbox_t.add_child(_distance_label)

	var lbl_hint := Label.new()
	lbl_hint.text = "WASD MOVE  |  LMB CAPTURE"
	lbl_hint.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	lbl_hint.add_theme_color_override("font_color", COL_TEXT_CYAN)
	lbl_hint.add_theme_font_size_override("font_size", 11)
	vbox_t.add_child(lbl_hint)

	# 5. 中心极简十字准星
	var reticle := Control.new()
	reticle.name = "Reticle"
	reticle.anchor_left = 0.5
	reticle.anchor_right = 0.5
	reticle.anchor_top = 0.5
	reticle.anchor_bottom = 0.5
	reticle.offset_left = -12.0
	reticle.offset_top = -12.0
	reticle.offset_right = 12.0
	reticle.offset_bottom = 12.0
	reticle.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(reticle)

	var pip_top := ColorRect.new()
	pip_top.color = COL_BORDER_CYAN
	pip_top.position = Vector2(11.0, 2.0)
	pip_top.size = Vector2(2.0, 6.0)
	reticle.add_child(pip_top)

	var pip_bot := ColorRect.new()
	pip_bot.color = COL_BORDER_CYAN
	pip_bot.position = Vector2(11.0, 16.0)
	pip_bot.size = Vector2(2.0, 6.0)
	reticle.add_child(pip_bot)

	var pip_left := ColorRect.new()
	pip_left.color = COL_BORDER_CYAN
	pip_left.position = Vector2(2.0, 11.0)
	pip_left.size = Vector2(6.0, 2.0)
	reticle.add_child(pip_left)

	var pip_right := ColorRect.new()
	pip_right.color = COL_BORDER_CYAN
	pip_right.position = Vector2(16.0, 11.0)
	pip_right.size = Vector2(6.0, 2.0)
	reticle.add_child(pip_right)


func _process(_delta: float) -> void:
	if not _player_node or not _compass_label:
		return
	var yaw_deg: float = fposmod(-rad_to_deg(_player_node.rotation.y), 360.0)
	var cardinal: String = "N"
	if yaw_deg >= 45.0 and yaw_deg < 135.0:
		cardinal = "E"
	elif yaw_deg >= 135.0 and yaw_deg < 225.0:
		cardinal = "S"
	elif yaw_deg >= 225.0 and yaw_deg < 315.0:
		cardinal = "W"
	var core_pos := Vector3(0.0, 1.35, -5.0)
	var dist_m: float = _player_node.global_position.distance_to(core_pos)
	_compass_label.text = "HDG %03d° %s  |  CORE DIST %.1fM" % [int(round(yaw_deg)) % 360, cardinal, dist_m]
