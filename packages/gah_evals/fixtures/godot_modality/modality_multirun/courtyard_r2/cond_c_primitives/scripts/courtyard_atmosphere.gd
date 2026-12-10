extends Node3D
## 听雨轩 · 栖云小院氛围与景致分区控制器
## 提供灯笼柔和呼吸光影与实时景致区提示，不修改任何锁定结构与初始相机姿态。

@export var lantern_flicker_strength: float = 0.05
@export var lantern_flicker_speed: float = 2.4

@onready var player: CharacterBody3D = $Player
@onready var hud: CanvasLayer = $CourtyardHUD
@onready var lights_group: Node3D = $Lighting

var _base_energies: Dictionary = {}
var _elapsed: float = 0.0
var _last_zone: String = ""


func _ready() -> void:
	if lights_group != null:
		for child: Node in lights_group.get_children():
			if child is OmniLight3D:
				var omni: OmniLight3D = child
				_base_energies[omni.name] = omni.light_energy
	_update_zone_badge()


func _process(delta: float) -> void:
	_elapsed += delta
	_animate_lantern_lights()
	_update_zone_badge()


func _animate_lantern_lights() -> void:
	if lights_group == null:
		return
	var idx: int = 0
	for child: Node in lights_group.get_children():
		if child is OmniLight3D:
			var omni: OmniLight3D = child
			var base_energy: float = float(_base_energies.get(omni.name, omni.light_energy))
			var phase: float = _elapsed * lantern_flicker_speed + float(idx) * 1.37
			var wave: float = sin(phase) * 0.65 + sin(phase * 2.13 + 0.8) * 0.35
			omni.light_energy = base_energy * (1.0 + wave * lantern_flicker_strength)
			idx += 1


func _update_zone_badge() -> void:
	if player == null or hud == null or not hud.has_method("set_zone"):
		return
	var p: Vector3 = player.global_position
	var zone_name: String = "栖云前庭"
	if p.z <= -3.0 and absf(p.x) <= 4.0:
		zone_name = "听雨轩"
	elif p.x <= -6.6 and p.z >= -5.4 and p.z <= 6.5:
		zone_name = "抄手游廊"
	elif p.x >= 4.1 and p.z <= -1.9:
		zone_name = "竹影太湖石"
	elif p.x >= 4.1 and p.z > -1.9 and p.z <= 2.4:
		zone_name = "月洞花墙"
	elif absf(p.x) <= 3.6 and p.z >= -2.1 and p.z <= 3.4:
		zone_name = "九曲荷风桥"
	if zone_name != _last_zone:
		_last_zone = zone_name
		hud.call("set_zone", zone_name)
