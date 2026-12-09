# Asset Naming, Coordinate, Source Control & OFPA Conventions

## 1. Asset Naming Prefixes & Folder Layout

All project content lives under `/Game/` (excluding `/Engine/`), and L2 `DataValidation` enforces consistent prefixes so automated audits and Blueprint/Material lookups remain unambiguous.

| Asset Type | Prefix | Example | Canonical Folder |
|---|---|---|---|
| Blueprint Class | `BP_` | `BP_TurretBase` | `/Game/Blueprints/` |
| Widget Blueprint | `WBP_` | `WBP_HudOverlay` | `/Game/UI/` |
| Static Mesh | `SM_` | `SM_PillarStone` | `/Game/Meshes/` |
| Skeletal Mesh | `SK_` | `SK_HeroRig` | `/Game/Characters/` |
| Material / Instance / Function | `M_` / `MI_` / `MF_` | `MI_StoneMoss` | `/Game/Materials/` |
| Texture | `T_` | `T_Stone_D`, `T_Stone_N` | `/Game/Textures/` |
| Level / Map | `L_` | `L_HarnessTestMap` | `/Game/Maps/` |
| Level Sequence | `LS_` | `LS_IntroCam` | `/Game/Cinematics/` |
| DataTable / DataAsset | `DT_` / `DA_` | `DT_WeaponStats` | `/Game/Data/` |
| Enum / Struct | `E_` / `F_` | `E_DoorState` | `/Game/Blueprints/Types/` |

## 2. Coordinate System & Vector Invariants

Unreal Engine 5 uses a **left-handed coordinate system**:
- **+Z**: Up (`Z-up`)
- **+X**: Forward (`X-forward`)
- **+Y**: Right (`Y-right`)
- Rotations follow `(Pitch, Yaw, Roll)` in degrees; scales MUST be finite and non-zero (`SchemaValidator` in `src/ue_harness/gateway/schema_validator.py` rejects `NaN`, `Inf`, zero-scale vectors, and wrong handedness metadata).

## 3. Modern Subsystem APIs (Deprecated API Ban)

Legacy level helper functions are **banned** across the harness (`SchemaValidator` and `skill_validator` reject `EditorLevelLibrary` in both tool arguments and skill Python scripts):

- **Actor spawning / selection / deletion**: `unreal.get_editor_subsystem(unreal.EditorActorSubsystem)`
- **Level load / save / current world**: `unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)`
- **Editor world / viewport**: `unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)`
- **Asset load / duplicate / save**: `unreal.EditorAssetLibrary` or `unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)`
- **Materials / Sequencer**: `unreal.MaterialEditingLibrary`, `unreal.get_editor_subsystem(unreal.LevelSequenceEditorSubsystem)`

## 4. World Partition OFPA & Source Control Lock Protocol

World Partition levels store per-actor binary packages outside the `.umap` file under hashed One File Per Actor (OFPA) directories:
- `/__ExternalActors__/`
- `/__ExternalObjects__/`

`readback.is_ofpa_path()` and `TransactionMiddleware.collect_affected_paths()` (`src/ue_harness/transactions/tx_middleware.py`) automatically include OFPA paths alongside asset/level paths:
1. **Pre-write query**: Call `query_source_control()` (`unreal.SourceControl.query_file_state()`).
2. **Exclusive lock abort**: If `is_valid and is_checked_out_other`, abort immediately (`SourceControlLockError`) and report `checked_out_by` — NEVER overwrite locked `.uasset`/`.umap` binaries.
3. **Checkout or add**: Call `checkout_or_add()` (`unreal.SourceControl.check_out_or_add_file()`) before `modify_object()` (`Modify()`).

## 5. Source Code Lock & Destructive `ASK` Gates

- **C++ Source Lock**: `RiskGate` (`src/ue_harness/gateway/risk_gate.py`) permits `.cpp`/`.h`/`.cs`/shader edits ONLY inside `/Source/` or `Plugins/<name>/Source/`, blocking writes to `Engine/`, `Content/`, `Config/`, `Saved/`, or `Intermediate/`.
- **Destructive `ASK` Gate (`RiskTier.DESTRUCTIVE_ASK`)**:
  - Deleting or running `Fix Up Redirectors` on **`> 10` `.uasset` files** (`DESTRUCTIVE_ASSET_COUNT_THRESHOLD = 10`) or `all_project=True`.
  - Modifying `.ini` (e.g., `DefaultEngine.ini`) or `.uproject` files.
  - Requires presenting the full affected asset list and receiving explicit human `approval_token`.

## 6. Headless DataValidation Gate (L2)

Every asset authoring or audit batch concludes outside PIE with L2 `DataValidation`:

```powershell
C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe ue5_project\HarnessSandbox\HarnessSandbox.uproject -run=DataValidation -ProjectOnly -unattended -nosplash -NullRHI
```

Exit code must be `0` with zero missing prefixes, broken redirectors, or invalid asset references.

See also: [Module Boundaries](../architecture/module-boundaries.md) and [UE5 Known Gotchas](../pitfalls/ue5-known-gotchas.md).
