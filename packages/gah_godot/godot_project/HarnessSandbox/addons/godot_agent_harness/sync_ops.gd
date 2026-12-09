@tool
extends RefCounted

const COLLAPSED_INTERNAL_CHILD_TYPES := [
	"CollisionShape2D",
	"CollisionPolygon2D",
	"Polygon2D",
	"CSGBox3D",
	"CSGCylinder3D",
	"CSGPolygon3D",
	"MeshInstance3D",
	"StaticBody2D",
]


func probe_scene_nodes(
	scene_root: Node,
	prefix: String,
	include_untagged: bool = false,
	max_nodes: int = 240,
) -> Dictionary:
	if scene_root == null:
		return {"success": true, "nodes": [], "truncated": false}

	var nodes_out: Array[Dictionary] = []
	var state := {"truncated": false}
	_walk_nodes(scene_root, scene_root, prefix, include_untagged, max_nodes, false, nodes_out, state)
	return {
		"success": true,
		"prefix": prefix,
		"nodes": nodes_out,
		"truncated": bool(state["truncated"]),
	}


func _walk_nodes(
	node: Node,
	scene_root: Node,
	prefix: String,
	include_untagged: bool,
	max_nodes: int,
	has_studio_ancestor: bool,
	out: Array[Dictionary],
	state: Dictionary,
) -> void:
	if out.size() >= max_nodes:
		state["truncated"] = true
		return

	var is_studio_node := bool(node.get_meta("harness_studio", false))
	var has_own_id := node.has_meta("harness_id") and not str(node.get_meta("harness_id", "")).is_empty()
	var node_prefix := str(node.get_meta("harness_prefix", ""))

	if is_studio_node:
		if prefix.is_empty() or node_prefix == prefix:
			out.append(_serialize_node(node, scene_root, true))
	elif include_untagged and node != scene_root:
		var cls_name := node.get_class()
		# Multi-level composite child folding rule: collapse any untagged descendant inside a harness_studio=true subtree
		var should_collapse := has_studio_ancestor and not has_own_id and (cls_name in COLLAPSED_INTERNAL_CHILD_TYPES or has_studio_ancestor)
		if not should_collapse:
			out.append(_serialize_node(node, scene_root, false))

	var next_studio_ancestor := has_studio_ancestor or is_studio_node
	for child in node.get_children():
		if out.size() >= max_nodes:
			state["truncated"] = true
			return
		_walk_nodes(child, scene_root, prefix, include_untagged, max_nodes, next_studio_ancestor, out, state)


func _serialize_node(node: Node, scene_root: Node, tagged: bool) -> Dictionary:
	var rel := str(scene_root.get_path_to(node))
	var canonical := "/root/" + str(scene_root.name) + ("" if rel == "." else "/" + rel)
	var entry := {
		"node_path": canonical,
		"name": str(node.name),
		"node_type": node.get_class(),
		"tagged": tagged,
		"harness_studio": bool(node.get_meta("harness_studio", false)),
		"harness_prefix": str(node.get_meta("harness_prefix", "")),
		"harness_id": str(node.get_meta("harness_id", "")),
		"harness_kind": str(node.get_meta("harness_kind", "")),
		"harness_floor": str(node.get_meta("harness_floor", "")),
		"harness_role": str(node.get_meta("harness_role", "")),
		"harness_lock": str(node.get_meta("harness_lock", "editable")),
		"harness_dim": str(node.get_meta("harness_dim", "3d" if node is Node3D else "2d")),
		"harness_mode": str(node.get_meta("harness_mode", "")),
	}
	if node.has_meta("harness_dim_tag"):
		entry["harness_dim_tag"] = str(node.get_meta("harness_dim_tag", ""))
	if node.has_meta("harness_openings"):
		var raw_ops: Variant = node.get_meta("harness_openings")
		if raw_ops is Array:
			entry["harness_openings"] = raw_ops

	if node is Node3D:
		var n3 := node as Node3D
		entry["position"] = [n3.position.x, n3.position.y, n3.position.z]
		entry["rotation_degrees"] = [n3.rotation_degrees.x, n3.rotation_degrees.y, n3.rotation_degrees.z]
		entry["scale"] = [n3.scale.x, n3.scale.y, n3.scale.z]
		if n3 is CSGBox3D:
			var b := n3 as CSGBox3D
			entry["size"] = [b.size.x, b.size.y, b.size.z]
		elif n3 is CSGCylinder3D:
			var cyl := n3 as CSGCylinder3D
			entry["radius"] = cyl.radius
			entry["height"] = cyl.height
		elif n3 is CSGCombiner3D:
			for c in n3.get_children():
				if c is CSGBox3D and (c as CSGBox3D).operation == CSGShape3D.OPERATION_UNION:
					var cb := c as CSGBox3D
					var sz_arr: Array[float] = [cb.size.x, cb.size.y, cb.size.z]
					entry["size"] = sz_arr
					entry["size_m"] = sz_arr
					break
		elif n3 is Light3D:
			var l3 := n3 as Light3D
			entry["light_energy"] = l3.light_energy
			entry["light_color"] = [l3.light_color.r, l3.light_color.g, l3.light_color.b, l3.light_color.a]
	elif node is Node2D:
		var n2 := node as Node2D
		entry["position_2d"] = [n2.position.x, n2.position.y]
		entry["rotation_degrees"] = n2.rotation_degrees
		entry["scale_2d"] = [n2.scale.x, n2.scale.y]
		if n2 is PointLight2D:
			var pl := n2 as PointLight2D
			entry["energy"] = pl.energy
			entry["color"] = [pl.color.r, pl.color.g, pl.color.b, pl.color.a]
			entry["texture_scale"] = pl.texture_scale
		elif n2 is Polygon2D:
			var pg := n2 as Polygon2D
			var poly_pts: Array = []
			for pt in pg.polygon:
				poly_pts.append([pt.x, pt.y])
			entry["polygon"] = poly_pts
			entry["color"] = [pg.color.r, pg.color.g, pg.color.b, pg.color.a]
		elif n2 is TileMapLayer:
			var tm := n2 as TileMapLayer
			var cells_arr: Array = []
			for cell_pos in tm.get_used_cells():
				cells_arr.append([cell_pos.x, cell_pos.y])
			entry["used_cells"] = cells_arr
			entry["cells"] = cells_arr
			if tm.tile_set != null:
				entry["tile_size"] = [tm.tile_set.tile_size.x, tm.tile_set.tile_size.y]
		elif n2 is Line2D:
			var ln := n2 as Line2D
			var pts_arr: Array = []
			for pt in ln.points:
				pts_arr.append([pt.x, pt.y])
			entry["points"] = pts_arr
			entry["width"] = ln.width
			entry["default_color"] = [ln.default_color.r, ln.default_color.g, ln.default_color.b, ln.default_color.a]
		elif n2 is StaticBody2D or n2 is Area2D:
			var one_way := false
			for c in n2.get_children():
				if c is CollisionShape2D:
					var cs := c as CollisionShape2D
					if cs.one_way_collision:
						one_way = true
					if cs.shape is RectangleShape2D:
						var rs := cs.shape as RectangleShape2D
						entry["size_px"] = [rs.size.x, rs.size.y]
					elif cs.shape is CircleShape2D:
						var cir := cs.shape as CircleShape2D
						entry["radius_px"] = cir.radius
			entry["one_way_collision"] = one_way
			entry["one_way"] = one_way
			if n2.has_meta("damage"):
				entry["damage"] = float(n2.get_meta("damage", 25.0))
	return entry
