---
name: ue5-asset-audit-and-p4
description: Audit UE5 asset naming, redirectors, World Partition OFPA packages (__ExternalActors__/__ExternalObjects__), and Perforce/SourceControl checkout locks; enforce >10 .uasset deletion/redirector ASK gates and headless DataValidation (L2). Use when checking P4 locks, cleaning redirectors, or auditing asset compliance. Do NOT use for C++ compilation or level/Blueprint authoring.
compatibility: "UE 5.8.4 (C:\\UE58) with SourceControl, EditorScriptingUtilities, DataValidation; Host Python 3.11+/3.14"
metadata:
  owner: ue5-agent-harness
  version: "1.0.0"
  ue_targets: "5.8+"
---

# UE5 Asset Audit and Perforce / OFPA Governance

Use this skill to guard binary `.uasset` and `.umap` packages against lock collisions, silent OFPA omissions, destructive bulk deletions, and naming/reference drift.

## Step 1: Pre-Write Source Control & OFPA Lock Audit
- Before modifying, renaming, or deleting any `.uasset`, `.umap`, or World Partition One File Per Actor (OFPA) hashed file under `__ExternalActors__/` or `__ExternalObjects__/`, inspect its lock status via `query_source_control` (UE Python: `unreal.SourceControl.query_file_state()`).
- **Immediate Abort on Exclusive Lock**: If any affected target (including OFPA actor files) reports `state.is_valid and state.is_checked_out_other`, **abort immediately** and report `other_checked_out_user`. Never overwrite binary UE assets held by another developer.
- For unlocked existing assets or newly created files, invoke `checkout_or_add` (`unreal.SourceControl.check_out_or_add_file()`) before writing.
- See [P4 & OFPA Audit Checklist](references/p4-and-ofpa-checklist.md) and [OFPA & Naming Audit Helper](scripts/audit_assets_and_locks.py).

## Step 2: Destructive `ASK` Gate (`> 10` Assets or Project-Wide Redirectors)
- Any asset deletion or `Fix Up Redirectors` batch affecting **`> 10` `.uasset` files** (or setting `all_project=True`) maps to `RiskTier.DESTRUCTIVE_ASK`.
- Before proceeding, pause and present:
  1. The complete list of affected `.uasset`, `.umap`, and OFPA paths;
  2. Dependent referencers and orphan status;
  3. Request for an explicit human `approval_token` (same `ASK` discipline applies to `.ini` / `.uproject` modifications).

## Step 3: Naming Prefix, Redirector & Dependency Audit
- Verify project naming conventions (`BP_`, `WBP_`, `SM_`, `SK_`, `M_`, `MI_`, `MF_`, `T_`, `L_`, `LS_`, `DT_`, `DA_`, `E_`, `F_`) under `/Game/` as documented in `docs/conventions/asset-naming.md`.
- Flag dangling redirectors, forbidden cross-level hard references, and circular package dependencies before persistence.
- Confirm `.harness/state/tasks.json` integrity: never delete, reorder, or alter immutable fields; flip status to `done` only with verified evidence.

## Step 4: Non-PIE Dirty Flush & L2 `DataValidation`
- Confirm `is_pie_active == False` before saving modified packages or running cleanup.
- Execute headless L2 `DataValidation` after every audit or redirector cleanup batch:
  `C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe <uproject> -run=DataValidation -ProjectOnly -unattended -nosplash -NullRHI`
- Require exit code `0` and confirm `UEditorValidatorBase` subclasses reside in Editor-only modules (never Runtime modules).
- Refer to `docs/architecture/module-boundaries.md` and `docs/pitfalls/ue5-known-gotchas.md` for global safeguards.

## Skill Resources
- [P4 & OFPA Audit Checklist](references/p4-and-ofpa-checklist.md)
- [OFPA & Naming Audit Helper](scripts/audit_assets_and_locks.py)
- [Skill Evaluation Cases](evals/evals.json)
