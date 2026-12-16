# NetScope

Linux desktop network analyzer with a system-tray icon.

- **Tray icon**: live down/up bars, tooltip with speeds + latency, click to show/hide, right-click → Quit. Closing the window keeps it in the tray.
- **Overview**: download/upload, internet + router latency, jitter, packet loss, Wi-Fi signal/band/channel/link rate, 60 s graphs.
- **Processes**: bandwidth per process (grouped by name, sortable), live and per-session totals.
- **Wi-Fi**: nearby networks, channel, signal, and how many networks share each channel.

## Run
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./scripts/grant-capture.sh        # once; lets the app sniff packets for per-process stats
.venv/bin/python -m netscope      # add --hidden to start in the tray, -i wlan0 to pick an interface
```
Without the capture permission everything works except the Processes tab (it tells you so).
To add an app-menu icon: `./scripts/install-desktop.sh` (add `--autostart` to also launch it in the tray at login).

## How per-process bandwidth works
Like `nethogs`: an `AF_PACKET` socket sniffs the interface, each packet's (proto, local ip, port) is
matched against the kernel socket table (psutil) to find the owning PID. Needs `CAP_NET_RAW`;
`CAP_SYS_PTRACE` is needed to attribute other users' processes. Limitations: very short-lived
connections (gone before the next 1 s socket-table refresh) land in "(other users / unknown)";
VPN/tunnel traffic is counted on whichever interface you select.

## Notes
- GNOME has no tray by default: install the *AppIndicator and KStatusNotifierItem* extension. KDE, XFCE, Cinnamon, MATE work out of the box. Without a tray the app behaves as a normal window.
- Wi-Fi details use `iw`; nearby-network scan uses `nmcli`; ping uses `ping` (falls back to TCP timing).
