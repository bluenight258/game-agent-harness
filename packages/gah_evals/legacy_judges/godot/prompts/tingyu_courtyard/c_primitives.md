你正在执行中式古典庭院四路输入模态盲测的 **(c) 结构图元 JSON 组 (`cond_c_primitives`)**。

- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\courtyard_ablation\cond_c_primitives`
- 空间输入来源（必须先用 `read_file` 读取结构图元 JSON）：
  `.harness\courtyard_ablation\cond_c_primitives\inputs\courtyard_primitives.json`
- 任务目标：
  严格按照 `courtyard_primitives.json` 中的全部 18 个结构图元名称、精确中心坐标、三维尺寸、锁定元数据（`metadata/harness_lock` / `harness_id` / `harness_role`）以及月洞门/方花窗参数，从零编写出完整精修的黄昏暖金江南古典庭院「听雨轩 · 栖云小院」（含重檐黛瓦飞檐亭轩、黑漆金字匾额「听 雨 轩」、亭内石桌石凳与背屏暖光格扇、CSG 实心镂空圆月洞门、门后竹林太湖石借景、西游廊朱柱红灯笼、荷叶粉荷与借景古松）。

【必做步骤】
1. 首先用 `read_file` 读取 `inputs/courtyard_primitives.json`。
2. 运行 `python Scripts/harness_preflight.py lookdev-export --theme chinese_courtyard --arena-size 22.0,3.7,18.0 --out .harness\courtyard_ablation\cond_c_primitives\inputs\courtyard_lookdev.json` 获取 4 套中式程序化 Shader 与黄昏氛围配方。
3. 严格 1:1 复原全部 18 个结构节点（保留同名、同位、同尺寸 `BoxShape3D` 碰撞体与 `metadata/harness_lock`），并叠加完整的 5 项中式园林美术精修、玩家漫游脚本（`Player` 位于 `(0.0, 0.08, 7.25)`，`Camera3D` `(0, 1.65, 0)`、`fov = 62.0`、`current = true`、面朝 `(0.0, 2.35, -5.6)`）和 0 裁切/0 重叠宋韵墨金 HUD，写入 `scenes/chinese_courtyard.tscn` 与 `scripts/*.gd`。
4. 运行 `python Scripts/harness_preflight.py audit-project --project .harness\courtyard_ablation\cond_c_primitives --out .harness\courtyard_ablation\cond_c_primitives\inputs\audit_project.json` 直到 `overall_pass == true`。
5. 严禁访问其他目录，完成后简洁汇报结果。