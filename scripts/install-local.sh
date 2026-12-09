#!/usr/bin/env bash
# Local development helper for macOS / Linux (Antigravity / Claude Code / Cursor)
set -euo pipefail

ACTION="${1:-status}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET_DIR="${HOME}/.gemini/config/plugins/cs-truth-guard"

case "$ACTION" in
  status)
    if [ -L "$TARGET_DIR" ]; then
      echo "[ACTIVE] Symlinked: $TARGET_DIR -> $(readlink "$TARGET_DIR")"
    elif [ -d "$TARGET_DIR" ]; then
      echo "[ACTIVE] Standalone copy at: $TARGET_DIR"
    else
      echo "[INACTIVE] Not mounted at $TARGET_DIR"
    fi
    ;;
  link)
    mkdir -p "$(dirname "$TARGET_DIR")"
    rm -rf "$TARGET_DIR"
    ln -s "$REPO_ROOT" "$TARGET_DIR"
    echo "[OK] Linked $TARGET_DIR -> $REPO_ROOT"
    ;;
  uninstall)
    if [ -e "$TARGET_DIR" ] || [ -L "$TARGET_DIR" ]; then
      rm -rf "$TARGET_DIR"
      echo "[OK] Removed $TARGET_DIR"
    else
      echo "[INFO] Not installed at $TARGET_DIR"
    fi
    ;;
  *)
    echo "Usage: $0 {status|link|uninstall}"
    exit 1
    ;;
esac
