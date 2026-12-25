#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENTS_SRC_DIR="${SCRIPT_DIR}/agents"
PATCHER="${SCRIPT_DIR}/scripts/patch_antigravity.py"

# Discover available repository agents (ordered: pure first, then alphabetical)
AVAILABLE_AGENTS=()
if [[ -d "${AGENTS_SRC_DIR}/pure" ]]; then
  AVAILABLE_AGENTS+=("pure")
fi
for d in "${AGENTS_SRC_DIR}"/*; do
  if [[ -d "${d}" ]]; then
    name="$(basename "${d}")"
    if [[ "${name}" != "pure" && ( -f "${d}/agent.json" || -f "${d}/agent.md" ) ]]; then
      AVAILABLE_AGENTS+=("${name}")
    fi
  fi
done

# Resolve real user's home directory when invoked under sudo
USER_HOME="${HOME}"
RUN_UNDER_SUDO=0
SUDO_GROUP=""
if [[ "${EUID:-$(id -u)}" -eq 0 && -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
  RESOLVED_HOME="$(python3 -c 'import os, pwd; print(pwd.getpwnam(os.environ["SUDO_USER"]).pw_dir)' 2>/dev/null || true)"
  if [[ -n "${RESOLVED_HOME}" ]]; then
    USER_HOME="${RESOLVED_HOME}"
    RUN_UNDER_SUDO=1
    SUDO_GROUP="$(id -gn "${SUDO_USER}" 2>/dev/null || true)"
  else
    echo "[WARN] Could not resolve home directory for SUDO_USER=${SUDO_USER}; using HOME=${HOME}" >&2
  fi
fi

AGENTS_TARGET_ROOT="${USER_HOME}/.gemini/config/agents"
PATCH_BACKUP_ROOT="${AGENTS_TARGET_ROOT}/pure"

MISSING_PARENTS=()

collect_missing_parents() {
  MISSING_PARENTS=()
  local d
  for d in \
    "${USER_HOME}/.gemini" \
    "${USER_HOME}/.gemini/config" \
    "${AGENTS_TARGET_ROOT}"
  do
    if [[ ! -d "${d}" ]]; then
      MISSING_PARENTS+=("${d}")
    fi
  done
}

chown_path() {
  local recursive="$1"
  local path="$2"
  if [[ "${RUN_UNDER_SUDO}" -ne 1 || ! -e "${path}" ]]; then
    return 0
  fi
  if [[ "${recursive}" == "-R" ]]; then
    if [[ -n "${SUDO_GROUP}" ]]; then
      chown -R "${SUDO_USER}:${SUDO_GROUP}" "${path}"
    else
      chown -R "${SUDO_USER}" "${path}"
    fi
  else
    if [[ -n "${SUDO_GROUP}" ]]; then
      chown "${SUDO_USER}:${SUDO_GROUP}" "${path}"
    else
      chown "${SUDO_USER}" "${path}"
    fi
  fi
}

fix_created_parents_and_targets() {
  if [[ "${RUN_UNDER_SUDO}" -ne 1 ]]; then
    return 0
  fi
  local d
  for d in ${MISSING_PARENTS[@]+"${MISSING_PARENTS[@]}"}; do
    chown_path "" "${d}"
  done
  chown_path "-R" "${PATCH_BACKUP_ROOT}"
  for d in "$@"; do
    chown_path "-R" "${d}"
  done
}

agent_exists() {
  local needle="$1"
  local a
  for a in ${AVAILABLE_AGENTS[@]+"${AVAILABLE_AGENTS[@]}"}; do
    if [[ "${a}" == "${needle}" ]]; then
      return 0
    fi
  done
  return 1
}

MODE="full"
EXTRA_ARGS=()
REQUESTED_AGENTS=()

while [[ $# -gt 0 ]]; do
  arg="$1"
  case "${arg}" in
    --no-patch|--md)
      MODE="md"
      shift
      ;;
    --repatch|--patch-only)
      MODE="repatch"
      shift
      ;;
    --status)
      MODE="status"
      shift
      ;;
    --doctor)
      MODE="doctor"
      shift
      ;;
    --agent)
      if [[ $# -lt 2 ]]; then
        echo "[ERROR] --agent requires a name (e.g. pure, pure-re, or all)" >&2
        exit 1
      fi
      REQUESTED_AGENTS+=("$2")
      shift 2
      ;;
    --agent=*)
      REQUESTED_AGENTS+=("${arg#--agent=}")
      shift
      ;;
    --target)
      if [[ $# -lt 2 ]]; then
        echo "[ERROR] --target requires a path argument" >&2
        exit 1
      fi
      EXTRA_ARGS+=("$1" "$2")
      shift 2
      ;;
    --target=*)
      EXTRA_ARGS+=("$1")
      shift
      ;;
    -h|--help)
      cat <<HELP
Usage: ./install.sh [OPTIONS]

Default (Full Mode):
  Unlocks Antigravity's native JSON Custom Main Agent support (4-byte patch to
  \`language_server\` & \`agy\` with automatic backups) and installs all agents
  under agents/ (${AVAILABLE_AGENTS[*]}) into ~/.gemini/config/agents/<name>/agent.json.

Options:
  --agent NAME    Agent to install or inspect (${AVAILABLE_AGENTS[*]}, or all; repeatable;
                  defaults to all)
  --repatch       Only re-apply the 4-byte binary patch (useful after Antigravity updates)
  --status        Check whether installed Antigravity binaries are patched
  --doctor        Run health check (patch status, macOS codesign Identifier,
                  agent.json prompt-section drift, and config.json eager overrides)
  --target PATH   Explicit Antigravity binary path to patch or inspect (repeatable;
                  forwarded to scripts/patch_antigravity.py)
  --no-patch      Install legacy zero-patch agent.md (note: Antigravity's Markdown agent
                  engine does not mount /compact, /swarm hooks, /plan, or /goal)
  -h, --help      Show this help message
HELP
      exit 0
      ;;
    *)
      EXTRA_ARGS+=("${arg}")
      shift
      ;;
  esac
done

SELECTED_AGENTS=()
EXPLICIT_AGENT_FILTER=0
if [[ "${#REQUESTED_AGENTS[@]}" -eq 0 ]]; then
  SELECTED_AGENTS=("${AVAILABLE_AGENTS[@]}")
else
  EXPLICIT_AGENT_FILTER=1
  for req in "${REQUESTED_AGENTS[@]}"; do
    if [[ "${req}" == "all" ]]; then
      for a in "${AVAILABLE_AGENTS[@]}"; do
        if [[ " ${SELECTED_AGENTS[*]:-} " != *" ${a} "* ]]; then
          SELECTED_AGENTS+=("${a}")
        fi
      done
    elif agent_exists "${req}"; then
      if [[ " ${SELECTED_AGENTS[*]:-} " != *" ${req} "* ]]; then
        SELECTED_AGENTS+=("${req}")
      fi
    else
      echo "[ERROR] Unknown agent: ${req} (available: ${AVAILABLE_AGENTS[*]}, all)" >&2
      exit 1
    fi
  done
fi

if [[ "${MODE}" != "md" && ! -f "${PATCHER}" ]]; then
  echo "[ERROR] Patcher script not found: ${PATCHER}" >&2
  exit 1
fi

if [[ "${MODE}" == "status" ]]; then
  RC=0
  HOME="${USER_HOME}" python3 "${PATCHER}" status ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"} || RC=$?
  exit "${RC}"
fi

if [[ "${MODE}" == "doctor" ]]; then
  DOCTOR_ARGS=()
  if [[ "${EXPLICIT_AGENT_FILTER}" -eq 1 ]]; then
    for name in "${SELECTED_AGENTS[@]}"; do
      inst_json="${AGENTS_TARGET_ROOT}/${name}/agent.json"
      repo_json="${AGENTS_SRC_DIR}/${name}/agent.json"
      if [[ -f "${inst_json}" ]]; then
        DOCTOR_ARGS+=("--agent-json" "${inst_json}")
      elif [[ -f "${repo_json}" ]]; then
        DOCTOR_ARGS+=("--agent-json" "${repo_json}")
      fi
    done
  fi
  RC=0
  HOME="${USER_HOME}" python3 "${PATCHER}" doctor \
    ${DOCTOR_ARGS[@]+"${DOCTOR_ARGS[@]}"} \
    ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"} || RC=$?
  exit "${RC}"
fi

if [[ "${MODE}" == "repatch" ]]; then
  collect_missing_parents
  PATCH_RC=0
  HOME="${USER_HOME}" python3 "${PATCHER}" patch ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"} || PATCH_RC=$?
  fix_created_parents_and_targets
  if [[ "${PATCH_RC}" -ne 0 ]]; then
    exit "${PATCH_RC}"
  fi
  echo ""
  echo "[OK] Re-patch complete. Restart Antigravity Desktop App (or run: agy server restart) to reload."
  exit 0
fi

if [[ "${MODE}" == "full" ]]; then
  for name in "${SELECTED_AGENTS[@]}"; do
    if [[ ! -f "${AGENTS_SRC_DIR}/${name}/agent.json" ]]; then
      echo "[ERROR] Template not found: ${AGENTS_SRC_DIR}/${name}/agent.json" >&2
      exit 1
    fi
  done

  collect_missing_parents

  echo "[1/2] Unlocking JSON Custom Main Agent support in Antigravity binaries..."
  PATCH_RC=0
  HOME="${USER_HOME}" python3 "${PATCHER}" patch ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"} || PATCH_RC=$?
  if [[ "${PATCH_RC}" -ne 0 ]]; then
    fix_created_parents_and_targets
    exit "${PATCH_RC}"
  fi

  echo ""
  echo "[2/2] Installing native agent.json template(s): ${SELECTED_AGENTS[*]} ..."
  TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
  INSTALLED_DIRS=()
  DOCTOR_JSON_ARGS=()

  for name in "${SELECTED_AGENTS[@]}"; do
    JSON_TEMPLATE="${AGENTS_SRC_DIR}/${name}/agent.json"
    TARGET_DIR="${AGENTS_TARGET_ROOT}/${name}"
    TARGET_JSON="${TARGET_DIR}/agent.json"
    LEGACY_MD="${TARGET_DIR}/agent.md"
    BACKUP_SUBDIR="${TARGET_DIR}/backups"
    mkdir -p "${BACKUP_SUBDIR}"

    if [[ -f "${TARGET_JSON}" ]]; then
      BACKUP_JSON="${BACKUP_SUBDIR}/agent.json.bak.${TIMESTAMP}"
      cp "${TARGET_JSON}" "${BACKUP_JSON}"
      echo "[INFO] Backed up existing ${name} agent.json to: ${BACKUP_JSON}"
    fi

    if [[ -f "${LEGACY_MD}" ]]; then
      BACKUP_MD="${BACKUP_SUBDIR}/agent.md.legacy.${TIMESTAMP}"
      mv "${LEGACY_MD}" "${BACKUP_MD}"
      echo "[INFO] Moved legacy ${name} agent.md -> ${BACKUP_MD} (so it does not shadow agent.json)"
    fi

    cp "${JSON_TEMPLATE}" "${TARGET_JSON}"
    INSTALLED_DIRS+=("${TARGET_DIR}")
    DOCTOR_JSON_ARGS+=("--agent-json" "${TARGET_JSON}")
    echo "[OK] Installed ${name} Main Agent -> ${TARGET_JSON}"
  done

  fix_created_parents_and_targets "${INSTALLED_DIRS[@]}"

  echo ""
  echo "--- Post-install health check (doctor) ---"
  HOME="${USER_HOME}" python3 "${PATCHER}" doctor \
    ${DOCTOR_JSON_ARGS[@]+"${DOCTOR_JSON_ARGS[@]}"} \
    ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"} || true

  echo ""
  echo "=========================================================="
  echo " Antigravity Pure (Full Native Mode) Installed!"
  echo "=========================================================="
  echo "已安装主智能体：${SELECTED_AGENTS[*]}"
  echo "已完整保留原版全部命令：/compact、/swarm、/plan、/goal、/browser、"
  echo "/teamwork、/boost、/schedule、/grill-me、/learn、自动压缩与全部内置 Skills。"
  echo "并基于原生 agentConfig.mixinConfig 架构彻底剔除（含 /swarm Workers 原生继承）："
  echo "  - <guidelines> (防御说教)"
  echo "  - <terminal_sandbox> (命令形状戒律)"
  echo "  - <featured_plugins> (商城推销)"
  echo ""
  echo "重要：请重启 Antigravity 桌面端（若使用 CLI 共享服务请执行 agy server restart）"
  echo "以加载已解锁的 language_server / agy 二进制与新智能体配置。"
  echo ""
  echo "后续若 Antigravity 自动更新覆盖了二进制，只需重新运行："
  echo "  ./install.sh --repatch"
  echo "可随时运行健康检查："
  echo "  ./install.sh --doctor"
  echo "=========================================================="
  exit 0
fi

# Legacy zero-patch Markdown mode (--no-patch)
for name in "${SELECTED_AGENTS[@]}"; do
  if [[ ! -f "${AGENTS_SRC_DIR}/${name}/agent.md" ]]; then
    echo "[ERROR] Template not found: ${AGENTS_SRC_DIR}/${name}/agent.md" >&2
    exit 1
  fi
done

collect_missing_parents
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
INSTALLED_DIRS=()

for name in "${SELECTED_AGENTS[@]}"; do
  MD_TEMPLATE="${AGENTS_SRC_DIR}/${name}/agent.md"
  TARGET_DIR="${AGENTS_TARGET_ROOT}/${name}"
  mkdir -p "${TARGET_DIR}"
  BACKUP_SUBDIR="${TARGET_DIR}/backups"

  TARGET_FILE="${TARGET_DIR}/agent.md"
  if [[ -f "${TARGET_FILE}" ]]; then
    mkdir -p "${BACKUP_SUBDIR}"
    BACKUP_FILE="${BACKUP_SUBDIR}/agent.md.bak.${TIMESTAMP}"
    cp "${TARGET_FILE}" "${BACKUP_FILE}"
    echo "[INFO] Backed up existing ${name} agent.md to: ${BACKUP_FILE}"
  fi

  TARGET_JSON="${TARGET_DIR}/agent.json"
  if [[ -f "${TARGET_JSON}" ]]; then
    mkdir -p "${BACKUP_SUBDIR}"
    BACKUP_JSON="${BACKUP_SUBDIR}/agent.json.bak.${TIMESTAMP}"
    mv "${TARGET_JSON}" "${BACKUP_JSON}"
    echo "[INFO] Backed up existing ${name} agent.json to: ${BACKUP_JSON}"
  fi

  python3 - "${MD_TEMPLATE}" "${TARGET_FILE}" "${USER_HOME}" "${name}" <<'PY'
import glob
import os
import re
import sys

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
    i = 0
    n = len(lines)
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
            val = " ".join(part for part in block_lines if part)
            fields[key] = re.sub(r"\s+", " ", val).strip()
        else:
            parts = []
            if rest:
                parts.append(rest)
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
            raw_val = unquote_yaml_scalar(" ".join(parts).strip())
            fields[key] = re.sub(r"\s+", " ", raw_val).strip()
    return fields


with open(template_path, "r", encoding="utf-8") as f:
    template = f.read()

skill_globs = [
    os.path.join(home_dir, ".gemini/antigravity/builtin/skills/*/SKILL.md"),
    os.path.join(home_dir, ".gemini/antigravity-cli/builtin/skills/*/SKILL.md"),
    os.path.join(home_dir, ".gemini/config/skills/*/SKILL.md"),
    os.path.join(home_dir, ".gemini/config/plugins/*/skills/*/SKILL.md"),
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
        m_front = re.match(
            r"^---[ \t]*\r?\n(.*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)",
            raw,
            re.DOTALL,
        )
        if m_front:
            fm_fields = parse_frontmatter(m_front.group(1))
            if fm_fields.get("name"):
                name = fm_fields["name"]
            if fm_fields.get("description"):
                desc = fm_fields["description"]
        skills_by_name[name] = f"- {name} ({sk_path}): {desc}"

