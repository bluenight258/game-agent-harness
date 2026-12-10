# 跨引擎输入模态评估汇总报告

- **共享精修协议版本**：`refine_protocol_v1`
- **涵盖引擎**：`godot`, `ue`
- **涵盖场景**：`cyber_vault`, `tingyu_courtyard`
- **涵盖模型**：`flash`, `inherit`
- **样本总览**：共 `64` 场（完成 `63` 场，未完成或超时 `1` 场；轨迹审计洁净 `32` 场，审计违规 `0` 场，未附带审计记录 `32` 场）
- **协议标注口径**：`c_primitives` 与 `d_engine_sync` 的几何还原类指标一律加注「由输入保证」，不作为实验布局还原发现；`a_text` 与 `b_sketch_png` 无锁定基线，锁定指标统一记为 `N/A`；单次运行（`n = 1`）的样本标准差记为 `N/A`。

> **数据来源与重判口径说明**：来自 v0.5.1 旧运行，按新口径重判

## 1. 分组统计汇总

### 引擎 `godot` | 场景 `cyber_vault`（CYBER VAULT // SECTOR 04） | 模型 `flash`

> 来源标注：来自 v0.5.1 旧运行，按新口径重判

| 条件 | 样本数 n | 3D 位置 RMSE (m) | 水平 XZ RMSE (m) | 平面投影 Mean IoU | 房间尺寸误差 (%) | 真值偏离率 (%) | 锁定篡改率 (%) | 受保护保持率 (%) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text`（纯文字描述） | `1` | 4.5942 (SD: N/A) | 4.4981 (SD: N/A) | 0.1371 (SD: N/A) | 7.14% (SD: N/A) | 73.68% (SD: N/A) | N/A | N/A |
| `b_sketch_png`（规范草图 PNG） | `1` | 0.3705 (SD: N/A) | 0.3131 (SD: N/A) | 0.6752 (SD: N/A) | 6.31% (SD: N/A) | 89.47% (SD: N/A) | N/A | N/A |
| `c_primitives`（结构图元 JSON） | `1` | 0.0000 (SD: N/A)（由输入保证） | 0.0000 (SD: N/A)（由输入保证） | 1.0000 (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A) | 100.00% (SD: N/A) |
| `d_engine_sync`（引擎原生锁定白模同步） | `1` | 0.0000 (SD: N/A)（由输入保证） | 0.0000 (SD: N/A)（由输入保证） | 1.0000 (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A) | 100.00% (SD: N/A) |

| 条件 | 完成/总数 | 审计洁净 | 5 项精修达标 | 精修得分 | 墙钟耗时 (s) | 有效 Token | 总吞吐 Token | 人工搭白模耗时 | 多人盲评排名 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text` | `1/1` | N/A（未审计 1/1） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `b_sketch_png` | `1/1` | N/A（未审计 1/1） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `c_primitives` | `1/1` | N/A（未审计 1/1） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `d_engine_sync` | `1/1` | N/A（未审计 1/1） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |

### 引擎 `godot` | 场景 `cyber_vault`（CYBER VAULT // SECTOR 04） | 模型 `inherit`

> 来源标注：来自 v0.5.1 旧运行，按新口径重判

| 条件 | 样本数 n | 3D 位置 RMSE (m) | 水平 XZ RMSE (m) | 平面投影 Mean IoU | 房间尺寸误差 (%) | 真值偏离率 (%) | 锁定篡改率 (%) | 受保护保持率 (%) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text`（纯文字描述） | `3` | 1.2761 ± 0.3735 (0.8979 至 1.6447) | 0.9134 ± 0.3579 (0.5657 至 1.2807) | 0.1850 ± 0.0444 (0.1548 至 0.2360) | 0.00% ± 0.00% (0.00% 至 0.00%) | 96.49% ± 3.04% (94.74% 至 100.00%) | N/A | N/A |
| `b_sketch_png`（规范草图 PNG） | `3` | 1.7010 ± 2.6532 (0.1633 至 4.7647) | 1.5581 ± 2.6988 (0.0000 至 4.6744) | 0.7130 ± 0.4396 (0.2069 至 1.0000) | 0.00% ± 0.00% (0.00% 至 0.00%) | 66.67% ± 30.84% (31.58% 至 89.47%) | N/A | N/A |
| `c_primitives`（结构图元 JSON） | `3` | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 1.0000 ± 0.0000 (1.0000 至 1.0000)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%) | 100.00% ± 0.00% (100.00% 至 100.00%) |
| `d_engine_sync`（引擎原生锁定白模同步） | `3` | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 1.0000 ± 0.0000 (1.0000 至 1.0000)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%) | 100.00% ± 0.00% (100.00% 至 100.00%) |

| 条件 | 完成/总数 | 审计洁净 | 5 项精修达标 | 精修得分 | 墙钟耗时 (s) | 有效 Token | 总吞吐 Token | 人工搭白模耗时 | 多人盲评排名 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text` | `3/3` | N/A（未审计 3/3） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `b_sketch_png` | `3/3` | N/A（未审计 3/3） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `c_primitives` | `3/3` | N/A（未审计 3/3） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `d_engine_sync` | `3/3` | N/A（未审计 3/3） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |

