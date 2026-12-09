@tool
extends RefCounted

const SyncOpsScript = preload("res://addons/godot_agent_harness/sync_ops.gd")
const PROTECTED_ADDON_PREFIX := "res://addons/godot_agent_harness/"

var _editor_interface: Variant = null
var _undo_redo: Variant = null
var _host_tree: SceneTree = null

var _tx_counter: int = 0
var _tx_slots: Dictionary = {}
var _undo_stack: Array[Dictionary] = []
var _redo_stack: Array[Dictionary] = []
var _resources_written_count: int = 0
var _logs: Array[Dictionary] = []


func setup(editor_interface: Variant, undo_redo: Variant, host_tree: SceneTree = null) -> void:
	_editor_interface = editor_interface
	_undo_redo = undo_redo
	_host_tree = host_tree


func get_scene_root() -> Node:
	if _editor_interface != null:
		return _editor_interface.get_edited_scene_root()
	if _host_tree != null:
		if _host_tree.current_scene != null:
			return _host_tree.current_scene
		if _host_tree.root.get_child_count() > 0:
			return _host_tree.root.get_child(0)
	return null


func get_runtime_state() -> Dictionary:
	var root := get_scene_root()
	var is_playtest := false
	if _editor_interface != null and _editor_interface.has_method("is_playing_scene"):
		is_playtest = bool(_editor_interface.is_playing_scene())
	var open_scene := ""
	if root != null:
		open_scene = String(root.scene_file_path)
	var dirty: Array[String] = []
	if root != null and not open_scene.is_empty():
		# EditorInterface marks modified scenes internally; report open scene if active tx/modified
		if _tx_slots.size() > 0:
			dirty.append(open_scene)
	var active_tx: Variant = null
	if _tx_slots.size() > 0:
		var keys := _tx_slots.keys()
		active_tx = keys[keys.size() - 1]
	return {
		"is_playtest_active": is_playtest,
		"open_scene": open_scene,
		"dirty_scenes": dirty,
		"active_transaction_id": active_tx,
		"editor_connected": _editor_interface != null,
		"godot_version": _godot_version_string(),
		"node_count": _count_nodes(root) if root != null else 0,
		"resources_written": _resources_written_count,
	}


func query_node_lock(node_path: String) -> Dictionary:
	var node := resolve_node(node_path)
	if node == null:
		return {"success": true, "exists": false, "lock": "editable"}
	var lock_val := "editable"
	if node.has_meta("harness_lock"):
		var raw_lock := str(node.get_meta("harness_lock")).strip_edges().to_lower()
		if raw_lock in ["editable", "protected", "locked"]:
			lock_val = raw_lock
	return {"success": true, "exists": true, "lock": lock_val}


func begin_transaction(label: String) -> Dictionary:
	_tx_counter += 1
	var tx_id := "tx-%04d" % _tx_counter
	var snapshot := _capture_tree_snapshot(get_scene_root())
	_tx_slots[tx_id] = {
		"tx_id": tx_id,
		"label": label,
		"snapshot": snapshot,
		"file_backups": {},
	}
	return {"success": true, "tx_id": tx_id}


func end_transaction(tx_id: String, commit: bool) -> Dictionary:
	if not _tx_slots.has(tx_id):
		return {"success": false, "committed": false, "rolled_back": false, "error": "Unknown transaction id: " + tx_id}
	var slot: Dictionary = _tx_slots[tx_id]
	_tx_slots.erase(tx_id)
	if commit:
		# Only commit to EditorUndoRedoManager AFTER L4 verification succeeded
		var pre_snap: Dictionary = slot.get("snapshot", {})
		var post_snap: Dictionary = _capture_tree_snapshot(get_scene_root())
		if _undo_redo != null:
			var label := str(slot.get("label", "Harness Action"))
			var current_root: Node = get_scene_root()
			_undo_redo.create_action(label, UndoRedo.MERGE_DISABLE, current_root)
			_undo_redo.add_do_method(self, "_apply_tree_snapshot_deferred", post_snap)
			_undo_redo.add_undo_method(self, "_apply_tree_snapshot_deferred", pre_snap)
			_undo_redo.commit_action(false)
		else:
			_undo_stack.append(pre_snap)
			_redo_stack.clear()
		return {"success": true, "committed": true, "rolled_back": false}

	# Rollback directly from in-memory snapshot WITHOUT dirtying EditorUndoRedoManager
	var snap: Dictionary = slot.get("snapshot", {})
	_restore_tree_snapshot(snap)
	var file_backups: Dictionary = slot.get("file_backups", {})
	for res_path in file_backups.keys():
		var backup_entry: Dictionary = file_backups[res_path]
		if bool(backup_entry.get("existed", false)):
			_write_text_file_raw(str(res_path), str(backup_entry.get("content", "")))
		else:
			_remove_file_if_exists(str(res_path))
	return {"success": true, "committed": false, "rolled_back": true}


func read_property(node_path: String, property_name: String) -> Dictionary:
	if property_name == "__file_sha256__":
		if not is_valid_res_path(node_path, false):
			return {"success": false, "exists": false, "value": null, "error": "Invalid res:// path"}
		if not FileAccess.file_exists(node_path):
			return {"success": true, "exists": false, "value": null}
		var text := FileAccess.get_file_as_string(node_path)
		var digest := _sha256_text(text)
		return {"success": true, "exists": true, "value": digest}

	if property_name == "__node_snapshot__":
		var snap_node := resolve_node(node_path)
		if snap_node == null:
			return {
				"success": true,
				"exists": false,
				"value": {
					"exists": false,
					"node_path": node_path,
					"child_count": 0,
					"children": [],
				},
			}
		return {"success": true, "exists": true, "value": _build_node_snapshot(snap_node, node_path)}

	var node := resolve_node(node_path)
	if node == null:
		return {"success": false, "exists": false, "value": null, "error": "Node not found: " + node_path}

	if property_name == "transform" and node is Node3D:
		var n3 := node as Node3D
		return {
			"success": true,
			"exists": true,
			"value": {
				"position": _vec3_to_array(n3.position),
				"rotation_degrees": _vec3_to_array(n3.rotation_degrees),
				"scale": _vec3_to_array(n3.scale),
			},
		}
	if property_name == "transform_2d" and node is Node2D:
		var n2 := node as Node2D
		return {
			"success": true,
			"exists": true,
			"value": {
				"position_2d": _vec2_to_array(n2.position),
				"rotation_degrees": n2.rotation_degrees,
				"scale_2d": _vec2_to_array(n2.scale),
			},
		}
	if property_name == "position_2d" and node is Node2D:
		return {"success": true, "exists": true, "value": _vec2_to_array((node as Node2D).position)}
	if property_name == "scale_2d" and node is Node2D:
		return {"success": true, "exists": true, "value": _vec2_to_array((node as Node2D).scale)}

	var raw_val: Variant = node.get(property_name)
	return {"success": true, "exists": true, "value": _to_json_value(raw_val)}


func save_scene(scene_path: Variant = null) -> Dictionary:
	var state := get_runtime_state()
	if bool(state.get("is_playtest_active", false)):
		return {
			"success": false,
			"code": "PLAYTEST_PERSISTENCE_BLOCKED",
			"saved_paths": [],
			"failed_paths": [],
			"error": "Cannot save scene while Playtest is active.",
		}
	var root := get_scene_root()
	if root == null:
		return {"success": false, "saved_paths": [], "failed_paths": [], "error": "No active scene root."}

	var target_path := ""
	if scene_path is String and not str(scene_path).strip_edges().is_empty():
		target_path = str(scene_path).strip_edges()
	else:
		target_path = String(root.scene_file_path)

	if not target_path.is_empty() and not is_valid_res_path(target_path, true):
		return {"success": false, "saved_paths": [], "failed_paths": [target_path], "error": "Invalid res:// scene path."}

	if _editor_interface != null and (scene_path == null or target_path == String(root.scene_file_path)):
		var err: Error = _editor_interface.save_scene()
		if err != OK:
			return {"success": false, "saved_paths": [], "failed_paths": [target_path], "error": "EditorInterface.save_scene failed: " + str(err)}
		return {"success": true, "saved_paths": [target_path], "failed_paths": []}

	if target_path.is_empty():
		return {"success": false, "saved_paths": [], "failed_paths": [], "error": "Missing scene_path for unsaved scene."}
	var packed := PackedScene.new()
	var pack_err := packed.pack(root)
	if pack_err != OK:
		return {"success": false, "saved_paths": [], "failed_paths": [target_path], "error": "PackedScene.pack failed: " + str(pack_err)}
	var save_err := ResourceSaver.save(packed, target_path)
	if save_err != OK:
		return {"success": false, "saved_paths": [], "failed_paths": [target_path], "error": "ResourceSaver.save failed: " + str(save_err)}
	return {"success": true, "saved_paths": [target_path], "failed_paths": []}


