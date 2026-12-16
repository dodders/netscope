#!/usr/bin/env bash
# Install an app-menu launcher + icon for NetScope (per-user, no sudo).
# Usage: scripts/install-desktop.sh [--autostart]   (--autostart also starts it, in the tray, at login)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || { echo "Create the venv first (see README)"; exit 1; }

ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$ICON_DIR" "$APP_DIR"
cp "$ROOT/assets/netscope.svg" "$ICON_DIR/netscope.svg"

cat > "$APP_DIR/netscope.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=NetScope
Comment=Wi-Fi / network analyzer with per-process bandwidth
Exec=$PY -m netscope
Path=$ROOT
Icon=netscope
Categories=Network;Monitor;
Terminal=false
StartupWMClass=netscope
DESK

if [ "${1:-}" = "--autostart" ]; then
  mkdir -p "$HOME/.config/autostart"
  sed 's|-m netscope$|-m netscope --hidden|' "$APP_DIR/netscope.desktop" > "$HOME/.config/autostart/netscope.desktop"
  echo "Autostart enabled."
fi
command -v update-desktop-database >/dev/null && update-desktop-database "$APP_DIR" || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || true
echo "Installed. Search for 'NetScope' in your app menu."
