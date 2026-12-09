@tool
extends EditorPlugin

const HarnessServerScript = preload("res://addons/godot_agent_harness/harness_server.gd")

const DEFAULT_HTTP_PORT := 19090
const DEFAULT_WS_PORT := 19091

var _server: RefCounted = null


func _enter_tree() -> void:
	var http_port := _parse_port_env("GODOT_HARNESS_PORT", DEFAULT_HTTP_PORT)
	var ws_port := _parse_port_env("GODOT_HARNESS_WS_PORT", DEFAULT_WS_PORT)

	_server = HarnessServerScript.new()
	_server.setup(self, get_editor_interface(), get_undo_redo())
	var started: bool = _server.start(http_port, ws_port)
	if not started:
		push_warning("[godot_agent_harness] Failed to bind 127.0.0.1:%d / :%d" % [http_port, ws_port])
	set_process(true)


func _process(delta: float) -> void:
	if _server != null:
		_server.poll(delta)


func _exit_tree() -> void:
	set_process(false)
	if _server != null:
		_server.stop()
		_server = null


func get_harness_server() -> RefCounted:
	return _server


func _parse_port_env(env_name: String, fallback: int) -> int:
	var raw := OS.get_environment(env_name).strip_edges()
	if raw.is_empty() or not raw.is_valid_int():
		return fallback
	var port := raw.to_int()
	if port < 1 or port > 65535:
		return fallback
	return port
