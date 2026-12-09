"""四级渐进式蓝图序列化器（Minimal / Standard / Extended / Complete，5000 节点硬上限）。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
import copy
from typing import Any

VALID_SERIALIZATION_DEPTHS: tuple[str, ...] = (
    "Minimal",
    "Standard",
    "Extended",
    "Complete",
)
MAX_BLUEPRINT_NODES: int = 5000


def serialize_blueprint(
    blueprint: Mapping[str, Any] | str | None = None,
    *,
    data: Mapping[str, Any] | None = None,
    asset_path: str | None = None,
    depth: str = "Standard",
    max_nodes: int = MAX_BLUEPRINT_NODES,
) -> dict[str, Any]:
    """
    按 4 级深度序列化蓝图节点与图结构，严格执行 5,000 节点硬上限。

    - Minimal: 资产元信息 + 节点 {id, type}
    - Standard: 增加节点 name/graph、按类型统计摘要
    - Extended: 增加节点 pins 与连接边 links
    - Complete: 增加节点 defaults、变量、函数与完整附加 metadata
    """
    if depth not in VALID_SERIALIZATION_DEPTHS:
        raise ValueError(
            f"Invalid serialization depth {depth!r}; expected one of "
            f"Minimal, Standard, Extended, Complete ({VALID_SERIALIZATION_DEPTHS})."
        )

    if isinstance(max_nodes, bool) or not isinstance(max_nodes, int) or max_nodes < 1:
        raise ValueError(f"max_nodes must be a positive integer, got {max_nodes!r}.")

    source: Mapping[str, Any] = {}
    if isinstance(blueprint, Mapping):
        source = blueprint
    elif isinstance(data, Mapping):
        source = data

    resolved_path = asset_path or source.get("asset_path")
    if not resolved_path:
        if isinstance(blueprint, str) and blueprint.strip():
            resolved_path = blueprint.strip()
        else:
            resolved_path = "/Game/Blueprints/BP_Unknown"

    raw_nodes_val = source.get("nodes")
    if raw_nodes_val is not None and not isinstance(raw_nodes_val, (list, tuple)):
        raise ValueError(
            f"Blueprint field 'nodes' must be a list or tuple, got {type(raw_nodes_val).__name__}."
        )
    raw_links_val = source.get("links")
    if raw_links_val is not None and not isinstance(raw_links_val, (list, tuple)):
        raise ValueError(
            f"Blueprint field 'links' must be a list or tuple, got {type(raw_links_val).__name__}."
        )
    raw_edges_val = source.get("edges")
    if raw_edges_val is not None and not isinstance(raw_edges_val, (list, tuple)):
        raise ValueError(
            f"Blueprint field 'edges' must be a list or tuple, got {type(raw_edges_val).__name__}."
        )
    raw_vars_val = source.get("variables")
    if raw_vars_val is not None and not isinstance(raw_vars_val, (list, tuple)):
        raise ValueError(
            f"Blueprint field 'variables' must be a list or tuple, got {type(raw_vars_val).__name__}."
        )
    raw_funcs_val = source.get("functions")
    if raw_funcs_val is not None and not isinstance(raw_funcs_val, (list, tuple)):
        raise ValueError(
            f"Blueprint field 'functions' must be a list or tuple, got {type(raw_funcs_val).__name__}."
        )

    raw_nodes = list(raw_nodes_val or [])
    raw_links = list(raw_links_val if raw_links_val else (raw_edges_val or []))

    effective_cap = min(max_nodes, MAX_BLUEPRINT_NODES)
    total_nodes = len(raw_nodes)
    truncated = total_nodes > effective_cap
    sliced_nodes = raw_nodes[:effective_cap]

    depth_rank = VALID_SERIALIZATION_DEPTHS.index(depth)
    nodes_out: list[dict[str, Any]] = []
    type_counter: Counter[str] = Counter()

    for idx, raw_node in enumerate(sliced_nodes):
        if isinstance(raw_node, Mapping):
            node_id = str(raw_node.get("id", f"Node_{idx}"))
            node_type = str(raw_node.get("type", "K2Node"))
        else:
            node_id = f"Node_{idx}"
            node_type = "K2Node"

        type_counter[node_type] += 1
        entry: dict[str, Any] = {
            "id": node_id,
            "type": node_type,
        }
        if depth_rank >= 1:  # Standard
            if isinstance(raw_node, Mapping):
                entry["name"] = str(raw_node.get("name", node_id))
                entry["graph"] = str(raw_node.get("graph", "EventGraph"))
            else:
                entry["name"] = node_id
                entry["graph"] = "EventGraph"
        if depth_rank >= 2:  # Extended
            raw_pins = raw_node.get("pins") if isinstance(raw_node, Mapping) else []
            pins = raw_pins if isinstance(raw_pins, (list, tuple)) else []
            entry["pins"] = copy.deepcopy(list(pins))
        if depth_rank >= 3:  # Complete
            defaults = raw_node.get("defaults", {}) if isinstance(raw_node, Mapping) else {}
            entry["defaults"] = copy.deepcopy(dict(defaults)) if isinstance(defaults, Mapping) else copy.deepcopy(defaults)
            if isinstance(raw_node, Mapping):
                extra_node = {
                    k: copy.deepcopy(v)
                    for k, v in raw_node.items()
                    if k not in {"id", "type", "name", "graph", "pins", "defaults"}
                }
                if extra_node:
                    entry["extra"] = extra_node
        nodes_out.append(entry)

    result: dict[str, Any] = {
        "asset_path": str(resolved_path),
        "depth": depth,
        "total_nodes": total_nodes,
        "returned_nodes": len(nodes_out),
        "truncated": truncated,
        "max_nodes": effective_cap,
        "nodes": nodes_out,
    }

    if depth_rank >= 1:  # Standard
        result["node_count_by_type"] = dict(sorted(type_counter.items()))
        result["summary"] = (
            f"Blueprint {resolved_path} ({len(nodes_out)}/{total_nodes} nodes, depth={depth})"
        )

    if depth_rank >= 2:  # Extended
        result["links"] = copy.deepcopy(raw_links)
        result["graph_edges_count"] = len(raw_links)

    if depth_rank >= 3:  # Complete
        result["variables"] = copy.deepcopy(list(raw_vars_val or []))
        result["functions"] = copy.deepcopy(list(raw_funcs_val or []))
        base_metadata = source.get("metadata")
        metadata = copy.deepcopy(dict(base_metadata)) if isinstance(base_metadata, Mapping) else {}
        for key, val in source.items():
            if key not in {"asset_path", "nodes", "links", "edges", "variables", "functions", "metadata"}:
                metadata[key] = copy.deepcopy(val)
        result["metadata"] = metadata

    return result
