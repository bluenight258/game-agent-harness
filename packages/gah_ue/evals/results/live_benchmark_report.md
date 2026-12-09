# UE 5.8 端到端实机评测基准报告

- **运行模式**：UE 5.8.4 实机 (live)
- **执行时间 (UTC)**：`2026-12-09T06:28:17.129719+00:00`
- **通过率**：**`10 / 10`（`100.0%`）**
- **总耗时**：`94269.3 ms`
- **关卡零残留恢复**：`True`（基线 `104` -> 清理 `92` -> 结束 `104`，未保存 `.umap`）

| 任务 ID | 评测项目 | 结果 | 耗时 (ms) | 关键证据 |
| --- | --- | :---: | ---: | --- |
| `LT-01` | 连通性探活与基线关卡快照 | **PASS** | 27.0 | `{"mode": "live", "endpoint": "http://127.0.0.1:30010", "engine_version": "5.8.4-58902052+++UE5+Release-5.8", "world_name": "Lvl_NeonRange...` |
| `LT-02` | 三层复式 (B1/1F/2F) + 可走楼梯 + 楼板开洞校验 | **PASS** | 11084.9 | `{"expected_actors": 65, "spawned_actors": 65, "b1_count": 17, "f1_count": 28, "f2_count": 20, "custom_placeholders": 3, "stair_groups": {...` |
| `LT-03` | 分层三重标签锁 (floor_scope='active') 防误删校验 | **PASS** | 12181.8 | `{"b1_f1_count": 45, "b1_f1_exact_paths_preserved": true, "f2_before": 20, "f2_after_no_custom": 19}` |
| `LT-04` | L1 AST 禁用 API 与 L2A PIE 禁存盘安全拦截 | **PASS** | 239.9 | `{"banned_api_blocked": true, "banned_code": "BANNED_API_EDITOR_LEVEL_LIBRARY", "pie_save_blocked": true, "pie_code": "PIE_PERSISTENCE_BLO...` |
| `LT-05` | 零插件深度原生配方（拱门/氛围/机位/体检）往返校验 | **PASS** | 9039.2 | `{"arch_created": 1, "arch_backend_path": "geometry_script_boolean", "arch_triangles": 828, "arch_bool_ops": 5, "atmos_created": 4, "cam_c...` |
| `LT-06` | 视口自动截图回读（PNG 魔数/分辨率/非黑亮度校验） | **PASS** | 1986.3 | `{"capture_method": "ue5_high_res_screenshot", "bytes": 628849, "saved_path": "", "luma_mean": 36.38, "luma_std": 38.37, "width": 1280, "h...` |
| `LT-07` | GeometryScript 布尔建模与旋转开洞楼板校验 | **PASS** | 24636.0 | `{"geometry_script_detected": true, "backend_path": "geometry_script_boolean", "portal_triangles": 2000, "portal_vertices": 998, "boolean_...` |
| `LT-08` | 360° 连续环拍 GIF 与 2×2 四视图巡检校验 | **PASS** | 8242.2 | `{"requested_frames": 8, "captured_frames": 8, "min_luma_mean": 23.21, "max_luma_mean": 54.55, "quad_size": [1284, 760], "quad_bytes": 443...` |
| `LT-09` | 布尔门窗墙、弧形挤压墙与语义白盒着色校验 | **PASS** | 10132.6 | `{"boolean_walls_created": [{"wall_id": "v4_main_wall", "cutouts": 4, "triangles": 134}], "curved_walls_created": [{"curved_id": "v4_curve...` |
| `LT-10` | UE5 双向同步回读、Diff 对比与增量合并闭环校验 | **PASS** | 16430.4 | `{"ue_mutations": {"moved_w": 1, "rot_c": 1, "del_t": 1}, "same_prefix_actors": 5, "same_prefix_diff": {"added": 0, "modified": 2, "remove...` |
