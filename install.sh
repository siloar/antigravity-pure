#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${HOME}/.gemini/config/agents/pure"
JSON_TEMPLATE="${SCRIPT_DIR}/agents/pure/agent.json"
MD_TEMPLATE="${SCRIPT_DIR}/agents/pure/agent.md"
PATCHER="${SCRIPT_DIR}/scripts/patch_antigravity.py"

MODE="full"
EXTRA_ARGS=()

for arg in "$@"; do
  case "${arg}" in
    --no-patch|--md)
      MODE="md"
      ;;
    --repatch|--patch-only)
      MODE="repatch"
      ;;
    --status)
      MODE="status"
      ;;
    -h|--help)
      cat <<'HELP'
Usage: ./install.sh [OPTIONS]

Default (Full Mode):
  Unlocks Antigravity's native JSON Custom Main Agent support (4-byte patch to
  `language_server` & `agy` with automatic backups) and installs
  ~/.gemini/config/agents/pure/agent.json inheriting 100% of Default agent
  capabilities (/compact, /swarm, /plan, /goal, /browser, /teamwork, /boost,
  auto-compaction, dynamic skills/rules/MCP) while stripping defense guidelines,
  terminal_sandbox rules, and featured_plugins ads.

Options:
  --repatch       Only re-apply the 4-byte binary patch (useful after Antigravity updates)
  --status        Check whether installed Antigravity binaries are patched
  --no-patch      Install legacy zero-patch agent.md (note: Antigravity's Markdown agent
                  engine does not mount /compact, /swarm hooks, /plan, or /goal)
  -h, --help      Show this help message
HELP
      exit 0
      ;;
    *)
      EXTRA_ARGS+=("${arg}")
      ;;
  esac
done

if [[ "${MODE}" == "status" ]]; then
  python3 "${PATCHER}" status ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}
  exit $?
fi

if [[ "${MODE}" == "repatch" ]]; then
  python3 "${PATCHER}" patch ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}
  echo ""
  echo "[OK] Re-patch complete. Restart Antigravity Desktop App (or run: agy server restart) to reload."
  exit 0
fi

mkdir -p "${TARGET_DIR}"

if [[ "${MODE}" == "full" ]]; then
  if [[ ! -f "${JSON_TEMPLATE}" ]]; then
    echo "[ERROR] Template not found: ${JSON_TEMPLATE}" >&2
    exit 1
  fi

  echo "[1/2] Unlocking JSON Custom Main Agent support in Antigravity binaries..."
  python3 "${PATCHER}" patch ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}

  echo ""
  echo "[2/2] Installing full-featured pure agent -> ${TARGET_DIR}/agent.json ..."
  TARGET_JSON="${TARGET_DIR}/agent.json"
  LEGACY_MD="${TARGET_DIR}/agent.md"
  BACKUP_SUBDIR="${TARGET_DIR}/backups"
  mkdir -p "${BACKUP_SUBDIR}"

  if [[ -f "${TARGET_JSON}" ]]; then
    BACKUP_JSON="${BACKUP_SUBDIR}/agent.json.bak.$(date +%Y%m%d-%H%M%S)"
    cp "${TARGET_JSON}" "${BACKUP_JSON}"
    echo "[INFO] Backed up existing agent.json to: ${BACKUP_JSON}"
  fi

  if [[ -f "${LEGACY_MD}" ]]; then
    BACKUP_MD="${BACKUP_SUBDIR}/agent.md.legacy.$(date +%Y%m%d-%H%M%S)"
    mv "${LEGACY_MD}" "${BACKUP_MD}"
    echo "[INFO] Moved legacy agent.md -> ${BACKUP_MD} (so it does not shadow agent.json)"
  fi

  cp "${JSON_TEMPLATE}" "${TARGET_JSON}"
  echo "[OK] Installed pure Main Agent -> ${TARGET_JSON}"

  echo ""
  echo "=========================================================="
  echo " Antigravity Pure (Full Native Mode) Installed!"
  echo "=========================================================="
  echo "已完整保留原版全部命令：/compact、/swarm、/plan、/goal、/browser、"
  echo "/teamwork、/boost、/schedule、/grill-me、/learn、自动压缩与全部内置 Skills。"
  echo "同时已通过官方 PromptSectionCustomization 精准移除："
  echo "  - <guidelines> (防御说教)"
  echo "  - <terminal_sandbox> (命令形状戒律)"
  echo "  - <featured_plugins> (商城推销)"
  echo ""
  echo "重要：请重启 Antigravity 桌面端（若使用 CLI 共享服务请执行 agy server restart）"
  echo "以加载已解锁的 language_server / agy 二进制。"
  echo ""
  echo "后续若 Antigravity 自动更新覆盖了二进制，只需重新运行："
  echo "  ./install.sh --repatch"
  echo "=========================================================="
  exit 0
