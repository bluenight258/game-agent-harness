"""Reusable opaque-box helpers, schema validators, HTTP stubs, and builders for tests/e2e."""

from __future__ import annotations

import dataclasses
import inspect
import json
import subprocess
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator, Mapping, Sequence

import jsonschema
import pytest

from tests.e2e._harness_loader import (
    ContractKind,
    HarnessContractError,
    load_symbol,
    require_symbol,
)

_MISSING = object()


def build_schema_validators() -> SimpleNamespace:
    """Build independent Draft 2020-12 jsonschema validators from PROJECT.md contracts."""
    schemas: dict[str, dict[str, Any]] = {
        "task_entry": {
            "type": "object",
            "required": [
                "id",
                "title",
                "milestone",
                "status",
                "acceptance_criteria",
                "verified_evidence",
            ],
            "properties": {
                "id": {"type": "string", "minLength": 1},
                "title": {"type": "string", "minLength": 1},
                "milestone": {"type": "string", "minLength": 1},
                "status": {
                    "type": "string",
                    "enum": ["pending", "in_progress", "done", "blocked"],
                },
                "acceptance_criteria": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "verified_evidence": {"type": ["string", "null"]},
            },
            "additionalProperties": True,
        },
        "tool_call_request": {
            "type": "object",
            "required": ["call_id", "tool_name", "toolset", "arguments"],
            "properties": {
                "call_id": {"type": "string", "minLength": 1},
                "tool_name": {"type": "string", "minLength": 1},
                "toolset": {"type": "string", "minLength": 1},
                "arguments": {"type": "object"},
                "batch_count": {"type": "integer", "minimum": 1},
                "is_homogeneous": {"type": "boolean"},
                "caller_step": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": True,
        },
        "write_verification_result": {
            "type": "object",
            "required": [
                "before",
                "after",
                "diff",
                "verified",
                "transaction_label",
                "saved",
            ],
            "properties": {
                "before": {},
                "after": {},
                "diff": {"type": "object"},
                "verified": {"type": "boolean"},
                "transaction_label": {"type": "string"},
                "saved": {"type": "boolean"},
            },
            "additionalProperties": True,
        },
        "compile_diagnostic": {
            "type": "object",
            "required": ["file", "line", "severity", "message"],
            "properties": {
                "file": {"type": "string", "minLength": 1},
                "line": {"type": "integer", "minimum": 0},
                "severity": {"type": "string", "enum": ["error", "warning"]},
                "message": {"type": "string", "minLength": 1},
            },
            "additionalProperties": True,
        },
        "mcp_tools_list": {
            "type": "object",
            "required": ["tools"],
            "properties": {
                "tools": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["name", "description", "inputSchema"],
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "description": {"type": "string"},
                            "inputSchema": {"type": "object"},
                        },
                        "additionalProperties": True,
                    },
                }
            },
            "additionalProperties": True,
        },
        "system_tools_request": {
            "type": "object",
            "required": ["action", "payload"],
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "health",
                        "acquire_lease",
                        "release_lease",
                        "tasks_snapshot",
                        "log_tail",
                    ],
                },
                "payload": {"type": "object"},
            },
            "additionalProperties": False,
        },
    }

    validators = {
        name: jsonschema.Draft202012Validator(schema)
        for name, schema in schemas.items()
    }

    def _validate(name: str, payload: Any) -> None:
        validators[name].validate(to_plain_value(payload))

    def _is_valid(name: str, payload: Any) -> bool:
        return validators[name].is_valid(to_plain_value(payload))

    return SimpleNamespace(
        schemas=schemas,
        validators=validators,
        validate=_validate,
        is_valid=_is_valid,
        validate_task_entry=lambda p: _validate("task_entry", p),
        validate_tool_call_request=lambda p: _validate("tool_call_request", p),
        validate_write_verification_result=lambda p: _validate(
            "write_verification_result", p
        ),
        validate_compile_diagnostic=lambda p: _validate("compile_diagnostic", p),
        validate_mcp_tools_list=lambda p: _validate("mcp_tools_list", p),
        validate_system_tools_request=lambda p: _validate("system_tools_request", p),
    )