func save_resources(resource_paths: Array) -> Dictionary:
	var state := get_runtime_state()
	if bool(state.get("is_playtest_active", false)):
		return {
			"success": false,
			"code": "PLAYTEST_PERSISTENCE_BLOCKED",
			"saved_paths": [],
			"failed_paths": resource_paths,
			"error": "Cannot save resources while Playtest is active.",
		}
	var saved: Array[String] = []
	var failed: Array[String] = []
	for item in resource_paths:
		var res_path := str(item).strip_edges()
		if not is_valid_res_path(res_path, true):
			failed.append(res_path)
			continue
		if ResourceLoader.exists(res_path):
			var res := ResourceLoader.load(res_path)
			if res != null and ResourceSaver.save(res, res_path) == OK:
				_resources_written_count += 1
				saved.append(res_path)
			else:
				failed.append(res_path)
		else:
			failed.append(res_path)
	return {
		"success": failed.is_empty(),
		"saved_paths": saved,
		"failed_paths": failed,
		"error": "" if failed.is_empty() else "Failed to save some resources.",
	}


func execute(action: String, params: Dictionary, _tx_id: String = "") -> Dictionary:
	var norm_action := action.strip_edges().to_lower()
	_append_log("info", "execute:" + norm_action)

	match norm_action:
		"get_state", "query_playtest_state":
			return {"success": true, "data": get_runtime_state()}
		"get_scene_tree":
			var root := resolve_node(str(params.get("root_path", "")))
			if root == null:
				root = get_scene_root()
			var max_depth := int(params.get("max_depth", 8))
			return {"success": true, "data": _dump_scene_tree(root, 0, max_depth)}
		"spawn_node_3d":
			return _op_spawn_node_3d(params)
		"spawn_node_2d":
			return _op_spawn_node_2d(params)
		"batch_spawn_nodes_3d":
			return _op_batch_spawn(params, true)
		"batch_spawn_nodes_2d":
			return _op_batch_spawn(params, false)
		"set_node_3d_transform":
			return _op_set_node_3d_transform(params)
		"set_node_2d_transform":
			return _op_set_node_2d_transform(params)
		"set_node_property":
			return _op_set_node_property(params)
		"create_csg_node":
			return _op_create_csg_node(params)
		"build_csg_boolean":
			return _op_build_csg_boolean(params)
		"create_polygon_2d":
			return _op_create_polygon_2d(params)
		"create_collision_2d":
			return _op_create_collision_2d(params)
		"set_tilemap_cells":
			return _op_set_tilemap_cells(params)
		"create_material_3d", "apply_semantic_blockout_colors":
			return _op_apply_semantic_colors(params)
		"set_material_parameter":
			return _op_set_material_parameter(params)
		"create_canvas_material_2d":
			return _op_create_canvas_material_2d(params)
		"set_light_3d":
			return _op_set_light_3d(params)
		"update_world_environment", "setup_sky_3d":
			return _op_world_env_3d(norm_action, params)
		"set_light_2d":
			return _op_set_light_2d(params)
		"create_canvas_modulate":
			return _op_create_canvas_modulate(params)
		"set_collision_layer_mask":
			return _op_set_collision_layer_mask(params)
		"create_animation_player", "add_animation_track", "play_animation":
			return _op_animation(norm_action, params)
		"delete_nodes":
			return _op_delete_nodes(params)
		"delete_resources":
			return _op_delete_resources(params)
		"write_gdscript", "edit_gdscript", "write_source_file":
			return _op_write_script(norm_action, params)
		"validate_gdscript_syntax":
			return _op_validate_gdscript_syntax(params)
		"eval_gdscript_expr":
			return _op_eval_gdscript_expr(params)
		"get_script_diagnostics":
			return _op_get_script_diagnostics(params)
		"probe_godot_scene", "probe_scene_nodes":
			var sync_ops: RefCounted = SyncOpsScript.new()
			var probe_res: Dictionary = sync_ops.probe_scene_nodes(
				get_scene_root(),
				str(params.get("prefix", "")),
				bool(params.get("include_untagged", false)),
				int(params.get("max_nodes", 240)),
			)
			return {"success": bool(probe_res.get("success", true)), "data": probe_res}
		"validate_res_path":
			var rp := str(params.get("res_path", ""))
			return {"success": true, "data": {"res_path": rp, "valid": is_valid_res_path(rp, true)}}
		"find_resources":
			return _op_find_resources(params)
		"open_scene":
			return _op_open_scene(params)
		"save_scene":
			var sr := save_scene(params.get("scene_path", null))
			return {"success": bool(sr.get("success", false)), "data": sr, "error": sr.get("error", null)}
		"save_resource", "save_resources":
			var paths: Array = params.get("resource_paths", [])
			if params.has("res_path") and paths.is_empty():
				paths = [str(params.get("res_path"))]
			var rres := save_resources(paths)
			return {"success": bool(rres.get("success", false)), "data": rres, "error": rres.get("error", null)}
		"undo":
			return _op_undo()
		"redo":
			return _op_redo()
		"start_playtest":
			if _editor_interface != null and _editor_interface.has_method("play_current_scene"):
				_editor_interface.play_current_scene()
				return {"success": true, "data": {"is_playtest_active": true}}
			return {"success": false, "error": "Playtest requires active EditorInterface."}
		"stop_playtest":
			if _editor_interface != null and _editor_interface.has_method("stop_playing_scene"):
				_editor_interface.stop_playing_scene()
				return {"success": true, "data": {"is_playtest_active": false}}
			return {"success": false, "error": "Playtest requires active EditorInterface."}
		"query_editor_logs":
			return {"success": true, "data": {"logs": _logs.duplicate(true)}}
		"get_godot_capabilities":
			return {
				"success": true,
				"data": {
					"godot_version": _godot_version_string(),
					"display_driver": DisplayServer.get_name(),
					"headless": DisplayServer.get_name() == "headless",
					"plugin_version": "0.1.0",
				},
			}
		_:
			return {"success": false, "error": "Unsupported action: " + action}


func _op_spawn_node_3d(params: Dictionary) -> Dictionary:
	var parent := resolve_node(str(params.get("parent_path", "")))
	if parent == null:
		return {"success": false, "error": "Parent node not found"}
	var node_name := str(params.get("node_name", "Node3D"))
	var node_type := str(params.get("node_type", "Node3D"))
	var node := _instantiate_node_type(node_type)
	if node == null:
		return {"success": false, "error": "Unsupported 3D node type: " + node_type}
	node.name = node_name
	parent.add_child(node)
	_set_owner_recursive(node, get_scene_root())
	if node is Node3D:
		var n3 := node as Node3D
		if params.has("position"):
			n3.position = _to_vec3(params["position"], Vector3.ZERO)
		if params.has("rotation_degrees"):
			n3.rotation_degrees = _to_vec3(params["rotation_degrees"], Vector3.ZERO)
		if params.has("scale"):
			n3.scale = _to_vec3(params["scale"], Vector3.ONE)
	if node is GeometryInstance3D and _has_material_override_param(params):
		(node as GeometryInstance3D).material_override = _build_material_from_params(params)
	_apply_harness_metadata(node, params)
	return {"success": true, "data": {"node_path": _canonical_node_path(node), "node_type": node.get_class()}}


