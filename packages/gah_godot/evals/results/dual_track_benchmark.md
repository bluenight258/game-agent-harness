# Godot 4.x Agent Harness 双轨端到端评测报告

- **请求模式 (`requested_mode`)**: `auto`
- **实际主执行轨道 (`executed_track`)**: `headless+sim`
- **是否降级至 Sim (`degraded_to_sim`)**: `False`
- **Godot 探测状态 (`godot_probe.status`)**: `available`
- **Godot 版本 (`godot_probe.version`)**: `4.6.1.stable.mono.official.14d19694e`
- **Godot 探测说明**: `可用`
- **基准通过统计**: `10/10` (`100.0%`)
- **总耗时 (`total_duration_ms`)**: `4507.5 ms`
- **零残留清理校验**: `temp_nodes_remaining=0`, `temp_files_remaining=0`, `clean=True`

## 1. 一键复现命令

```powershell
$env:PYTHONPATH="src"
python evals/run_dual_track_benchmark.py --mode auto
```

## 2. 端到端基准任务明细

| 任务编号 | 基准名称 | 轨道 | 结果 | 耗时 (ms) | 核心实测证据 |
| --- | --- | --- | --- | --- | --- |
| DT-01 | 引擎探活、Tool Search 压缩率 (>85%) 与系统通道隔离 | headless+sim | 通过 | 0.3 | `{"engine_version": "4.6.1-Sim", "meta_tools": 4, "flat_tools": 58, "savings_percent": 93.98, "hidden_blocked": "HIDDE...` |
| DT-02 | 3D CSG 布尔门窗墙、弧形挤压墙与复式楼梯开洞建造 | headless+sim | 通过 | 2.7 | `{"arena_csg_assemblies": 4, "duplex_csg_assemblies": 2, "stair_steps": 10, "stair_monotonic_y": true, "executed_comma...` |
| DT-03 | 2D 平台关卡与 TileMapLayer 内存 TileSet 场景建造 | headless+sim | 通过 | 1.3 | `{"executed_commands": 27, "node_types_2d": ["Area2D", "Line2D", "Marker2D", "PointLight2D", "Polygon2D", "StaticBody2...` |
| DT-04 | 非写盘内存态语义着色 (resources_written == 0) | headless+sim | 通过 | 22.0 | `{"resources_written": 0, "in_memory_material": true, "new_disk_files": 0}` |
| DT-05 | 分层防误删锁 (editable / protected / locked) 保护校验 | headless+sim | 通过 | 5.3 | `{"preserved_locked": ["lk_lock"], "preserved_protected": ["lk_prot"], "removed_editable": ["/root/Demo3D/lk_edit"], "...` |
| DT-06 | L1 / L2A / L4 全栈安全护栏拦截与静默空操作回滚 | headless+sim | 通过 | 22.1 | `{"l1_os_exec": "BANNED_API_OS_EXEC", "l1_tilemap_blocked": "DEPRECATED_GODOT3_API", "l1_tilemaplayer_allowed": true, ...` |
| DT-07 | 3D 视口截图 PNG + 2×2 四视图 + 360° GIF89a 视觉 QA | headless+sim | 通过 | 418.9 | `{"viewport_png_size": [960, 540], "viewport_luma_mean": 65.56, "quad_size": [1284, 760], "gif_frames": 8, "gif_bytes"...` |
| DT-08 | 2D 视口截图 QA 与 Headless 显式禁用伪造黑图校验 | headless+sim | 通过 | 12.8 | `{"png_2d_size": [960, 540], "png_2d_luma_mean": 42.47, "png_2d_luma_std": 38.05, "headless_capture_rejected": true}` |
| DT-09 | Godot <-> Studio 双向同步、复合子节点折叠与 Merge 合入 | headless+sim | 通过 | 150.2 | `{"folded_child_count": 1, "elevation_xz_status": 400, "diff_summary": {"added": 7, "deleted": 1, "modified": 1, "unch...` |
| DT-10 | 评测后零临时节点与零临时文件残留清理校验 | headless+sim | 通过 | 0.0 | `{"temp_nodes_remaining": 0, "temp_files_remaining": 0, "clean": true}` |

## 3. 真实 Godot 4.x 实机/无头轨道校验

- **执行模式**: `headless`
- **执行结果 (`ok`)**: `True`
- **摘要**: Godot --headless 实机连通、CSG 布尔执行、Dummy 截屏显式拒绝与零残留清理全部通过。
