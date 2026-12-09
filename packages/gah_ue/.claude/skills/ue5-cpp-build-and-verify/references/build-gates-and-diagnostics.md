# C++ Dual-Track Build Gates & Diagnostics Reference

## 1. Track A vs. Track B Decision Matrix

| Change Pattern (`git diff`) | Selected Track | Required Pre-Action | Timeout Floor |
|---|---|---|---|
| `.cpp` function body only | Track A (`LIVE_CODING`) | Verify `IsLiveCodingEnabled` | `>= 120s` |
| Any `.h` / `.hpp` / `.inl` edit | Track B (`COLD_UBT_REBUILD`) | Save/close editor + kill zombies + `SharedBuildLease` | `>= 120s` |
| `UCLASS` / `UPROPERTY` / `UFUNCTION` / `USTRUCT` / `UENUM` | Track B (`COLD_UBT_REBUILD`) | Save/close editor + `SharedBuildLease` | `>= 120s` |
| Added or deleted `.cpp` / `.h` | Track B (`COLD_UBT_REBUILD`) | Run UBT `-projectfiles` before build | `>= 120s` |
| `.Build.cs` / `.Target.cs` / constructor defaults | Track B (`COLD_UBT_REBUILD`) | Save/close editor + `SharedBuildLease` | `>= 120s` |

## 2. Known Compile & Lock Diagnostics
- **`MSB3073` / `Unable to build while Live Coding is active`**: Live Coding console or editor session is still holding locks; terminate `UnrealEditor.exe` and `LiveCodingConsole.exe` before invoking UBT.
- **Structured Diagnostic Schema (`CompileDiagnostic`)**:
  `{ "file": str, "line": int, "severity": "error" | "warning", "message": str }`
- **Zombie Lock Holders**: Always check both `UnrealEditor.exe` and `LiveCodingConsole.exe` before acquiring `SharedBuildLease`.

## 3. L2 & L3 Headless Gate Commands
- **L2 `DataValidation`**:
  `C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe <uproject> -run=DataValidation -ProjectOnly -unattended -nosplash -NullRHI`
- **L3 `Automation RunTests`**:
  `C:\UE58\Engine\Binaries\Win64\UnrealEditor-Cmd.exe <uproject> -NullRHI -unattended -nosplash -nopause -ExecCmds="Automation RunTests <Prefix>;Quit" -ReportExportPath="<fresh_empty_dir>"`
- **Watchdog Safe Restart**:
  `UnrealEditor.exe <uproject> -noloadstartupmap -log -unattended -nopause -nosplash`