func _op_spawn_node_2d(params: Dictionary) -> Dictionary:
	var parent := resolve_node(str(params.get("parent_path", "")))
	if parent == null:
		return {"success": false, "error": "Parent node not found"}
	var node_name := str(params.get("node_name", "Node2D"))
	var node_type := str(params.get("node_type", "Node2D"))
	var node := _instantiate_node_type(node_type)
	if node == null:
		return {"success": false, "error": "Unsupported 2D node type: " + node_type}
	node.name = node_name
	parent.add_child(node)
	_set_owner_recursive(node, get_scene_root())
	if node is Node2D:
		var n2 := node as Node2D
		if params.has("position_2d"):
			n2.position = _to_vec2(params["position_2d"], Vector2.ZERO)
		elif params.has("position"):
			n2.position = _to_vec2(params["position"], Vector2.ZERO)
		if params.has("rotation_degrees") and params["rotation_degrees"] != null:
			n2.rotation_degrees = float(params["rotation_degrees"])
		if params.has("scale_2d"):
			n2.scale = _to_vec2(params["scale_2d"], Vector2.ONE)
		elif params.has("scale"):
			n2.scale = _to_vec2(params["scale"], Vector2.ONE)
	if node is Line2D:
		var ln := node as Line2D
		var pts := PackedVector2Array()
		for pt in params.get("points", []):
			pts.append(_to_vec2(pt, Vector2.ZERO))
		ln.points = pts
		if params.has("width") and params["width"] != null:
			ln.width = float(params["width"])
		if params.has("default_color") and params["default_color"] != null:
			ln.default_color = _to_color(params["default_color"], Color(0.22, 0.82, 0.94, 1.0))
		elif params.has("color") and params["color"] != null:
			ln.default_color = _to_color(params["color"], Color(0.22, 0.82, 0.94, 1.0))
	elif node is PointLight2D:
		var pl := node as PointLight2D
		if pl.texture == null:
			var grad := Gradient.new()
			grad.colors = PackedColorArray([Color(1, 1, 1, 1), Color(0, 0, 0, 0)])
			var gtex := GradientTexture2D.new()
			gtex.gradient = grad
			gtex.width = 128
			gtex.height = 128
			gtex.fill = GradientTexture2D.FILL_RADIAL
			gtex.fill_from = Vector2(0.5, 0.5)
			gtex.fill_to = Vector2(0.5, 0.0)
			pl.texture = gtex
	elif node is TileMapLayer:
		_ensure_tilemap_layer_tileset(node as TileMapLayer, params)
	if params.has("damage") and params["damage"] != null:
		node.set_meta("damage", float(params["damage"]))
	_apply_harness_metadata(node, params)
	return {"success": true, "data": {"node_path": _canonical_node_path(node), "node_type": node.get_class()}}


func _op_batch_spawn(params: Dictionary, is_3d: bool) -> Dictionary:
	var items: Array = params.get("items", [])
	var spawned: Array[String] = []
	for item in items:
		if not (item is Dictionary):
			continue
		var merged: Dictionary = item.duplicate(true)
		if not merged.has("parent_path") and params.has("parent_path"):
			merged["parent_path"] = params["parent_path"]
		var res := _op_spawn_node_3d(merged) if is_3d else _op_spawn_node_2d(merged)
		if not bool(res.get("success", false)):
			return res
		spawned.append(str(res["data"]["node_path"]))
	return {"success": true, "data": {"spawned_paths": spawned, "count": spawned.size()}}


func _op_set_node_3d_transform(params: Dictionary) -> Dictionary:
	var node := resolve_node(str(params.get("node_path", "")))
	if not (node is Node3D):
		return {"success": false, "error": "Target Node3D not found"}
	var n3 := node as Node3D
	if params.has("position"):
		n3.position = _to_vec3(params["position"], n3.position)
	if params.has("rotation_degrees"):
		n3.rotation_degrees = _to_vec3(params["rotation_degrees"], n3.rotation_degrees)
	if params.has("scale"):
		n3.scale = _to_vec3(params["scale"], n3.scale)
	return {
		"success": true,
		"data": {
			"node_path": _canonical_node_path(n3),
			"position": _vec3_to_array(n3.position),
			"rotation_degrees": _vec3_to_array(n3.rotation_degrees),
			"scale": _vec3_to_array(n3.scale),
		},
	}


func _op_set_node_2d_transform(params: Dictionary) -> Dictionary:
	var node := resolve_node(str(params.get("node_path", "")))
	if not (node is Node2D):
		return {"success": false, "error": "Target Node2D not found"}
	var n2 := node as Node2D
	if params.has("position_2d"):
		n2.position = _to_vec2(params["position_2d"], n2.position)
	elif params.has("position"):
		n2.position = _to_vec2(params["position"], n2.position)
	if params.has("rotation_degrees"):
		n2.rotation_degrees = float(params["rotation_degrees"])
	if params.has("scale_2d"):
		n2.scale = _to_vec2(params["scale_2d"], n2.scale)
	elif params.has("scale"):
		n2.scale = _to_vec2(params["scale"], n2.scale)
	return {
		"success": true,
		"data": {
			"node_path": _canonical_node_path(n2),
			"position_2d": _vec2_to_array(n2.position),
			"rotation_degrees": n2.rotation_degrees,
			"scale_2d": _vec2_to_array(n2.scale),
		},
	}


func _op_set_node_property(params: Dictionary) -> Dictionary:
	var node := resolve_node(str(params.get("node_path", "")))
	if node == null:
		return {"success": false, "error": "Target node not found"}
	var prop := str(params.get("property_name", params.get("property", ""))).strip_edges()
	if prop.is_empty():
		return {"success": false, "error": "Missing property_name"}
	var val: Variant = params.get("value", null)
	if prop == "position_2d" and node is Node2D:
		(node as Node2D).position = _to_vec2(val, Vector2.ZERO)
	elif prop == "scale_2d" and node is Node2D:
		(node as Node2D).scale = _to_vec2(val, Vector2.ONE)
	elif prop in ["position", "rotation_degrees", "scale", "size"] and node is Node3D:
		node.set(prop, _to_vec3(val, Vector3.ZERO))
	elif prop in ["color", "albedo_color", "light_color"] and val is Array:
		node.set(prop, _to_color(val, Color.WHITE))
	else:
		node.set(prop, val)
	return {"success": true, "data": {"node_path": _canonical_node_path(node), "property_name": prop}}


func _op_create_csg_node(params: Dictionary) -> Dictionary:
	var parent := resolve_node(str(params.get("parent_path", "")))
	if parent == null:
		return {"success": false, "error": "Parent node not found"}
	var csg_type := str(params.get("csg_type", "CSGBox3D"))
	var node := _instantiate_node_type(csg_type)
	if not (node is CSGShape3D):
		return {"success": false, "error": "Unsupported CSG node type: " + csg_type}
	node.name = str(params.get("node_name", csg_type))
	parent.add_child(node)
	_set_owner_recursive(node, get_scene_root())
	var shape := node as CSGShape3D
	shape.use_collision = bool(params.get("use_collision", true))
	shape.operation = _parse_csg_operation(str(params.get("operation", "union")))
	if shape is CSGBox3D and params.has("size"):
		(shape as CSGBox3D).size = _to_vec3(params["size"], Vector3.ONE)
	elif shape is CSGCylinder3D:
		var cyl := shape as CSGCylinder3D
		if params.has("radius") and params["radius"] != null:
			cyl.radius = float(params["radius"])
		if params.has("height") and params["height"] != null:
			cyl.height = float(params["height"])
	if params.has("position"):
		shape.position = _to_vec3(params["position"], Vector3.ZERO)
	if params.has("rotation_degrees"):
		shape.rotation_degrees = _to_vec3(params["rotation_degrees"], Vector3.ZERO)
	if _has_material_override_param(params):
		shape.material_override = _build_material_from_params(params)
	_apply_harness_metadata(shape, params)
	return {"success": true, "data": {"node_path": _canonical_node_path(shape), "csg_type": csg_type}}


