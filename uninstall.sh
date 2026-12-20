#!/usr/bin/env bash
set -euo pipefail

TARGET_DIR="${HOME}/.gemini/config/agents/pure"
TARGET_FILE="${TARGET_DIR}/agent.md"

if [[ -f "${TARGET_FILE}" ]]; then
  rm -f "${TARGET_FILE}"
  rmdir "${TARGET_DIR}" 2>/dev/null || true
  echo "[OK] Removed ${TARGET_FILE} — Antigravity reverted cleanly to Default agent."
else
  echo "[INFO] ${TARGET_FILE} not found (already uninstalled)."
fi
