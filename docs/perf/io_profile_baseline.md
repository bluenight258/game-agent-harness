# 旧 LLM 盲测会话输入输出开销基线剖析报告

## 1. 数据来源与统计口径

- **数据来源**：Godot 真实 LLM 端到端盲测正式会话归档（`LLM-01` 到 `LLM-06`，每题含 `baseline` 与 `full_harness` 两组，共 12 场 `session.json`，由 `MANIFEST.sha256.json` 锁定完整性，不含截图二进制目录 `captures/`）。
- **工具键格式**：统一采用 `<tool>:<inner_tool>`（若缺失内部工具名则记为 `<tool>:-`）；`baseline` 直接暴露底层工具，而 `full_harness` 通过四元检索宿主（`list_toolsets`、`describe_toolsets`、`describe_tools`、`call_tool`）渐进发现并转发执行。
- **分位数口径**：单次 `p95` 采用包含端点的线性插值法（排序位置 `0.95 * (n - 1)`）；`adapter_state` 平均字节数按 `json.dumps(session["adapter_state"], ensure_ascii=False).encode("utf-8")` 计算算术平均值。

## 2. 实验组总体开销对比

| 实验组 (`arm`) | 会话数 | 总调用次数 | 发现调用次数（占比） | 累计 IO Token 总量 | 场均 IO Token | 发现阶段 IO Token（占比） | `adapter_state` 平均字节数 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `baseline` | 6 | 67 | 0 (0.00%) | 16,986 | 2,831.00 | 0 (0.00%) | 6,421.17 |
| `full_harness` | 6 | 98 | 20 (20.41%) | 56,747 | 9,457.83 | 18,793 (33.12%) | 31,301.00 |

### 组间差异拆解

- `full_harness` 组累计工具输入输出 Token 为 **56,747**，是 `baseline` 组（**16,986**）的 **3.34 倍**（相对增幅 **+234.08%**）。
- 在 `full_harness` 的累计 IO Token 中，渐进发现阶段（`is_discovery == true`）消耗 **18,793** Token（占组内累计 IO Token 的 **33.12%**，占两组总增量的 **47.26%**）。
- 扣除发现阶段后，`full_harness` 实际动作执行阶段（`call_tool:*`）共消耗 **37,954** Token，仍比 `baseline` 高出 **+123.44%**，主要源于写后回读（L4 验证快照 `before` / `after`）随返回体一并回传给模型。

## 3. `baseline` 组按工具排名前 10 的开销明细（共 22 类工具）

| 排名 | 工具键 (`<tool>:<inner_tool>`) | 调用次数 | 总 IO Token | 占组内累计 IO 比例 | 单次均值 | 单次 p95 |
| ---: | :--- | ---: | ---: | ---: | ---: | ---: |
| 1 | `get_scene_tree:get_scene_tree` | 15 | 11,927 | 70.22% | 795.13 | 1182.20 |
| 2 | `execute_gdscript:execute_gdscript` | 1 | 502 | 2.96% | 502.00 | 502.00 |
| 3 | `spawn_node_2d:spawn_node_2d` | 6 | 493 | 2.90% | 82.17 | 83.75 |
| 4 | `create_csg_node:create_csg_node` | 5 | 477 | 2.81% | 95.40 | 99.00 |
| 5 | `create_material_3d:create_material_3d` | 6 | 438 | 2.58% | 73.00 | 73.00 |
| 6 | `create_polygon_2d:create_polygon_2d` | 4 | 380 | 2.24% | 95.00 | 95.00 |
| 7 | `create_collision_2d:create_collision_2d` | 4 | 370 | 2.18% | 92.50 | 95.00 |
| 8 | `set_node_3d_transform:set_node_3d_transform` | 4 | 362 | 2.13% | 90.50 | 101.50 |
| 9 | `batch_spawn_nodes_3d:batch_spawn_nodes_3d` | 1 | 325 | 1.91% | 325.00 | 325.00 |
| 10 | `set_node_2d_transform:set_node_2d_transform` | 3 | 257 | 1.51% | 85.67 | 100.50 |

## 4. `full_harness` 组按工具排名前 10 的开销明细（共 24 类工具）

| 排名 | 工具键 (`<tool>:<inner_tool>`) | 调用次数 | 总 IO Token | 占组内累计 IO 比例 | 单次均值 | 单次 p95 |
| ---: | :--- | ---: | ---: | ---: | ---: | ---: |
| 1 | `call_tool:get_scene_tree` | 13 | 11,342 | 19.99% | 872.46 | 1235.20 |
| 2 | `describe_toolsets:describe_toolsets` | 7 | 9,756 | 17.19% | 1393.71 | 1748.00 |
| 3 | `call_tool:spawn_node_2d` | 6 | 5,480 | 9.66% | 913.33 | 975.50 |
| 4 | `describe_tools:describe_tools` | 7 | 5,299 | 9.34% | 757.00 | 949.80 |
| 5 | `call_tool:create_csg_node` | 5 | 4,990 | 8.79% | 998.00 | 1057.80 |
| 6 | `list_toolsets:list_toolsets` | 6 | 3,738 | 6.59% | 623.00 | 623.00 |
| 7 | `call_tool:create_polygon_2d` | 4 | 3,122 | 5.50% | 780.50 | 787.00 |
| 8 | `call_tool:set_node_3d_transform` | 6 | 2,136 | 3.76% | 356.00 | 389.00 |
| 9 | `call_tool:capture_viewport_png` | 9 | 1,621 | 2.86% | 180.11 | 194.00 |
| 10 | `call_tool:set_tilemap_cells` | 2 | 1,359 | 2.39% | 679.50 | 691.65 |
