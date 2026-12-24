#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${HOME}/.gemini/config/agents/pure"
PATCHER="${SCRIPT_DIR}/scripts/patch_antigravity.py"

if [[ -f "${PATCHER}" ]]; then
  echo "[1/2] Restoring original Antigravity binaries (if patched)..."
  python3 "${PATCHER}" unpatch
fi

echo "[2/2] Removing pure agent files..."
REMOVED=0
for f in "${TARGET_DIR}/agent.json" "${TARGET_DIR}/agent.md"; do
  if [[ -f "${f}" ]]; then
    rm -f "${f}"
    echo "[OK] Removed ${f}"
    REMOVED=1
  fi
done

if [[ -d "${TARGET_DIR}/backups" ]]; then
  rm -rf "${TARGET_DIR}/backups"
  echo "[OK] Cleaned up ${TARGET_DIR}/backups"
fi

rmdir "${TARGET_DIR}" 2>/dev/null || true

if [[ "${REMOVED}" -eq 0 ]]; then
  echo "[INFO] No installed pure agent config found (already uninstalled)."
else
  echo "[OK] Antigravity reverted cleanly to original Default agent (restart Desktop App / agy server to reload)."
fi