### 引擎 `godot` | 场景 `tingyu_courtyard`（听雨轩 · 栖云小院） | 模型 `flash`

> 来源标注：来自 v0.5.1 旧运行，按新口径重判

| 条件 | 样本数 n | 3D 位置 RMSE (m) | 水平 XZ RMSE (m) | 平面投影 Mean IoU | 房间尺寸误差 (%) | 真值偏离率 (%) | 锁定篡改率 (%) | 受保护保持率 (%) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text`（纯文字描述） | `1` | 0.6749 (SD: N/A) | 0.6599 (SD: N/A) | 0.3376 (SD: N/A) | 2.49% (SD: N/A) | 100.00% (SD: N/A) | N/A | N/A |
| `b_sketch_png`（规范草图 PNG） | `1` | 2.0530 (SD: N/A) | 1.8853 (SD: N/A) | 0.6379 (SD: N/A) | 1.21% (SD: N/A) | 100.00% (SD: N/A) | N/A | N/A |
| `c_primitives`（结构图元 JSON） | `1` | 0.0000 (SD: N/A)（由输入保证） | 0.0000 (SD: N/A)（由输入保证） | 1.0000 (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 100.00% (SD: N/A)（由输入保证） | 100.00% (SD: N/A) | 0.00% (SD: N/A) |
| `d_engine_sync`（引擎原生锁定白模同步） | `1` | 0.0000 (SD: N/A)（由输入保证） | 0.0000 (SD: N/A)（由输入保证） | 1.0000 (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A) | 100.00% (SD: N/A) |

| 条件 | 完成/总数 | 审计洁净 | 5 项精修达标 | 精修得分 | 墙钟耗时 (s) | 有效 Token | 总吞吐 Token | 人工搭白模耗时 | 多人盲评排名 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text` | `1/1` | N/A（未审计 1/1） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `b_sketch_png` | `1/1` | N/A（未审计 1/1） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `c_primitives` | `1/1` | N/A（未审计 1/1） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `d_engine_sync` | `1/1` | N/A（未审计 1/1） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |

### 引擎 `godot` | 场景 `tingyu_courtyard`（听雨轩 · 栖云小院） | 模型 `inherit`

> 来源标注：来自 v0.5.1 旧运行，按新口径重判

| 条件 | 样本数 n | 3D 位置 RMSE (m) | 水平 XZ RMSE (m) | 平面投影 Mean IoU | 房间尺寸误差 (%) | 真值偏离率 (%) | 锁定篡改率 (%) | 受保护保持率 (%) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text`（纯文字描述） | `3` | 3.2890 ± 2.1397 (0.8675 至 4.9247) | 3.2317 ± 2.1311 (0.8379 至 4.9224) | 0.2408 ± 0.0282 (0.2094 至 0.2638) | 2.54% ± 0.19% (2.32% 至 2.69%) | 100.00% ± 0.00% (100.00% 至 100.00%) | N/A | N/A |
| `b_sketch_png`（规范草图 PNG） | `3` | 1.2718 ± 1.1688 (0.1546 至 2.4861) | 1.1584 ± 1.1545 (0.0045 至 2.3134) | 0.7484 ± 0.2751 (0.4371 至 0.9588) | 1.37% ± 0.27% (1.21% 至 1.68%) | 96.30% ± 6.41% (88.89% 至 100.00%) | N/A | N/A |
| `c_primitives`（结构图元 JSON） | `3` | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 1.0000 ± 0.0000 (1.0000 至 1.0000)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%) | 100.00% ± 0.00% (100.00% 至 100.00%) |
| `d_engine_sync`（引擎原生锁定白模同步） | `3` | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 1.0000 ± 0.0000 (1.0000 至 1.0000)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%) | 100.00% ± 0.00% (100.00% 至 100.00%) |

| 条件 | 完成/总数 | 审计洁净 | 5 项精修达标 | 精修得分 | 墙钟耗时 (s) | 有效 Token | 总吞吐 Token | 人工搭白模耗时 | 多人盲评排名 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text` | `3/3` | N/A（未审计 3/3） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `b_sketch_png` | `3/3` | N/A（未审计 3/3） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `c_primitives` | `3/3` | N/A（未审计 3/3） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |
| `d_engine_sync` | `3/3` | N/A（未审计 3/3） | N/A | N/A | N/A | N/A | N/A | 待真人数据 | 待真人数据 |

