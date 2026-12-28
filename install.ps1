[CmdletBinding()]
param(
    [string[]]$Agent = @(),
    [switch]$Doctor,
    [switch]$Status,
    [switch]$Repatch,
    [switch]$NoPatch,
    [string[]]$Target = @(),
    [switch]$Help
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AgentsSrcDir = Join-Path $ScriptDir "agents"
$AgentsTargetRoot = Join-Path $env:USERPROFILE ".gemini\config\agents"
$Patcher = Join-Path $ScriptDir "scripts\patch_antigravity.py"

# Discover available repository agents (pure first, then alphabetical)
$AvailableAgents = @()
if (Test-Path (Join-Path $AgentsSrcDir "pure")) {
    $AvailableAgents += "pure"
}
Get-ChildItem -Path $AgentsSrcDir -Directory | Sort-Object Name | ForEach-Object {
    if ($_.Name -ne "pure" -and ((Test-Path (Join-Path $_.FullName "agent.json")) -or (Test-Path (Join-Path $_.FullName "agent.md")))) {
        $AvailableAgents += $_.Name
    }
}

if ($Help) {
    @"
Usage: .\install.ps1 [OPTIONS]

Default (Full Mode):
  Unlocks Antigravity's native JSON Custom Main Agent support on Windows
  (version-resilient PE64 patch to language_server.exe / agy.exe with automatic backups
  and running-binary hot-swap) and installs all agents under agents/ ($($AvailableAgents -join ', '))
  into ~/.gemini/config/agents/<name>/agent.json.

Options:
  -Agent <name>    Agent(s) to install or inspect ($($AvailableAgents -join ', '), or all; defaults to all)
  -Doctor          Run comprehensive read-only health check (patch, agent.json, prompt drift, config.json)
  -Repatch         Only re-apply the binary patch (useful after Antigravity updates)
  -Status          Check whether installed Antigravity binaries are patched
  -NoPatch         Install legacy zero-patch agent.md (no /compact, /swarm hooks, /plan, /goal)
  -Target <path>   Explicit binary path(s) to patch/check
  -Help            Show this help message
"@
    exit 0
}

function Resolve-Python {
    foreach ($cmd in @("python", "python3", "py")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if (-not $found) { continue }
        # Skip 0-byte Microsoft Store app execution alias stubs while allowing real Store Python installs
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
    throw "Python 3.9+ not found on PATH. Please install Python 3."
}

function Invoke-Python {
    param([string[]]$Arguments)
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $PythonInfo.Exe @($PythonInfo.Prefix) -X utf8 @Arguments
        $script:LastPythonExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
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

$PythonInfo = Resolve-Python
$SelectedAgents = @(Resolve-SelectedAgents $Agent)
$TargetArgs = @()
foreach ($t in $Target) {
    $TargetArgs += @("--target", $t)
}

if ($Status) {
    Invoke-Python (@($Patcher, "status") + $TargetArgs)
    exit $script:LastPythonExitCode
}

if ($Doctor) {
    $AgentJsonArgs = @()
    if ($Agent -and $Agent.Count -gt 0) {
        foreach ($a in $SelectedAgents) {
            $inst = Join-Path $AgentsTargetRoot "$a\agent.json"
            $tmpl = Join-Path $AgentsSrcDir "$a\agent.json"
            if (Test-Path $inst) {
                $AgentJsonArgs += @("--agent-json", $inst)
            } elseif (Test-Path $tmpl) {
                $AgentJsonArgs += @("--agent-json", $tmpl)
            }
        }
    }
    Invoke-Python (@($Patcher, "doctor") + $TargetArgs + $AgentJsonArgs)
    exit $script:LastPythonExitCode
}

if ($Repatch) {
    Invoke-Python (@($Patcher, "patch") + $TargetArgs)
    if ($script:LastPythonExitCode -ne 0) { exit $script:LastPythonExitCode }
    Write-Host ""
    Write-Host "[OK] Re-patch complete. Restart Antigravity Desktop App to reload."
    exit 0
}

New-Item -ItemType Directory -Force -Path $AgentsTargetRoot | Out-Null
$ts = Get-Date -Format "yyyyMMdd-HHmmss"

if (-not $NoPatch) {
    Write-Host "[1/2] Unlocking JSON Custom Main Agent support in Antigravity binaries..."
    Invoke-Python (@($Patcher, "patch") + $TargetArgs)
    if ($script:LastPythonExitCode -ne 0) { exit $script:LastPythonExitCode }

    Write-Host ""
    Write-Host "[2/2] Installing native JSON agent(s): $($SelectedAgents -join ', ') ..."

    $InstalledJsons = @()
    foreach ($a in $SelectedAgents) {
        $JsonTemplate = Join-Path $AgentsSrcDir "$a\agent.json"
        if (-not (Test-Path $JsonTemplate)) {
            throw "Template not found: $JsonTemplate"
        }
        $TargetDir = Join-Path $AgentsTargetRoot $a
        $BackupSubdir = Join-Path $TargetDir "backups"
        New-Item -ItemType Directory -Force -Path $BackupSubdir | Out-Null

        $TargetJson = Join-Path $TargetDir "agent.json"
        $LegacyMd = Join-Path $TargetDir "agent.md"

        if (Test-Path $TargetJson) {
            $BackupJson = Join-Path $BackupSubdir "agent.json.bak.$ts"
            Copy-Item -Path $TargetJson -Destination $BackupJson -Force
            Write-Host "[INFO] Backed up existing $a/agent.json -> $BackupJson"
        }
        if (Test-Path $LegacyMd) {
            $BackupMd = Join-Path $BackupSubdir "agent.md.legacy.$ts"
            Move-Item -Path $LegacyMd -Destination $BackupMd -Force
            Write-Host "[INFO] Moved legacy $a/agent.md -> $BackupMd (so it does not shadow agent.json)"
        }

        Copy-Item -Path $JsonTemplate -Destination $TargetJson -Force
        Write-Host "[OK] Installed $a Main Agent -> $TargetJson"
        $InstalledJsons += @("--agent-json", $TargetJson)
    }

    Write-Host ""
    Write-Host "Running post-install health check (--doctor)..."
    Invoke-Python (@($Patcher, "doctor") + $TargetArgs + $InstalledJsons)
    $doctorExit = $script:LastPythonExitCode

    Write-Host ""
    Write-Host "=========================================================="
    Write-Host " Antigravity Pure (Windows Native Mode) Installed!"
    Write-Host " Agents: $($SelectedAgents -join ', ')"
    Write-Host "=========================================================="
    Write-Host "重要：若首次打补丁或新增智能体，请重启 Antigravity 桌面端并在「+ 新建会话」中切换使用。"
    Write-Host "后续若 Antigravity 自动更新覆盖了二进制，只需重新运行：.\install.ps1 -Repatch"
    Write-Host "=========================================================="
    exit $doctorExit
}

# Legacy zero-patch Markdown mode (-NoPatch)
$RenderPy = @'
import glob, os, re, sys

template_path, target_path, home_dir, agent_name = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]

BLOCK_SCALAR_RE = re.compile(r"^[|>](?:[+-]?[1-9]?|[1-9]?[+-]?)(?:\s+#.*)?$")
TOP_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*)$")
DOUBLE_QUOTED_RE = re.compile(r'^"((?:[^"\\]|\\.)*)"(?:\s+#.*)?$')
SINGLE_QUOTED_RE = re.compile(r"^'((?:[^']|'')*)'(?:\s+#.*)?$")


def unquote_yaml_scalar(val: str) -> str:
    val = val.strip()
    m_dq = DOUBLE_QUOTED_RE.match(val)
    if m_dq:
        escapes = {'"': '"', "\\": "\\", "n": " ", "t": " "}
        return re.sub(r'\\(["\\nt])', lambda m: escapes[m.group(1)], m_dq.group(1))
    m_sq = SINGLE_QUOTED_RE.match(val)
    if m_sq:
        return m_sq.group(1).replace("''", "'")
    return val


def parse_frontmatter(fm: str) -> dict:
    fields = {}
    lines = fm.splitlines()
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip() or line[0] in (" ", "\t", "#"):
            i += 1
            continue
        m = TOP_KEY_RE.match(line)
        if not m:
            i += 1
            continue
        key, rest = m.group(1), m.group(2).rstrip()
        i += 1
        if BLOCK_SCALAR_RE.match(rest):
            block_lines = []
            while i < n:
                nxt = lines[i]
                if not nxt.strip():
                    block_lines.append("")
                    i += 1
                elif nxt[0] in (" ", "\t"):
                    block_lines.append(nxt.strip())
                    i += 1
                else:
                    break
            fields[key] = re.sub(r"\s+", " ", " ".join(p for p in block_lines if p)).strip()
        else:
            parts = [rest] if rest else []
            while i < n:
                nxt = lines[i]
                if not nxt.strip():
                    j = i + 1
                    while j < n and not lines[j].strip():
                        j += 1
                    if j < n and lines[j][0] in (" ", "\t"):
                        i = j
                        continue
                    break
                if nxt[0] in (" ", "\t"):
                    parts.append(nxt.strip())
                    i += 1
                else:
                    break
            fields[key] = re.sub(r"\s+", " ", unquote_yaml_scalar(" ".join(parts).strip())).strip()
    return fields


with open(template_path, "r", encoding="utf-8") as f:
    template = f.read()

skill_globs = [
    os.path.join(home_dir, ".gemini", "antigravity", "builtin", "skills", "*", "SKILL.md"),
    os.path.join(home_dir, ".gemini", "antigravity-cli", "builtin", "skills", "*", "SKILL.md"),
    os.path.join(home_dir, ".gemini", "config", "skills", "*", "SKILL.md"),
    os.path.join(home_dir, ".gemini", "config", "plugins", "*", "skills", "*", "SKILL.md"),
]

skills_by_name = {}
for pattern in skill_globs:
    for sk_path in sorted(glob.glob(pattern)):
        try:
            with open(sk_path, "r", encoding="utf-8") as sf:
                raw = sf.read(16384).lstrip("\ufeff")
        except OSError:
            continue
        name = os.path.basename(os.path.dirname(sk_path))
        desc = "Antigravity skill"
        m_front = re.match(r"^---[ \t]*\r?\n(.*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)", raw, re.DOTALL)
        if m_front:
            fm_fields = parse_frontmatter(m_front.group(1))
            if fm_fields.get("name"):
                name = fm_fields["name"]
            if fm_fields.get("description"):
                desc = fm_fields["description"]
        skills_by_name[name] = f"- {name} ({sk_path}): {desc}"

skills_block = "\n".join(skills_by_name[k] for k in sorted(skills_by_name))
if not skills_block:
    skills_block = f"- agy-customizations ({os.path.join(home_dir, '.gemini', 'antigravity', 'builtin', 'skills', 'agy-customizations', 'SKILL.md')}): Antigravity Customization System reference."

rule_globs = [
    os.path.join(home_dir, ".gemini", "config", "rules", "*.md"),
    os.path.join(home_dir, ".gemini", "config", "plugins", "*", "rules", "*.md"),
]
rule_blocks = []
for pattern in rule_globs:
    for r_path in sorted(glob.glob(pattern)):
        if r_path.endswith(".local.md"):
            continue
        try:
            with open(r_path, "r", encoding="utf-8") as rf:
                r_raw = rf.read().lstrip("\ufeff").strip()
        except OSError:
            continue
        r_body = re.sub(r"^---[ \t]*\r?\n.*?\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)", "", r_raw, count=1, flags=re.DOTALL).strip()
        if r_body:
            rule_blocks.append(f"<RULE[{r_path}]>\n{r_body}\n</RULE[{r_path}]>")

rules_section = "\n<user_rules>\n" + "\n".join(rule_blocks) + "\n</user_rules>" if rule_blocks else ""
rendered = (
    template
    .replace("__DISCOVERED_SKILLS__", skills_block)
    .replace("__DISCOVERED_RULES__", rules_section)
    .replace("__USER_HOME__", home_dir.replace("\\", "/"))
)

with open(target_path, "w", encoding="utf-8") as out:
    out.write(rendered)

print(f"[OK] Installed legacy {agent_name} agent.md -> {target_path} ({len(skills_by_name)} skills, {len(rule_blocks)} active rules linked)")
'@

$TempRenderScript = [System.IO.Path]::Combine([System.IO.Path]::GetTempPath(), "antigravity-pure-render-$PID.py")
try {
    [System.IO.File]::WriteAllText($TempRenderScript, $RenderPy, [System.Text.UTF8Encoding]::new($false))
    foreach ($a in $SelectedAgents) {
        $MdTemplate = Join-Path $AgentsSrcDir "$a\agent.md"
        if (-not (Test-Path $MdTemplate)) {
            throw "Template not found: $MdTemplate"
        }
        $TargetDir = Join-Path $AgentsTargetRoot $a
        $BackupSubdir = Join-Path $TargetDir "backups"
        New-Item -ItemType Directory -Force -Path $BackupSubdir | Out-Null

        $TargetMd = Join-Path $TargetDir "agent.md"
        $TargetJson = Join-Path $TargetDir "agent.json"
        if (Test-Path $TargetMd) {
            Copy-Item -Path $TargetMd -Destination (Join-Path $BackupSubdir "agent.md.bak.$ts") -Force
        }
        if (Test-Path $TargetJson) {
            Move-Item -Path $TargetJson -Destination (Join-Path $BackupSubdir "agent.json.bak.$ts") -Force
        }
        Invoke-Python @($TempRenderScript, $MdTemplate, $TargetMd, $env:USERPROFILE, $a)
        if ($script:LastPythonExitCode -ne 0) { exit $script:LastPythonExitCode }
    }
} finally {
    if (Test-Path $TempRenderScript) {
        Remove-Item -Path $TempRenderScript -Force -ErrorAction SilentlyContinue
    }
}
Write-Host ""
Write-Host "[NOTE] Legacy -NoPatch mode does not include /compact, /swarm, /plan, or /goal."