func _op_build_csg_boolean(params: Dictionary) -> Dictionary:
	var parent := resolve_node(str(params.get("parent_path", "")))
	if parent == null:
		return {"success": false, "error": "Parent node not found"}
	var combiner := CSGCombiner3D.new()
	combiner.name = str(params.get("combiner_name", params.get("node_name", "CSGCombiner3D")))
	combiner.use_collision = bool(params.get("use_collision", true))
	parent.add_child(combiner)
	_set_owner_recursive(combiner, get_scene_root())
	if params.has("position"):
		combiner.position = _to_vec3(params["position"], Vector3.ZERO)
	if params.has("rotation_degrees"):
		combiner.rotation_degrees = _to_vec3(params["rotation_degrees"], Vector3.ZERO)
	if _has_material_override_param(params):
		combiner.material_override = _build_material_from_params(params)

	var ops: Array = params.get("operations", [])
	for idx in range(ops.size()):
		if not (ops[idx] is Dictionary):
			continue
		var op_dict: Dictionary = ops[idx]
		var shape_type := str(op_dict.get("csg_type", op_dict.get("node_type", op_dict.get("type", "CSGBox3D"))))
		var child := _instantiate_node_type(shape_type)
		if not (child is CSGShape3D):
			continue
		child.name = str(op_dict.get("name", "CSGPart_%d" % idx))
		var csg_child := child as CSGShape3D
		csg_child.operation = _parse_csg_operation(str(op_dict.get("operation", "union")))
		if csg_child is CSGBox3D and op_dict.has("size"):
			(csg_child as CSGBox3D).size = _to_vec3(op_dict["size"], Vector3.ONE)
		elif csg_child is CSGCylinder3D:
			var cyl := csg_child as CSGCylinder3D
			if op_dict.has("radius") and op_dict["radius"] != null:
				cyl.radius = float(op_dict["radius"])
			if op_dict.has("height") and op_dict["height"] != null:
				cyl.height = float(op_dict["height"])
			if op_dict.has("sides") and op_dict["sides"] != null:
				cyl.sides = int(op_dict["sides"])
		if op_dict.has("position"):
			csg_child.position = _to_vec3(op_dict["position"], Vector3.ZERO)
		if op_dict.has("rotation_degrees"):
			csg_child.rotation_degrees = _to_vec3(op_dict["rotation_degrees"], Vector3.ZERO)
		combiner.add_child(csg_child)
		_set_owner_recursive(csg_child, get_scene_root())

	_apply_harness_metadata(combiner, params)
	return {"success": true, "data": {"node_path": _canonical_node_path(combiner), "child_count": combiner.get_child_count()}}


func _op_create_polygon_2d(params: Dictionary) -> Dictionary:
	var parent := resolve_node(str(params.get("parent_path", "")))
	if parent == null:
		return {"success": false, "error": "Parent node not found"}
	var poly := Polygon2D.new()
	poly.name = str(params.get("node_name", "Polygon2D"))
	var pts := PackedVector2Array()
	for pt in params.get("polygon", []):
		pts.append(_to_vec2(pt, Vector2.ZERO))
	poly.polygon = pts
	if params.has("color"):
		poly.color = _to_color(params["color"], Color.WHITE)
	if params.has("position_2d"):
		poly.position = _to_vec2(params["position_2d"], Vector2.ZERO)
	if params.has("rotation_degrees") and params["rotation_degrees"] != null:
		poly.rotation_degrees = float(params["rotation_degrees"])
	parent.add_child(poly)
	_set_owner_recursive(poly, get_scene_root())
	_apply_harness_metadata(poly, params)
	return {"success": true, "data": {"node_path": _canonical_node_path(poly), "vertex_count": pts.size()}}


func _op_create_collision_2d(params: Dictionary) -> Dictionary:
	var parent := resolve_node(str(params.get("parent_path", "")))
	if parent == null:
		return {"success": false, "error": "Parent node not found"}
	var shape_type := str(params.get("shape_type", "rectangle")).strip_edges().to_lower()
	var one_way := bool(params.get("one_way_collision", false))
	if shape_type in ["polygon", "collisionpolygon2d"]:
		var col_poly := CollisionPolygon2D.new()
		col_poly.name = str(params.get("node_name", "CollisionPolygon2D"))
		var pts := PackedVector2Array()
		for pt in params.get("polygon", []):
			pts.append(_to_vec2(pt, Vector2.ZERO))
		col_poly.polygon = pts
		col_poly.one_way_collision = one_way
		parent.add_child(col_poly)
		_set_owner_recursive(col_poly, get_scene_root())
		return {"success": true, "data": {"node_path": _canonical_node_path(col_poly), "shape_type": "CollisionPolygon2D"}}

	var col := CollisionShape2D.new()
	col.name = str(params.get("node_name", "CollisionShape2D"))
	col.one_way_collision = one_way
	if shape_type in ["circle", "circleshape2d"]:
		var circle := CircleShape2D.new()
		circle.radius = float(params["radius"]) if (params.has("radius") and params["radius"] != null) else 16.0
		col.shape = circle
	elif shape_type in ["capsule", "capsuleshape2d"]:
		var cap := CapsuleShape2D.new()
		cap.radius = float(params["radius"]) if (params.has("radius") and params["radius"] != null) else 16.0
		cap.height = float(params["height"]) if (params.has("height") and params["height"] != null) else 48.0
		col.shape = cap
	else:
		var rect := RectangleShape2D.new()
		var raw_size: Variant = params.get("size", null)
		rect.size = _to_vec2(raw_size, Vector2(64.0, 32.0)) if raw_size != null else Vector2(64.0, 32.0)
		col.shape = rect
	parent.add_child(col)
	_set_owner_recursive(col, get_scene_root())
	return {"success": true, "data": {"node_path": _canonical_node_path(col), "shape_type": shape_type}}


func _op_set_tilemap_cells(params: Dictionary) -> Dictionary:
	var node := resolve_node(str(params.get("node_path", "")))
	if not (node is TileMapLayer):
		return {"success": false, "error": "Target TileMapLayer not found"}
	var layer := node as TileMapLayer
	_ensure_tilemap_layer_tileset(layer, params)
	var cells: Array = params.get("cells", [])
	var placed := 0
	for cell in cells:
		if cell is Dictionary:
			var cx := int(cell.get("x", 0))
			var cy := int(cell.get("y", 0))
			var source_id := int(cell.get("source_id", 0))
			var atlas_coords := Vector2i(int(cell.get("atlas_x", 0)), int(cell.get("atlas_y", 0)))
			layer.set_cell(Vector2i(cx, cy), source_id, atlas_coords)
			placed += 1
		elif cell is Array and cell.size() >= 2:
			layer.set_cell(Vector2i(int(cell[0]), int(cell[1])), 0, Vector2i(0, 0))
			placed += 1
	return {
		"success": true,
		"data": {
			"node_path": _canonical_node_path(layer),
			"placed_cells": placed,
			"used_cells": layer.get_used_cells().size(),
			"resources_written": _resources_written_count,
		},
	}


func _ensure_tilemap_layer_tileset(layer: TileMapLayer, params: Dictionary) -> void:
	var raw_ts: Dictionary = params.get("tile_set", {}) if params.get("tile_set", {}) is Dictionary else {}
	if layer.tile_set != null and raw_ts.is_empty() and not params.has("tile_size") and not params.has("tile_color"):
		return
	# Strictly in-memory TileSet construction: Image -> ImageTexture -> TileSetAtlasSource -> TileSet (zero disk writes!)
	var raw_sz: Variant = params.get("tile_size", raw_ts.get("tile_size", [32, 32]))
	var tile_sz := _to_vec2(raw_sz, Vector2(32, 32))
	var tw := maxi(8, int(tile_sz.x))
	var th := maxi(8, int(tile_sz.y))
	var raw_col: Variant = raw_ts.get("color_rgba", params.get("tile_color", [0.28, 0.56, 0.78, 1.0]))
	var img := Image.create(tw, th, false, Image.FORMAT_RGBA8)
	var fill_color := _to_color(raw_col, Color(0.28, 0.56, 0.78, 1.0))
	img.fill(fill_color)
	var tex := ImageTexture.create_from_image(img)
	var atlas := TileSetAtlasSource.new()
	atlas.texture = tex
	atlas.texture_region_size = Vector2i(tw, th)
	atlas.create_tile(Vector2i(0, 0))
	var ts := TileSet.new()
	ts.tile_size = Vector2i(tw, th)
	ts.add_source(atlas, 0)
	layer.tile_set = ts


