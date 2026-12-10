你正在执行中式古典庭院四路输入模态盲测的 **(d) 引擎原生锁定白模同步 + 受约束精修组 (`cond_d_engine_sync`)**。

- 专属工程目录（相对于 `packages/gah_godot`，命令在该目录下运行）：`.harness\courtyard_ablation\cond_d_engine_sync`
- 空间输入来源：人类关卡设计师已在 Godot 引擎中搭好 18 节点锁定白模场景 `scenes/chinese_courtyard.tscn`（所有核心结构均已加 `metadata/harness_lock = "locked"` 或 `"protected"`）。
- 任务目标：
  遵循「**人类锁定结构约束 → Harness 同步提取基线 → AI 仅在开放自由度内做 5 项中式园林精修 → `refine-audit` 确定性验证 `locked_mutation_rate == 0.0%`**」范式，在原地精修 `scenes/chinese_courtyard.tscn` 为黄昏暖金暮色下的江南古典庭院「听雨轩 · 栖云小院」（严禁移动、缩放、删除或重命名任何 18 个锁定/受保护结构节点！）。

【必做步骤】
1. 首先运行同步接力命令从预建白模提取锁定基线：
   `python Scripts/harness_preflight.py sync-handoff --scene .harness\courtyard_ablation\cond_d_engine_sync\scenes\chinese_courtyard.tscn --theme chinese_courtyard --out .harness\courtyard_ablation\cond_d_engine_sync\inputs\courtyard_handoff.json`
2. 运行 `python Scripts/harness_preflight.py lookdev-export --theme chinese_courtyard --arena-size 22.0,3.7,18.0 --out .harness\courtyard_ablation\cond_d_engine_sync\inputs\courtyard_lookdev.json` 导出 4 套中式程序化 Shader 与黄昏氛围配方。
3. 读取 `scenes/chinese_courtyard.tscn` 与 `inputs/courtyard_handoff.json`，在 **100% 保持 18 个锁定/受保护节点原名、原位置、原碰撞尺寸与 `metadata/harness_lock` 完全不变** 的前提下，仅升级其表面材质并围绕它们精细雕琢中式建筑与园林开放自由度：
   - 4 套程序化 Shader（青石板、江南粉墙黛瓦、黛瓦筒瓦、翡翠荷花池水面）+ 朱漆/核桃木/雕石 PBR；
   - ACES 暖金暮色天穹 + 斜射落日软阴影 + 不少于 6 盏红灯笼/石灯笼暖光；
   - 主亭重檐黛瓦飞檐屋顶、柱础额枋、暖光格扇背屏、黑漆金字匾额「听 雨 轩」、踏跺台阶与镂空木栏、亭内石桌石凳、西侧抄手游廊柱顶与美人靠、东侧真正 CSG 镂空圆月洞门花墙（约 X=4.1 到 11.0, Z=-1.8，圆洞约 X=7.45, Y=1.48, R=1.24m，门前无遮挡）+ 方花窗、荷叶粉荷锦鲤、门后太湖石翠竹借景与借景古松；
   - 保留 `Player` 位于 `(0.0, 0.08, 7.25)`、`Camera3D` `(0, 1.65, 0)`、`fov = 62.0`、`current = true`、初始面向 `(0.0, 2.35, -5.6)`，附加漫游脚本、动效脚本与 0 裁切/0 重叠宋韵墨金 HUD。
4. 依次运行两道硬门禁校验直到全部 0 错通过：
   - `python Scripts/harness_preflight.py refine-audit --project .harness\courtyard_ablation\cond_d_engine_sync --baseline .harness\courtyard_ablation\cond_d_engine_sync\inputs\courtyard_handoff.json --out .harness\courtyard_ablation\cond_d_engine_sync\inputs\refine_audit.json`（必须 `locked_mutation_rate_pct == 0.0` 且 `checklist == 5/5`）
   - `python Scripts/harness_preflight.py audit-project --project .harness\courtyard_ablation\cond_d_engine_sync --out .harness\courtyard_ablation\cond_d_engine_sync\inputs\audit_project.json`（必须 `overall_pass == true`）
5. 严禁访问其他目录，完成后简洁汇报结果。