#!/usr/bin/env bash
# Build the capture helper and install it, root-owned, with the capabilities it needs.
# Run as yourself (not with sudo); it asks for sudo only for the install.
# Only members of your primary group can run the installed helper.
#
#   scripts/grant-capture.sh              name your own processes only (cap_net_raw)
#   scripts/grant-capture.sh --all-users  also name other users' processes (adds cap_sys_ptrace)
#
# Uninstall with:  sudo rm /usr/local/libexec/netscope-capture
set -euo pipefail
cd "$(dirname "$0")/.."

CAPS=cap_net_raw
case "${1:-}" in
  "") ;;
  --all-users) CAPS=cap_net_raw,cap_sys_ptrace ;;
  *) echo "usage: $0 [--all-users]" >&2; exit 2 ;;
esac

PATH="$PATH:$HOME/.cargo/bin"
cargo build --release --locked --manifest-path helper/Cargo.toml

DEST=/usr/local/libexec/netscope-capture
sudo install -D -o root -g "$(id -gn)" -m 750 helper/target/release/netscope-capture "$DEST"
sudo setcap "$CAPS+ep" "$DEST"
getcap "$DEST"
