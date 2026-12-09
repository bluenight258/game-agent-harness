@tool
extends RefCounted

const SceneOpsScript = preload("res://addons/godot_agent_harness/scene_ops.gd")
const ViewportOpsScript = preload("res://addons/godot_agent_harness/viewport_ops.gd")
const SyncOpsScript = preload("res://addons/godot_agent_harness/sync_ops.gd")

const BIND_HOST := "127.0.0.1"

var _plugin_node: Node = null
var _editor_interface: Variant = null
var _undo_redo: Variant = null

var _scene_ops: RefCounted = null
var _viewport_ops: RefCounted = null
var _sync_ops: RefCounted = null

# Dual independent TCPServers (strictly separate ports to prevent byte pre-read breaking WebSocketPeer.accept_stream)
var _http_server: TCPServer = TCPServer.new()
var _ws_server: TCPServer = TCPServer.new()

var _http_port: int = 19090
var _ws_port: int = 19091
var _running: bool = false

var _http_clients: Array[Dictionary] = []
var _ws_peers: Array[WebSocketPeer] = []


func setup(plugin_node: Node, editor_interface: Variant, undo_redo: Variant) -> void:
	_plugin_node = plugin_node
	_editor_interface = editor_interface
	_undo_redo = undo_redo
	_scene_ops = SceneOpsScript.new()
	_scene_ops.setup(editor_interface, undo_redo, plugin_node.get_tree() if plugin_node != null else null)
	_viewport_ops = ViewportOpsScript.new()
	_sync_ops = SyncOpsScript.new()


func start(http_port: int = 19090, ws_port: int = 19091) -> bool:
	stop()
	_http_port = http_port
	_ws_port = ws_port
	var http_err := _http_server.listen(_http_port, BIND_HOST)
	if http_err != OK:
		return false
	var ws_err := _ws_server.listen(_ws_port, BIND_HOST)
	if ws_err != OK:
		_http_server.stop()
		return false
	_running = true
	return true


func stop() -> void:
	_running = false
	for c in _http_clients:
		var peer: StreamPeerTCP = c.get("peer", null)
		if peer != null:
			peer.disconnect_from_host()
	_http_clients.clear()
	for ws in _ws_peers:
		ws.close()
	_ws_peers.clear()
	if _http_server.is_listening():
		_http_server.stop()
	if _ws_server.is_listening():
		_ws_server.stop()


func poll(_delta: float) -> void:
	if not _running:
		return
	_poll_http_accept()
	_poll_http_clients()
	_poll_ws_accept()
	_poll_ws_peers()


func _poll_http_accept() -> void:
	while _http_server.is_connection_available():
		var tcp := _http_server.take_connection()
		if tcp != null:
			tcp.set_no_delay(true)
			_http_clients.append({
				"peer": tcp,
				"buffer": PackedByteArray(),
				"pending_async": false,
				"created_msec": Time.get_ticks_msec(),
			})


func _poll_http_clients() -> void:
	var idx := _http_clients.size() - 1
	while idx >= 0:
		var entry: Dictionary = _http_clients[idx]
		var peer: StreamPeerTCP = entry["peer"]
		peer.poll()
		var status := peer.get_status()
		if status == StreamPeerTCP.STATUS_NONE or status == StreamPeerTCP.STATUS_ERROR:
			_http_clients.remove_at(idx)
			idx -= 1
			continue

		if bool(entry["pending_async"]):
			idx -= 1
			continue

		var avail := peer.get_available_bytes()
		if avail > 0:
			var res := peer.get_data(avail)
			if res[0] == OK:
				var buf: PackedByteArray = entry["buffer"]
				buf.append_array(res[1])
				entry["buffer"] = buf

		var req := _try_parse_http_request(entry["buffer"])
		if not req.is_empty():
			var keep_open := _dispatch_http_request(entry, req)
			if not keep_open:
				peer.disconnect_from_host()
				_http_clients.remove_at(idx)
		idx -= 1


