#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENTS_SRC_DIR="${SCRIPT_DIR}/agents"
PATCHER="${SCRIPT_DIR}/scripts/patch_antigravity.py"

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
if [[ "${#AVAILABLE_AGENTS[@]}" -eq 0 ]]; then
  AVAILABLE_AGENTS=("pure")
fi

agent_exists() {
  local needle="$1"
  local a
  for a in "${AVAILABLE_AGENTS[@]}"; do
    if [[ "${a}" == "${needle}" ]]; then
      return 0
    fi
  done
  return 1
}

PURGE_BACKUPS=0
REQUESTED_AGENTS=()

while [[ $# -gt 0 ]]; do
  arg="$1"
  case "${arg}" in
    --purge-backups)
      PURGE_BACKUPS=1
      shift
      ;;
    --agent)
      if [[ $# -lt 2 ]]; then
        echo "[ERROR] --agent requires a name (${AVAILABLE_AGENTS[*]}, or all)" >&2
        exit 1
      fi
      REQUESTED_AGENTS+=("$2")
      shift 2
      ;;
    --agent=*)
      REQUESTED_AGENTS+=("${arg#--agent=}")
      shift
      ;;
    -h|--help)
      cat <<HELP
Usage: ./uninstall.sh [OPTIONS]

Restores original Antigravity binaries from patch backups (if patched and no
other repo-managed agent.json remains installed) and removes installed
agent.json / agent.md under ~/.gemini/config/agents/<name>/.

By default, user config backups under ~/.gemini/config/agents/<name>/backups/
(agent.json.bak.*, agent.md.bak.*, agent.md.legacy.*) are preserved, while
binary patch artifacts (*.orig, *.meta.json) are removed only after a clean
binary restore.

Options:
  --agent NAME     Agent to uninstall (${AVAILABLE_AGENTS[*]}, or all; repeatable;
                   defaults to all)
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

SELECTED_AGENTS=()
UNINSTALL_ALL=1
if [[ "${#REQUESTED_AGENTS[@]}" -eq 0 ]]; then
  SELECTED_AGENTS=("${AVAILABLE_AGENTS[@]}")
else
  UNINSTALL_ALL=0
  for req in "${REQUESTED_AGENTS[@]}"; do
    if [[ "${req}" == "all" ]]; then
      UNINSTALL_ALL=1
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

AGENTS_TARGET_ROOT="${USER_HOME}/.gemini/config/agents"
PATCH_BACKUP_DIR="${AGENTS_TARGET_ROOT}/pure/backups"

# Check whether any non-selected repo agent still needs the binary patch
REMAINING_JSON_AGENTS=()
if [[ "${UNINSTALL_ALL}" -eq 0 ]]; then
  for a in "${AVAILABLE_AGENTS[@]}"; do
    if [[ " ${SELECTED_AGENTS[*]} " == *" ${a} "* ]]; then
      continue
    fi
    if [[ -f "${AGENTS_TARGET_ROOT}/${a}/agent.json" ]]; then
      REMAINING_JSON_AGENTS+=("${a}")
    fi
  done
fi

SHOULD_UNPATCH=1
if [[ "${#REMAINING_JSON_AGENTS[@]}" -gt 0 ]]; then
  SHOULD_UNPATCH=0
fi

UNPATCH_RC=0
if [[ "${SHOULD_UNPATCH}" -eq 1 ]]; then
  if [[ -f "${PATCHER}" ]]; then
    echo "[1/2] Restoring original Antigravity binaries (if patched)..."
    HOME="${USER_HOME}" python3 "${PATCHER}" unpatch || UNPATCH_RC=$?
  else
    echo "[WARN] Patcher script not found: ${PATCHER}; skipping binary restore." >&2
    UNPATCH_RC=1
  fi
else
  echo "[1/2] Skipping binary unpatch (remaining installed native agent(s): ${REMAINING_JSON_AGENTS[*]})."
fi

