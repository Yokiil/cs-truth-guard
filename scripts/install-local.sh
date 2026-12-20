#!/usr/bin/env bash
# Safe local development installer for macOS / Linux (v0.10.0)
set -euo pipefail

ACTION="status"
FORCE=0
TARGET_DIR="${HOME}/.gemini/config/plugins/cs-truth-guard"

while [[ $# -gt 0 ]]; do
  case "$1" in
    status|link|copy|uninstall|refresh-snapshot|enable-strict-hook|disable-strict-hook)
      ACTION="$1"
      shift
      ;;
    --force|-f)
      FORCE=1
      shift
      ;;
    --target)
      TARGET_DIR="$2"
      shift 2
      ;;
    *)
      echo "Usage: $0 {status|link|copy|uninstall|refresh-snapshot|enable-strict-hook|disable-strict-hook} [--force] [--target DIR]" >&2
      exit 1
      ;;
  esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOOKS_JSON="${REPO_ROOT}/hooks.json"
SNAPSHOT_SCRIPT="${REPO_ROOT}/skills/cs-deep-verify/scripts/env_snapshot.py"
SNAPSHOT_FILE="${REPO_ROOT}/.local_env_snapshot.md"

refresh_snapshot() {
  local out_path="$1"
  if command -v python3 >/dev/null 2>&1; then
    python3 "$SNAPSHOT_SCRIPT" --out "$out_path" >/dev/null
    echo "[OK] Refreshed local env snapshot: $out_path"
  fi
}

is_owned_plugin_copy() {
  local dir="$1"
  [[ -f "${dir}/plugin.json" ]] && grep -q '"name"[[:space:]]*:[[:space:]]*"cs-truth-guard"' "${dir}/plugin.json"
}

remove_target_safely() {
  if [[ -L "$TARGET_DIR" ]]; then
    rm -f "$TARGET_DIR"
    echo "[OK] Unlinked symlink: $TARGET_DIR"
    return 0
  fi

  if [[ -e "$TARGET_DIR" ]]; then
    if [[ "$FORCE" -ne 1 ]]; then
      if ! is_owned_plugin_copy "$TARGET_DIR"; then
        echo "[ABORT] Refusing to overwrite or delete foreign path '$TARGET_DIR' (missing cs-truth-guard plugin.json). Pass --force only if certain." >&2
        exit 1
      else
        echo "[ABORT] '$TARGET_DIR' is a standalone directory copy (may contain local edits). Pass --force to overwrite or remove it." >&2
        exit 1
      fi
    fi
    rm -rf "$TARGET_DIR"
    echo "[OK] Removed directory: $TARGET_DIR"
  fi
}

set_hook_state() {
  local enabled_py="$1"
  python3 -c "
import json, pathlib
p = pathlib.Path(r'''${HOOKS_JSON}''')
cfg = json.loads(p.read_text(encoding='utf-8'))
cfg['citation-and-claim-stop-gate']['enabled'] = ${enabled_py}
p.write_text(json.dumps(cfg, indent=2) + '\n', encoding='utf-8')
"
  echo "[OK] Updated citation-and-claim-stop-gate.enabled = ${enabled_py} in ${HOOKS_JSON}"
}

case "$ACTION" in
  status)
    if [[ -L "$TARGET_DIR" ]]; then
      echo "[ACTIVE] Symlinked: $TARGET_DIR -> $(readlink "$TARGET_DIR")"
    elif [[ -d "$TARGET_DIR" ]]; then
      if is_owned_plugin_copy "$TARGET_DIR"; then
        echo "[ACTIVE] Standalone copy at: $TARGET_DIR"
      else
        echo "[WARN]   Path exists at $TARGET_DIR but is NOT a cs-truth-guard plugin directory"
      fi
    else
      echo "[INACTIVE] Not mounted at $TARGET_DIR"
    fi
    ;;
  refresh-snapshot)
    refresh_snapshot "$SNAPSHOT_FILE"
    ;;
  link)
    remove_target_safely
    mkdir -p "$(dirname "$TARGET_DIR")"
    refresh_snapshot "$SNAPSHOT_FILE"
    ln -s "$REPO_ROOT" "$TARGET_DIR"
    echo "[OK] Linked $TARGET_DIR -> $REPO_ROOT"
    ;;
  copy)
    remove_target_safely
    mkdir -p "$TARGET_DIR"
    for item in plugin.json README.md hooks.json assets rules skills agents hooks; do
      cp -R "${REPO_ROOT}/${item}" "${TARGET_DIR}/${item}"
    done
    refresh_snapshot "${TARGET_DIR}/.local_env_snapshot.md"
    echo "[OK] Copied standalone snapshot to $TARGET_DIR"
    ;;
  uninstall)
    if [[ ! -e "$TARGET_DIR" && ! -L "$TARGET_DIR" ]]; then
      echo "[INFO] Not installed at $TARGET_DIR"
    else
      remove_target_safely
    fi
    ;;
  enable-strict-hook)
    set_hook_state "True"
    ;;
  disable-strict-hook)
    set_hook_state "False"
    ;;
esac
