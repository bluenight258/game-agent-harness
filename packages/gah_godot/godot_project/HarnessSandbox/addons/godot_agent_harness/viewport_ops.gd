@tool
extends RefCounted


static func is_headless_rendering() -> bool:
	return DisplayServer.get_name() == "headless"


func start_capture(
	host_node: Node,
	scene_root: Node,
	params: Dictionary,
	on_complete: Callable,
) -> Dictionary:
	if is_headless_rendering():
		return {
			"accepted": false,
			"immediate": {
				"success": false,
				"code": "HEADLESS_RENDERING_UNAVAILABLE",
				"error": "Godot --headless uses Dummy renderer without GPU framebuffer.",
			},
		}

	if host_node == null or not is_instance_valid(host_node):
		return {
			"accepted": false,
			"immediate": {
				"success": false,
				"code": "CAPTURE_HOST_UNAVAILABLE",
				"error": "Plugin host node unavailable for SubViewport capture.",
			},
		}

	var dimension := str(params.get("dimension", "3d")).strip_edges().to_lower()
	if dimension != "2d" and dimension != "3d":
		dimension = "3d"
	var width := clampi(int(params.get("width", 960)), 64, 4096)
	var height := clampi(int(params.get("height", 540)), 64, 4096)
	var camera_pose: Dictionary = {}
	if params.has("camera_pose") and params["camera_pose"] is Dictionary:
		camera_pose = params["camera_pose"]

	var sub_vp := SubViewport.new()
	sub_vp.name = "HarnessCaptureSubViewport"
	sub_vp.size = Vector2i(width, height)
	sub_vp.render_target_update_mode = SubViewport.UPDATE_ONCE
	sub_vp.transparent_bg = false

	var base_vp: Viewport = scene_root.get_viewport() if scene_root != null and is_instance_valid(scene_root) else host_node.get_viewport()
	if dimension == "2d":
		if base_vp != null and base_vp.world_2d != null:
			sub_vp.world_2d = base_vp.world_2d
		var cam2d := Camera2D.new()
		cam2d.name = "HarnessCaptureCamera2D"
		if camera_pose.has("position") and camera_pose["position"] is Array:
			var pos_arr: Array = camera_pose["position"]
			if pos_arr.size() >= 2:
				cam2d.position = Vector2(float(pos_arr[0]), float(pos_arr[1]))
		if camera_pose.has("zoom") and camera_pose["zoom"] is Array:
			var z_arr: Array = camera_pose["zoom"]
			if z_arr.size() >= 2:
				cam2d.zoom = Vector2(maxf(0.05, float(z_arr[0])), maxf(0.05, float(z_arr[1])))
		cam2d.enabled = true
		sub_vp.add_child(cam2d)
		cam2d.make_current()
	else:
		if base_vp != null and base_vp.world_3d != null:
			sub_vp.world_3d = base_vp.world_3d
		var cam3d := Camera3D.new()
		cam3d.name = "HarnessCaptureCamera3D"
		var pos := Vector3(5.5, 4.5, 7.5)
		if camera_pose.has("position") and camera_pose["position"] is Array:
			var p_arr: Array = camera_pose["position"]
			if p_arr.size() >= 3:
				pos = Vector3(float(p_arr[0]), float(p_arr[1]), float(p_arr[2]))
		cam3d.position = pos
		if camera_pose.has("fov"):
			cam3d.fov = clampf(float(camera_pose["fov"]), 10.0, 170.0)
		sub_vp.add_child(cam3d)
		if camera_pose.has("look_at") and camera_pose["look_at"] is Array:
			var la: Array = camera_pose["look_at"]
			if la.size() >= 3:
				var target := Vector3(float(la[0]), float(la[1]), float(la[2]))
				if not target.is_equal_approx(pos):
					cam3d.look_at(target, Vector3.UP)
		elif camera_pose.has("rotation_degrees") and camera_pose["rotation_degrees"] is Array:
			var rot: Array = camera_pose["rotation_degrees"]
			if rot.size() >= 3:
				cam3d.rotation_degrees = Vector3(float(rot[0]), float(rot[1]), float(rot[2]))
		else:
			if not pos.is_zero_approx():
				cam3d.look_at(Vector3.ZERO, Vector3.UP)
		cam3d.current = true

	host_node.add_child(sub_vp)

	var cb: Callable = func() -> void:
		var result: Dictionary = {}
		if is_instance_valid(sub_vp):
			var tex: Texture2D = sub_vp.get_texture()
			var img: Image = tex.get_image() if tex != null else null
			if img != null and not img.is_empty():
				var png_buf: PackedByteArray = img.save_png_to_buffer()
				result = {
					"success": true,
					"png_base64": Marshalls.raw_to_base64(png_buf),
					"width": img.get_width(),
					"height": img.get_height(),
					"dimension": dimension,
				}
			else:
				result = {
					"success": false,
					"code": "CAPTURE_EMPTY_FRAME",
					"error": "SubViewport produced empty image.",
				}
			sub_vp.queue_free()
		else:
			result = {
				"success": false,
				"code": "CAPTURE_ABORTED",
				"error": "SubViewport freed before frame_post_draw.",
			}
		on_complete.call(result)

	RenderingServer.frame_post_draw.connect(cb, CONNECT_ONE_SHOT)
	return {"accepted": true}