func _op_apply_semantic_colors(params: Dictionary) -> Dictionary:
	# Pure in-memory StandardMaterial3D via material_override, zero ResourceSaver.save() calls
	var targets: Array = params.get("targets", [])
	if targets.is_empty() and params.has("node_path"):
		targets = [{
			"node_path": params.get("node_path"),
			"color": params.get("albedo_color", [0.4, 0.65, 0.85, 1.0]),
			"material_override": params.get("material_override", null),
		}]
	var palette: Dictionary = params.get("palette", {})
	var applied := 0
	for item in targets:
		var np := ""
		var col := Color(0.5, 0.7, 0.85, 1.0)
		var rough := float(params.get("roughness", 0.65))
		var target: Node = null
		if item is String:
			np = item
			target = resolve_node(np)
			if target != null and target.has_meta("harness_role"):
				var role := str(target.get_meta("harness_role"))
				if palette.has(role):
					col = _to_color(palette[role], col)
		elif item is Dictionary:
			var item_dict: Dictionary = item
			np = str(item_dict.get("node_path", ""))
			target = resolve_node(np)
			var mat_spec: Variant = item_dict.get("material_override", null)
			if mat_spec is Dictionary:
				var ms: Dictionary = mat_spec
				if ms.has("albedo_color"):
					col = _to_color(ms["albedo_color"], col)
				if ms.has("roughness") and ms["roughness"] != null:
					rough = float(ms["roughness"])
			elif item_dict.has("albedo_color"):
				col = _to_color(item_dict["albedo_color"], col)
			elif item_dict.has("color"):
				col = _to_color(item_dict["color"], col)
			elif item_dict.has("role") and palette.has(str(item_dict["role"])):
				col = _to_color(palette[str(item_dict["role"])], col)
			elif target != null and target.has_meta("harness_role"):
				var t_role := str(target.get_meta("harness_role"))
				if palette.has(t_role):
					col = _to_color(palette[t_role], col)
			if item_dict.has("roughness") and item_dict["roughness"] != null:
				rough = float(item_dict["roughness"])
		if target == null:
			continue
		var mat := StandardMaterial3D.new()
		mat.albedo_color = col
		mat.roughness = rough
		if target is GeometryInstance3D:
			(target as GeometryInstance3D).material_override = mat
			applied += 1
		elif target is CSGShape3D:
			(target as CSGShape3D).material_override = mat
			applied += 1
	return {"success": true, "data": {"applied": applied, "resources_written": _resources_written_count}}


func _op_set_material_parameter(params: Dictionary) -> Dictionary:
	var target := resolve_node(str(params.get("node_path", "")))
	if target == null:
		return {"success": false, "error": "Node not found"}
	var prop := str(params.get("property_name", "albedo_color"))
	var mat: Material = null
	if target is GeometryInstance3D:
		mat = (target as GeometryInstance3D).material_override
		if mat == null:
			mat = StandardMaterial3D.new()
			(target as GeometryInstance3D).material_override = mat
	if mat == null:
		return {"success": false, "error": "Target node has no GeometryInstance3D material"}
	var val: Variant = params.get("value", null)
	if prop == "albedo_color" and val is Array:
		mat.set(prop, _to_color(val, Color.WHITE))
	else:
		mat.set(prop, val)
	return {"success": true, "data": {"node_path": _canonical_node_path(target), "property_name": prop, "resources_written": _resources_written_count}}


func _op_create_canvas_material_2d(params: Dictionary) -> Dictionary:
	var target := resolve_node(str(params.get("node_path", "")))
	if not (target is CanvasItem):
		return {"success": false, "error": "Target CanvasItem not found"}
	var mat := CanvasItemMaterial.new()
	var mode_str := str(params.get("blend_mode", "mix")).to_lower()
	if mode_str == "add":
		mat.blend_mode = CanvasItemMaterial.BLEND_MODE_ADD
	elif mode_str == "sub":
		mat.blend_mode = CanvasItemMaterial.BLEND_MODE_SUB
	(target as CanvasItem).material = mat
	return {"success": true, "data": {"node_path": _canonical_node_path(target), "resources_written": _resources_written_count}}


func _op_set_light_3d(params: Dictionary) -> Dictionary:
	var target := resolve_node(str(params.get("node_path", "")))
	if not (target is Light3D):
		return {"success": false, "error": "Light3D not found"}
	var l3 := target as Light3D
	if params.has("light_energy"):
		l3.light_energy = float(params["light_energy"])
	if params.has("light_color"):
		l3.light_color = _to_color(params["light_color"], l3.light_color)
	if params.has("shadow_enabled"):
		l3.shadow_enabled = bool(params["shadow_enabled"])
	return {"success": true, "data": {"node_path": _canonical_node_path(l3), "light_energy": l3.light_energy}}


func _op_world_env_3d(action: String, params: Dictionary) -> Dictionary:
	var target := resolve_node(str(params.get("node_path", "")))
	if not (target is WorldEnvironment):
		return {"success": false, "error": "WorldEnvironment not found"}
	var we := target as WorldEnvironment
	if we.environment == null:
		we.environment = Environment.new()
	var env := we.environment
	if action == "update_world_environment":
		if params.has("ambient_light_energy"):
			env.ambient_light_energy = float(params["ambient_light_energy"])
		if params.has("fog_enabled"):
			env.fog_enabled = bool(params["fog_enabled"])
	else:
		var sky_mat := ProceduralSkyMaterial.new()
		if params.has("sky_top_color"):
			sky_mat.sky_top_color = _to_color(params["sky_top_color"], sky_mat.sky_top_color)
		if params.has("sky_horizon_color"):
			sky_mat.sky_horizon_color = _to_color(params["sky_horizon_color"], sky_mat.sky_horizon_color)
		var sky := Sky.new()
		sky.sky_material = sky_mat
		env.background_mode = Environment.BG_SKY
		env.sky = sky
	return {"success": true, "data": {"node_path": _canonical_node_path(we)}}


func _op_set_light_2d(params: Dictionary) -> Dictionary:
	var target := resolve_node(str(params.get("node_path", "")))
	if not (target is Light2D):
		return {"success": false, "error": "Light2D not found"}
	var l2 := target as Light2D
	if params.has("energy"):
		l2.energy = float(params["energy"])
	if params.has("color"):
		l2.color = _to_color(params["color"], l2.color)
	if l2 is PointLight2D and params.has("texture_scale"):
		(l2 as PointLight2D).texture_scale = float(params["texture_scale"])
	return {"success": true, "data": {"node_path": _canonical_node_path(l2), "energy": l2.energy}}


func _op_create_canvas_modulate(params: Dictionary) -> Dictionary:
	var parent := resolve_node(str(params.get("parent_path", "")))
	if parent == null:
		return {"success": false, "error": "Parent node not found"}
	var cm := CanvasModulate.new()
	cm.name = str(params.get("node_name", "CanvasModulate"))
	cm.color = _to_color(params.get("color", [0.45, 0.5, 0.65, 1.0]), Color(0.45, 0.5, 0.65, 1.0))
	parent.add_child(cm)
	_set_owner_recursive(cm, get_scene_root())
	_apply_harness_metadata(cm, params)
	return {"success": true, "data": {"node_path": _canonical_node_path(cm)}}


func _op_set_collision_layer_mask(params: Dictionary) -> Dictionary:
	var target := resolve_node(str(params.get("node_path", "")))
	if target == null:
		return {"success": false, "error": "Node not found"}
	if params.has("collision_layer"):
		target.set("collision_layer", int(params["collision_layer"]))
	if params.has("collision_mask"):
		target.set("collision_mask", int(params["collision_mask"]))
	return {"success": true, "data": {"node_path": _canonical_node_path(target)}}


