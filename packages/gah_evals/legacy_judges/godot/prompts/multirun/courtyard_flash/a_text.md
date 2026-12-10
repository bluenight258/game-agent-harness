你正在执行中式古典庭院四路输入模态跨模型盲测 **Flash-(a) 纯文字描述组**。
- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\modality_multirun\courtyard_flash\cond_a_text`
- 唯一空间输入（纯自然语言，无草图/无JSON/无预建白模）：
  请搭建一座宽约 22 米（X）× 长约 18 米（Z）× 围墙高约 3.7 米的江南古典中式庭院「听雨轩 · 栖云小院」：四围粉墙黛瓦青石板院坪、中央偏南下沉翡翠荷花池配三段折转九曲青石桥、北侧青石台基立四朱柱建重檐黛瓦飞檐亭轩「听雨轩」（黑漆金字匾额、暖光格扇背屏、石桌石凳、红宫灯）、西侧抄手游廊、东侧偏北 CSG 实心镂空圆月洞门+方花窗花墙（门后太湖石翠竹暖光石灯笼借景）与古松天际线。
【必做步骤】
1. 调用 `python Scripts/harness_preflight.py lookdev-export --theme chinese_courtyard --arena-size 22.0,3.7,18.0 --out .harness\modality_multirun\courtyard_flash\cond_a_text\inputs\courtyard_lookdev.json`。
2. 构建完整可漫游 `scenes/chinese_courtyard.tscn` 与 `scripts/*.gd`（`Player` 在 `(0.0, 0.08, 7.25)` 面朝 `(0.0, 2.35, -5.6)`、0 裁切 2D HUD）。
3. 运行 `python Scripts/harness_preflight.py audit-project --project .harness\modality_multirun\courtyard_flash\cond_a_text --out .harness\modality_multirun\courtyard_flash\cond_a_text\inputs\audit_project.json` 直到 `overall_pass == true`。
4. 严禁访问其他目录，完成后简洁汇报。