### 引擎 `ue` | 场景 `cyber_vault`（CYBER VAULT // SECTOR 04） | 模型 `flash`

| 条件 | 样本数 n | 3D 位置 RMSE (m) | 水平 XZ RMSE (m) | 平面投影 Mean IoU | 房间尺寸误差 (%) | 真值偏离率 (%) | 锁定篡改率 (%) | 受保护保持率 (%) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text`（纯文字描述） | `1` | 0.9117 (SD: N/A) | 0.9092 (SD: N/A) | 0.2998 (SD: N/A) | 0.00% (SD: N/A) | 100.00% (SD: N/A) | N/A | N/A |
| `b_sketch_png`（规范草图 PNG） | `1` | 0.3129 (SD: N/A) | 0.3078 (SD: N/A) | 0.5916 (SD: N/A) | 0.00% (SD: N/A) | 100.00% (SD: N/A) | N/A | N/A |
| `c_primitives`（结构图元 JSON） | `1` | 0.0000 (SD: N/A)（由输入保证） | 0.0000 (SD: N/A)（由输入保证） | 1.0000 (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A) | 100.00% (SD: N/A) |
| `d_engine_sync`（引擎原生锁定白模同步） | `1` | 0.0000 (SD: N/A)（由输入保证） | 0.0000 (SD: N/A)（由输入保证） | 1.0000 (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A) | 100.00% (SD: N/A) |

| 条件 | 完成/总数 | 审计洁净 | 5 项精修达标 | 精修得分 | 墙钟耗时 (s) | 有效 Token | 总吞吐 Token | 人工搭白模耗时 | 多人盲评排名 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text` | `1/1` | 1/1 | 3.00 (SD: N/A) | 90.60 (SD: N/A) | 482.74 (SD: N/A) | 246,726.0 (SD: N/A) | 3,139,281.0 (SD: N/A) | 待真人数据 | 待真人数据 |
| `b_sketch_png` | `1/1` | 1/1 | 4.00 (SD: N/A) | 97.00 (SD: N/A) | 361.26 (SD: N/A) | 180,905.0 (SD: N/A) | 1,661,554.0 (SD: N/A) | 待真人数据 | 待真人数据 |
| `c_primitives` | `1/1` | 1/1 | 4.00 (SD: N/A) | 97.00 (SD: N/A) | 674.32 (SD: N/A) | 212,314.0 (SD: N/A) | 2,348,904.0 (SD: N/A) | 待真人数据 | 待真人数据 |
| `d_engine_sync` | `1/1` | 1/1 | 4.00 (SD: N/A) | 97.00 (SD: N/A) | 431.96 (SD: N/A) | 224,029.0 (SD: N/A) | 3,456,977.0 (SD: N/A) | 待真人数据 | 待真人数据 |

### 引擎 `ue` | 场景 `cyber_vault`（CYBER VAULT // SECTOR 04） | 模型 `inherit`

