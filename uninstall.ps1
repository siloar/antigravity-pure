[CmdletBinding()]
param(
    [string[]]$Agent = @(),
    [switch]$PurgeBackups,
    [string[]]$Target = @(),
    [switch]$Help
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AgentsSrcDir = Join-Path $ScriptDir "agents"
$AgentsTargetRoot = Join-Path $env:USERPROFILE ".gemini\config\agents"
$PatchBackupDir = Join-Path $AgentsTargetRoot "pure\backups"
$Patcher = Join-Path $ScriptDir "scripts\patch_antigravity.py"

$AvailableAgents = @()
if (Test-Path (Join-Path $AgentsSrcDir "pure")) {
    $AvailableAgents += "pure"
}
if (Test-Path $AgentsSrcDir) {
    Get-ChildItem -Path $AgentsSrcDir -Directory | Sort-Object Name | ForEach-Object {
        if ($_.Name -ne "pure" -and ((Test-Path (Join-Path $_.FullName "agent.json")) -or (Test-Path (Join-Path $_.FullName "agent.md")))) {
            $AvailableAgents += $_.Name
        }
    }
}
if ($AvailableAgents.Count -eq 0) {
    $AvailableAgents = @("pure")
}

if ($Help) {
    @"
Usage: .\uninstall.ps1 [OPTIONS]

Restores original Antigravity binaries from patch backups (if patched and no
other repo-managed agent.json remains installed) and removes installed
agent.json / agent.md under ~/.gemini/config/agents/<name>/.

By default, user config backups under ~/.gemini/config/agents/<name>/backups/
(agent.json.bak.*, agent.md.bak.*, agent.md.legacy.*) are preserved, while
binary patch artifacts (*.orig, *.meta.json) are cleaned up after a clean
binary restore.

Options:
  -Agent <name>    Agent(s) to uninstall ($($AvailableAgents -join ', '), or all; defaults to all)
  -PurgeBackups    Also remove preserved user config backups after a successful restore
  -Target <path>   Explicit binary path(s) to restore
  -Help            Show this help message
"@
    exit 0
}

function Resolve-Python {
    foreach ($cmd in @("python", "python3", "py")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if (-not $found) { continue }
        if ($found.Source -match "WindowsApps") {
            try {
                if ((Get-Item -LiteralPath $found.Source -Force).Length -eq 0) { continue }
            } catch {
                continue
            }
        }
        $prefix = if ($cmd -eq "py") { @("-3") } else { @() }
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & $found.Source @prefix -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" 2>$null
            $ok = ($LASTEXITCODE -eq 0)
        } finally {
            $ErrorActionPreference = $prevEap
        }
        if ($ok) {
            return @{ Exe = $found.Source; Prefix = $prefix }
        }
    }
    throw "Python 3.9+ not found on PATH."
}

function Resolve-SelectedAgents([string[]]$Requested) {
    if (-not $Requested -or $Requested.Count -eq 0) {
        return $AvailableAgents
    }
    $selected = @()
    foreach ($item in $Requested) {
        foreach ($part in ($item -split ",")) {
            $name = $part.Trim()
            if (-not $name) { continue }
            if ($name -eq "all") {
                return $AvailableAgents
            }
            if ($AvailableAgents -notcontains $name) {
                throw "Unknown agent '$name'. Available: $($AvailableAgents -join ', ')"
            }
            if ($selected -notcontains $name) {
                $selected += $name
            }
        }
    }
    if ($selected.Count -eq 0) { return $AvailableAgents }
    return $selected
}

$SelectedAgents = @(Resolve-SelectedAgents $Agent)
$TargetArgs = @()
foreach ($t in $Target) {
    $TargetArgs += @("--target", $t)
}

# Check whether any non-selected repo agent still needs the binary patch
$RemainingJson = @()
foreach ($a in $AvailableAgents) {
    if ($SelectedAgents -contains $a) { continue }
    if (Test-Path (Join-Path $AgentsTargetRoot "$a\agent.json")) {
        $RemainingJson += $a
    }
}