func _poll_ws_accept() -> void:
	# Zero-consumption handoff: never read bytes from StreamPeerTCP before WebSocketPeer.accept_stream()
	while _ws_server.is_connection_available():
		var tcp := _ws_server.take_connection()
		if tcp != null:
			var ws := WebSocketPeer.new()
			var err := ws.accept_stream(tcp)
			if err == OK:
				_ws_peers.append(ws)


func _poll_ws_peers() -> void:
	var idx := _ws_peers.size() - 1
	while idx >= 0:
		var ws := _ws_peers[idx]
		ws.poll()
		var st := ws.get_ready_state()
		if st == WebSocketPeer.STATE_OPEN:
			while ws.get_available_packet_count() > 0:
				var pkt := ws.get_packet()
				var text := pkt.get_string_from_utf8()
				var reply := _handle_ws_message(text)
				ws.send_text(JSON.stringify(reply))
		elif st == WebSocketPeer.STATE_CLOSED:
			_ws_peers.remove_at(idx)
		idx -= 1


func _handle_ws_message(raw_text: String) -> Dictionary:
	var parsed: Variant = JSON.parse_string(raw_text)
	if not (parsed is Dictionary):
		return {"ok": false, "error": "Invalid JSON WebSocket payload"}
	var msg: Dictionary = parsed
	var msg_type := str(msg.get("type", "ping"))
	if msg_type == "ping":
		return {"ok": true, "type": "pong", "ws_port": _ws_port}
	if msg_type == "get_state":
		return {"ok": true, "type": "state", "data": _scene_ops.get_runtime_state()}
	return {"ok": true, "type": "ack", "echo": msg_type}


func broadcast_ws_event(event_type: String, payload: Dictionary) -> void:
	var frame := JSON.stringify({"type": event_type, "data": payload})
	for ws in _ws_peers:
		if ws.get_ready_state() == WebSocketPeer.STATE_OPEN:
			ws.send_text(frame)


func _try_parse_http_request(buf: PackedByteArray) -> Dictionary:
	var raw_str := buf.get_string_from_utf8()
	var header_end := raw_str.find("\r\n\r\n")
	var sep_len := 4
	if header_end == -1:
		header_end = raw_str.find("\n\n")
		sep_len = 2
	if header_end == -1:
		return {}

	var header_block := raw_str.substr(0, header_end)
	var lines := header_block.split("\n")
	if lines.is_empty():
		return {}
	var req_line := lines[0].strip_edges().split(" ", false)
	if req_line.size() < 2:
		return {}
	var method := req_line[0].to_upper()
	var path := req_line[1]

	var content_length := 0
	for i in range(1, lines.size()):
		var line := lines[i].strip_edges()
		var colon := line.find(":")
		if colon > 0:
			var k := line.substr(0, colon).strip_edges().to_lower()
			var v := line.substr(colon + 1).strip_edges()
			if k == "content-length" and v.is_valid_int():
				content_length = v.to_int()

	var header_bytes := raw_str.substr(0, header_end).to_utf8_buffer().size() + sep_len
	if buf.size() < header_bytes + content_length:
		return {}

	var body_bytes := buf.slice(header_bytes, header_bytes + content_length)
	var body_text := body_bytes.get_string_from_utf8()
	var body_json: Dictionary = {}
	if not body_text.strip_edges().is_empty():
		var parsed: Variant = JSON.parse_string(body_text)
		if parsed is Dictionary:
			body_json = parsed

	return {
		"method": method,
		"path": path,
		"body": body_json,
	}


