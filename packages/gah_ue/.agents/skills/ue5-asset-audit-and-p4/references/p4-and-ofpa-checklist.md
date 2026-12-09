# P4, OFPA & Asset Audit Checklist

## 1. World Partition OFPA Package Mapping
- World Partition maps store individual actor packages outside the `.umap` file under:
  - `Content/__ExternalActors__/<MapPath>/<Hash>.uasset`
  - `Content/__ExternalObjects__/<MapPath>/<Hash>.uasset`
- Whenever modifying or auditing a World Partition level, collect all affected OFPA `.uasset` paths alongside the `.umap` path before querying Source Control.

## 2. Source Control Pre-Write Protocol
1. Call `unreal.SourceControl.query_file_state(path)` on every target and OFPA file.
2. If `is_valid and is_checked_out_other`, abort the entire batch immediately and list `other_checked_out_user`.
3. Call `unreal.SourceControl.check_out_or_add_file(path)` for writable unlocked assets.

## 3. Destructive `ASK` Gate (`> 10` Assets)
Before deleting or running `Fix Up Redirectors` on **more than 10 `.uasset` files** (or `all_project=True`), present:
- Exact count of `.uasset` / `.umap` / OFPA files affected
- Full asset path list and referencer summary
- Confirmation prompt awaiting explicit human `approval_token`

## 4. L2 `DataValidation` Checklist
- `UEditorValidatorBase` classes belong in **Editor-only** modules (`Type: "Editor"` in `.uplugin`/`.uproject`), never Runtime modules.
- Run headless validation outside PIE:
  `C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe <uproject> -run=DataValidation -ProjectOnly -unattended -nosplash -NullRHI`
- Require process exit code `0`.
