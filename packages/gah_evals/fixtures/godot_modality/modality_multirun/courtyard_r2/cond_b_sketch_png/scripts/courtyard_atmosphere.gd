extends Node3D
## 听雨轩 · 栖云小院 氛围光影与 2D 宋韵墨金 HUD 管理器（Godot 4.6.1）

var _elapsed: float = 0.0
var _lantern_lights: Array[OmniLight3D] = []
var _base_energies: Array[float] = []
var _bamboo_nodes: Array[Node3D] = []
var _bamboo_base_rot: Array[Vector3] = []

@onready var _player: CharacterBody3D = get_node_or_null("Player")
@onready var _hud: CanvasLayer = get_node_or_null("CourtyardHUD")
@onready var _zone_label: Label = get_node_or_null("CourtyardHUD/TitleCard/TitleMargin/TitleVBox/SubtitleLabel")


func _ready() -> void:
	_collect_animated_nodes(self)
	_update_zone_text()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey and event.pressed and not event.echo and event.keycode == KEY_H:
		if _hud:
			_hud.visible = not _hud.visible


func _process(delta: float) -> void:
	_elapsed += delta

	# 宫灯与石灯笼柔和烛火呼吸微闪（幅度克制，不破坏截屏构图）
	for i in range(_lantern_lights.size()):
		var light := _lantern_lights[i]
		if is_instance_valid(light):
			var phase := _elapsed * (2.1 + float(i % 3) * 0.45) + float(i) * 1.37
			var flicker := 1.0 + 0.035 * sin(phase) + 0.02 * cos(phase * 2.3)
			light.light_energy = _base_energies[i] * flicker

	# 借景区翠竹轻风微摇
	for j in range(_bamboo_nodes.size()):
		var stalk := _bamboo_nodes[j]
		if is_instance_valid(stalk):
			var sway_phase := _elapsed * 0.85 + float(j) * 0.73
			var base_r := _bamboo_base_rot[j]
			stalk.rotation = Vector3(
				base_r.x + 0.012 * sin(sway_phase),
				base_r.y,
				base_r.z + 0.014 * cos(sway_phase * 0.8)
			)

	_update_zone_text()


func _collect_animated_nodes(node: Node) -> void:
	if node is OmniLight3D and node.name.begins_with("Lantern_"):
		_lantern_lights.append(node)
		_base_energies.append(node.light_energy)
	elif node is Node3D and node.name.begins_with("BambooClump_"):
		_bamboo_nodes.append(node)
		_bamboo_base_rot.append(node.rotation)
	for child in node.get_children():
		_collect_animated_nodes(child)


func _update_zone_text() -> void:
	if _player and _zone_label and _player.has_method("get_courtyard_zone"):
		var zone_name: String = _player.get_courtyard_zone()
		_zone_label.text = "暮色游园  ·  " + zone_name
