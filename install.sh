#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE_FILE="${SCRIPT_DIR}/agents/pure/agent.md"
TARGET_DIR="${HOME}/.gemini/config/agents/pure"
TARGET_FILE="${TARGET_DIR}/agent.md"

if [[ ! -f "${TEMPLATE_FILE}" ]]; then
  echo "[ERROR] Template not found: ${TEMPLATE_FILE}" >&2
  exit 1
fi

mkdir -p "${TARGET_DIR}"

if [[ -f "${TARGET_FILE}" ]]; then
  BACKUP_FILE="${TARGET_FILE}.bak.$(date +%Y%m%d-%H%M%S)"
  cp "${TARGET_FILE}" "${BACKUP_FILE}"
  echo "[INFO] Backed up existing pure agent to: ${BACKUP_FILE}"
fi

python3 - "${TEMPLATE_FILE}" "${TARGET_FILE}" "${HOME}" <<'PY'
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

# Auto-discover functional user/plugin rules (skipping "ponytail" lazy persona override)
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
        # Strip optional YAML frontmatter in rule files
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

print(f"[OK] Installed pure Main Agent -> {target_path} ({len(skills_by_name)} skills, {len(rule_blocks)} active rules linked)")
PY

echo ""
echo "=========================================================="
echo " Antigravity Pure Main Agent Installed!"
echo "=========================================================="
echo "1) CLI 启用方式:"
echo "   agy --agent pure"
echo "   (或在会话内输入 /agents 选择 pure)"
echo ""
echo "2) Desktop App 桌面端切换方式:"
echo "   Step 1: 点击左上角「+ 新建会话 / New Conversation」(旧会话里不显示切换项)"
echo "   Step 2: 点击输入框左下角的「模型选择下拉菜单」"
echo "   Step 3: 移至菜单最底部「智能体 / Main Agent」子菜单 → 点选「pure」"
echo "=========================================================="