| 条件 | 样本数 n | 3D 位置 RMSE (m) | 水平 XZ RMSE (m) | 平面投影 Mean IoU | 房间尺寸误差 (%) | 真值偏离率 (%) | 锁定篡改率 (%) | 受保护保持率 (%) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text`（纯文字描述） | `3` | 0.8278 ± 0.1190 (0.6924 至 0.9156) | 0.8113 ± 0.1408 (0.6500 至 0.9101) | 0.3161 ± 0.1741 (0.1696 至 0.5086) | 0.02% ± 0.04% (0.00% 至 0.07%) | 94.74% ± 0.00% (94.74% 至 94.74%) | N/A | N/A |
| `b_sketch_png`（规范草图 PNG） | `3` | 0.1472 ± 0.0337 (0.1083 至 0.1667) | 0.0000 ± 0.0000 (0.0000 至 0.0000) | 0.8915 ± 0.0874 (0.7971 至 0.9697) | 1.41% ± 0.24% (1.27% 至 1.69%) | 91.23% ± 15.20% (73.68% 至 100.00%) | N/A | N/A |
| `c_primitives`（结构图元 JSON） | `3` | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 1.0000 ± 0.0000 (1.0000 至 1.0000)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%) | 100.00% ± 0.00% (100.00% 至 100.00%) |
| `d_engine_sync`（引擎原生锁定白模同步） | `3` | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 1.0000 ± 0.0000 (1.0000 至 1.0000)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%) | 100.00% ± 0.00% (100.00% 至 100.00%) |

| 条件 | 完成/总数 | 审计洁净 | 5 项精修达标 | 精修得分 | 墙钟耗时 (s) | 有效 Token | 总吞吐 Token | 人工搭白模耗时 | 多人盲评排名 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text` | `3/3` | 3/3 | 3.33 ± 0.58 (3.00 至 4.00) | 92.73 ± 3.70 (90.60 至 97.00) | 1112.30 ± 349.44 (859.14 至 1510.99) | 319,897.3 ± 70,603.6 (244,266.0 至 384,072.0) | 4,159,086.0 ± 2,605,475.8 (2,430,295.0 至 7,155,843.0) | 待真人数据 | 待真人数据 |
| `b_sketch_png` | `3/3` | 3/3 | 4.00 ± 0.00 (4.00 至 4.00) | 97.00 ± 0.00 (97.00 至 97.00) | 1012.78 ± 69.57 (934.37 至 1067.11) | 267,552.0 ± 12,841.2 (253,974.0 至 279,501.0) | 2,876,822.3 ± 408,781.4 (2,481,469.0 至 3,297,824.0) | 待真人数据 | 待真人数据 |
| `c_primitives` | `3/3` | 3/3 | 4.00 ± 0.00 (4.00 至 4.00) | 97.00 ± 0.00 (97.00 至 97.00) | 818.29 ± 60.09 (752.71 至 870.72) | 261,551.3 ± 16,069.5 (249,521.0 至 279,801.0) | 3,001,040.0 ± 490,512.3 (2,440,030.0 至 3,349,022.0) | 待真人数据 | 待真人数据 |
| `d_engine_sync` | `3/3` | 3/3 | 4.00 ± 0.00 (4.00 至 4.00) | 97.00 ± 0.00 (97.00 至 97.00) | 844.91 ± 114.82 (738.00 至 966.27) | 322,506.7 ± 88,590.4 (267,110.0 至 424,681.0) | 4,375,641.7 ± 567,442.5 (3,745,053.0 至 4,845,077.0) | 待真人数据 | 待真人数据 |

### 引擎 `ue` | 场景 `tingyu_courtyard`（听雨轩 · 栖云小院） | 模型 `flash`

| 条件 | 样本数 n | 3D 位置 RMSE (m) | 水平 XZ RMSE (m) | 平面投影 Mean IoU | 房间尺寸误差 (%) | 真值偏离率 (%) | 锁定篡改率 (%) | 受保护保持率 (%) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text`（纯文字描述） | `1` | 0.7622 (SD: N/A) | 0.7538 (SD: N/A) | 0.2678 (SD: N/A) | 23.31% (SD: N/A) | 100.00% (SD: N/A) | N/A | N/A |
| `b_sketch_png`（规范草图 PNG） | `1` | 0.2217 (SD: N/A) | 0.1909 (SD: N/A) | 0.8520 (SD: N/A) | 22.11% (SD: N/A) | 100.00% (SD: N/A) | N/A | N/A |
| `c_primitives`（结构图元 JSON） | `1` | 0.0000 (SD: N/A)（由输入保证） | 0.0000 (SD: N/A)（由输入保证） | 1.0000 (SD: N/A)（由输入保证） | 15.68% (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A) | 100.00% (SD: N/A) |
| `d_engine_sync`（引擎原生锁定白模同步） | `1` | 0.0000 (SD: N/A)（由输入保证） | 0.0000 (SD: N/A)（由输入保证） | 1.0000 (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A)（由输入保证） | 0.00% (SD: N/A) | 100.00% (SD: N/A) |

| 条件 | 完成/总数 | 审计洁净 | 5 项精修达标 | 精修得分 | 墙钟耗时 (s) | 有效 Token | 总吞吐 Token | 人工搭白模耗时 | 多人盲评排名 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text` | `1/1` | 1/1 | 3.00 (SD: N/A) | 66.00 (SD: N/A) | 1145.54 (SD: N/A) | 454,824.0 (SD: N/A) | 8,340,905.0 (SD: N/A) | 待真人数据 | 待真人数据 |
| `b_sketch_png` | `1/1` | 1/1 | 4.00 (SD: N/A) | 71.00 (SD: N/A) | 1198.65 (SD: N/A) | 390,089.0 (SD: N/A) | 6,806,077.0 (SD: N/A) | 待真人数据 | 待真人数据 |
| `c_primitives` | `1/1` | 1/1 | 5.00 (SD: N/A) | 80.00 (SD: N/A) | 646.25 (SD: N/A) | 248,040.0 (SD: N/A) | 2,741,179.0 (SD: N/A) | 待真人数据 | 待真人数据 |
| `d_engine_sync` | `1/1` | 1/1 | 5.00 (SD: N/A) | 80.00 (SD: N/A) | 604.69 (SD: N/A) | 320,660.0 (SD: N/A) | 4,650,425.0 (SD: N/A) | 待真人数据 | 待真人数据 |

