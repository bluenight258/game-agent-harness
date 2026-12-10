extends Node3D

## 庭院氛围微动效（灯笼暖光呼吸、翠竹微风摇曳、宋韵 HUD 区域提示）

var _time: float = 0.0
var _lantern_lights: Array[OmniLight3D] = []
var _lantern_base_energies: Array[float] = []
var _sway_nodes: Array[Node3D] = []
var _sway_base_rot_z: Array[float] = []

@onready var _player: CharacterBody3D = get_node_or_null("Player")
@onready var _zone_label: Label = get_node_or_null("CourtyardHUD/SafeArea/TopRightPanel/ZoneMargin/ZoneLabel")


func _ready() -> void:
	var lighting := get_node_or_null("Lighting")
	if lighting:
		for child in lighting.get_children():
			if child is OmniLight3D:
				var omni := child as OmniLight3D
				_lantern_lights.append(omni)
				_lantern_base_energies.append(omni.light_energy)

	var greenery := get_node_or_null("GardenGreenery_Skyline")
	if greenery:
		for child in greenery.get_children():
			if child.name.begins_with("BambooCluster") and child is Node3D:
				var n := child as Node3D
				_sway_nodes.append(n)
				_sway_base_rot_z.append(n.rotation.z)


func _process(delta: float) -> void:
	_time += delta

	for i in range(_lantern_lights.size()):
		var light := _lantern_lights[i]
		var base_e := _lantern_base_energies[i]
		var pulse := sin(_time * 2.1 + float(i) * 1.37) * 0.06 + cos(_time * 3.4 + float(i) * 0.7) * 0.03
		light.light_energy = maxf(0.5, base_e + pulse)

	for i in range(_sway_nodes.size()):
		var node := _sway_nodes[i]
		var base_z := _sway_base_rot_z[i]
		node.rotation.z = base_z + sin(_time * 1.25 + float(i) * 0.85) * 0.018

	_update_zone_label()


func _update_zone_label() -> void:
	if _player == null or _zone_label == null:
		return
	var p := _player.global_position
	var zone_name := "庭前青石坪"
	if p.z <= -3.2 and absf(p.x) <= 3.8:
		zone_name = "听雨轩 · 主亭"
	elif p.x <= -6.8 and p.z >= -5.2 and p.z <= 6.4:
		zone_name = "西隅 · 抄手游廊"
	elif p.x >= 4.2 and p.z <= -0.5:
		zone_name = "东隅 · 月洞门竹影"
	elif absf(p.x) <= 2.6 and p.z > -2.1 and p.z < 3.4:
		zone_name = "九曲荷风桥"
	elif p.z > 3.5:
		zone_name = "南庭青石坪"
	else:
		zone_name = "池畔漫步"
	_zone_label.text = "当前所在：" + zone_name
