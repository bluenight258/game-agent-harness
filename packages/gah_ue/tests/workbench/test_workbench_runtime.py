"""WorkbenchRuntime 核心运行时、一次性审批令牌、配置脱敏与隔离消融单元测试。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import time
from typing import Any

import pytest

from ue_harness.models import HealthStatus, ToolCallRequest
from ue_harness.workbench import (
    EventRingBuffer,
    PendingApprovalStore,
    WorkbenchRuntime,
    WorkbenchSettings,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_approval_token_is_one_time_tool_bound_and_expires(tmp_path: Path) -> None:
    assets = [f"/Game/Temp/T_Asset_{i:02d}" for i in range(12)]
    with WorkbenchRuntime(tmp_path) as runtime:
        # 1. >10 项资产删除应触发 Layer 2A DESTRUCTIVE_APPROVAL_REQUIRED
        blocked = runtime.call_meta_tool(
            "call_tool",
            {
                "name": "delete_assets",
                "arguments": {"asset_paths": assets},
            },
        )
        assert blocked["success"] is False
        assert blocked["error"]["code"] == "DESTRUCTIVE_APPROVAL_REQUIRED"
        assert blocked["error"]["details"]["risk_tier"] == "DESTRUCTIVE_ASK"
        last_ev = runtime.events.since(0, limit=10)[-1]
        assert last_ev["payload"]["layers"][1]["id"] == "L2A"
        assert last_ev["payload"]["layers"][1]["status"] == "failed"
        assert last_ev["payload"]["layers"][1]["tier"] == "DESTRUCTIVE_ASK"

        # 2. 创建待审批请求并批准，生成一次性 wb-ask-* 令牌
        pending = runtime.approvals.create(
            tool_name="delete_assets",
            arguments={"asset_paths": assets},
            toolset="asset_registry",
            batch_count=len(assets),
            reason="清理 12 个临时测试资产",
        )
        approval_id = pending["approval_id"]
        assert pending["status"] == "pending"
        assert len(runtime.approvals.list_pending()) == 1

        approved_record, token = runtime.approvals.approve(approval_id)
        assert token.startswith("wb-ask-")
        assert approved_record["status"] == "approved"
        assert "approval_token" not in approved_record
        assert runtime.approvals.list_pending() == []

        # 3. 工具名不匹配或参数不匹配均返回 False，且不消耗正确令牌
        wrong_tool_req = ToolCallRequest(
            call_id="req-wrong-tool",
            tool_name="fix_up_redirectors",
            toolset="asset_registry",
            arguments={"asset_paths": assets},
            approval_token=token,
        )
        assert runtime.approvals.verify_and_consume(token, wrong_tool_req) is False

        wrong_args_req = ToolCallRequest(
            call_id="req-wrong-args",
            tool_name="delete_assets",
            toolset="asset_registry",
            arguments={"asset_paths": assets[:11]},
            approval_token=token,
        )
        assert runtime.approvals.verify_and_consume(token, wrong_args_req) is False

        # 4. 精确匹配通过网关放行一次
        allowed = runtime.call_meta_tool(
            "call_tool",
            {
                "name": "delete_assets",
                "arguments": {"asset_paths": assets},
                "approval_token": token,
            },
        )
        assert allowed["success"] is True
        assert allowed["risk_tier"] == "DESTRUCTIVE_ASK"
        consumed_record = runtime.approvals.get(approval_id)
        assert consumed_record is not None
        assert consumed_record["status"] == "consumed"

        # 5. 重放同一令牌必须失败（False + DESTRUCTIVE_APPROVAL_REQUIRED）
        exact_req = ToolCallRequest(
            call_id="req-replay",
            tool_name="delete_assets",
            toolset="asset_registry",
            arguments={"asset_paths": assets},
            approval_token=token,
        )
        assert runtime.approvals.verify_and_consume(token, exact_req) is False

        replay = runtime.call_meta_tool(
            "call_tool",
            {
                "name": "delete_assets",
                "arguments": {"asset_paths": assets},
                "approval_token": token,
            },
        )
        assert replay["success"] is False
        assert replay["error"]["code"] == "DESTRUCTIVE_APPROVAL_REQUIRED"

        # 6. ttl_s=0 过期策略：待审批即刻过期，已批准令牌 ttl_s=0 也不可消费
        stale_pending = runtime.approvals.create(
            tool_name="delete_assets",
            arguments={"asset_paths": assets},
            ttl_s=0,
        )
        assert runtime.approvals.list_pending() == []
        stale_loaded = runtime.approvals.get(stale_pending["approval_id"])
        assert stale_loaded is not None
        assert stale_loaded["status"] == "expired"
        with pytest.raises(ValueError):
            runtime.approvals.approve(stale_pending["approval_id"])

        exp_pending = runtime.approvals.create(
            tool_name="delete_assets",
            arguments={"asset_paths": assets},
            ttl_s=60.0,
        )
        _, exp_token = runtime.approvals.approve(exp_pending["approval_id"], ttl_s=0)
        assert runtime.approvals.verify_and_consume(exp_token, exact_req) is False

        # 7. 短 TTL 自然过期与并发一次性消费互斥
        wall_pending = runtime.approvals.create(
            tool_name="delete_assets",
            arguments={"asset_paths": assets},
            ttl_s=0.02,
        )
        _, wall_token = runtime.approvals.approve(wall_pending["approval_id"])
        time.sleep(0.03)
        assert runtime.approvals.verify_and_consume(wall_token, exact_req) is False

        race_pending = runtime.approvals.create(
            tool_name="delete_assets",
            arguments={"asset_paths": assets},
        )
        _, race_token = runtime.approvals.approve(race_pending["approval_id"])
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(
                pool.map(
                    lambda idx: runtime.approvals.verify_and_consume(
                        race_token,
                        ToolCallRequest(
                            call_id=f"race-{idx}",
                            tool_name="delete_assets",
                            toolset="asset_registry",
                            arguments={"asset_paths": assets},
                        ),
                    ),
                    range(4),
                )
            )
        assert outcomes.count(True) == 1
        assert outcomes.count(False) == 3

        # 8. reject 与异常分支
        rej = runtime.approvals.create(
            tool_name="delete_assets",
            arguments={"asset_paths": assets},
        )
        rej_done = runtime.approvals.reject(rej["approval_id"])
        assert rej_done["status"] == "rejected"
        with pytest.raises(ValueError):
            runtime.approvals.approve(rej["approval_id"])
        with pytest.raises(KeyError):
            runtime.approvals.approve("apr-nonexistent")


def test_settings_masking_and_persistence(tmp_path: Path) -> None:
    assert WorkbenchSettings(api_key="").mask_api_key() == ""
    assert WorkbenchSettings(api_key="short").mask_api_key() == "***"
    assert WorkbenchSettings(api_key="12345678").mask_api_key() == "***"
    assert WorkbenchSettings(api_key="sk-test-secret-9999").mask_api_key() == "sk-...9999"

    secret_key = "sk-live-super-secret-4321"
    with WorkbenchRuntime(tmp_path) as rt1:
        initial = rt1.get_settings(masked=True)
        assert initial["provider"] == "mock_demo"
        assert initial["has_api_key"] is False
        assert initial["api_key_masked"] == ""
        assert "api_key" not in initial

        updated = rt1.update_settings(
            {
                "provider": "openai_compat",
                "base_url": "https://api.openai.com/v1",
                "api_key": secret_key,
                "model": "gpt-4o-mini",
                "temperature": 0.35,
                "max_tool_rounds": 12,
            }
        )
        assert updated["provider"] == "openai_compat"
        assert updated["api_key_masked"] == "sk-...4321"
        assert updated["has_api_key"] is True
        assert "api_key" not in updated

        unmasked = rt1.get_settings(masked=False)
        assert unmasked["api_key"] == secret_key

        # 审计事件绝不能泄露明文密钥
        events_json = json.dumps(rt1.events.since(0), ensure_ascii=False)
        assert secret_key not in events_json

    expected_file = tmp_path / ".harness" / "state" / "workbench_settings.json"
    assert expected_file.is_file()

    # 跨实例重载校验
    with WorkbenchRuntime(tmp_path) as rt2:
        reloaded_masked = rt2.get_settings(masked=True)
        assert reloaded_masked["provider"] == "openai_compat"
        assert reloaded_masked["base_url"] == "https://api.openai.com/v1"
        assert reloaded_masked["model"] == "gpt-4o-mini"
        assert reloaded_masked["temperature"] == pytest.approx(0.35)
        assert reloaded_masked["max_tool_rounds"] == 12
        assert reloaded_masked["api_key_masked"] == "sk-...4321"
        assert reloaded_masked["has_api_key"] is True
        assert "api_key" not in reloaded_masked

        assert rt2.get_settings(masked=False)["api_key"] == secret_key

        # 局部更新省略 api_key 时应保留原密钥
        rt2.update_settings({"model": "gpt-4.1"})
        assert rt2.get_settings(masked=False)["api_key"] == secret_key


def test_event_ring_tracks_sources_and_backend_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ring = EventRingBuffer(maxlen=3)
    for i in range(5):
        ring.emit("ping", "test", {"seq": i})
    recent = ring.since(0, limit=10)
    assert [e["id"] for e in recent] == [3, 4, 5]
    assert [e["id"] for e in ring.since(last_id=3, limit=1)] == [4]

    with WorkbenchRuntime(tmp_path) as runtime:
        # 1. workbench_manual 调用
        manual_meta = runtime.call_meta_tool("list_toolsets", {}, source="workbench_manual")
        assert manual_meta["success"] is True
        assert manual_meta["count"] == 16

        manual_call = runtime.call_meta_tool(
            "call_tool",
            {
                "name": "spawn_actor",
                "arguments": {
                    "actor_path": "/Game/Maps/Main.Main:PersistentLevel.WorkbenchCube",
                    "location": [10.0, 20.0, 30.0],
                },
            },
            source="workbench_manual",
        )
        assert manual_call["success"] is True

        # 2. external_mcp JSON-RPC 调用
        rpc_resp = runtime.handle_mcp_rpc(
            {
                "jsonrpc": "2.0",
                "id": 42,
                "method": "tools/call",
                "params": {
                    "name": "call_tool",
                    "arguments": {"name": "get_scene_info", "arguments": {}},
                },
            },
            source="external_mcp",
        )
        assert rpc_resp["result"]["success"] is True
        assert "WorkbenchCube" in json.dumps(rpc_resp["result"]["data"])

        # 3. 验证禁止 API 在 Layer 1 拦截时的五层 trace
        banned_res = runtime.call_meta_tool(
            "call_tool",
            {
                "name": "execute_python",
                "arguments": {"code": "import unreal; unreal.EditorLevelLibrary.get_all_level_actors()"},
            },
            source="workbench_manual",
        )
        assert banned_res["success"] is False
        assert banned_res["error"]["code"] == "BANNED_API_EDITOR_LEVEL_LIBRARY"

        # 4. 模拟在线 UE5 不可达时的安全降级与 force=True 强制切换
        from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter

        def _fake_unreachable(self: UE5LiveBridgeAdapter) -> HealthStatus:
            return HealthStatus(
                healthy=False,
                engine_version="",
                endpoint="127.0.0.1",
                error="Simulated UE5 offline",
            )

        monkeypatch.setattr(UE5LiveBridgeAdapter, "connect", _fake_unreachable)

        fail_switch = runtime.switch_backend("ue5_live")
        assert fail_switch["success"] is False
        assert fail_switch["switched"] is False
        assert runtime.backend_mode == "sim"
        assert fail_switch["error"]["code"] == "UE5_LIVE_UNREACHABLE"

        forced_switch = runtime.switch_backend("ue5_live", force=True)
        assert forced_switch["success"] is True
        assert forced_switch["switched"] is True
        assert runtime.backend_mode == "ue5_live"
        assert runtime.orchestrator.adapter._session.trust_env is False

        back_to_sim = runtime.switch_backend("sim")
        assert back_to_sim["success"] is True
        assert runtime.backend_mode == "sim"

        # 5. 校验事件环形缓冲区单调 id、来源标记、backend_switched 与 5-layer trace
        events = runtime.events.since(0, limit=50)
        ids = [e["id"] for e in events]
        assert ids == list(range(1, len(events) + 1))
        assert {e["source"] for e in events} >= {"workbench_manual", "external_mcp"}

        switched_events = [e for e in events if e["kind"] == "backend_switched"]
        assert len(switched_events) == 2
        assert switched_events[0]["payload"]["to"] == "ue5_live"
        assert switched_events[1]["payload"]["to"] == "sim"

        tool_events = [
            e for e in events
            if isinstance(e["payload"], dict) and "layers" in e["payload"]
        ]
        assert any(e["source"] == "workbench_manual" for e in tool_events)
        assert any(e["source"] == "external_mcp" for e in tool_events)
        for ev in tool_events:
            layers = ev["payload"]["layers"]
            assert [layer["id"] for layer in layers] == ["L1", "L2A", "L2B", "L3", "L4"]

        banned_ev = next(
            e for e in tool_events
            if e["payload"].get("tool_name") == "execute_python"
        )
        assert banned_ev["payload"]["layers"][0]["status"] == "failed"
        assert all(l["status"] == "skipped" for l in banned_ev["payload"]["layers"][1:])

        # 6. 验证目录与状态快照契约
        catalog = runtime.get_catalog_summary()
        assert catalog["toolset_count"] == 16
        assert catalog["total_tool_count"] == 50
        assert len(catalog["meta_tools"]) == 4
        assert catalog["token_comparison"]["savings_percent"] > 85.0

        snap = runtime.get_status_snapshot()
        assert snap["backend_mode"] == "sim"
        assert snap["ports"]["host"] == "127.0.0.1"
        assert set(snap["ports"]["ports"].keys()) == {
            "system_tools",
            "remote_control_http",
            "remote_control_ws",
            "ue5_mcp",
        }
        assert "steps_used" in snap["budget"]
        assert "circuit_open" in snap["budget"]
        assert snap["event_cursor"] == events[-1]["id"]


def test_isolated_ablation_preserves_repo_baseline(tmp_path: Path) -> None:
    baseline_json = REPO_ROOT / "evals" / "results" / "ablation_results.json"
    baseline_md = REPO_ROOT / "evals" / "results" / "ablation_report.md"

    before_json_hash = _sha256_file(baseline_json)
    before_md_hash = _sha256_file(baseline_md)
    before_json_mtime = baseline_json.stat().st_mtime_ns
    before_md_mtime = baseline_md.stat().st_mtime_ns

    with WorkbenchRuntime(
        REPO_ROOT, settings_path=tmp_path / "workbench_settings.json"
    ) as runtime:
        summary = runtime.get_ablation_summary()
        assert summary["exists"] is True
        assert summary["sha256"] == before_json_hash
        assert summary["task_count"] == 18

        result = runtime.run_reproducible_ablation(seed=42)
        assert result["determinism_verified"] is True
        assert result["baseline_sha256_match"] is True
        assert result["json_sha256_match"] is True
        assert result["markdown_sha256_match"] is True

    assert _sha256_file(baseline_json) == before_json_hash
    assert _sha256_file(baseline_md) == before_md_hash
    assert baseline_json.stat().st_mtime_ns == before_json_mtime
    assert baseline_md.stat().st_mtime_ns == before_md_mtime


def test_self_checks_pass_on_repo(tmp_path: Path) -> None:
    with WorkbenchRuntime(
        REPO_ROOT, settings_path=tmp_path / "workbench_settings.json"
    ) as runtime:
        report = runtime.run_self_checks()
        assert report["passed"] is True
        assert report["paper"]["passed"] is True
        assert report["skills"]["passed"] is True


def test_switch_backend_connect_exception_cleans_up_and_events_stay_ordered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from ue_harness.adapters.ue5_live_bridge import UE5LiveBridgeAdapter
    from ue_harness.gateway.orchestrator import HarnessOrchestrator

    with WorkbenchRuntime(tmp_path) as runtime:
        baseline_threads = threading.active_count()
        closed_sessions: list[Any] = []
        closed_orchs: list[HarnessOrchestrator] = []
        orig_orch_close = HarnessOrchestrator.close

        def _tracked_orch_close(self: HarnessOrchestrator) -> None:
            closed_orchs.append(self)
            orig_orch_close(self)

        def _raising_connect(self: UE5LiveBridgeAdapter) -> HealthStatus:
            orig_sess_close = self._session.close

            def _tracked_sess_close() -> None:
                closed_sessions.append(self._session)
                orig_sess_close()

            monkeypatch.setattr(self._session, "close", _tracked_sess_close)
            raise RuntimeError("Unexpected non-RequestException failure")

        monkeypatch.setattr(HarnessOrchestrator, "close", _tracked_orch_close)
        monkeypatch.setattr(UE5LiveBridgeAdapter, "connect", _raising_connect)

        with pytest.raises(RuntimeError, match="Unexpected non-RequestException failure"):
            runtime.switch_backend("ue5_live")

        assert runtime.backend_mode == "sim"
        assert len(closed_orchs) == 1
        assert closed_orchs[0] is not runtime.orchestrator
        assert closed_orchs[0].dispatcher._closed is True
        assert len(closed_sessions) == 1
        assert threading.active_count() == baseline_threads

        # 验证并发 call_meta_tool 与 handle_mcp_rpc 在锁内 emit，审计顺序与 step_index 执行顺序严格一致
        def _worker(idx: int) -> None:
            if idx % 2 == 0:
                runtime.call_meta_tool(
                    "call_tool",
                    {"name": "get_scene_info", "arguments": {}},
                    source="workbench_manual",
                )
            else:
                runtime.handle_mcp_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": idx,
                        "method": "tools/call",
                        "params": {
                            "name": "call_tool",
                            "arguments": {"name": "get_scene_info", "arguments": {}},
                        },
                    },
                    source="external_mcp",
                )

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(_worker, range(12)))

        tool_events = [
            e for e in runtime.events.since(0, limit=50)
            if e["kind"] == "tool_call"
        ]
        assert len(tool_events) == 12
        assert [e["payload"]["step_index"] for e in tool_events] == list(range(1, 13))


def test_catalog_summary_includes_complete_zh_annotations_without_altering_mcp_tokens(
    tmp_path: Path,
) -> None:
    """确认全部 4 个元工具、16 个工具集与 50 个规范工具均具备完整中文注释，且不改动 MCP 原始 Token 基线。"""
    from ue_harness.workbench.runtime import WorkbenchRuntime

    runtime = WorkbenchRuntime(
        REPO_ROOT,
        initial_backend="sim",
        settings_path=tmp_path / "settings.json",
    )
    try:
        catalog = runtime.get_catalog_summary()
        assert catalog["toolset_count"] == 16
        assert catalog["total_tool_count"] == 50

        # 原始 MCP Token 基线字节数与论文数值绝对不可被中文注释破坏
        cmp = catalog["token_comparison"]
        assert cmp["flat_raw_schema_chars"] == 14343
        assert cmp["flat_schema_tokens"] == 3586
        assert cmp["meta_schema_tokens"] == 289

        # 全部 4 个元工具均有中文标题与说明
        assert len(catalog["meta_tools"]) == 4
        for mt in catalog["meta_tools"]:
            assert isinstance(mt.get("title_zh"), str) and mt["title_zh"].strip()
            assert isinstance(mt.get("description_zh"), str) and mt["description_zh"].strip()

        # 全部 16 个工具集与 50 个工具均有完整中文标题、中文说明与参数中文注释
        for ts in catalog["toolsets"]:
            assert isinstance(ts.get("title_zh"), str) and ts["title_zh"].strip()
            assert isinstance(ts.get("description_zh"), str) and ts["description_zh"].strip()
            for tool in ts["tools"]:
                assert isinstance(tool.get("title_zh"), str) and tool["title_zh"].strip(), tool["name"]
                assert isinstance(tool.get("description_zh"), str) and tool["description_zh"].strip(), tool["name"]
                assert isinstance(tool.get("risk_hint_zh"), str) and tool["risk_hint_zh"].strip(), tool["name"]
                props = (tool.get("inputSchema") or {}).get("properties") or {}
                params_zh = tool.get("params_zh") or {}
                for p_name in props:
                    assert isinstance(params_zh.get(p_name), str) and params_zh[p_name].strip(), (
                        f"Missing zh param doc for {tool['name']}.{p_name}"
                    )
    finally:
        runtime.close()


