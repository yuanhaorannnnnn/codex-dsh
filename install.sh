#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="${CROSS_TO_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/cross-to}"
CODEX_SKILLS_DIR="${CROSS_TO_CODEX_SKILLS_DIR:-$HOME/.codex/skills}"
ANTI_SKILLS_DIR="${CROSS_TO_ANTIGRAVITY_SKILLS_DIR:-$HOME/.gemini/config/skills}"
DSH_SKILLS_DIR="${CROSS_TO_DSH_SKILLS_DIR:-$HOME/.dsh/skills}"

ENABLE_CODEX=1
ENABLE_ANTI=1
ENABLE_DSH=1
ONLY_SET=0
FORCE=0
RUN_PROBE=1

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Installs the cross> runtime into ~/.local/share/cross-to and wires a single
unified `cross-to` skill into each detected harness (Codex, Antigravity, DSH).
The router detects the active caller harness at runtime and blocks self-delegation.

Options:
  --only HARNESS   Install skill only for codex, antigravity, or dsh (repeatable)
  --force          Overwrite an existing unmanaged `cross-to` skill directory
  --no-probe       Skip running live bridge probes after install
  -h, --help       Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --only)
      if [[ "$ONLY_SET" -eq 0 ]]; then
        ENABLE_CODEX=0; ENABLE_ANTI=0; ENABLE_DSH=0; ONLY_SET=1
      fi
      case "$2" in
        codex) ENABLE_CODEX=1 ;;
        antigravity) ENABLE_ANTI=1 ;;
        dsh) ENABLE_DSH=1 ;;
        *) echo "Unknown harness: $2 (expected codex, antigravity, or dsh)" >&2; exit 2 ;;
      esac
      shift 2
      ;;
    --force) FORCE=1; shift ;;
    --no-probe) RUN_PROBE=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

echo "==> Installing cross> runtime into $DATA_DIR..."
rm -rf "$DATA_DIR/skills" "$DATA_DIR/host"
install -d -m 0700 "$DATA_DIR" "$DATA_DIR/skills" "$DATA_DIR/host"
cp -a "$REPO_DIR/host/." "$DATA_DIR/host/"
cp -a "$REPO_DIR/skills/." "$DATA_DIR/skills/"
find "$DATA_DIR" -name '__pycache__' -type d -exec rm -rf {} +
chmod +x "$DATA_DIR/skills/cross-to/scripts/cross_to.py"

SKILL_SRC="$DATA_DIR/skills/cross-to"
for ref in "$SKILL_SRC"/references/*.md; do
  [[ -f "$ref" ]] || continue
  sed "s|<skill-dir>|$SKILL_SRC|g" "$ref" > "$ref.tmp"
  mv "$ref.tmp" "$ref"
done

cleanup_legacy_managed() {
  local target_root="$1"
  for legacy in antigravity codex-desktop dsh; do
    if [[ -f "$target_root/$legacy/.cross-to-managed" ]]; then
      rm -rf "$target_root/$legacy"
      echo "  cleaned legacy $target_root/$legacy"
    fi
  done
}

install_unified_skill() {
  local target_root="$1"
  local dest="$target_root/cross-to"

  cleanup_legacy_managed "$target_root"

  if [[ -e "$dest" && ! -f "$dest/.cross-to-managed" && "$FORCE" -ne 1 ]]; then
    echo "  skip $dest (already exists and not managed by cross>; pass --force to overwrite)"
    return 0
  fi
  install -d -m 0700 "$dest"
  sed "s|<skill-dir>|$SKILL_SRC|g" "$SKILL_SRC/SKILL.md" > "$dest/SKILL.md"
  chmod 0600 "$dest/SKILL.md"
  printf '%s\n' "$SKILL_SRC" > "$dest/.cross-to-managed"
  chmod 0600 "$dest/.cross-to-managed"
  echo "  installed $dest -> $SKILL_SRC"
}

if [[ "$ENABLE_CODEX" -eq 1 && -d "$HOME/.codex" ]]; then
  echo "==> Wiring Codex ($CODEX_SKILLS_DIR/cross-to)"
  install_unified_skill "$CODEX_SKILLS_DIR"
fi

if [[ "$ENABLE_ANTI" -eq 1 && -d "$HOME/.gemini" ]]; then
  echo "==> Wiring Antigravity ($ANTI_SKILLS_DIR/cross-to)"
  install_unified_skill "$ANTI_SKILLS_DIR"
fi

if [[ "$ENABLE_DSH" -eq 1 && -d "$HOME/.dsh" ]]; then
  echo "==> Wiring DSH ($DSH_SKILLS_DIR/cross-to)"
  install_unified_skill "$DSH_SKILLS_DIR"
fi

if [[ "$RUN_PROBE" -eq 1 ]]; then
  echo ""
  echo "==> Probing target bridges..."
  python3 -B "$SKILL_SRC/scripts/cross_to.py" probe --all 2>&1 || true
fi

echo ""
echo "Done! Unified cross-to skill installed."
