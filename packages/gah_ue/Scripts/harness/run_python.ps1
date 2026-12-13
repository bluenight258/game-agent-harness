# Windows PowerShell 5.1 and PowerShell 7. With no arguments, print the resolved
# interpreter. Otherwise run the supplied script in the same interpreter.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

function Find-HarnessPython {
    $package = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
    $root = [IO.Path]::GetFullPath((Join-Path $package '..\..'))
    if ($env:GAH_PYTHON) {
        $candidates = @($env:GAH_PYTHON.Trim().Trim('"'))
    } else {
        $candidates = @(
            foreach ($base in @($env:VIRTUAL_ENV, (Join-Path $root '.venv'), (Join-Path $package '.venv'))) {
                if ($base) { Join-Path $base 'Scripts\python.exe' }
            }
            foreach ($exe in 'python.exe', 'python3.exe', 'py.exe') {
                Get-Command $exe -All -CommandType Application -ErrorAction SilentlyContinue |
                    Where-Object { $_.Source -notmatch '\\WindowsApps\\python[0-9.]*\.exe$' } |
                    ForEach-Object { $_.Source }
            }
            foreach ($base in @($env:LOCALAPPDATA, $env:ProgramFiles)) {
                if (-not $base) { continue }
                foreach ($pattern in 'Python\bin\python.exe','Python\pythoncore-*\python.exe','Programs\Python\Python3*\python.exe','Python3*\python.exe') {
                    Get-ChildItem -Path (Join-Path $base $pattern) -File -ErrorAction SilentlyContinue |
                        Sort-Object FullName -Descending | ForEach-Object { $_.FullName }
                }
            }
        )
    }
    $seen = @{}
    foreach ($candidate in $candidates) {
        if (-not $candidate -or $seen[$candidate] -or -not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        $seen[$candidate] = $true
        $flags = @()
        if ([IO.Path]::GetFileName($candidate) -ieq 'py.exe') { $flags = @('-3') }
        try {
            $resolved = & $candidate @flags -E -s -X utf8 -c 'import sys; sys.exit(1) if sys.version_info < (3,11) else print(sys.executable)' 2>$null
            if ($LASTEXITCODE -eq 0 -and $resolved -and (Test-Path -LiteralPath $resolved -PathType Leaf)) {
                return $resolved
            }
        } catch { continue }
    }
    if ($env:GAH_PYTHON) { throw 'GAH_PYTHON must point to a working Python 3.11+ executable.' }
    throw 'Install Python 3.11+ or set GAH_PYTHON to the full path of python.exe.'
}

$python = Find-HarnessPython
if (-not $args.Count) {
    Write-Output $python
} else {
    & $python @args
    exit $LASTEXITCODE
}
