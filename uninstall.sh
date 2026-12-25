#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PATCHER="${SCRIPT_DIR}/scripts/patch_antigravity.py"

PURGE_BACKUPS=0

for arg in "$@"; do
  case "${arg}" in
    --purge-backups)
      PURGE_BACKUPS=1
      ;;
    -h|--help)
      cat <<'HELP'
Usage: ./uninstall.sh [OPTIONS]

Restores original Antigravity binaries from patch backups (if patched) and
removes ~/.gemini/config/agents/pure/agent.json and agent.md.

By default, user config backups under ~/.gemini/config/agents/pure/backups/
(agent.json.bak.*, agent.md.bak.*, agent.md.legacy.*) are preserved, while
binary patch artifacts (*.orig, *.meta.json) are removed only after a clean
binary restore.

Options:
  --purge-backups  Also remove preserved user config backups after a
                   successful binary restore (all backups are kept intact
                   if binary restore fails)
  -h, --help       Show this help message
HELP
      exit 0
      ;;
    *)
      echo "[ERROR] Unknown option: ${arg}" >&2
      echo "Run './uninstall.sh --help' for usage." >&2
      exit 1
      ;;
  esac
done

# Resolve real user's home directory when invoked under sudo
USER_HOME="${HOME}"
if [[ "${EUID:-$(id -u)}" -eq 0 && -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
  RESOLVED_HOME="$(python3 -c 'import os, pwd; print(pwd.getpwnam(os.environ["SUDO_USER"]).pw_dir)' 2>/dev/null || true)"
  if [[ -n "${RESOLVED_HOME}" ]]; then
    USER_HOME="${RESOLVED_HOME}"
  else
    echo "[WARN] Could not resolve home directory for SUDO_USER=${SUDO_USER}; using HOME=${HOME}" >&2
  fi
fi

TARGET_DIR="${USER_HOME}/.gemini/config/agents/pure"
BACKUP_DIR="${TARGET_DIR}/backups"

UNPATCH_RC=0
if [[ -f "${PATCHER}" ]]; then
  echo "[1/2] Restoring original Antigravity binaries (if patched)..."
  HOME="${USER_HOME}" python3 "${PATCHER}" unpatch || UNPATCH_RC=$?
else
  echo "[WARN] Patcher script not found: ${PATCHER}; skipping binary restore." >&2
  UNPATCH_RC=1
fi

echo "[2/2] Removing pure agent files..."
REMOVED=0
for f in "${TARGET_DIR}/agent.json" "${TARGET_DIR}/agent.md"; do
  if [[ -f "${f}" || -L "${f}" ]]; then
    rm -f "${f}"
    echo "[OK] Removed ${f}"
    REMOVED=1
  fi
done

CLEANED_PATCH_ARTIFACTS=0
PURGED_USER_BACKUPS=0
if [[ "${UNPATCH_RC}" -eq 0 ]]; then
  if [[ -d "${BACKUP_DIR}" ]]; then
    for artifact in "${BACKUP_DIR}"/*.orig "${BACKUP_DIR}"/*.meta.json; do
      if [[ -e "${artifact}" || -L "${artifact}" ]]; then
        rm -f "${artifact}"
        CLEANED_PATCH_ARTIFACTS=1
      fi
    done
    if [[ "${CLEANED_PATCH_ARTIFACTS}" -eq 1 ]]; then
      echo "[OK] Cleaned up binary patch artifacts in ${BACKUP_DIR}"
    fi

    if [[ "${PURGE_BACKUPS}" -eq 1 ]]; then
      for ubak in \
        "${BACKUP_DIR}"/agent.md.legacy.* \
        "${BACKUP_DIR}"/agent.json.bak.* \
        "${BACKUP_DIR}"/agent.md.bak.*
      do
        if [[ -e "${ubak}" || -L "${ubak}" ]]; then
          rm -f "${ubak}"
          PURGED_USER_BACKUPS=1
        fi
      done
      if [[ "${PURGED_USER_BACKUPS}" -eq 1 ]]; then
        echo "[OK] Purged user config backups in ${BACKUP_DIR} (--purge-backups)"
      fi
    else
      PRESERVED_USER_BACKUPS=0
      for ubak in \
        "${BACKUP_DIR}"/agent.md.legacy.* \
        "${BACKUP_DIR}"/agent.json.bak.* \
        "${BACKUP_DIR}"/agent.md.bak.*
      do
        if [[ -e "${ubak}" || -L "${ubak}" ]]; then
          PRESERVED_USER_BACKUPS=1
          break
        fi
      done
      if [[ "${PRESERVED_USER_BACKUPS}" -eq 1 ]]; then
        echo "[INFO] Preserved user config backups in ${BACKUP_DIR} (pass --purge-backups to remove them)."
      fi
    fi

    rmdir "${BACKUP_DIR}" 2>/dev/null || true
  fi
else
  if [[ -d "${BACKUP_DIR}" ]]; then
    echo "[WARN] Binary restore failed (exit code ${UNPATCH_RC}); preserving ALL backup files in ${BACKUP_DIR} so you can retry or restore manually." >&2
  else
    echo "[WARN] Binary restore failed (exit code ${UNPATCH_RC})." >&2
  fi
  rmdir "${TARGET_DIR}" 2>/dev/null || true
  exit "${UNPATCH_RC}"
fi

rmdir "${TARGET_DIR}" 2>/dev/null || true

if [[ "${REMOVED}" -eq 0 && "${CLEANED_PATCH_ARTIFACTS}" -eq 0 && "${PURGED_USER_BACKUPS}" -eq 0 ]]; then
  echo "[INFO] No installed pure agent config found (already uninstalled)."
elif [[ "${REMOVED}" -eq 0 && "${CLEANED_PATCH_ARTIFACTS}" -eq 0 && "${PURGED_USER_BACKUPS}" -eq 1 ]]; then
  echo "[OK] Purged remaining pure agent config backups."
else
  echo "[OK] Antigravity reverted cleanly to original Default agent (restart Desktop App / agy server to reload)."
fi