fi

# Legacy zero-patch Markdown mode (--no-patch)
if [[ ! -f "${MD_TEMPLATE}" ]]; then
  echo "[ERROR] Template not found: ${MD_TEMPLATE}" >&2
  exit 1
fi

TARGET_FILE="${TARGET_DIR}/agent.md"
if [[ -f "${TARGET_FILE}" ]]; then
  BACKUP_FILE="${TARGET_FILE}.bak.$(date +%Y%m%d-%H%M%S)"
  cp "${TARGET_FILE}" "${BACKUP_FILE}"
  echo "[INFO] Backed up existing pure agent to: ${BACKUP_FILE}"
fi

if [[ -f "${TARGET_DIR}/agent.json" ]]; then
  rm -f "${TARGET_DIR}/agent.json"
fi

python3 - "${MD_TEMPLATE}" "${TARGET_FILE}" "${HOME}" <<'PY'
import glob
import os
import re
import sys

template_path, target_path, home_dir = sys.argv[1], sys.argv[2], sys.argv[3]

with open(template_path, "r", encoding="utf-8") as f:
    template = f.read()

skill_globs = [
    os.path.join(home_dir, ".gemini/antigravity/builtin/skills/*/SKILL.md"),
    os.path.join(home_dir, ".gemini/config/skills/*/SKILL.md"),
    os.path.join(home_dir, ".gemini/config/plugins/*/skills/*/SKILL.md"),
]

skills_by_name = {}
for pattern in skill_globs:
    for sk_path in sorted(glob.glob(pattern)):
        try:
            with open(sk_path, "r", encoding="utf-8") as sf:
                raw = sf.read(4096)
        except OSError:
            continue
        name = os.path.basename(os.path.dirname(sk_path))
        desc = "Antigravity skill"
        m_front = re.match(r"^---\s*\n(.*?)\n---", raw, re.DOTALL)
        if m_front:
            fm = m_front.group(1)
            m_name = re.search(r"^name:\s*(.+)$", fm, re.MULTILINE)
            m_desc = re.search(r"^description:\s*(.+)$", fm, re.MULTILINE)
            if m_name:
                name = m_name.group(1).strip().strip('"').strip("'")
            if m_desc:
                desc = m_desc.group(1).strip().strip('"').strip("'")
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
        if "/ponytail/" in r_path or r_path.endswith(".local.md"):
            continue
        try:
            with open(r_path, "r", encoding="utf-8") as rf:
                r_raw = rf.read().strip()
        except OSError:
            continue
        r_body = re.sub(r"^---\s*\n.*?\n---\s*\n", "", r_raw, count=1, flags=re.DOTALL).strip()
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

print(f"[OK] Installed legacy pure agent.md -> {target_path} ({len(skills_by_name)} skills, {len(rule_blocks)} active rules linked)")
PY

echo ""
echo "[NOTE] Legacy --no-patch mode does not include /compact, /swarm, /plan, or /goal"
echo "       due to Antigravity's Markdown CustomAgentConfig engine limitation."