func _op_animation(action: String, params: Dictionary) -> Dictionary:
	if action == "create_animation_player":
		var parent := resolve_node(str(params.get("parent_path", "")))
		if parent == null:
			return {"success": false, "error": "Parent node not found"}
		var ap := AnimationPlayer.new()
		ap.name = str(params.get("node_name", "AnimationPlayer"))
		parent.add_child(ap)
		_set_owner_recursive(ap, get_scene_root())
		return {"success": true, "data": {"node_path": _canonical_node_path(ap)}}
	var ap_node := resolve_node(str(params.get("node_path", "")))
	if not (ap_node is AnimationPlayer):
		return {"success": false, "error": "AnimationPlayer not found"}
	var player := ap_node as AnimationPlayer
	var anim_name := str(params.get("animation_name", "default"))
	if action == "play_animation":
		player.play(anim_name)
		return {"success": true, "data": {"playing": anim_name}}
	# add_animation_track
	var track_path := str(params.get("track_path", "")).strip_edges()
	if track_path.is_empty():
		return {"success": false, "error": "Missing track_path for add_animation_track"}
	var lib: AnimationLibrary = null
	if player.has_animation_library(""):
		lib = player.get_animation_library("")
	else:
		lib = AnimationLibrary.new()
		player.add_animation_library("", lib)
	var anim: Animation = null
	if lib.has_animation(anim_name):
		anim = lib.get_animation(anim_name)
	else:
		anim = Animation.new()
		lib.add_animation(anim_name, anim)
	var track_idx: int = anim.add_track(Animation.TYPE_VALUE)
	anim.track_set_path(track_idx, NodePath(track_path))
	var keyframes: Array = params.get("keyframes", []) if params.get("keyframes", []) is Array else []
	var max_t := anim.length
	for kf in keyframes:
		var t := 0.0
		var v: Variant = null
		if kf is Dictionary:
			var kd: Dictionary = kf
			t = float(kd.get("time", 0.0))
			v = kd.get("value", null)
		elif kf is Array and (kf as Array).size() >= 2:
			var ka: Array = kf
			t = float(ka[0])
			v = ka[1]
		else:
			continue
		anim.track_insert_key(track_idx, t, v)
		if t > max_t:
			max_t = t
	anim.length = maxf(0.1, max_t)
	return {"success": true, "data": {"animation_name": anim_name, "track_index": track_idx, "keyframe_count": keyframes.size()}}


func _op_delete_nodes(params: Dictionary) -> Dictionary:
	var targets: Array = params.get("node_paths", [])
	if params.has("node_path") and targets.is_empty():
		targets = [str(params["node_path"])]
	var nodes_to_delete: Array[Node] = []
	for item in targets:
		var np := str(item)
		var lock_info := query_node_lock(np)
		var lock_val := str(lock_info.get("lock", "editable"))
		if lock_val in ["locked", "protected"]:
			return {"success": false, "code": "HARNESS_NODE_LOCKED", "error": "Node is protected/locked: " + np}
		var node := resolve_node(np)
		if node != null and node != get_scene_root():
			var desc_info: Dictionary = _collect_descendant_locks(node)
			var desc_locks: Array = desc_info.get("locks", [])
			if not desc_locks.is_empty():
				var first_lock: Dictionary = desc_locks[0]
				return {
					"success": false,
					"code": "HARNESS_NODE_LOCKED",
					"error": "Cannot delete '%s': descendant '%s' is protected/locked (%s)." % [np, str(first_lock.get("node_path", "")), str(first_lock.get("lock", "locked"))],
				}
			nodes_to_delete.append(node)

	var deleted: Array[String] = []
	for node in nodes_to_delete:
		if is_instance_valid(node):
			var cpath := _canonical_node_path(node)
			if node.get_parent() != null:
				node.get_parent().remove_child(node)
			node.queue_free()
			deleted.append(cpath)
	return {"success": true, "data": {"deleted": deleted}}


func _op_delete_resources(params: Dictionary) -> Dictionary:
	var paths: Array = params.get("resource_paths", [])
	var removed: Array[String] = []
	for item in paths:
		var rp := str(item).strip_edges()
		if not is_valid_res_path(rp, true):
			return {"success": false, "code": "SOURCE_OUTSIDE_LOCK", "error": "Invalid delete path: " + rp}
		if FileAccess.file_exists(rp):
			var abs_path := ProjectSettings.globalize_path(rp)
			if DirAccess.remove_absolute(abs_path) == OK:
				removed.append(rp)
	return {"success": true, "data": {"deleted_resources": removed}}


func _op_write_script(action: String, params: Dictionary) -> Dictionary:
	var res_path := str(params.get("res_path", params.get("script_path", params.get("file_path", "")))).strip_edges()
	if not is_valid_res_path(res_path, true):
		return {"success": false, "code": "SOURCE_OUTSIDE_LOCK", "error": "Path violates res:// write lock: " + res_path}
	var existed := FileAccess.file_exists(res_path)
	var old_content := FileAccess.get_file_as_string(res_path) if existed else ""
	var content := ""
	if action == "edit_gdscript" and params.has("old_text") and params.has("new_text") and not params.has("content"):
		if not existed:
			return {"success": false, "error": "Target script not found: " + res_path}
		var old_text := str(params["old_text"])
		var new_text := str(params["new_text"])
		var pos := old_content.find(old_text)
		if pos == -1:
			return {"success": false, "error": "old_text not found in script: " + res_path}
		content = old_content.substr(0, pos) + new_text + old_content.substr(pos + old_text.length())
	else:
		content = str(params.get("content", ""))
	# Backup into active transactions for rollback
	for tx_id in _tx_slots.keys():
		var slot: Dictionary = _tx_slots[tx_id]
		var backups: Dictionary = slot["file_backups"]
		if not backups.has(res_path):
			backups[res_path] = {"existed": existed, "content": old_content}
	var ok := _write_text_file_raw(res_path, content)
	if not ok:
		return {"success": false, "error": "Failed to write script: " + res_path}
	return {"success": true, "data": {"res_path": res_path, "sha256": _sha256_text(content)}}


func _op_validate_gdscript_syntax(params: Dictionary) -> Dictionary:
	var code := str(params.get("code", ""))
	if code.strip_edges().is_empty():
		return {"success": false, "error": "Missing code for validate_gdscript_syntax"}
	var script := GDScript.new()
	script.source_code = code
	var err: Error = script.reload()
	return {"success": true, "data": {"valid": err == OK, "error_code": err}}


func _op_eval_gdscript_expr(params: Dictionary) -> Dictionary:
	var expr_text := str(params.get("expression", "")).strip_edges()
	if expr_text.is_empty():
		return {"success": false, "error": "Missing expression"}
	var expr := Expression.new()
	var parse_err: Error = expr.parse(expr_text)
	if parse_err != OK:
		return {"success": false, "error": "Expression parse error: " + expr.get_error_text()}
	# Execute without base instance to restrict to pure expressions/math
	var val: Variant = expr.execute([], null, false)
	if expr.has_execute_failed():
		return {"success": false, "error": "Expression execution failed: " + expr.get_error_text()}
	return {"success": true, "data": {"expression": expr_text, "value": _to_json_value(val)}}


func _op_get_script_diagnostics(params: Dictionary) -> Dictionary:
	var res_path := str(params.get("res_path", "")).strip_edges()
	if res_path.is_empty():
		return {"success": true, "data": {"diagnostics": []}}
	if not is_valid_res_path(res_path, false) or not FileAccess.file_exists(res_path):
		return {"success": false, "error": "Script not found or invalid res:// path: " + res_path}
	var src := FileAccess.get_file_as_string(res_path)
	var script := GDScript.new()
	script.source_code = src
	var err: Error = script.reload()
	var diags: Array[Dictionary] = []
	if err != OK:
		diags.append({"file": res_path, "line": 1, "severity": "error", "message": "GDScript reload error code: " + str(err)})
	return {"success": true, "data": {"res_path": res_path, "valid": err == OK, "diagnostics": diags}}


func _op_undo() -> Dictionary:
	if _undo_redo != null:
		if _undo_redo.has_method("undo"):
			var ok_direct: bool = bool(_undo_redo.undo())
			return {"success": ok_direct, "data": {"undone": ok_direct}}
		var root: Node = get_scene_root()
		if root != null and _undo_redo.has_method("get_object_history_id") and _undo_redo.has_method("get_history_undo_redo"):
			var hist_id: int = int(_undo_redo.get_object_history_id(root))
			var ur: UndoRedo = _undo_redo.get_history_undo_redo(hist_id)
			if ur != null and ur.has_undo():
				var ok_ur: bool = bool(ur.undo())
				return {"success": ok_ur, "data": {"undone": ok_ur}}
		return {"success": false, "error": "Nothing to undo in EditorUndoRedoManager"}
	if _undo_stack.is_empty():
		return {"success": false, "error": "Undo stack is empty"}
	var cur_snap: Dictionary = _capture_tree_snapshot(get_scene_root())
	var prev_snap: Dictionary = _undo_stack.pop_back()
	_redo_stack.append(cur_snap)
	_restore_tree_snapshot(prev_snap)
	return {"success": true, "data": {"undone": true}}


