#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${CROSS_TO_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/cross-to}"
CODEX_SKILLS_DIR="${CROSS_TO_CODEX_SKILLS_DIR:-$HOME/.codex/skills}"
ANTI_SKILLS_DIR="${CROSS_TO_ANTIGRAVITY_SKILLS_DIR:-$HOME/.gemini/config/skills}"
DSH_SKILLS_DIR="${CROSS_TO_DSH_SKILLS_DIR:-$HOME/.dsh/skills}"

remove_managed_skill() {
  local dir="$1"
  if [[ -f "$dir/.cross-to-managed" ]]; then
    rm -rf "$dir"
    echo "  removed $dir"
  fi
}

echo "==> Removing cross>-managed skills..."
remove_managed_skill "$CODEX_SKILLS_DIR/antigravity"
remove_managed_skill "$CODEX_SKILLS_DIR/dsh"
remove_managed_skill "$ANTI_SKILLS_DIR/codex-desktop"
remove_managed_skill "$ANTI_SKILLS_DIR/dsh"
remove_managed_skill "$DSH_SKILLS_DIR/codex-desktop"
remove_managed_skill "$DSH_SKILLS_DIR/antigravity"

echo "==> Removing $DATA_DIR..."
rm -rf "$DATA_DIR"
echo "Uninstalled cross>."
