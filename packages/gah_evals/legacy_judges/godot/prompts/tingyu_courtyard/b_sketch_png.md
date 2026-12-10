你正在执行中式古典庭院四路输入模态盲测的 **(b) 规范草图 PNG 识图组 (`cond_b_sketch_png`)**。

- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\courtyard_ablation\cond_b_sketch_png`
- 空间输入来源（必须先用 `read_file` 查看你的俯视草图）：
  `.harness\courtyard_ablation\cond_b_sketch_png\inputs\courtyard_sketch.png`
- 任务目标：
  严格忠实于俯视草图中的空间比例、建筑位置、九曲桥折线、主亭四柱布局、西侧抄手游廊范围、中央荷花池与东侧圆月洞门+方花窗位置，打造黄昏暖金暮色下的江南古典中式庭院「听雨轩 · 栖云小院」（含重檐黛瓦飞檐亭轩、黑漆金字匾额「听 雨 轩」、亭内石桌石凳与背屏暖光格扇、CSG 镂空圆月洞门、门后竹林太湖石借景、暖红灯笼与借景古松）。

【必做步骤】
1. 首先用 `read_file` 仔细观察 `inputs/courtyard_sketch.png` 的网格比例尺、各区空间关系与高度标注。
2. 运行 `python Scripts/harness_preflight.py lookdev-export --theme chinese_courtyard --arena-size 22.0,3.7,18.0 --out .harness\courtyard_ablation\cond_b_sketch_png\inputs\courtyard_lookdev.json` 获取 4 套中式程序化 Shader 与黄昏氛围配方。
3. 构建完整可漫游的 `scenes/chinese_courtyard.tscn` 与 `scripts/*.gd`（`Player` 位于 `(0.0, 0.08, 7.25)`，`Camera3D` 位于 `(0, 1.65, 0)`、`fov = 62.0`、`current = true`、面朝正北看向 `(0.0, 2.35, -5.6)`；配套 0 裁切/0 重叠的宋韵墨金 2D HUD），保证所有核心建筑（`PavilionTerrace`、`PavilionPillar_*`、`BridgeSeg_*`、`PondBasinFloor`、`WestCorridorDeck`、`Wall_*`、`CourtFloor_*`）带真实 `CollisionShape3D` 且与草图位置一致。
4. 运行 `python Scripts/harness_preflight.py audit-project --project .harness\courtyard_ablation\cond_b_sketch_png --out .harness\courtyard_ablation\cond_b_sketch_png\inputs\audit_project.json` 直到 `overall_pass == true`。
5. 严禁访问其他目录，完成后简洁汇报结果。