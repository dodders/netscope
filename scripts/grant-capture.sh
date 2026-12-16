#!/usr/bin/env bash
# Give this app's Python interpreter permission to sniff packets (CAP_NET_RAW) and to see
# which process owns each socket (CAP_SYS_PTRACE, only needed for other users' processes).
# Run once; needs sudo. Undo with:  sudo setcap -r <python>
set -euo pipefail
cd "$(dirname "$0")/.."
PY="$(readlink -f .venv/bin/python)"
echo "Granting capture capabilities to: $PY"
sudo setcap cap_net_raw,cap_sys_ptrace+ep "$PY"
getcap "$PY"