func _op_redo() -> Dictionary:
	if _undo_redo != null:
		if _undo_redo.has_method("redo"):
			var ok_direct: bool = bool(_undo_redo.redo())
			return {"success": ok_direct, "data": {"redone": ok_direct}}
		var root: Node = get_scene_root()
		if root != null and _undo_redo.has_method("get_object_history_id") and _undo_redo.has_method("get_history_undo_redo"):
			var hist_id: int = int(_undo_redo.get_object_history_id(root))
			var ur: UndoRedo = _undo_redo.get_history_undo_redo(hist_id)
			if ur != null and ur.has_redo():
				var ok_ur: bool = bool(ur.redo())
				return {"success": ok_ur, "data": {"redone": ok_ur}}
		return {"success": false, "error": "Nothing to redo in EditorUndoRedoManager"}
	if _redo_stack.is_empty():
		return {"success": false, "error": "Redo stack is empty"}
	var cur_snap: Dictionary = _capture_tree_snapshot(get_scene_root())
	var nxt_snap: Dictionary = _redo_stack.pop_back()
	_undo_stack.append(cur_snap)
	_restore_tree_snapshot(nxt_snap)
	return {"success": true, "data": {"redone": true}}


func _op_find_resources(params: Dictionary) -> Dictionary:
	var root_path := str(params.get("root_path", "res://")).strip_edges()
	if not is_valid_res_path(root_path, false):
		return {"success": false, "error": "Invalid res:// root_path"}
	var ext := str(params.get("extension", "")).strip_edges().to_lower()
	var found: Array[String] = []
	_scan_res_dir(root_path, ext, found, 0)
	return {"success": true, "data": {"resources": found, "count": found.size()}}


func _op_open_scene(params: Dictionary) -> Dictionary:
	var scene_path := str(params.get("scene_path", "")).strip_edges()
	if not is_valid_res_path(scene_path, false):
		return {"success": false, "error": "Invalid res:// scene_path"}
	if _editor_interface != null:
		_editor_interface.open_scene_from_path(scene_path)
		return {"success": true, "data": {"open_scene": scene_path}}
	if _host_tree != null:
		var err := _host_tree.change_scene_to_file(scene_path)
		return {"success": err == OK, "data": {"open_scene": scene_path}}
	return {"success": false, "error": "No SceneTree available to open scene."}


func resolve_node(node_path: String) -> Node:
	var root := get_scene_root()
	if root == null:
		return null
	var clean := node_path.strip_edges()
	if clean.is_empty() or clean == "." or clean == "/root":
		return root
	if clean == "/root/" + root.name or clean == root.name:
		return root
	if clean.begins_with("/root/" + root.name + "/"):
		var rel := clean.substr(("/root/" + root.name + "/").length())
		return root.get_node_or_null(NodePath(rel))
	if clean.begins_with("/root/"):
		var rel2 := clean.substr("/root/".length())
		var parts := rel2.split("/", false)
		if parts.size() >= 2:
			var sub := "/".join(parts.slice(1))
			return root.get_node_or_null(NodePath(sub))
	return root.get_node_or_null(NodePath(clean))


func is_valid_res_path(path: String, forbid_protected_addon: bool) -> bool:
	var clean := path.strip_edges().replace("\\", "/")
	if clean.is_empty() or clean.contains("\u0000"):
		return false
	if not clean.begins_with("res://"):
		return false
	var rel := clean.substr("res://".length())
	if rel.begins_with("/") or rel.contains(":"):
		return false
	var parts := rel.split("/", false)
	var norm_parts: Array[String] = []
	for seg in parts:
		if seg == ".":
			continue
		if seg == "..":
			return false
		norm_parts.append(seg)
	if norm_parts.is_empty():
		return false
	var normalized := "res://" + "/".join(norm_parts)
	if forbid_protected_addon:
		var lower := normalized.to_lower()
		var prot := PROTECTED_ADDON_PREFIX.trim_suffix("/").to_lower()
		if lower == prot or lower.begins_with(prot + "/"):
			return false
	return true


func _canonical_node_path(node: Node) -> String:
	var root := get_scene_root()
	if root == null or node == root:
		return "/root/" + (root.name if root != null else "Main")
	var rel := str(root.get_path_to(node))
	if rel == "." or rel.is_empty():
		return "/root/" + root.name
	return "/root/" + root.name + "/" + rel


func _collect_descendant_locks(node: Node) -> Dictionary:
	var desc_count := 0
	var locks: Array[Dictionary] = []
	var stack: Array[Node] = []
	for c in node.get_children():
		stack.append(c)
	while not stack.is_empty():
		var cur: Node = stack.pop_front()
		desc_count += 1
		var lk := str(cur.get_meta("harness_lock", "editable")).strip_edges().to_lower()
		if lk in ["locked", "protected"]:
			locks.append({"node_path": _canonical_node_path(cur), "lock": lk})
		for sub in cur.get_children():
			stack.append(sub)
	return {"descendant_count": desc_count, "locks": locks}


func _build_node_snapshot(node: Node, requested_path: String) -> Dictionary:
	var children: Array[String] = []
	var csg_count := 0
	for c in node.get_children():
		children.append(str(c.name))
		if c is CSGShape3D:
			csg_count += 1
	var desc_info: Dictionary = _collect_descendant_locks(node)
	var desc_locks: Array = desc_info.get("locks", [])
	var tile_count := 0
	if node is TileMapLayer:
		tile_count = (node as TileMapLayer).get_used_cells().size()
	var mat_color: Variant = null
	if node is GeometryInstance3D and (node as GeometryInstance3D).material_override is StandardMaterial3D:
		var sm := (node as GeometryInstance3D).material_override as StandardMaterial3D
		mat_color = _color_to_array(sm.albedo_color)
	var snap := {
		"exists": true,
		"node_path": _canonical_node_path(node),
		"requested_path": requested_path,
		"node_type": node.get_class(),
		"child_count": children.size(),
		"children": children,
		"descendant_count": int(desc_info.get("descendant_count", 0)),
		"csg_shape_count": csg_count,
		"tile_cell_count": tile_count,
		"material_override_color": mat_color,
		"harness_lock": str(node.get_meta("harness_lock", "editable")),
		"has_locked_descendant": not desc_locks.is_empty(),
		"descendant_locks": desc_locks,
	}
	if node is Node3D:
		var n3 := node as Node3D
		snap["position"] = _vec3_to_array(n3.position)
		snap["rotation_degrees"] = _vec3_to_array(n3.rotation_degrees)
		snap["scale"] = _vec3_to_array(n3.scale)
	elif node is Node2D:
		var n2 := node as Node2D
		snap["position_2d"] = _vec2_to_array(n2.position)
		snap["rotation_degrees"] = n2.rotation_degrees
		snap["scale_2d"] = _vec2_to_array(n2.scale)
	return snap


func _capture_tree_snapshot(root: Node) -> Dictionary:
	if root == null:
		return {"valid": false}
	var packed := PackedScene.new()
	var err := packed.pack(root)
	return {"valid": err == OK, "packed": packed, "scene_file_path": String(root.scene_file_path)}


func _restore_tree_snapshot(snap: Dictionary) -> void:
	if not bool(snap.get("valid", false)):
		return
	var packed: PackedScene = snap.get("packed", null)
	if packed == null:
		return
	var current_root := get_scene_root()
	if current_root == null:
		return
	var parent := current_root.get_parent()
	var restored := packed.instantiate()
	if restored == null or parent == null:
		return
	var prev_scene_path := str(snap.get("scene_file_path", ""))
	if not prev_scene_path.is_empty():
		restored.scene_file_path = prev_scene_path
	var idx := current_root.get_index()
	parent.remove_child(current_root)
	current_root.queue_free()
	parent.add_child(restored)
	parent.move_child(restored, idx)
	_set_owner_recursive(restored, restored)
	if _host_tree != null:
		_host_tree.current_scene = restored
	if _editor_interface != null and _editor_interface.has_method("mark_scene_as_unsaved"):
		_editor_interface.mark_scene_as_unsaved()


func _apply_tree_snapshot_deferred(snap: Dictionary) -> void:
	_restore_tree_snapshot(snap)


