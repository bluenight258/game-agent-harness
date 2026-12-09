# UE5 Naming & Modern Subsystem API Cheatsheet

## 1. Coordinate System & Units
- **Handedness**: Left-handed **Z-up / X-forward / Y-right**.
- **Units**: `1 Unreal Unit = 1 cm`. Angles in degrees `(Pitch, Yaw, Roll)`.
- **Scale invariant**: All scale components must be finite and non-zero.

## 2. Modern Subsystem Replacements
Never call legacy `EditorLevelLibrary` methods (banned by `SchemaValidator` and `skill_validator`). Use UE 5.8 editor subsystems instead:

| Task | Modern UE 5.8 API |
|---|---|
| Spawn / Destroy / Select Actors | `unreal.get_editor_subsystem(unreal.EditorActorSubsystem)` |
| Load / Save / Check PIE Level | `unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)` |
| Get Editor World / Viewport Camera | `unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)` |
| Load / Rename / Save Assets | `unreal.EditorAssetLibrary` / `unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)` |
| Edit & Recompile Materials | `unreal.MaterialEditingLibrary` |
| Edit Level Sequences | `unreal.get_editor_subsystem(unreal.LevelSequenceEditorSubsystem)` |

## 3. Asset Prefixes & Lighting Baseline
- Prefixes: `BP_`, `WBP_`, `SM_`, `SK_`, `M_`, `MI_`, `MF_`, `T_`, `L_`, `LS_`, `DT_`, `DA_`.
- **Template Lighting Calibration**: Starter/blank UE5 levels commonly calibrate `DirectionalLight` near `intensity: 10`. Check existing exposure and directional intensity before applying values like `100000` lux.
- **PIE Runtime Paths**: While PIE is running, level actor object paths carry the `UEDPIE_<id>_` prefix (e.g., `/Game/Maps/UEDPIE_0_L_Main.UEDPIE_0_L_Main:PersistentLevel.ActorA`). Never save packages during PIE.
- **GPU Stability**: For heavy lighting/shader work on Windows, configure `TdrDelay=60` and `TdrDdiDelay=60` under `GraphicsDrivers`.