skills_block = "\n".join(skills_by_name[k] for k in sorted(skills_by_name))
if not skills_block:
    skills_block = f"- agy-customizations ({home_dir}/.gemini/antigravity/builtin/skills/agy-customizations/SKILL.md): Antigravity Customization System reference."

rule_globs = [
    os.path.join(home_dir, ".gemini/config/rules/*.md"),
    os.path.join(home_dir, ".gemini/config/plugins/*/rules/*.md"),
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
        r_body = re.sub(
            r"^---[ \t]*\r?\n.*?\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)",
            "",
            r_raw,
            count=1,
            flags=re.DOTALL,
        ).strip()
        if r_body:
            rule_blocks.append(f"<RULE[{r_path}]>\n{r_body}\n</RULE[{r_path}]>")

rules_section = ""
if rule_blocks:
    rules_section = "\n<user_rules>\n" + "\n".join(rule_blocks) + "\n</user_rules>"

rendered = (
    template
    .replace("__DISCOVERED_SKILLS__", skills_block)
    .replace("__DISCOVERED_RULES__", rules_section)
    .replace("__USER_HOME__", home_dir)
)

with open(target_path, "w", encoding="utf-8") as out:
    out.write(rendered)

print(f"[OK] Installed legacy {agent_name} agent.md -> {target_path} ({len(skills_by_name)} skills, {len(rule_blocks)} active rules linked)")
PY

  INSTALLED_DIRS+=("${TARGET_DIR}")
done

fix_created_parents_and_targets "${INSTALLED_DIRS[@]}"

echo ""
echo "[NOTE] Legacy --no-patch mode does not include /compact, /swarm, /plan, or /goal"
echo "       due to Antigravity's Markdown CustomAgentConfig engine limitation."
