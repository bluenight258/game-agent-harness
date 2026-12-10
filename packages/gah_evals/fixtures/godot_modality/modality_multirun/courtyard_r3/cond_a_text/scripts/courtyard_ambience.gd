extends Node3D

## 听雨轩 · 栖云小院 氛围动效与区域游览提示控制器（Godot 4.6.1）
## 负责宫灯/石灯笼微暖烛火摇曳、荷叶微风轻拂与 HUD 当前景致名称联动

@onready var player: CharacterBody3D = get_node_or_null("Player")
@onready var zone_label: Label = get_node_or_null("CourtyardHUD/ZonePanel/ZoneMargin/ZoneVBox/ZoneName")

var _time: float = 0.0
var _lantern_lights: Array[Dictionary] = []
var _sway_nodes: Array[Dictionary] = []


func _ready() -> void:
	_collect_lantern_lights(self)
	_collect_sway_nodes()
	_update_zone_caption()


func _collect_lantern_lights(node: Node) -> void:
	for child in node.get_children():
		if child is OmniLight3D:
			var omni: OmniLight3D = child as OmniLight3D
			_lantern_lights.append({
				"light": omni,
				"base_energy": omni.light_energy,
				"phase": float(_lantern_lights.size()) * 1.37
			})
		_collect_lantern_lights(child)


func _collect_sway_nodes() -> void:
	var lotus_group: Node = get_node_or_null("LotusPond/LotusFlora")
	if lotus_group != null:
		var idx: int = 0
		for child in lotus_group.get_children():
			if child is Node3D:
				var n3: Node3D = child as Node3D
				_sway_nodes.append({
					"node": n3,
					"base_rot": n3.rotation,
					"amp": 0.032,
					"speed": 1.15 + float(idx % 5) * 0.14,
					"phase": float(idx) * 0.91
				})
				idx += 1


func _process(delta: float) -> void:
	_time += delta

	# 暖灯轻柔烛火呼吸感
	for item in _lantern_lights:
		var omni: OmniLight3D = item["light"]
		if is_instance_valid(omni):
			var phase: float = item["phase"]
			var flicker: float = 1.0 + 0.042 * sin(_time * 2.4 + phase) + 0.022 * cos(_time * 5.3 + phase * 1.7)
			omni.light_energy = float(item["base_energy"]) * flicker

	# 荷塘荷叶粉荷微风摇曳
	for item in _sway_nodes:
		var n3: Node3D = item["node"]
		if is_instance_valid(n3):
			var base_rot: Vector3 = item["base_rot"]
			var amp: float = item["amp"]
			var spd: float = item["speed"]
			var phase: float = item["phase"]
			n3.rotation.x = base_rot.x + sin(_time * spd + phase) * amp
			n3.rotation.z = base_rot.z + cos(_time * spd * 0.85 + phase) * amp

	_update_zone_caption()


func _update_zone_caption() -> void:
	if player == null or zone_label == null:
		return
	var p: Vector3 = player.global_position
	var caption: String = "南院青石坪 · 远眺听雨轩"
	if p.x > 4.6 and p.z < -2.35:
		caption = "东小院 · 太湖奇石竹影"
	elif p.x > 4.2 and p.z >= -2.5 and p.z <= 2.8:
		caption = "粉墙月洞门 · 移步借景"
	elif p.x < -7.4 and p.z >= -6.0 and p.z <= 6.0:
		caption = "西侧抄手游廊 · 美人靠"
	elif absf(p.x) <= 4.1 and p.z <= -2.6:
		caption = "听雨轩 · 重檐飞檐主亭"
	elif absf(p.x) <= 4.8 and p.z > -2.0 and p.z < 4.1:
		caption = "九曲青石桥 · 翡翠荷塘"
	if zone_label.text != caption:
		zone_label.text = caption