func _instantiate_node_type(type_name: String) -> Node:
	match type_name:
		"Node3D":
			return Node3D.new()
		"MeshInstance3D":
			return MeshInstance3D.new()
		"CSGCombiner3D":
			return CSGCombiner3D.new()
		"CSGBox3D":
			return CSGBox3D.new()
		"CSGCylinder3D":
			return CSGCylinder3D.new()
		"CSGPolygon3D":
			return CSGPolygon3D.new()
		"StaticBody3D":
			return StaticBody3D.new()
		"CharacterBody3D":
			return CharacterBody3D.new()
		"Area3D":
			return Area3D.new()
		"CollisionShape3D":
			return CollisionShape3D.new()
		"DirectionalLight3D":
			return DirectionalLight3D.new()
		"OmniLight3D":
			return OmniLight3D.new()
		"SpotLight3D":
			return SpotLight3D.new()
		"Camera3D":
			return Camera3D.new()
		"WorldEnvironment":
			return WorldEnvironment.new()
		"NavigationRegion3D":
			return NavigationRegion3D.new()
		"Node2D":
			return Node2D.new()
		"StaticBody2D":
			return StaticBody2D.new()
		"CharacterBody2D":
			return CharacterBody2D.new()
		"Area2D":
			return Area2D.new()
		"CollisionShape2D":
			return CollisionShape2D.new()
		"CollisionPolygon2D":
			return CollisionPolygon2D.new()
		"Polygon2D":
			return Polygon2D.new()
		"Sprite2D":
			return Sprite2D.new()
		"TileMapLayer":
			return TileMapLayer.new()
		"PointLight2D":
			return PointLight2D.new()
		"DirectionalLight2D":
			return DirectionalLight2D.new()
		"CanvasModulate":
			return CanvasModulate.new()
		"Marker2D":
			return Marker2D.new()
		"Line2D":
			return Line2D.new()
		"Camera2D":
			return Camera2D.new()
		"NavigationRegion2D":
			return NavigationRegion2D.new()
		"AnimationPlayer":
			return AnimationPlayer.new()
		_:
			return null


func _has_material_override_param(params: Dictionary) -> bool:
	return (params.has("material_override") and params["material_override"] is Dictionary) or params.has("color") or params.has("albedo_color")


func _build_material_from_params(params: Dictionary) -> StandardMaterial3D:
	var mat := StandardMaterial3D.new()
	var col := Color(0.6, 0.7, 0.8, 1.0)
	var rough := 0.65
	if params.has("material_override") and params["material_override"] is Dictionary:
		var ms: Dictionary = params["material_override"]
		if ms.has("albedo_color"):
			col = _to_color(ms["albedo_color"], col)
		if ms.has("roughness") and ms["roughness"] != null:
			rough = float(ms["roughness"])
	elif params.has("albedo_color"):
		col = _to_color(params["albedo_color"], col)
	elif params.has("color"):
		col = _to_color(params["color"], col)
	if params.has("roughness") and params["roughness"] != null:
		rough = float(params["roughness"])
	mat.albedo_color = col
	mat.roughness = rough
	return mat


func _apply_harness_metadata(node: Node, params: Dictionary) -> void:
	for key in [
		"harness_studio",
		"harness_prefix",
		"harness_id",
		"harness_kind",
		"harness_floor",
		"harness_role",
		"harness_lock",
		"harness_dim",
		"harness_mode",
		"harness_dim_tag",
		"harness_openings",
	]:
		if params.has(key):
			node.set_meta(key, params[key])
	if params.has("meta") and params["meta"] is Dictionary:
		var meta_dict: Dictionary = params["meta"]
		for mk in meta_dict.keys():
			node.set_meta(str(mk), meta_dict[mk])
	if params.has("groups") and params["groups"] is Array:
		for g in params["groups"]:
			node.add_to_group(str(g), true)


func _set_owner_recursive(node: Node, owner_root: Node) -> void:
	if owner_root == null or node == owner_root:
		return
	node.owner = owner_root
	for c in node.get_children():
		_set_owner_recursive(c, owner_root)


func _parse_csg_operation(op: String) -> CSGShape3D.Operation:
	var low := op.strip_edges().to_lower()
	if low in ["subtraction", "subtract", "operation_subtraction"]:
		return CSGShape3D.OPERATION_SUBTRACTION
	if low in ["intersection", "intersect", "operation_intersection"]:
		return CSGShape3D.OPERATION_INTERSECTION
	return CSGShape3D.OPERATION_UNION


func _dump_scene_tree(node: Node, depth: int, max_depth: int) -> Dictionary:
	if node == null:
		return {}
	var out := {
		"name": str(node.name),
		"type": node.get_class(),
		"path": _canonical_node_path(node),
		"children": [],
	}
	if depth < max_depth:
		for c in node.get_children():
			out["children"].append(_dump_scene_tree(c, depth + 1, max_depth))
	return out


func _count_nodes(node: Node) -> int:
	if node == null:
		return 0
	var count := 1
	for c in node.get_children():
		count += _count_nodes(c)
	return count


func _scan_res_dir(dir_path: String, ext: String, out: Array[String], depth: int) -> void:
	if depth > 8 or out.size() >= 256:
		return
	var da := DirAccess.open(dir_path)
	if da == null:
		return
	da.list_dir_begin()
	var entry := da.get_next()
	while not entry.is_empty():
		if not entry.begins_with("."):
			var full := dir_path.path_join(entry)
			if da.current_is_dir():
				_scan_res_dir(full, ext, out, depth + 1)
			elif ext.is_empty() or entry.to_lower().ends_with(ext):
				out.append(full)
		entry = da.get_next()
	da.list_dir_end()


func _write_text_file_raw(res_path: String, content: String) -> bool:
	var dir_path := res_path.get_base_dir()
	var abs_dir := ProjectSettings.globalize_path(dir_path)
	if not DirAccess.dir_exists_absolute(abs_dir):
		DirAccess.make_dir_recursive_absolute(abs_dir)
	var fa := FileAccess.open(res_path, FileAccess.WRITE)
	if fa == null:
		return false
	fa.store_string(content)
	fa.close()
	return true


func _remove_file_if_exists(res_path: String) -> void:
	if FileAccess.file_exists(res_path):
		DirAccess.remove_absolute(ProjectSettings.globalize_path(res_path))


func _sha256_text(text: String) -> String:
	var ctx := HashingContext.new()
	ctx.start(HashingContext.HASH_SHA256)
	ctx.update(text.to_utf8_buffer())
	return ctx.finish().hex_encode()


func _godot_version_string() -> String:
	var info := Engine.get_version_info()
	return "%d.%d.%d" % [int(info.get("major", 4)), int(info.get("minor", 6)), int(info.get("patch", 0))]


func _append_log(severity: String, message: String) -> void:
	_logs.append({"severity": severity, "message": message, "msec": Time.get_ticks_msec()})
	if _logs.size() > 200:
		_logs.pop_front()


func _to_vec3(raw: Variant, fallback: Vector3) -> Vector3:
	if raw is Vector3:
		return raw
	if raw is Array and raw.size() >= 3:
		return Vector3(float(raw[0]), float(raw[1]), float(raw[2]))
	if raw is Dictionary:
		return Vector3(float(raw.get("x", fallback.x)), float(raw.get("y", fallback.y)), float(raw.get("z", fallback.z)))
	return fallback


func _to_vec2(raw: Variant, fallback: Vector2) -> Vector2:
	if raw is Vector2:
		return raw
	if raw is Array and raw.size() >= 2:
		return Vector2(float(raw[0]), float(raw[1]))
	if raw is Dictionary:
		return Vector2(float(raw.get("x", fallback.x)), float(raw.get("y", fallback.y)))
	return fallback


func _to_color(raw: Variant, fallback: Color) -> Color:
	if raw is Color:
		return raw
	if raw is Array and raw.size() >= 3:
		var a := float(raw[3]) if raw.size() >= 4 else 1.0
		return Color(float(raw[0]), float(raw[1]), float(raw[2]), a)
	return fallback


func _vec3_to_array(v: Vector3) -> Array[float]:
	return [v.x, v.y, v.z]


func _vec2_to_array(v: Vector2) -> Array[float]:
	return [v.x, v.y]


func _color_to_array(c: Color) -> Array[float]:
	return [c.r, c.g, c.b, c.a]


func _to_json_value(v: Variant) -> Variant:
	if v is Vector3:
		return _vec3_to_array(v as Vector3)
	if v is Vector2:
		return _vec2_to_array(v as Vector2)
	if v is Color:
		return _color_to_array(v as Color)
	return v