$ShouldUnpatch = ($RemainingJson.Count -eq 0)
$UnpatchExit = 0
if ($ShouldUnpatch) {
    if (Test-Path $Patcher) {
        Write-Host "[1/2] Restoring original Antigravity binaries (if patched)..."
        $PythonInfo = Resolve-Python
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & $PythonInfo.Exe @($PythonInfo.Prefix) -X utf8 $Patcher "unpatch" @TargetArgs
            $UnpatchExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEap
        }
    } else {
        Write-Warning "Patcher script not found: $Patcher; skipping binary restore."
        $UnpatchExit = 1
    }
} else {
    Write-Host "[1/2] Skipping binary unpatch (remaining installed native agent(s): $($RemainingJson -join ', '))."
}

Write-Host "[2/2] Removing agent files ($($SelectedAgents -join ', '))..."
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

$CleanedArtifacts = $false
$PurgedUserBackups = $false
if ($UnpatchExit -eq 0) {
    if ($ShouldUnpatch -and (Test-Path $PatchBackupDir)) {
        foreach ($pat in @("*.orig", "*.meta.json")) {
            Get-ChildItem -Path $PatchBackupDir -Filter $pat -File -ErrorAction SilentlyContinue | ForEach-Object {
                Remove-Item -Path $_.FullName -Force -ErrorAction SilentlyContinue
                $CleanedArtifacts = $true
            }
        }
        $StaleDir = Join-Path $PatchBackupDir "stale"
        if (Test-Path $StaleDir) {
            Get-ChildItem -Path $StaleDir -Force -ErrorAction SilentlyContinue | ForEach-Object {
                try { Remove-Item -Path $_.FullName -Force -ErrorAction Stop } catch {}
            }
            try {
                if (-not (Get-ChildItem -Path $StaleDir -Force -ErrorAction SilentlyContinue)) {
                    Remove-Item -Path $StaleDir -Force
                }
            } catch {}
        }
        if ($CleanedArtifacts) {
            Write-Host "[OK] Cleaned up binary patch artifacts in $PatchBackupDir"
        }
    }

    foreach ($a in $SelectedAgents) {
        $TargetDir = Join-Path $AgentsTargetRoot $a
        $BackupDir = Join-Path $TargetDir "backups"
        if (Test-Path $BackupDir) {
            $userBaks = @(
                Get-ChildItem -Path $BackupDir -File -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -like "agent.json.bak.*" -or $_.Name -like "agent.md.bak.*" -or $_.Name -like "agent.md.legacy.*" }
            )
            if ($PurgeBackups) {
                foreach ($ub in $userBaks) {
                    Remove-Item -Path $ub.FullName -Force -ErrorAction SilentlyContinue
                    $PurgedUserBackups = $true
                }
            } elseif ($userBaks.Count -gt 0) {
                Write-Host "[INFO] Preserved user config backups in $BackupDir (pass -PurgeBackups to remove them)."
            }
            try {
                if ((Test-Path $BackupDir) -and -not (Get-ChildItem -Path $BackupDir -Force -ErrorAction SilentlyContinue)) {
                    Remove-Item -Path $BackupDir -Force
                }
            } catch {}
        }
        try {
            if ((Test-Path $TargetDir) -and -not (Get-ChildItem -Path $TargetDir -Force -ErrorAction SilentlyContinue)) {
                Remove-Item -Path $TargetDir -Force
            }
        } catch {}
    }

    if ($PurgedUserBackups) {
        Write-Host "[OK] Purged user config backups (-PurgeBackups)"
    }
} else {
    Write-Warning "Binary restore failed (exit code $UnpatchExit); preserving ALL backup files in $PatchBackupDir so you can retry or restore manually."
    foreach ($a in $SelectedAgents) {
        $TargetDir = Join-Path $AgentsTargetRoot $a
        try {
            if ((Test-Path $TargetDir) -and -not (Get-ChildItem -Path $TargetDir -Force -ErrorAction SilentlyContinue)) {
                Remove-Item -Path $TargetDir -Force
            }
        } catch {}
    }
    exit $UnpatchExit
}

if (-not $Removed -and -not $CleanedArtifacts -and -not $PurgedUserBackups) {
    Write-Host "[INFO] No installed agent config found for ($($SelectedAgents -join ', '))."
} elseif (-not $Removed -and -not $CleanedArtifacts -and $PurgedUserBackups) {
    Write-Host "[OK] Purged remaining config backups."
} elseif (-not $ShouldUnpatch) {
    Write-Host "[OK] Uninstalled $($SelectedAgents -join ', ') (kept binary patch for: $($RemainingJson -join ', '))."
} else {
    Write-Host "[OK] Uninstall finished (restart Antigravity Desktop App to reload)."
}
