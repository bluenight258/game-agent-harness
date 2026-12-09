extends SceneTree

const SceneOpsScript = preload("res://addons/godot_agent_harness/scene_ops.gd")
const ViewportOpsScript = preload("res://addons/godot_agent_harness/viewport_ops.gd")
const SyncOpsScript = preload("res://addons/godot_agent_harness/sync_ops.gd")


func _init() -> void:
	call_deferred("_run_cli")


func _run_cli() -> void:
	var args := OS.get_cmdline_user_args()
	if args.is_empty():
		args = OS.get_cmdline_args()

	var check_only := false
	var command_json := ""
	var command_file := ""
	var result_file := ""
	var scene_path := ""

	var i := 0
	while i < args.size():
		var arg := str(args[i])
		if arg == "--check-only":
			check_only = true
		elif arg == "--command-json" and i + 1 < args.size():
			i += 1
			command_json = str(args[i])
		elif arg == "--command-file" and i + 1 < args.size():
			i += 1
			command_file = str(args[i])
		elif arg == "--result-file" and i + 1 < args.size():
			i += 1
			result_file = str(args[i])
		elif arg == "--scene" and i + 1 < args.size():
			i += 1
			scene_path = str(args[i])
		i += 1

	var target_scene := scene_path
	if target_scene.is_empty():
		target_scene = str(ProjectSettings.get_setting("application/run/main_scene", "res://scenes/demo_3d.tscn"))
	if not target_scene.is_empty() and ResourceLoader.exists(target_scene):
		var packed := ResourceLoader.load(target_scene) as PackedScene
		if packed != null:
			var inst := packed.instantiate()
			if inst != null:
				inst.scene_file_path = target_scene
				root.add_child(inst)
				current_scene = inst
				await process_frame

	var scene_ops := SceneOpsScript.new()
	scene_ops.setup(null, null, self)
	var sync_ops := SyncOpsScript.new()

	var output: Dictionary = {"success": true, "mode": "headless"}
	if check_only:
		output["check_only"] = true
		output["state"] = scene_ops.get_runtime_state()
		_emit_result(output, result_file)
		quit(0)
		return

	var payload_obj: Variant = null
	if not command_json.is_empty():
		payload_obj = JSON.parse_string(command_json)
	elif not command_file.is_empty() and FileAccess.file_exists(command_file):
		var raw := FileAccess.get_file_as_string(command_file)
		payload_obj = JSON.parse_string(raw)

	if payload_obj is Dictionary:
		output = _dispatch_single(payload_obj as Dictionary, scene_ops, sync_ops)
	elif payload_obj is Array:
		var results: Array[Dictionary] = []
		var all_ok := true
		for item in payload_obj:
			if item is Dictionary:
				var single_res := _dispatch_single(item as Dictionary, scene_ops, sync_ops)
				results.append(single_res)
				if not bool(single_res.get("success", false)):
					all_ok = false
		output = {"success": all_ok, "results": results}
	else:
		output = {"success": false, "error": "Missing or invalid --command-json / --command-file payload."}

	_emit_result(output, result_file)
	quit(0 if bool(output.get("success", false)) else 1)


func _dispatch_single(cmd: Dictionary, scene_ops: RefCounted, sync_ops: RefCounted) -> Dictionary:
	var op := str(cmd.get("op", "execute")).strip_edges().to_lower()
	var action := str(cmd.get("action", "")).strip_edges().to_lower()
	if action.is_empty() and op != "execute":
		action = op
	var params: Dictionary = cmd.get("params", {}) if cmd.get("params", {}) is Dictionary else {}

	if op == "capture" or action in ["capture_viewport", "capture_viewport_png", "capture_orbit_turntable"]:
		return {
			"success": false,
			"code": "HEADLESS_RENDERING_UNAVAILABLE",
			"error": "Godot --headless uses Dummy renderer without GPU framebuffer.",
		}
	if op == "state" or action == "get_state":
		return {"success": true, "data": scene_ops.get_runtime_state()}
	if op == "read_property":
		return scene_ops.read_property(str(cmd.get("node_path", params.get("node_path", ""))), str(cmd.get("property_name", params.get("property_name", ""))))
	if op == "query_node_lock":
		return scene_ops.query_node_lock(str(cmd.get("node_path", params.get("node_path", ""))))
	if op == "tx_begin":
		return scene_ops.begin_transaction(str(cmd.get("label", params.get("label", "Headless Transaction"))))
	if op == "tx_end":
		return scene_ops.end_transaction(str(cmd.get("tx_id", params.get("tx_id", ""))), bool(cmd.get("commit", params.get("commit", true))))
	if op == "save_scene":
		return scene_ops.save_scene(cmd.get("scene_path", params.get("scene_path", null)))
	if op == "save_resources":
		var rp: Array = cmd.get("resource_paths", params.get("resource_paths", []))
		return scene_ops.save_resources(rp)
	if op == "sync_probe":
		return sync_ops.probe_scene_nodes(
			scene_ops.get_scene_root(),
			str(cmd.get("prefix", params.get("prefix", ""))),
			bool(cmd.get("include_untagged", params.get("include_untagged", false))),
			int(cmd.get("max_nodes", params.get("max_nodes", 240))),
		)
	return scene_ops.execute(action, params)


func _emit_result(payload: Dictionary, result_file: String) -> void:
	var encoded := JSON.stringify(payload)
	if not result_file.is_empty():
		var fa := FileAccess.open(result_file, FileAccess.WRITE)
		if fa != null:
			fa.store_string(encoded)
			fa.close()
	print("GODOT_HARNESS_RESULT:" + encoded)
