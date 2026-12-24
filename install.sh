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

Installs cross> into ~/.local/share/cross-to and wires the non-self delegation
skills into each detected harness (6 directions total, zero self-delegation):
  - Codex       <- antigravity, dsh
  - Antigravity <- codex-desktop, dsh
  - DSH         <- codex-desktop, antigravity

Options:
  --only HARNESS   Install skills only for codex, antigravity, or dsh (repeatable)
  --force          Overwrite an existing unmanaged skill directory of the same name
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
install -d -m 0700 "$DATA_DIR" "$DATA_DIR/skills" "$DATA_DIR/host"
cp -a "$REPO_DIR/host/." "$DATA_DIR/host/"
cp -a "$REPO_DIR/skills/." "$DATA_DIR/skills/"
find "$DATA_DIR" -name '__pycache__' -type d -exec rm -rf {} +

install_skill_link() {
  local target_root="$1"
  local skill_name="$2"
  local src_subdir="$3"
  local dest="$target_root/$skill_name"
  local src_dir="$DATA_DIR/skills/$src_subdir"

  if [[ -e "$dest" && ! -f "$dest/.cross-to-managed" && "$FORCE" -ne 1 ]]; then
    echo "  skip $dest (already exists and not managed by cross>; pass --force to overwrite)"
    return 0
  fi
  install -d -m 0700 "$dest"
  sed "s|<skill-dir>|$src_dir|g" "$src_dir/SKILL.md" > "$dest/SKILL.md"
  chmod 0600 "$dest/SKILL.md"
  printf '%s\n' "$src_dir" > "$dest/.cross-to-managed"
  chmod 0600 "$dest/.cross-to-managed"
  echo "  installed $dest -> $src_dir"
}

if [[ "$ENABLE_CODEX" -eq 1 && -d "$HOME/.codex" ]]; then
  echo "==> Wiring Codex skills ($CODEX_SKILLS_DIR): antigravity, dsh"
  install_skill_link "$CODEX_SKILLS_DIR" "antigravity" "antigravity"
  install_skill_link "$CODEX_SKILLS_DIR" "dsh" "dsh"
fi

if [[ "$ENABLE_ANTI" -eq 1 && -d "$HOME/.gemini" ]]; then
  echo "==> Wiring Antigravity skills ($ANTI_SKILLS_DIR): codex-desktop, dsh"
  install_skill_link "$ANTI_SKILLS_DIR" "codex-desktop" "codex"
  install_skill_link "$ANTI_SKILLS_DIR" "dsh" "dsh"
fi

if [[ "$ENABLE_DSH" -eq 1 && -d "$HOME/.dsh" ]]; then
  echo "==> Wiring DSH skills ($DSH_SKILLS_DIR): codex-desktop, antigravity"
  install_skill_link "$DSH_SKILLS_DIR" "codex-desktop" "codex"
  install_skill_link "$DSH_SKILLS_DIR" "antigravity" "antigravity"
fi

if [[ "$RUN_PROBE" -eq 1 ]]; then
  echo ""
  echo "==> Probing target bridges..."
  printf "  [-> Codex]       "; python3 -B "$DATA_DIR/skills/codex/scripts/codex_bridge.py" probe 2>&1 || true
  printf "  [-> Antigravity] "; python3 -B "$DATA_DIR/skills/antigravity/scripts/bridge.py" probe 2>&1 || true
  printf "  [-> DSH]         "; python3 -B "$DATA_DIR/skills/dsh/scripts/web_host.py" probe 2>&1 || true
fi

echo ""
echo "Done! cross> 6-way local delegation is installed."
