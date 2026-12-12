from unittest.mock import Mock

from ue_harness.workbench import WorkbenchChatEngine, WorkbenchRuntime, create_workbench_app
from ue_harness.workbench.llm_client import ProviderTurn, ToolCallProposal
from ue_harness.workbench.runtime import compute_tool_token_stats
from ue_harness.workbench.studio_collab import build_studio_proposal, validate_and_filter_studio_ops


def test_preview_tool_boundary(tmp_path, monkeypatch):
    class Provider:
        calls = 0

        def complete(self, messages, meta_tools, settings):
            assert len(meta_tools) == 4
            assert "AI 提案预览模式" in messages[0]["content"]
            self.calls += 1
            if self.calls == 1:
                return ProviderTurn("", [
                    ToolCallProposal("e", "call_tool", {"name": "eval_python_expr"}),
                    ToolCallProposal("a", "call_tool", {"name": "execute_python", "arguments": {"code": "pass"}}),
                    ToolCallProposal("b", "call_tool", {"name": "delete_assets", "batch_count": 12}),
                    ToolCallProposal("c", "list_toolsets"),
                    ToolCallProposal("d", "call_tool", {"name": "get_state", "arguments": {}}),
                ])
            assert "studio_ops" in messages[-4]["content"]
            return ProviderTurn('```studio_ops\n[{"op":"set_intent","intent":"测试"}]\n```')

    with WorkbenchRuntime(tmp_path) as runtime:
        runtime.update_settings({"provider": "openai_compat", "model": "fake"})
        invoke = Mock(wraps=runtime.call_meta_tool)
        monkeypatch.setattr(runtime, "call_meta_tool", invoke)
        engine = WorkbenchChatEngine(runtime, providers={"openai_compat": Provider()})
        result = engine.send_message("预览", proposal_mode=True)
        assert [c.args[1].get("name", c.args[0]) for c in invoke.call_args_list] == ["list_toolsets", "get_state"]
        assert not runtime.approvals.list_pending()
        assert result["studio_patch"]["proposal"]["counts"]["modified"] == 1
        assert compute_tool_token_stats()["meta_schema_tokens"] == 289


def test_groups_and_locks():
    ctx = {"proposal_mode": True, "primitives": [
        dict(id="w", kind="wall", floor_id="F1", x1=0, y1=0, x2=400, y2=0),
        dict(id="c", kind="cover"), dict(id="l", kind="pillar", lock="locked", name="柱子"),
    ]}
    patch = validate_and_filter_studio_ops([
        dict(op="add_primitive", primitive=dict(id="d", kind="door", x=200, y=0)),
        dict(op="delete_primitive", id="c"), dict(op="move_primitive", id="w", dx=10),
        dict(op="delete_primitive", id="l"),
    ], ctx)
    proposal = patch["proposal"]
    assert proposal["counts"] == dict(added=1, modified=1, removed=1, blocked=1)
    assert [g["op_indices"] for g in proposal["groups"]] == [[0, 2], [1]]
    assert proposal["blocked"][0]["target_id"] == "l"
    assert proposal["blocked"][0]["label"] == "柱子"


def test_uid_floor_and_projection():
    items = [dict(id="w", kind="wall", x1=0, y1=0, x2=100, y2=0, floor_id="F1")]
    for i, (x, y, floor) in enumerate([(50, 65, "F1"), (101, 0, "F1"), (50, 0, "F2"), (50, 66, "F1")]):
        items.append(dict(id=str(i), kind="window", x=x, y=y, floor_id=floor))
    items[2]["entity_uid"] = items[3]["entity_uid"] = "shared"
    ops = [dict(op="add_primitive", primitive=p) for p in items]
    ops.append(dict(op="set_lock", id="w", lock="protected"))
    groups = build_studio_proposal({}, ops, [])["groups"]
    assert [g["op_indices"] for g in groups] == [[0, 1, 5], [2, 3], [4]]


def test_mock_modes(tmp_path):
    with WorkbenchRuntime(tmp_path) as runtime:
        client = create_workbench_app(runtime).test_client()
        ctx = dict(selected_id="c", selected_kind="cover", primitives=[dict(id="c", kind="cover", x=0, y=0)])
        for options in ({}, {"proposal_mode": False}, {"proposal_mode": True},
                        {"studio_context": dict(ctx, proposal_mode=True)}):
            body = {"message": "把选中元素往右移 200", "studio_context": ctx, **options}
            patch = client.post("/api/workbench/chat", json=body).get_json()["studio_patch"]
            if options.get("proposal_mode") or "studio_context" in options:
                assert patch["proposal_mode"] is True
                assert patch["proposal"]["groups"][0]["op_indices"] == [0]
            else:
                assert "proposal_mode" not in patch and "proposal" not in patch
