---
name: godot-game-build
description: 使用 godot_agent_harness 高效构建高颜值、零报错、静态可编辑的 Godot 4.6.x 3D/2D 完整游戏工程（Phase 1 空间白盒 QA -> Phase 2 程序化 Shader Look-Dev 精修 -> Phase 3 2D HUD 与 L1–L4 一键审计）。
---

# Godot 4.6.x Harness 完整游戏构建技能

请严格按以下 3 步执行，控制工具调用在高效紧凑范围内（无需反复翻阅仓库内部源码）：

1. **Phase 1 — 空间白盒与防遮挡校验**：
   - 准备 `sketch.json`（含 3D 场馆围墙/立柱/掩体 + `qa_targets` / `qa_scoreboards` / `qa_pillars` / `qa_wall_labels`）；
   - 运行 `Scripts/harness_preflight.py blockout-qa --sketch ... --out-dir ...`；
   - 用 `read_file` 查看 `qa_pov.png` 与 `qa_quad.png` 两张图，确认目标间距 `>= 42px`、3D 记分牌 0 遮挡、侧墙 `10M/18M/24M` 标牌不被立柱挡住。
2. **Phase 2 — Look-Dev 质感与静态 `.tscn` 精修**：
   - 运行 `Scripts/harness_preflight.py lookdev-export --out ...` 获取 Godot 4.6 零外部资产程序化地板/墙面/吊顶 `ShaderMaterial` 与暗调高对比 PBR 灯光方案；
   - 将程序化 `ShaderMaterial` 直接作为 `[sub_resource type="Shader"]` / `[sub_resource type="ShaderMaterial"]` 嵌入静态 `.tscn`（既保留 Godot 编辑器所见即所得可编辑性，又具备顶级地板高光网格与工业金属墙面面板纹理！）；
   - 压低平环境光（`ambient_light_energy` 约 `0.22–0.28`），布置 6 盏冷暖交替 `OmniLight3D` 与密集拱门结构梁柱/水平灯带；
   - 第一人称武器模型细化（机匣、双发光导轨、全息瞄具框+中心红点、双武器差异化枪管、枪口闪光）。
3. **Phase 3 — 2D HUD 零裁切布局与一键 Preflight**：
   - 右下武器框必设 `grow_horizontal = Control.GROW_DIRECTION_BEGIN`、`grow_vertical = Control.GROW_DIRECTION_BEGIN` 与充裕 `offset_left`/`offset_right`；`READY` 横幅置顶于遥测栏下方，杜绝底部与武器框撞车；
   - 运行 `Scripts/harness_preflight.py audit-project --project ... --viewport 1280x720 --out harness_audit.json`，确保 `overall_pass == true` 且全部 `.gd` 通过 L1 安全校验。