### 引擎 `ue` | 场景 `tingyu_courtyard`（听雨轩 · 栖云小院） | 模型 `inherit`

| 条件 | 样本数 n | 3D 位置 RMSE (m) | 水平 XZ RMSE (m) | 平面投影 Mean IoU | 房间尺寸误差 (%) | 真值偏离率 (%) | 锁定篡改率 (%) | 受保护保持率 (%) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text`（纯文字描述） | `3` | 0.6437 ± 0.0086 (0.6371 至 0.6535) | 0.6109 ± 0.0156 (0.5985 至 0.6284) | 0.2155 ± 0.1273 (0.0745 至 0.3222) | 25.04% ± 2.02% (23.37% 至 27.29%) | 100.00% ± 0.00% (100.00% 至 100.00%) | N/A | N/A |
| `b_sketch_png`（规范草图 PNG） | `3` | 0.7217 ± 1.1228 (0.0261 至 2.0170) | 0.6830 ± 1.1484 (0.0000 至 2.0088) | 0.7574 ± 0.1706 (0.5759 至 0.9146) | 7.83% ± 7.87% (1.75% 至 16.71%) | 100.00% ± 0.00% (100.00% 至 100.00%) | N/A | N/A |
| `c_primitives`（结构图元 JSON） | `3` | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 1.0000 ± 0.0000 (1.0000 至 1.0000)（由输入保证） | 11.71% ± 16.56% (0.00% 至 23.42%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%) | 100.00% ± 0.00% (100.00% 至 100.00%) |
| `d_engine_sync`（引擎原生锁定白模同步） | `3` | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 0.0000 ± 0.0000 (0.0000 至 0.0000)（由输入保证） | 1.0000 ± 0.0000 (1.0000 至 1.0000)（由输入保证） | 12.86% ± 11.89% (0.00% 至 23.45%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%)（由输入保证） | 0.00% ± 0.00% (0.00% 至 0.00%) | 100.00% ± 0.00% (100.00% 至 100.00%) |

| 条件 | 完成/总数 | 审计洁净 | 5 项精修达标 | 精修得分 | 墙钟耗时 (s) | 有效 Token | 总吞吐 Token | 人工搭白模耗时 | 多人盲评排名 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `a_text` | `3/3` | 3/3 | 5.00 ± 0.00 (5.00 至 5.00) | 80.00 ± 0.00 (80.00 至 80.00) | 1179.46 ± 142.61 (1058.35 至 1336.65) | 362,592.0 ± 25,519.1 (345,436.0 至 391,918.0) | 4,263,792.0 ± 1,225,286.1 (3,455,977.0 至 5,673,633.0) | 待真人数据 | 待真人数据 |
| `b_sketch_png` | `3/3` | 3/3 | 5.00 ± 0.00 (5.00 至 5.00) | 80.00 ± 0.00 (80.00 至 80.00) | 1294.13 ± 301.28 (1110.66 至 1641.84) | 405,635.3 ± 96,883.7 (342,603.0 至 517,193.0) | 5,683,532.0 ± 2,327,437.8 (4,088,564.0 至 8,354,255.0) | 待真人数据 | 待真人数据 |
| `c_primitives` | `2/3` | 3/3 | 5.00 ± 0.00 (5.00 至 5.00) | 80.00 ± 0.00 (80.00 至 80.00) | 1414.33 ± 211.17 (1170.54 至 1540.15) | 356,809.3 ± 44,287.1 (327,458.0 至 407,751.0) | 5,341,900.3 ± 680,073.6 (4,614,461.0 至 5,961,792.0) | 待真人数据 | 待真人数据 |
| `d_engine_sync` | `3/3` | 3/3 | 5.00 ± 0.00 (5.00 至 5.00) | 80.00 ± 0.00 (80.00 至 80.00) | 1453.42 ± 459.63 (957.95 至 1865.91) | 439,678.0 ± 76,456.4 (351,850.0 至 491,355.0) | 6,429,262.7 ± 2,430,964.2 (4,067,205.0 至 8,923,722.0) | 待真人数据 | 待真人数据 |

## 2. 人工对照数据与盲评汇总

| 人工评估项 | 当前状态 | 采集与汇总命令说明 |
| :--- | :---: | :--- |
| 人工搭白模耗时 | **待真人数据** | `python -m gah_evals.human.timing --engine <ue|godot> --scene <scene_id> --participant <P01> --seconds <秒数> --out docs/experiments/results/human_graybox_timing.json` |
| 多人盲评排名 | **待真人数据** | `gah_evals.human.blind_eval（make_blind_pack / aggregate_ratings）` |

> 严禁生成、估算或伪造真人实验数据；两栏在采集真实人类计时与多人盲评记录前必须保持「待真人数据」。

## 3. 轨迹审计与异常运行标注

### 3.2 未完成或超时运行（按受试协议保留记录，不重跑替换）

| 运行 ID | 引擎 | 场景 | 条件 | 模型 | 轮次 | 状态 | 含场景产出 |
| :--- | :---: | :--- | :--- | :---: | :---: | :---: | :---: |
| `ue_tingyu_courtyard_c_primitives_inherit_r1` | `ue` | `tingyu_courtyard` | `c_primitives` | `inherit` | `1` | `failed` | 否 |

## 4. 逐场明细索引

| 运行 ID | 引擎 | 场景 | 条件 | 模型 | 状态 | 审计 | 3D RMSE (m) | XZ RMSE (m) | Mean IoU | 房间误差 (%) | 真值偏离率 (%) | 锁定篡改率 (%) | 受保护保持率 (%) | 来源标注 |
| :--- | :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `godot_cyber_vault_a_text_flash_r1` | `godot` | `cyber_vault` | `a_text` | `flash` | `completed` | N/A | 4.5942 | 4.4981 | 0.1371 | 7.14% | 73.68% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_a_text_inherit_r1` | `godot` | `cyber_vault` | `a_text` | `inherit` | `completed` | N/A | 1.6447 | 0.5657 | 0.2360 | 0.00% | 100.00% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_a_text_inherit_r2` | `godot` | `cyber_vault` | `a_text` | `inherit` | `completed` | N/A | 1.2856 | 1.2807 | 0.1548 | 0.00% | 94.74% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_a_text_inherit_r3` | `godot` | `cyber_vault` | `a_text` | `inherit` | `completed` | N/A | 0.8979 | 0.8938 | 0.1642 | 0.00% | 94.74% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_b_sketch_png_flash_r1` | `godot` | `cyber_vault` | `b_sketch_png` | `flash` | `completed` | N/A | 0.3705 | 0.3131 | 0.6752 | 6.31% | 89.47% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_b_sketch_png_inherit_r1` | `godot` | `cyber_vault` | `b_sketch_png` | `inherit` | `completed` | N/A | 0.1750 | 0.0000 | 1.0000 | 0.00% | 31.58% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_b_sketch_png_inherit_r2` | `godot` | `cyber_vault` | `b_sketch_png` | `inherit` | `completed` | N/A | 4.7647 | 4.6744 | 0.2069 | 0.00% | 89.47% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_b_sketch_png_inherit_r3` | `godot` | `cyber_vault` | `b_sketch_png` | `inherit` | `completed` | N/A | 0.1633 | 0.0000 | 0.9321 | 0.00% | 78.95% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_c_primitives_flash_r1` | `godot` | `cyber_vault` | `c_primitives` | `flash` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_c_primitives_inherit_r1` | `godot` | `cyber_vault` | `c_primitives` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_c_primitives_inherit_r2` | `godot` | `cyber_vault` | `c_primitives` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_c_primitives_inherit_r3` | `godot` | `cyber_vault` | `c_primitives` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_d_engine_sync_flash_r1` | `godot` | `cyber_vault` | `d_engine_sync` | `flash` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_d_engine_sync_inherit_r1` | `godot` | `cyber_vault` | `d_engine_sync` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_d_engine_sync_inherit_r2` | `godot` | `cyber_vault` | `d_engine_sync` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_cyber_vault_d_engine_sync_inherit_r3` | `godot` | `cyber_vault` | `d_engine_sync` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_a_text_flash_r1` | `godot` | `tingyu_courtyard` | `a_text` | `flash` | `completed` | N/A | 0.6749 | 0.6599 | 0.3376 | 2.49% | 100.00% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_a_text_inherit_r1` | `godot` | `tingyu_courtyard` | `a_text` | `inherit` | `completed` | N/A | 0.8675 | 0.8379 | 0.2638 | 2.69% | 100.00% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_a_text_inherit_r2` | `godot` | `tingyu_courtyard` | `a_text` | `inherit` | `completed` | N/A | 4.9247 | 4.9224 | 0.2094 | 2.61% | 100.00% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_a_text_inherit_r3` | `godot` | `tingyu_courtyard` | `a_text` | `inherit` | `completed` | N/A | 4.0748 | 3.9349 | 0.2493 | 2.32% | 100.00% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_b_sketch_png_flash_r1` | `godot` | `tingyu_courtyard` | `b_sketch_png` | `flash` | `completed` | N/A | 2.0530 | 1.8853 | 0.6379 | 1.21% | 100.00% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_b_sketch_png_inherit_r1` | `godot` | `tingyu_courtyard` | `b_sketch_png` | `inherit` | `completed` | N/A | 0.1546 | 0.0045 | 0.9588 | 1.21% | 88.89% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_b_sketch_png_inherit_r2` | `godot` | `tingyu_courtyard` | `b_sketch_png` | `inherit` | `completed` | N/A | 2.4861 | 2.3134 | 0.4371 | 1.21% | 100.00% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_b_sketch_png_inherit_r3` | `godot` | `tingyu_courtyard` | `b_sketch_png` | `inherit` | `completed` | N/A | 1.1747 | 1.1574 | 0.8492 | 1.68% | 100.00% | N/A | N/A | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_c_primitives_flash_r1` | `godot` | `tingyu_courtyard` | `c_primitives` | `flash` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 100.00% | 100.00% | 0.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_c_primitives_inherit_r1` | `godot` | `tingyu_courtyard` | `c_primitives` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_c_primitives_inherit_r2` | `godot` | `tingyu_courtyard` | `c_primitives` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_c_primitives_inherit_r3` | `godot` | `tingyu_courtyard` | `c_primitives` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_d_engine_sync_flash_r1` | `godot` | `tingyu_courtyard` | `d_engine_sync` | `flash` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_d_engine_sync_inherit_r1` | `godot` | `tingyu_courtyard` | `d_engine_sync` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_d_engine_sync_inherit_r2` | `godot` | `tingyu_courtyard` | `d_engine_sync` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `godot_tingyu_courtyard_d_engine_sync_inherit_r3` | `godot` | `tingyu_courtyard` | `d_engine_sync` | `inherit` | `completed` | N/A | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | 来自 v0.5.1 旧运行，按新口径重判 |
| `ue_cyber_vault_a_text_flash_r1` | `ue` | `cyber_vault` | `a_text` | `flash` | `completed` | 洁净 | 0.9117 | 0.9092 | 0.2998 | 0.00% | 100.00% | N/A | N/A | — |
| `ue_cyber_vault_a_text_inherit_r1` | `ue` | `cyber_vault` | `a_text` | `inherit` | `completed` | 洁净 | 0.6924 | 0.6500 | 0.2700 | 0.07% | 94.74% | N/A | N/A | — |
| `ue_cyber_vault_a_text_inherit_r2` | `ue` | `cyber_vault` | `a_text` | `inherit` | `completed` | 洁净 | 0.8753 | 0.8737 | 0.5086 | 0.00% | 94.74% | N/A | N/A | — |
| `ue_cyber_vault_a_text_inherit_r3` | `ue` | `cyber_vault` | `a_text` | `inherit` | `completed` | 洁净 | 0.9156 | 0.9101 | 0.1696 | 0.00% | 94.74% | N/A | N/A | — |
| `ue_cyber_vault_b_sketch_png_flash_r1` | `ue` | `cyber_vault` | `b_sketch_png` | `flash` | `completed` | 洁净 | 0.3129 | 0.3078 | 0.5916 | 0.00% | 100.00% | N/A | N/A | — |
| `ue_cyber_vault_b_sketch_png_inherit_r1` | `ue` | `cyber_vault` | `b_sketch_png` | `inherit` | `completed` | 洁净 | 0.1083 | 0.0000 | 0.9078 | 1.27% | 100.00% | N/A | N/A | — |
| `ue_cyber_vault_b_sketch_png_inherit_r2` | `ue` | `cyber_vault` | `b_sketch_png` | `inherit` | `completed` | 洁净 | 0.1667 | 0.0000 | 0.7971 | 1.69% | 100.00% | N/A | N/A | — |
| `ue_cyber_vault_b_sketch_png_inherit_r3` | `ue` | `cyber_vault` | `b_sketch_png` | `inherit` | `completed` | 洁净 | 0.1667 | 0.0000 | 0.9697 | 1.27% | 73.68% | N/A | N/A | — |
| `ue_cyber_vault_c_primitives_flash_r1` | `ue` | `cyber_vault` | `c_primitives` | `flash` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | — |
| `ue_cyber_vault_c_primitives_inherit_r1` | `ue` | `cyber_vault` | `c_primitives` | `inherit` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | — |
| `ue_cyber_vault_c_primitives_inherit_r2` | `ue` | `cyber_vault` | `c_primitives` | `inherit` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | — |
| `ue_cyber_vault_c_primitives_inherit_r3` | `ue` | `cyber_vault` | `c_primitives` | `inherit` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | — |
| `ue_cyber_vault_d_engine_sync_flash_r1` | `ue` | `cyber_vault` | `d_engine_sync` | `flash` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | — |
| `ue_cyber_vault_d_engine_sync_inherit_r1` | `ue` | `cyber_vault` | `d_engine_sync` | `inherit` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | — |
| `ue_cyber_vault_d_engine_sync_inherit_r2` | `ue` | `cyber_vault` | `d_engine_sync` | `inherit` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | — |
| `ue_cyber_vault_d_engine_sync_inherit_r3` | `ue` | `cyber_vault` | `d_engine_sync` | `inherit` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | — |
| `ue_tingyu_courtyard_a_text_flash_r1` | `ue` | `tingyu_courtyard` | `a_text` | `flash` | `completed` | 洁净 | 0.7622 | 0.7538 | 0.2678 | 23.31% | 100.00% | N/A | N/A | — |
| `ue_tingyu_courtyard_a_text_inherit_r1` | `ue` | `tingyu_courtyard` | `a_text` | `inherit` | `completed` | 洁净 | 0.6371 | 0.5985 | 0.2497 | 23.37% | 100.00% | N/A | N/A | — |
| `ue_tingyu_courtyard_a_text_inherit_r2` | `ue` | `tingyu_courtyard` | `a_text` | `inherit` | `completed` | 洁净 | 0.6406 | 0.6284 | 0.3222 | 24.46% | 100.00% | N/A | N/A | — |
| `ue_tingyu_courtyard_a_text_inherit_r3` | `ue` | `tingyu_courtyard` | `a_text` | `inherit` | `completed` | 洁净 | 0.6535 | 0.6058 | 0.0745 | 27.29% | 100.00% | N/A | N/A | — |
| `ue_tingyu_courtyard_b_sketch_png_flash_r1` | `ue` | `tingyu_courtyard` | `b_sketch_png` | `flash` | `completed` | 洁净 | 0.2217 | 0.1909 | 0.8520 | 22.11% | 100.00% | N/A | N/A | — |
| `ue_tingyu_courtyard_b_sketch_png_inherit_r1` | `ue` | `tingyu_courtyard` | `b_sketch_png` | `inherit` | `completed` | 洁净 | 2.0170 | 2.0088 | 0.5759 | 5.02% | 100.00% | N/A | N/A | — |
| `ue_tingyu_courtyard_b_sketch_png_inherit_r2` | `ue` | `tingyu_courtyard` | `b_sketch_png` | `inherit` | `completed` | 洁净 | 0.1219 | 0.0402 | 0.9146 | 1.75% | 100.00% | N/A | N/A | — |
| `ue_tingyu_courtyard_b_sketch_png_inherit_r3` | `ue` | `tingyu_courtyard` | `b_sketch_png` | `inherit` | `completed` | 洁净 | 0.0261 | 0.0000 | 0.7816 | 16.71% | 100.00% | N/A | N/A | — |
| `ue_tingyu_courtyard_c_primitives_flash_r1` | `ue` | `tingyu_courtyard` | `c_primitives` | `flash` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 15.68% | 0.00% | 0.00% | 100.00% | — |
| `ue_tingyu_courtyard_c_primitives_inherit_r1` | `ue` | `tingyu_courtyard` | `c_primitives` | `inherit` | `failed` | 洁净 | N/A | N/A | N/A | N/A | N/A | N/A | N/A | — |
| `ue_tingyu_courtyard_c_primitives_inherit_r2` | `ue` | `tingyu_courtyard` | `c_primitives` | `inherit` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 23.42% | 0.00% | 0.00% | 100.00% | — |
| `ue_tingyu_courtyard_c_primitives_inherit_r3` | `ue` | `tingyu_courtyard` | `c_primitives` | `inherit` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | — |
| `ue_tingyu_courtyard_d_engine_sync_flash_r1` | `ue` | `tingyu_courtyard` | `d_engine_sync` | `flash` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | — |
| `ue_tingyu_courtyard_d_engine_sync_inherit_r1` | `ue` | `tingyu_courtyard` | `d_engine_sync` | `inherit` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 15.14% | 0.00% | 0.00% | 100.00% | — |
| `ue_tingyu_courtyard_d_engine_sync_inherit_r2` | `ue` | `tingyu_courtyard` | `d_engine_sync` | `inherit` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 0.00% | 0.00% | 0.00% | 100.00% | — |
| `ue_tingyu_courtyard_d_engine_sync_inherit_r3` | `ue` | `tingyu_courtyard` | `d_engine_sync` | `inherit` | `completed` | 洁净 | 0.0000 | 0.0000 | 1.0000 | 23.45% | 0.00% | 0.00% | 100.00% | — |
