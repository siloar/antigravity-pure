[CmdletBinding()]
param(
    [string[]]$Agent = @(),
    [switch]$PurgeBackups
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AgentsSrcDir = Join-Path $ScriptDir "agents"
$AgentsTargetRoot = Join-Path $env:USERPROFILE ".gemini\config\agents"
$Patcher = Join-Path $ScriptDir "scripts\patch_antigravity.py"

$AvailableAgents = @()
if (Test-Path (Join-Path $AgentsSrcDir "pure")) {
    $AvailableAgents += "pure"
}
Get-ChildItem -Path $AgentsSrcDir -Directory | Sort-Object Name | ForEach-Object {
    if ($_.Name -ne "pure" -and ((Test-Path (Join-Path $_.FullName "agent.json")) -or (Test-Path (Join-Path $_.FullName "agent.md")))) {
        $AvailableAgents += $_.Name
    }
}

function Resolve-Python {
    foreach ($cmd in @("python", "py")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found -and $found.Source -notmatch "WindowsApps") {
            return $found.Source
        }
    }
    throw "Python 3 not found on PATH."
}

$SelectedAgents = if (-not $Agent -or $Agent.Count -eq 0) { $AvailableAgents } else {
    $res = @()
    foreach ($item in $Agent) {
        foreach ($part in ($item -split ",")) {
            $n = $part.Trim()
            if (-not $n) { continue }
            if ($n -eq "all") { $res = $AvailableAgents; break }
            if ($AvailableAgents -notcontains $n) { throw "Unknown agent '$n'." }
            if ($res -notcontains $n) { $res += $n }
        }
    }
    $res
}

Write-Host "[1/2] Removing agent files ($($SelectedAgents -join ', '))..."
$Removed = $false
foreach ($a in $SelectedAgents) {
    $TargetDir = Join-Path $AgentsTargetRoot $a
    foreach ($name in @("agent.json", "agent.md")) {
        $f = Join-Path $TargetDir $name
        if (Test-Path $f) {
            Remove-Item -Path $f -Force
            Write-Host "[OK] Removed $f"
            $Removed = $true
        }
    }
}

# Only unpatch binaries when no other native JSON agent remains installed
$RemainingJson = @()
if (Test-Path $AgentsTargetRoot) {
    Get-ChildItem -Path $AgentsTargetRoot -Directory | ForEach-Object {
        if (Test-Path (Join-Path $_.FullName "agent.json")) {
            $RemainingJson += $_.Name
        }
    }
}

$UnpatchOk = $true
if ($RemainingJson.Count -gt 0) {
    Write-Host "[2/2] Keeping binary patch active (remaining JSON agents: $($RemainingJson -join ', '))."
} elseif (Test-Path $Patcher) {
    Write-Host "[2/2] Restoring original Antigravity binaries (if patched)..."
    $PythonExe = Resolve-Python
    & $PythonExe $Patcher "unpatch"
    if ($LASTEXITCODE -ne 0) {
        $UnpatchOk = $false
        Write-Warning "Binary restore reported errors; keeping backups/ intact."
    }
}

if ($PurgeBackups -and $UnpatchOk -and $RemainingJson.Count -eq 0) {
    foreach ($a in $SelectedAgents) {
        $BackupDir = Join-Path $AgentsTargetRoot "$a\backups"
        if (Test-Path $BackupDir) {
            Get-ChildItem -Path $BackupDir -Recurse -Force -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object {
                try { Remove-Item -Path $_.FullName -Force -ErrorAction Stop } catch {}
            }
            try {
                if ((Test-Path $BackupDir) -and -not (Get-ChildItem -Path $BackupDir -Force -ErrorAction SilentlyContinue)) {
                    Remove-Item -Path $BackupDir -Force
                }
            } catch {}
        }
    }
}

foreach ($a in $SelectedAgents) {
    $TargetDir = Join-Path $AgentsTargetRoot $a
    try {
        if ((Test-Path $TargetDir) -and -not (Get-ChildItem -Path $TargetDir -Force -ErrorAction SilentlyContinue)) {
            Remove-Item -Path $TargetDir -Force
        }
    } catch {}
}

if (-not $Removed) {
    Write-Host "[INFO] No installed agent config found for ($($SelectedAgents -join ', '))."
} else {
    Write-Host "[OK] Uninstall finished (restart Antigravity Desktop App to reload)."
}
