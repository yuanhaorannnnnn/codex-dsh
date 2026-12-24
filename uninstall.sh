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
for root in "$CODEX_SKILLS_DIR" "$ANTI_SKILLS_DIR" "$DSH_SKILLS_DIR"; do
  for name in cross-to antigravity codex-desktop dsh; do
    remove_managed_skill "$root/$name"
  done
done

echo "==> Removing $DATA_DIR..."
rm -rf "$DATA_DIR"
echo "Uninstalled cross>."
