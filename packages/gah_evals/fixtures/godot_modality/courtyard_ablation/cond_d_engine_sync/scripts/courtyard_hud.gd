extends CanvasLayer

## 听雨轩 · 宋韵墨金 2D HUD 控制器（Godot 4.6）
## 实时根据玩家位置更新右上角雅致景致区域铭牌，保持 1280x720 下零裁切零重叠。

@onready var zone_label: Label = $ZoneBadge/ZoneMargin/ZoneLabel
@onready var player_node: Node3D = get_parent().get_node_or_null("Player")


func _process(_delta: float) -> void:
	if player_node == null or zone_label == null:
		return
	var p: Vector3 = player_node.global_position
	var zone_text: String = "南庭青石 · 正北观亭"
	if p.z < -2.6 and absf(p.x) < 4.2:
		zone_text = "听雨轩内 · 临池品茗"
	elif p.x < -6.4 and p.z > -5.5 and p.z < 6.6:
		zone_text = "西侧抄手游廊 · 凭栏赏荷"
	elif p.x > 4.2 and p.z < -1.8:
		zone_text = "月洞后院 · 竹石借景"
	elif p.x > 4.2 and p.z >= -1.8:
		zone_text = "东庭月门 · 框景映翠"
	elif p.z >= -2.1 and p.z <= 3.4 and absf(p.x) <= 2.4:
		zone_text = "九曲青石桥 · 步莲观鱼"
	zone_label.text = zone_text