def to_plain_value(obj: Any) -> Any:
    """Convert dataclasses or model objects into plain JSON-serializable structures."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {k: to_plain_value(v) for k, v in dataclasses.asdict(obj).items()}
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        return to_plain_value(obj.model_dump())
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return to_plain_value(obj.to_dict())
    if isinstance(obj, Mapping):
        return {k: to_plain_value(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain_value(v) for v in obj]
    return obj


def extract_field(obj: Any, *names: str, default: Any = _MISSING) -> Any:
    """Read the first matching attribute or mapping key from obj."""
    if obj is None:
        if default is not _MISSING:
            return default
        raise KeyError(f"Cannot extract {names} from None")

    for name in names:
        if isinstance(obj, Mapping) and name in obj:
            return obj[name]
        if hasattr(obj, name):
            return getattr(obj, name)

    if default is not _MISSING:
        return default
    raise KeyError(f"None of fields {names!r} found on {type(obj).__name__}: {obj!r}")


def resolve_first_symbol(
    module: str,
    candidates: Sequence[str],
    *,
    kind: ContractKind = "any",
    required_attrs: tuple[str, ...] = (),
) -> Any:
    """Try candidate symbol names in module; fail loudly if none resolve."""
    errors: list[str] = []
    for candidate in candidates:
        try:
            return load_symbol(
                module,
                candidate,
                kind=kind,
                required_attrs=required_attrs,
            )
        except HarnessContractError as exc:
            errors.append(str(exc))
    pytest.fail(
        f"[CONTRACT_MISSING] Could not resolve any of {list(candidates)} from '{module}':\n"
        + "\n".join(f"  - {e}" for e in errors),
        pytrace=False,
    )


def call_with_accepted_kwargs(target: Any, /, *args: Any, **candidate_kwargs: Any) -> Any:
    """Invoke target passing only keyword parameters accepted by its signature."""
    sig = inspect.signature(target)
    accepts_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if accepts_var_kw:
        return target(*args, **candidate_kwargs)
    filtered = {
        k: v
        for k, v in candidate_kwargs.items()
        if (param := sig.parameters.get(k)) is not None
        and param.kind
        in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    }
    return target(*args, **filtered)


def make_tool_call_request(
    *,
    call_id: str = "call-001",
    tool_name: str = "set_actor_location",
    toolset: str = "level_actors",
    arguments: dict[str, Any] | None = None,
    batch_count: int = 1,
    is_homogeneous: bool = False,
    caller_step: int = 0,
    **extra: Any,
) -> Any:
    """Construct ue_harness.models.ToolCallRequest lazily."""
    cls = require_symbol("ue_harness.models", "ToolCallRequest", kind="class")
    kwargs = {
        "call_id": call_id,
        "tool_name": tool_name,
        "toolset": toolset,
        "arguments": {} if arguments is None else arguments,
        "batch_count": batch_count,
        "is_homogeneous": is_homogeneous,
        "caller_step": caller_step,
        **extra,
    }
    return call_with_accepted_kwargs(cls, **kwargs)


def make_budget_config(**overrides: Any) -> Any:
    """Construct ue_harness.models.BudgetConfig lazily."""
    cls = require_symbol("ue_harness.models", "BudgetConfig", kind="class")
    return call_with_accepted_kwargs(cls, **overrides)


def create_sim_adapter(
    workspace: Path | None = None,
    *,
    state_file: Path | None = None,
    seed: int = 42,
    **extra: Any,
) -> Any:
    """Instantiate ue_harness.adapters.sim_adapter.SimUEAdapter lazily."""
    sim_cls = require_symbol(
        "ue_harness.adapters.sim_adapter", "SimUEAdapter", kind="class"
    )
    resolved_state = state_file
    if resolved_state is None and workspace is not None:
        resolved_state = workspace / ".harness" / "state" / "sim_ue_state.json"

    candidates = {
        "state_file": resolved_state,
        "state_path": resolved_state,
        "persist_path": resolved_state,
        "workspace_root": workspace,
        "workspace": workspace,
        "project_root": workspace,
        "seed": seed,
        **extra,
    }
    clean_candidates = {k: v for k, v in candidates.items() if v is not None}
    return call_with_accepted_kwargs(sim_cls, **clean_candidates)


def create_orchestrator(
    workspace: Path,
    *,
    adapter: Any = None,
    budget_config: Any = None,
    **extra: Any,
) -> SimpleNamespace:
    """Lazily resolve and wire the real 5-layer Orchestrator + components."""
    sim_adapter = adapter if adapter is not None else create_sim_adapter(workspace)
    override_cfg = extra.pop("config", None)
    if budget_config is not None:
        budget_cfg = budget_config
    elif override_cfg is not None and getattr(override_cfg, "budget", None) is not None:
        budget_cfg = getattr(override_cfg, "budget")
    else:
        budget_cfg = make_budget_config()

    harness_cfg_cls = require_symbol(
        "ue_harness.config", "HarnessConfig", kind="class"
    )
    harness_cfg = (
        override_cfg
        if override_cfg is not None
        else call_with_accepted_kwargs(harness_cfg_cls, budget=budget_cfg)
    )

    orch_cls = resolve_first_symbol(
        "ue_harness.gateway.orchestrator",
        ("Orchestrator", "HarnessOrchestrator", "AgentOrchestrator"),
        kind="class",
    )
    schema_cls = resolve_first_symbol(
        "ue_harness.gateway.schema_validator",
        ("SchemaValidator", "IntentSchemaValidator"),
        kind="class",
    )
    risk_cls = resolve_first_symbol(
        "ue_harness.gateway.risk_gate",
        ("RiskGate", "RiskPolicyGate"),
        kind="class",
    )
    budget_cls = resolve_first_symbol(
        "ue_harness.gateway.budget",
        ("BudgetTracker", "BudgetManager", "BudgetGuard", "BudgetController"),
        kind="class",
    )
    scheduler_cls = resolve_first_symbol(
        "ue_harness.scheduler.serial_dispatcher",
        ("SerialDispatcher", "SerialCommandDispatcher", "SerialScheduler"),
        kind="class",
    )
    tx_cls = resolve_first_symbol(
        "ue_harness.transactions.tx_middleware",
        ("TransactionMiddleware", "TxMiddleware"),
        kind="class",
    )
    readback_fn = require_symbol(
        "ue_harness.transactions.readback",
        "evaluate_write_readback",
        kind="callable",
    )
    readback: Any = readback_fn
    for candidate in ("ReadbackVerifier", "WriteReadbackVerifier", "SilentNoOpVerifier"):
        try:
            readback_cls = load_symbol(
                "ue_harness.transactions.readback", candidate, kind="class"
            )
            readback = call_with_accepted_kwargs(
                readback_cls, adapter=sim_adapter, engine_adapter=sim_adapter
            )
            break
        except HarnessContractError:
            continue

    schema_kwargs: dict[str, Any] = {
        "workspace_root": workspace,
        "workspace": workspace,
    }
    strict_registry = extract_field(
        harness_cfg, "strict_tool_registry", "strict_registry", default=None
    )
    if strict_registry is not None:
        schema_kwargs["strict_registry"] = strict_registry
        schema_kwargs["strict_tool_registry"] = strict_registry
    schema_validator = call_with_accepted_kwargs(schema_cls, **schema_kwargs)

    risk_kwargs: dict[str, Any] = {
        "workspace_root": workspace,
        "workspace": workspace,
    }
    destructive_threshold = extract_field(
        harness_cfg,
        "destructive_asset_threshold",
        "destructive_asset_count_threshold",
        default=None,
    )
    if destructive_threshold is not None:
        risk_kwargs["destructive_asset_threshold"] = destructive_threshold
        risk_kwargs["destructive_asset_count_threshold"] = destructive_threshold
    risk_gate = call_with_accepted_kwargs(risk_cls, **risk_kwargs)

    budget = call_with_accepted_kwargs(
        budget_cls, config=budget_cfg, budget_config=budget_cfg
    )

    scheduler_kwargs: dict[str, Any] = {
        "adapter": sim_adapter,
        "engine_adapter": sim_adapter,
    }
    collision_policy = extract_field(
        harness_cfg, "scheduler_collision_policy", "collision_policy", default=None
    )
    if collision_policy is not None:
        scheduler_kwargs["collision_policy"] = collision_policy
        scheduler_kwargs["scheduler_collision_policy"] = collision_policy
    batch_threshold = extract_field(
        harness_cfg, "batch_threshold", "batch_homogeneous_threshold", default=None
    )
    if batch_threshold is not None:
        scheduler_kwargs["batch_threshold"] = batch_threshold
        scheduler_kwargs["batch_homogeneous_threshold"] = batch_threshold
    scheduler = call_with_accepted_kwargs(scheduler_cls, **scheduler_kwargs)
    tx_params = inspect.signature(tx_cls).parameters
    tx_kwargs: dict[str, Any] = {
        "adapter": sim_adapter,
        "engine_adapter": sim_adapter,
    }
    if any(name in tx_params for name in ("readback_verifier", "readback", "verifier")):
        tx_kwargs["readback_verifier"] = readback
        tx_kwargs["readback"] = readback
        tx_kwargs["verifier"] = readback
    tx_middleware = call_with_accepted_kwargs(tx_cls, **tx_kwargs)

    orchestrator = call_with_accepted_kwargs(
        orch_cls,
        adapter=sim_adapter,
        engine_adapter=sim_adapter,
        workspace_root=workspace,
        workspace=workspace,
        schema_validator=schema_validator,
        risk_gate=risk_gate,
        budget=budget,
        budget_guard=budget,
        budget_tracker=budget,
        budget_config=budget_cfg,
        config=harness_cfg,
        scheduler=scheduler,
        serial_dispatcher=scheduler,
        dispatcher=scheduler,
        tx_middleware=tx_middleware,
        transaction_middleware=tx_middleware,
        readback=readback,
        readback_verifier=readback,
        **extra,
    )

    return SimpleNamespace(
        orchestrator=orchestrator,
        adapter=sim_adapter,
        schema_validator=schema_validator,
        risk_gate=risk_gate,
        budget=budget,
        budget_config=budget_cfg,
        config=harness_cfg,
        scheduler=scheduler,
        tx_middleware=tx_middleware,
        readback=readback,
    )


def dispatch_tool_call(orchestrator: Any, request: Any) -> Any:
    """Invoke the primary public dispatch/execute method on an Orchestrator."""
    candidates = (
        "handle_tool_call",
        "execute",
        "dispatch",
        "handle",
        "run_tool",
        "submit",
        "process",
    )
    for method_name in candidates:
        fn = getattr(orchestrator, method_name, None)
        if callable(fn):
            return fn(request)
    pytest.fail(
        f"[CONTRACT_MISSING] Orchestrator {type(orchestrator).__name__} exposes none of "
        + "/".join(candidates),
        pytrace=False,
    )


def make_instrumented_adapter(
    delegate: Any,
    *,
    delay_by_action: Mapping[str, float] | None = None,
    raise_on_actions: Mapping[str, Exception] | None = None,
    silent_noop_properties: set[str] | None = None,
    drop_object_after_write: set[str] | None = None,
) -> Any:
    """Wrap a real UEEngineAdapter in an ABC-compliant observer for concurrency & fault tests."""
    base_cls = require_symbol("ue_harness.adapters.base", "UEEngineAdapter", kind="class")

    delay_map = dict(delay_by_action or {})
    raise_map = dict(raise_on_actions or {})
    noop_props = set(silent_noop_properties or set())
    drop_objs = set(drop_object_after_write or set())

    class InstrumentedUEAdapter(base_cls):  # type: ignore[misc,valid-type]
        def __init__(self) -> None:
            self._delegate = delegate
            self._lock = threading.Lock()
            self.active_count = 0
            self.max_observed_concurrent = 0
            self.call_log: list[dict[str, Any]] = []
            self.intervals: list[dict[str, Any]] = []

        def _record_call(self, method: str, detail: Any = None) -> None:
            with self._lock:
                self.call_log.append(
                    {"method": method, "detail": detail, "ts": time.monotonic()}
                )

        def connect(self) -> Any:
            self._record_call("connect")
            return self._delegate.connect()

        def get_state(self) -> Any:
            self._record_call("get_state")
            return self._delegate.get_state()

        def execute_serial(
            self, action: str, params: dict[str, Any], timeout_s: float = 30.0
        ) -> Any:
            with self._lock:
                self.active_count += 1
                if self.active_count > self.max_observed_concurrent:
                    self.max_observed_concurrent = self.active_count
            start = time.monotonic()
            tag = params.get("call_id") or params.get("task_id") or action
            try:
                self._record_call("execute_serial", {"action": action, "params": params})
                if action in delay_map:
                    time.sleep(delay_map[action])
                elif "__default__" in delay_map:
                    time.sleep(delay_map["__default__"])
                if action in raise_map:
                    raise raise_map[action]
                prop_name = params.get("property_name") or params.get("property")
                if prop_name and prop_name in noop_props:
                    # Simulate UE silent no-op: return success-like result without delegating write
                    try:
                        res_cls: Any = load_symbol(
                            "ue_harness.models", "AdapterResult", kind="class"
                        )
                    except HarnessContractError:
                        res_cls = SimpleNamespace
                    return call_with_accepted_kwargs(
                        res_cls,
                        success=True,
                        ok=True,
                        action=action,
                        data={"silent_noop_injected": True},
                    )
                res = self._delegate.execute_serial(action, params, timeout_s)
                obj_path = params.get("actor_path") or params.get("object_path")
                if obj_path and obj_path in drop_objs:
                    if hasattr(self._delegate, "remove_object"):
                        self._delegate.remove_object(obj_path)
                return res
            finally:
                end = time.monotonic()
                with self._lock:
                    self.active_count -= 1
                    self.intervals.append(
                        {"tag": tag, "action": action, "start": start, "end": end}
                    )

        def read_property(self, object_path: str, property_name: str) -> Any:
            self._record_call(
                "read_property",
                {"object_path": object_path, "property_name": property_name},
            )
            return self._delegate.read_property(object_path, property_name)

        def begin_transaction(self, label: str) -> str:
            self._record_call("begin_transaction", {"label": label})
            return self._delegate.begin_transaction(label)

        def end_transaction(self, tx_id: str, commit: bool) -> None:
            self._record_call("end_transaction", {"tx_id": tx_id, "commit": commit})
            return self._delegate.end_transaction(tx_id, commit)

        def modify_object(self, object_path: str) -> bool:
            self._record_call("modify_object", {"object_path": object_path})
            return self._delegate.modify_object(object_path)

        def save_assets(self, asset_paths: list[str]) -> Any:
            self._record_call("save_assets", {"asset_paths": list(asset_paths)})
            return self._delegate.save_assets(asset_paths)

        def save_current_level(self) -> Any:
            self._record_call("save_current_level")
            return self._delegate.save_current_level()

        def query_source_control(self, paths: list[str]) -> Any:
            self._record_call("query_source_control", {"paths": list(paths)})
            return self._delegate.query_source_control(paths)

        def checkout_or_add(self, paths: list[str]) -> Any:
            self._record_call("checkout_or_add", {"paths": list(paths)})
            return self._delegate.checkout_or_add(paths)

        def serialize_blueprint(
            self, asset_path: str, depth: str, max_nodes: int = 5000
        ) -> dict[str, Any]:
            self._record_call(
                "serialize_blueprint",
                {"asset_path": asset_path, "depth": depth, "max_nodes": max_nodes},
            )
            return self._delegate.serialize_blueprint(asset_path, depth, max_nodes)

        def __getattr__(self, item: str) -> Any:
            return getattr(self._delegate, item)

    return InstrumentedUEAdapter()


@contextmanager
def LocalLoopbackHTTPStub(
    port: int,
    *,
    routes: Mapping[str, Callable[[str, dict[str, Any] | None], tuple[int, dict[str, Any]]]]
    | None = None,
    delay_s: float = 0.0,
) -> Iterator[SimpleNamespace]:
    """Run a deterministic 127.0.0.1 ThreadingHTTPServer stub on an ephemeral port."""
    requests_received: list[dict[str, Any]] = []
    req_lock = threading.Lock()
    state: dict[str, Any] = {
        "is_pie_active": False,
        "pie_instance": 0,
        "properties": {
            "/Game/Maps/Main.Main:PersistentLevel.Cube_1": {
                "RelativeLocation": [0.0, 0.0, 0.0]
            },
            "/Game/Maps/UEDPIE_0_Main.Main:PersistentLevel.Cube_1": {
                "RelativeLocation": [111.0, 222.0, 333.0]
            },
        },
    }
    custom_routes = dict(routes or {})

    class StubHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _handle(self, method: str) -> None:
            if delay_s > 0:
                time.sleep(delay_s)
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_body = self.rfile.read(length) if length > 0 else b""
            parsed_body: dict[str, Any] | None = None
            if raw_body:
                try:
                    parsed_body = json.loads(raw_body.decode("utf-8"))
                except Exception:
                    parsed_body = {"_raw": raw_body.decode("utf-8", errors="replace")}

            with req_lock:
                requests_received.append(
                    {
                        "method": method,
                        "path": self.path,
                        "headers": dict(self.headers),
                        "body": parsed_body,
                    }
                )

            if self.path in custom_routes:
                status, payload = custom_routes[self.path](method, parsed_body)
            elif self.path == "/health" or self.path == "/remote/info":
                status, payload = 200, {
                    "ok": True,
                    "healthy": True,
                    "engine": "UE5.8.4-Stub",
                    "is_pie_active": state["is_pie_active"],
                }
            elif self.path == "/mcp":
                body = parsed_body or {}
                rpc_method = body.get("method", "")
                rpc_id = body.get("id", 1)
                if rpc_method == "initialize":
                    result = {"protocolVersion": "2025-03-26", "capabilities": {}}
                elif rpc_method == "tools/list":
                    result = {"tools": [{"name": "list_toolsets", "description": "stub", "inputSchema": {"type": "object"}}]}
                elif rpc_method == "tools/call":
                    params = body.get("params") or {}
                    result = {
                        "content": [{"type": "text", "text": json.dumps({"ok": True, "tool": params.get("name")})}],
                        "ok": True,
                        "tool": params.get("name"),
                        "arguments": params.get("arguments", {}),
                    }
                else:
                    result = {"ok": True, "echo": body}
                status, payload = 200, {"jsonrpc": "2.0", "id": rpc_id, "result": result}
            elif self.path == "/remote/object/property":
                body = parsed_body or {}
                obj_path = body.get("objectPath") or body.get("object_path") or ""
                prop_name = body.get("propertyName") or body.get("property_name") or ""
                access = str(body.get("access", "READ_ACCESS")).upper()
                if "WRITE" in access and "propertyValue" in body:
                    state["properties"].setdefault(obj_path, {})[prop_name] = body["propertyValue"]
                val = state["properties"].get(obj_path, {}).get(prop_name)
                status, payload = 200, {
                    "ok": True,
                    "objectPath": obj_path,
                    "propertyName": prop_name,
                    "propertyValue": val,
                    prop_name: val,
                }
            else:
                status, payload = 404, {"ok": False, "error": f"Unknown path: {self.path}"}

            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

        def do_PUT(self) -> None:
            self._handle("PUT")

    server = ThreadingHTTPServer(("127.0.0.1", port), StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(
            base_url=f"http://127.0.0.1:{port}",
            mcp_url=f"http://127.0.0.1:{port}/mcp",
            remote_control_url=f"http://127.0.0.1:{port}",
            requests_received=requests_received,
            state=state,
            server=server,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def init_temp_git_repo(repo_dir: Path) -> Path:
    """Initialize a temporary git repository with initial UE C++ files for F-11 tests."""
    (repo_dir / "Source" / "HarnessSandbox").mkdir(parents=True, exist_ok=True)
    (repo_dir / "Source" / "HarnessSandbox" / "HarnessSandbox.Build.cs").write_text(
        "using UnrealBuildTool;\npublic class HarnessSandbox : ModuleRules {}\n",
        encoding="utf-8",
    )
    (repo_dir / "Source" / "HarnessSandbox" / "SampleActor.h").write_text(
        "#pragma once\n#include \"GameFramework/Actor.h\"\nclass ASampleActor : public AActor {};\n",
        encoding="utf-8",
    )
    (repo_dir / "Source" / "HarnessSandbox" / "SampleActor.cpp").write_text(
        "#include \"SampleActor.h\"\nvoid ASampleActor::Tick(float DeltaTime) { (void)DeltaTime; }\n",
        encoding="utf-8",
    )

    for cmd in (
        ["git", "init"],
        ["git", "config", "user.name", "E2E Tester"],
        ["git", "config", "user.email", "e2e@example.invalid"],
        ["git", "add", "."],
        ["git", "commit", "-m", "Initial UE C++ baseline"],
    ):
        subprocess.run(
            cmd,
            cwd=repo_dir,
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
    return repo_dir


def build_temp_aaif_workspace(
    root: Path,
    *,
    agents_line_count: int = 100,
    skill_body_lines: int = 80,
) -> Path:
    """Create a compliant temporary AAIF workspace for F-14/F-16 boundary tests."""
    skills = (
        "ue5-level-and-blueprint-authoring",
        "ue5-cpp-build-and-verify",
        "ue5-asset-audit-and-p4",
    )
    for rel_dir in (
        "docs/architecture",
        "docs/conventions",
        "docs/workflows",
        "docs/pitfalls",
        "Scripts/harness",
    ):
        (root / rel_dir).mkdir(parents=True, exist_ok=True)

    for doc_rel in (
        "docs/architecture/module-boundaries.md",
        "docs/conventions/asset-naming.md",
        "docs/workflows/pie-testing-guide.md",
        "docs/pitfalls/ue5-known-gotchas.md",
    ):
        (root / doc_rel).write_text(f"# {doc_rel}\n\nVerified reference doc.\n", encoding="utf-8")

    base_agents_lines = [
        "# AGENTS.md — UE5 Agent Harness",
        "",
        "## Mission & Core Constraints",
        "- Left-handed coordinate convention: Z-up / X-forward / Y-right.",
        "- Game Thread serial execution only.",
        "- Network endpoints strictly bind 127.0.0.1.",
        "",
        "## Toolchain Registry",
        "- Host Python: `.\\.venv\\Scripts\\python.exe`",
        "- Cold Build: `pwsh Scripts/harness/build_with_lease.ps1`",
        "- Data Validation: `UnrealEditor-Cmd.exe HarnessSandbox.uproject -run=DataValidation -ProjectOnly -unattended -nosplash -NullRHI`",
        "- Automation Tests: `.\\.venv\\Scripts\\python.exe Scripts/harness/run_automation_tests.py`",
        "- Visual Capture: `UnrealEditor-Cmd.exe HarnessSandbox.uproject -RenderOffScreen -unattended -nosplash`",
        "- Skill Validator: `.\\.venv\\Scripts\\python.exe -m ue_harness.skill_validator`",
        "",
        "## Judgment Boundaries",
        "- NEVER: Edit assets without Source Control checkout; mutate without ScopedEditorTransaction + Modify(); use EditorLevelLibrary; bind non-127.0.0.1.",
        "- ASK: Delete or Fix Up Redirectors > 10 .uasset files; edit DefaultEngine.ini or .uproject.",
        "- ALWAYS: Read back properties after writes; save dirty packages outside PIE.",
        "",
        "## Available Skills",
        "- `ue5-level-and-blueprint-authoring`",
        "- `ue5-cpp-build-and-verify`",
        "- `ue5-asset-audit-and-p4`",
        "",
        "## Context Map",
        "- [Module Boundaries](docs/architecture/module-boundaries.md)",
        "- [Asset Naming](docs/conventions/asset-naming.md)",
        "- [PIE Testing Guide](docs/workflows/pie-testing-guide.md)",
        "- [UE5 Known Gotchas](docs/pitfalls/ue5-known-gotchas.md)",
    ]
    if agents_line_count <= len(base_agents_lines):
        agents_lines = base_agents_lines[:agents_line_count]
    else:
        agents_lines = base_agents_lines + [
            f"- Guidance note {idx}"
            for idx in range(len(base_agents_lines) + 1, agents_line_count + 1)
        ]
    agents_text = "\n".join(agents_lines) + "\n"
    (root / "AGENTS.md").write_text(agents_text, encoding="utf-8")
    (root / "CLAUDE.md").write_text(agents_text, encoding="utf-8")

    for skill in skills:
        skill_dir = root / ".agents" / "skills" / skill
        claude_skill_dir = root / ".claude" / "skills" / skill
        for base in (skill_dir, claude_skill_dir):
            (base / "references").mkdir(parents=True, exist_ok=True)
            (base / "scripts").mkdir(parents=True, exist_ok=True)
            (base / "evals").mkdir(parents=True, exist_ok=True)
            (base / "references" / "guide.md").write_text("# Guide\n", encoding="utf-8")
            (base / "scripts" / "safe_batch_template.py").write_text(
                "def run():\n    return 'EditorActorSubsystem'\n",
                encoding="utf-8",
            )
            evals_payload = {
                "skill": skill,
                "trigger_boundary_tests": [
                    {"id": "pos-1", "prompt": f"run {skill} task 1", "should_trigger": True},
                    {"id": "pos-2", "prompt": f"run {skill} task 2", "should_trigger": True},
                    {"id": "pos-3", "prompt": f"run {skill} task 3", "should_trigger": True},
                    {"id": "neg-1", "prompt": "unrelated cooking recipe", "should_trigger": False},
                    {"id": "neg-2", "prompt": "write poem about rain", "should_trigger": False},
                ],
                "output_quality_evals": [
                    {"id": f"qual-{i}", "prompt": f"quality case {i}", "assertions": ["ok"]}
                    for i in range(1, 6)
                ],
            }
            (base / "evals" / "evals.json").write_text(
                json.dumps(evals_payload, indent=2), encoding="utf-8"
            )
            body_lines = [
                f"# {skill}",
                "",
                "- Reference: [Guide](references/guide.md)",
                "- Script: [Safe Batch](scripts/safe_batch_template.py)",
            ]
            while len(body_lines) < skill_body_lines:
                body_lines.append(f"Step detail {len(body_lines) + 1}")
            skill_md = (
                "---\n"
                f"name: {skill}\n"
                f"description: Use when executing {skill} workflows in UE 5.8.4.\n"
                "---\n\n"
                + "\n".join(body_lines[:skill_body_lines])
                + "\n"
            )
            (base / "SKILL.md").write_text(skill_md, encoding="utf-8")

    return root