echo "[2/2] Removing agent files for: ${SELECTED_AGENTS[*]} ..."
REMOVED=0
for name in "${SELECTED_AGENTS[@]}"; do
  TARGET_DIR="${AGENTS_TARGET_ROOT}/${name}"
  for f in "${TARGET_DIR}/agent.json" "${TARGET_DIR}/agent.md"; do
    if [[ -f "${f}" || -L "${f}" ]]; then
      rm -f "${f}"
      echo "[OK] Removed ${f}"
      REMOVED=1
    fi
  done
done

CLEANED_PATCH_ARTIFACTS=0
PURGED_USER_BACKUPS=0
if [[ "${UNPATCH_RC}" -eq 0 ]]; then
  if [[ "${SHOULD_UNPATCH}" -eq 1 && -d "${PATCH_BACKUP_DIR}" ]]; then
    for artifact in "${PATCH_BACKUP_DIR}"/*.orig "${PATCH_BACKUP_DIR}"/*.meta.json; do
      if [[ -e "${artifact}" || -L "${artifact}" ]]; then
        rm -f "${artifact}"
        CLEANED_PATCH_ARTIFACTS=1
      fi
    done
    if [[ "${CLEANED_PATCH_ARTIFACTS}" -eq 1 ]]; then
      echo "[OK] Cleaned up binary patch artifacts in ${PATCH_BACKUP_DIR}"
    fi
  fi

  for name in "${SELECTED_AGENTS[@]}"; do
    TARGET_DIR="${AGENTS_TARGET_ROOT}/${name}"
    BACKUP_DIR="${TARGET_DIR}/backups"
    if [[ -d "${BACKUP_DIR}" ]]; then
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
      else
        for ubak in \
          "${BACKUP_DIR}"/agent.md.legacy.* \
          "${BACKUP_DIR}"/agent.json.bak.* \
          "${BACKUP_DIR}"/agent.md.bak.*
        do
          if [[ -e "${ubak}" || -L "${ubak}" ]]; then
            echo "[INFO] Preserved user config backups in ${BACKUP_DIR} (pass --purge-backups to remove them)."
            break
          fi
        done
      fi
      rmdir "${BACKUP_DIR}" 2>/dev/null || true
    fi
    rmdir "${TARGET_DIR}" 2>/dev/null || true
  done

  if [[ "${PURGED_USER_BACKUPS}" -eq 1 ]]; then
    echo "[OK] Purged user config backups (--purge-backups)"
  fi
else
  if [[ -d "${PATCH_BACKUP_DIR}" ]]; then
    echo "[WARN] Binary restore failed (exit code ${UNPATCH_RC}); preserving ALL backup files in ${PATCH_BACKUP_DIR} so you can retry or restore manually." >&2
  else
    echo "[WARN] Binary restore failed (exit code ${UNPATCH_RC})." >&2
  fi
  for name in "${SELECTED_AGENTS[@]}"; do
    rmdir "${AGENTS_TARGET_ROOT}/${name}" 2>/dev/null || true
  done
  exit "${UNPATCH_RC}"
fi

if [[ "${REMOVED}" -eq 0 && "${CLEANED_PATCH_ARTIFACTS}" -eq 0 && "${PURGED_USER_BACKUPS}" -eq 0 ]]; then
  echo "[INFO] No installed config found for ${SELECTED_AGENTS[*]} (already uninstalled)."
elif [[ "${REMOVED}" -eq 0 && "${CLEANED_PATCH_ARTIFACTS}" -eq 0 && "${PURGED_USER_BACKUPS}" -eq 1 ]]; then
  echo "[OK] Purged remaining config backups."
elif [[ "${SHOULD_UNPATCH}" -eq 0 ]]; then
  echo "[OK] Uninstalled ${SELECTED_AGENTS[*]} (kept binary patch for: ${REMAINING_JSON_AGENTS[*]})."
else
  echo "[OK] Antigravity reverted cleanly to original Default agent (restart Desktop App / agy server to reload)."
fi
