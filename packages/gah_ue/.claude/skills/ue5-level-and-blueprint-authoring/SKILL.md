---
name: ue5-level-and-blueprint-authoring
description: Author and modify UE 5.8.4 levels, actors, Blueprints, Material Instances, and off-screen viewport captures through serialized transactions, read-back verification, and modern editor subsystems. Use when placing or batching actors (>=5 homogeneous ops), editing Blueprint/Material properties, or capturing -RenderOffScreen screenshots. Do NOT use for C++ .h/.cpp compilation or standalone P4/OFPA redirector cleanup audits.
compatibility: "UE 5.8.4 (C:\\UE58) with PythonScriptPlugin, EditorScriptingUtilities, ModelContextProtocol; Host Python 3.11+/3.14"
metadata:
  owner: ue5-agent-harness
  version: "1.2.0"
  ue_targets: "5.8+"
---

# UE5 Level and Blueprint Authoring

Follow this strict 7-step authoring loop for every level, actor, Blueprint, and material modification in UE 5.8.4. Keep all mutations deterministic, undoable, and verified against read-back state.

## Strict 7-Step Loop

### Step 1: Discover Tools & Inspect Scene State
- Query the MCP Tool Search registry first: call `list_toolsets`, then `describe_toolsets` for `level_actors`, `blueprint_graph`, `material_graph`, `lighting_env`, and `visual_capture`.
- Inspect existing scene lighting and bounds before spawning or tuning lights. Template levels typically calibrate `DirectionalLight` around `intensity: 10` (avoid blindly injecting high physical lux values such as `100000` that blow out exposure).
- Before editing a Blueprint, call `serialize_blueprint(..., depth="Minimal", max_nodes=5000)` to map graphs, variables, and parent class without exhausting context tokens; escalate to `Standard` or `Extended` only for the target graph.
- Check runtime state (`is_pie_active`, `open_level`) and respect left-handed `Z-up / X-forward / Y-right` coordinates with finite, non-zero scales.

### Step 2: Enforce Game-Thread Serial Execution & Batching (`>= 5`)
- Never dispatch parallel write tool calls; the UE Game Thread executes one command at a time via `SerialDispatcher`.
- When performing **`>= 5` homogeneous operations** (spawning meshes, setting actor transforms, batching material parameters), consolidate them into a single `execute_python` batch script instead of N individual MCP calls.
- Start from the verified pattern in [Safe Batch Script Template](scripts/safe_batch_template.py).

### Step 3: Source Control Checkout, Transaction & Modern Subsystems
- Before modifying any `.uasset`, `.umap`, or OFPA (`__ExternalActors__` / `__ExternalObjects__`) package, query Source Control (`query_source_control` / `unreal.SourceControl.query_file_state()`). If any target reports `is_checked_out_other`, abort immediately and report the lock holder.
- Wrap all mutations inside `unreal.ScopedEditorTransaction("<ClearLabel>")` and invoke `obj.modify()` before changing properties so Undo (`Ctrl+Z`) and dirty-package tracking work reliably.
- Use modern editor subsystems exclusively: `unreal.get_editor_subsystem(unreal.EditorActorSubsystem)` and `unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)`. Never use deprecated level helpers (see [UE5 Naming & API Cheatsheet](references/ue5-naming-and-api-cheatsheet.md)).
- If inspecting or manipulating live PIE level actors (`is_pie_active == True`), ensure paths include the `UEDPIE_X_` runtime prefix.

### Step 4: Compile & Write-Readback Verification
- After Blueprint edits, structurally mark and compile (`FKismetEditorUtilities::CompileBlueprint()`), failing fast on any compile error or warning. Format modified nodes cleanly.
- After Material edits, call `unreal.MaterialEditingLibrary.recompile_material(material)`.
- Always execute **`Write -> Read-Back -> Assert -> Diff`** immediately after mutation (checking numeric tolerances `abs <= 1e-4`, `rel <= 1e-5`) to catch UE silent no-ops.

### Step 5: Milestone Persistence (Banned During PIE)
- **PIE Persistence Ban**: Never invoke `save_assets()` or `save_current_level()` while `is_pie_active == True`.
- Confirm PIE is stopped (`is_pie_active == False`), then persist modified assets and the current level explicitly after each milestone or batch.

### Step 6: Off-Screen Visual Verification (`-RenderOffScreen`)
- Never capture screenshots under `-NullRHI`. Use `-RenderOffScreen` for headless visual verification.
- Synchronize `unreal.AutomationLibrary.take_high_res_screenshot()` inside `unreal.register_slate_pre_tick_callback(...)` (unregistering immediately after scheduling) so async capture frames do not race.
- Deliver the rendered image and state summary to an independent evaluator to verify composition, scale, lighting, and UI occlusion.

### Step 7: Structured Report & State Handoff
- Report exact modified asset/actor paths, read-back diff summary, compile/validation status, and screenshot paths.
- Update `.harness/state/tasks.json` status to `done` ONLY after verified acceptance; never delete, reorder, or alter immutable task fields.
- Consult `docs/conventions/asset-naming.md`, `docs/workflows/pie-testing-guide.md`, and `docs/pitfalls/ue5-known-gotchas.md` for project-wide rules.

## Skill Resources
- [UE5 Naming & API Cheatsheet](references/ue5-naming-and-api-cheatsheet.md)
- [Safe Batch Script Template](scripts/safe_batch_template.py)
- [Skill Evaluation Cases](evals/evals.json)