func _dispatch_http_request(entry: Dictionary, req: Dictionary) -> bool:
	var peer: StreamPeerTCP = entry["peer"]
	var method := str(req["method"])
	var path := str(req["path"])
	var body: Dictionary = req["body"]

	if method == "GET" and path == "/health":
		var st: Dictionary = _scene_ops.get_runtime_state()
		_write_http_json(peer, 200, {
			"ok": true,
			"engine": "godot",
			"version": st.get("godot_version", "4.6.1"),
			"plugin_version": "0.1.0",
			"editor_mode": _editor_interface != null,
			"ws_port": _ws_port,
		})
		return false

	if method == "GET" and path == "/state":
		_write_http_json(peer, 200, _scene_ops.get_runtime_state())
		return false

	if method == "POST" and path == "/execute":
		var action := str(body.get("action", ""))
		var params: Dictionary = body.get("params", {}) if body.get("params", {}) is Dictionary else {}
		var tx_id := str(body.get("tx_id", ""))
		var res: Dictionary = _scene_ops.execute(action, params, tx_id)
		broadcast_ws_event("executed", {"action": action, "success": res.get("success", false)})
		_write_http_json(peer, 200, res)
		return false

	if method == "POST" and path == "/read_property":
		var res: Dictionary = _scene_ops.read_property(str(body.get("node_path", "")), str(body.get("property_name", "")))
		_write_http_json(peer, 200, res)
		return false

	if method == "POST" and path == "/tx_begin":
		var res: Dictionary = _scene_ops.begin_transaction(str(body.get("label", "Harness Transaction")))
		_write_http_json(peer, 200, res)
		return false

	if method == "POST" and path == "/tx_end":
		var res: Dictionary = _scene_ops.end_transaction(str(body.get("tx_id", "")), bool(body.get("commit", true)))
		_write_http_json(peer, 200, res)
		return false

	if method == "POST" and path == "/save_scene":
		var res: Dictionary = _scene_ops.save_scene(body.get("scene_path", null))
		_write_http_json(peer, 200, res)
		return false

	if method == "POST" and path == "/save_resources":
		var rp: Array = body.get("resource_paths", []) if body.get("resource_paths", []) is Array else []
		var res: Dictionary = _scene_ops.save_resources(rp)
		_write_http_json(peer, 200, res)
		return false

	if method == "POST" and path == "/query_node_lock":
		var res: Dictionary = _scene_ops.query_node_lock(str(body.get("node_path", "")))
		_write_http_json(peer, 200, res)
		return false

	if method == "POST" and path == "/sync_probe":
		var prefix := str(body.get("prefix", ""))
		var include_untagged := bool(body.get("include_untagged", false))
		var max_nodes := int(body.get("max_nodes", 240))
		var res: Dictionary = _sync_ops.probe_scene_nodes(_scene_ops.get_scene_root(), prefix, include_untagged, max_nodes)
		_write_http_json(peer, 200, res)
		return false

	if method == "POST" and path == "/capture":
		# Non-blocking cross-frame capture state machine via RenderingServer.frame_post_draw
		entry["pending_async"] = true
		var on_complete := func(result: Dictionary) -> void:
			if peer.get_status() == StreamPeerTCP.STATUS_CONNECTED:
				_write_http_json(peer, 200, result)
				peer.disconnect_from_host()
			var pos := _http_clients.find(entry)
			if pos >= 0:
				_http_clients.remove_at(pos)
		var start_res: Dictionary = _viewport_ops.start_capture(_plugin_node, _scene_ops.get_scene_root(), body, on_complete)
		if not bool(start_res.get("accepted", false)):
			entry["pending_async"] = false
			_write_http_json(peer, 200, start_res.get("immediate", {"success": false, "code": "HEADLESS_RENDERING_UNAVAILABLE"}))
			return false
		return true

	_write_http_json(peer, 404, {"success": false, "error": "Unknown route: " + method + " " + path})
	return false


func _write_http_json(peer: StreamPeerTCP, status_code: int, payload: Dictionary) -> void:
	var body_bytes := JSON.stringify(payload).to_utf8_buffer()
	var reason := "OK" if status_code == 200 else "Not Found"
	var header := (
		"HTTP/1.1 %d %s\r\n" % [status_code, reason]
		+ "Content-Type: application/json; charset=utf-8\r\n"
		+ "Content-Length: %d\r\n" % body_bytes.size()
		+ "Connection: close\r\n\r\n"
	)
	peer.put_data(header.to_utf8_buffer())
	peer.put_data(body_bytes)
