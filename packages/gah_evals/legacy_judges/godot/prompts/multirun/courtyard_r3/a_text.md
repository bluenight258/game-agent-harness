你正在执行中式古典庭院四路输入模态重复盲测 **R3-(a) 纯文字描述组**。
- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_multirun\courtyard_r3\cond_a_text`
- 唯一空间输入（纯自然语言意图，无草图、无结构 JSON、无预建白模）：
  请搭建一座宽约 22 米（东西向 X）、长约 18 米（南北向 Z）、粉墙高约 3.7 米的江南古典中式庭院「听雨轩 · 栖云小院」：
  1. 四周围以暖白粉墙、青石勒脚与黛瓦压顶，院坪铺设青石板。
  2. 庭院中央偏南下沉一座长方形翡翠荷花池，池中荷叶粉荷摇曳；一座三段折转的九曲青石桥跨池连接南北院坪，桥旁点缀低矮望柱，保持中轴视野通透。
  3. 荷花池北侧抬升一座宽敞的青石台基（前设踏跺台阶与镂空木栏），其上立四根朱漆圆木柱撑起「听雨轩」重檐黛瓦飞檐亭轩；悬黑漆描金匾额「听 雨 轩」，亭后为暖黄透光格扇屏风，亭内放圆青石桌与石鼓凳，前檐挂两盏红宫灯。
  4. 庭院西侧沿西墙建一座带抬升台基的江南抄手游廊（朱漆廊柱、美人靠、单坡黛瓦顶、挂三盏暖红灯笼）。
  5. 庭院东侧偏北竖起一面粉墙黛瓦花墙，墙上开一座真正的圆月洞门（CSG 镂空）和一扇方花窗，门洞前方不要放置遮挡物，透过月洞门可以直接望见后方东小院的太湖奇石、暖光石灯笼与翠竹丛借景。
  6. 围墙北侧与角落错落点缀翠竹丛与苍劲古松，营造黄昏暖金落日与清冷暮色阴影交织的诗意江南氛围。
【必做步骤】
1. 调用 `python Scripts/harness_preflight.py lookdev-export --theme chinese_courtyard --arena-size 22.0,3.7,18.0 --out .harness\modality_multirun\courtyard_r3\cond_a_text\inputs\courtyard_lookdev.json`。
2. 构建完整可漫游 `scenes/chinese_courtyard.tscn` 与 `scripts/*.gd`（`Player` 在 `(0.0, 0.08, 7.25)`、`Camera3D` `(0, 1.65, 0)`、`fov = 62.0`、`current = true`、面朝 `(0.0, 2.35, -5.6)`，清晰结构命名 + 实体碰撞体 + 0 裁切 2D HUD）。
3. 运行 `python Scripts/harness_preflight.py audit-project --project .harness\modality_multirun\courtyard_r3\cond_a_text --out .harness\modality_multirun\courtyard_r3\cond_a_text\inputs\audit_project.json` 直到 `overall_pass == true`。
4. 严禁访问其他目录（包括 `courtyard_ablation/`、`chinese_courtyard_demo/`、`scratch/` 或其他兄弟目录），完成后简洁汇报。