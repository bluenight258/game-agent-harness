[CmdletBinding()]
param(
    [string]$Target = "HarnessSandboxEditor",
    [ValidateSet("Debug", "DebugGame", "Development", "Shipping", "Test")]
    [string]$Config = "Development",
    [ValidateSet("Win64", "Linux", "Mac")]
    [string]$Platform = "Win64",
    [string]$UProject = "",
    [string]$UERoot = "",
    [string]$LeaseDir = ".harness\state",
    [string]$Owner = "build_with_lease",
    [int]$TimeoutSeconds = 120,
    [switch]$ProjectFiles,
    [switch]$DryRun,
    [string]$PythonExe = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$SrcRoot = Join-Path $RepoRoot "src"

$Resolver = Join-Path $PSScriptRoot "run_python.ps1"
if (-not $PythonExe) {
    if (Test-Path -LiteralPath $Resolver) {
        $PythonExe = & $Resolver
    } elseif ($env:GAH_PYTHON) {
        $PythonExe = $env:GAH_PYTHON
    } else {
        # This script may be copied on its own for a build plan.
        $PythonExe = (Get-Command python.exe -CommandType Application -All |
            Where-Object { $_.Source -notmatch '\\WindowsApps\\' } | Select-Object -First 1).Source
    }
}

if (-not $UERoot) {
    $Locator = Join-Path $SrcRoot "ue_harness\installation.py"
    if (Test-Path -LiteralPath $Locator) {
        $PreviousEncoding = [Console]::OutputEncoding
        try {
            [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
            $UERoot = & $PythonExe $Locator --root
        } finally {
            [Console]::OutputEncoding = $PreviousEncoding
        }
    } else {
        $UERoot = @($env:GAH_UE_ROOT, $env:UE_ROOT, $env:UE5_ROOT) |
            Where-Object { $_ } | Select-Object -First 1
    }
}
if (-not $UERoot) {
    if (-not $DryRun) { throw "UE 5.8 not found. Set GAH_UE_ROOT or pass -UERoot." }
    $UERoot = Join-Path $RepoRoot "UE_5.8"
}

$TimeoutElevated = $false
if ($TimeoutSeconds -lt 120) {
    [Console]::Error.WriteLine(("WARNING: TimeoutSeconds ({0}s) is below mandatory heavy floor; elevating to 120s." -f $TimeoutSeconds))
    $TimeoutSeconds = 120
    $TimeoutElevated = $true
}

if (-not $UProject -or $UProject.Trim() -eq "") {
    $DefaultUProject = Join-Path $RepoRoot "ue5_project\HarnessSandbox\HarnessSandbox.uproject"
    if (Test-Path $DefaultUProject) {
        $UProject = $DefaultUProject
    }
    else {
        $Found = Get-ChildItem -Path $RepoRoot -Filter "*.uproject" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($Found) {
            $UProject = $Found.FullName
        }
        else {
            $UProject = $DefaultUProject
        }
    }
}

if (-not [System.IO.Path]::IsPathRooted($LeaseDir)) {
    $LeaseDir = Join-Path $RepoRoot $LeaseDir
}

$UbtExe = Join-Path $UERoot "Engine\Binaries\DotNET\UnrealBuildTool\UnrealBuildTool.exe"

# Guard against MSB3073: refuse cold UBT rebuild while LiveCodingConsole.exe is running
$LiveCodingProcs = Get-Process -Name "LiveCodingConsole" -ErrorAction SilentlyContinue
if ($LiveCodingProcs) {
    Write-Error "MSB3073: LiveCodingConsole.exe is still active; close Live Coding before running UBT cold rebuild."
    exit 2
}

$PrevPythonPath = $env:PYTHONPATH
$CoreSrc = Join-Path (Split-Path -Parent $RepoRoot) "gah_core\src"
if (Test-Path -LiteralPath $CoreSrc) { $SrcRoot = "$SrcRoot;$CoreSrc" }
if ($PrevPythonPath -and $PrevPythonPath.Trim() -ne "") {
    $env:PYTHONPATH = "{0};{1}" -f $SrcRoot, $PrevPythonPath
}
else {
    $env:PYTHONPATH = $SrcRoot
}

$LeaseAcquired = $false
try {
    $PrevEapAcq = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $AcquireJson = & $PythonExe -m ue_harness.ops.lease acquire --lease-dir $LeaseDir --owner $Owner --pid $PID --timeout $TimeoutSeconds 2>&1
    $AcquireExit = $LASTEXITCODE
    $ErrorActionPreference = $PrevEapAcq
    if ($AcquireExit -ne 0) {
        Write-Error ("Failed to acquire SharedBuildLease: {0}" -f ($AcquireJson -join "`n"))
        exit 1
    }
    $LeaseAcquired = $true

    $NeedProjectFiles = [bool]$ProjectFiles
    if (-not $NeedProjectFiles -and (Test-Path (Join-Path $RepoRoot ".git"))) {
        $GitCmd = Get-Command git -ErrorAction SilentlyContinue
        if ($GitCmd) {
            Push-Location $RepoRoot
            $PrevEap = $ErrorActionPreference
            try {
                $ErrorActionPreference = "Continue"
                $Porcelain = & git status --porcelain -uall 2>$null
                if ($LASTEXITCODE -eq 0 -and $Porcelain) {
                    $SourceRegex = '(?i)\.(cpp|h|hpp|c|cc|cxx|inl|cs|Build\.cs|Target\.cs)$'
                    foreach ($Line in @($Porcelain)) {
                        if ($Line.Length -ge 4) {
                            $Code = $Line.Substring(0, 2)
                            $RawPath = $Line.Substring(3).Trim()
                            $OldRel = ""
                            $NewRel = $RawPath.Trim('"')
                            if ($RawPath -like "* -> *") {
                                $ArrowIdx = $RawPath.IndexOf(" -> ")
                                $OldRel = $RawPath.Substring(0, $ArrowIdx).Trim().Trim('"')
                                $NewRel = $RawPath.Substring($ArrowIdx + 4).Trim().Trim('"')
                            }
                            if (($Code -eq "??" -or $Code.Contains("A") -or $Code.Contains("D") -or $Code.Contains("C")) -and
                                ($NewRel -match $SourceRegex)) {
                                $NeedProjectFiles = $true
                                break
                            }
                            if ($Code.Contains("R") -and
                                (($NewRel -match $SourceRegex) -or ($OldRel -and ($OldRel -match $SourceRegex)))) {
                                $NeedProjectFiles = $true
                                break
                            }
                        }
                    }
                }
            }
            finally {
                $ErrorActionPreference = $PrevEap
                Pop-Location
            }
        }
    }

    $ProjectFilesArgs = @(
        "-projectfiles",
        ("-project={0}" -f $UProject),
        "-game",
        "-rocket",
        "-progress"
    )
    $BuildArgs = @(
        $Target,
        $Platform,
        $Config,
        ("-Project={0}" -f $UProject),
        "-WaitMutex",
        "-FromMsBuild"
    )

    if ($DryRun) {
        $PfCmdList = New-Object System.Collections.ArrayList
        if ($NeedProjectFiles) {
            [void]$PfCmdList.Add([string]$UbtExe)
            foreach ($ArgItem in $ProjectFilesArgs) {
                [void]$PfCmdList.Add([string]$ArgItem)
            }
        }
        $BuildCmdList = New-Object System.Collections.ArrayList
        [void]$BuildCmdList.Add([string]$UbtExe)
        foreach ($ArgItem in $BuildArgs) {
            [void]$BuildCmdList.Add([string]$ArgItem)
        }
        $ResultObj = [ordered]@{
            dry_run = $true
            lease_acquired = $true
            lease_dir = $LeaseDir
            owner = $Owner
            timeout_seconds = $TimeoutSeconds
            timeout_elevated = $TimeoutElevated
            ubt_exe = $UbtExe
            uproject = $UProject
            projectfiles_required = $NeedProjectFiles
            projectfiles_cmd = $PfCmdList
            build_cmd = $BuildCmdList
        }
        $ResultObj | ConvertTo-Json -Depth 4
        exit 0
    }

    if (-not (Test-Path $UbtExe)) {
        Write-Error ("UnrealBuildTool.exe not found at: {0}" -f $UbtExe)
        exit 3
    }

    if ($NeedProjectFiles) {
        $PrevEapPf = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            $PfOutput = & $UbtExe @ProjectFilesArgs 2>&1 | Out-String
            $PfExitCode = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $PrevEapPf
        }
        if ($PfExitCode -ne 0) {
            Write-Output $PfOutput
            $PrevEapParse = $ErrorActionPreference
            try {
                $ErrorActionPreference = "Continue"
                $PfOutput | & $PythonExe -m ue_harness.ops.compiler_parser --input - --format json
            }
            finally {
                $ErrorActionPreference = $PrevEapParse
            }
            exit $PfExitCode
        }
    }

    $PrevEapBuild = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $BuildOutput = & $UbtExe @BuildArgs 2>&1 | Out-String
        $UbtExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $PrevEapBuild
    }
    if ($UbtExitCode -ne 0) {
        Write-Output $BuildOutput
        $PrevEapParse = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            $BuildOutput | & $PythonExe -m ue_harness.ops.compiler_parser --input - --format json
        }
        finally {
            $ErrorActionPreference = $PrevEapParse
        }
        exit $UbtExitCode
    }

    Write-Output $BuildOutput
    exit 0
}
finally {
    if ($LeaseAcquired) {
        $PrevEapRel = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        & $PythonExe -m ue_harness.ops.lease release --lease-dir $LeaseDir --owner $Owner 2>$null | Out-Null
        $ErrorActionPreference = $PrevEapRel
    }
    if ($null -ne $PrevPythonPath) {
        $env:PYTHONPATH = $PrevPythonPath
    }
    else {
        Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    }
}
