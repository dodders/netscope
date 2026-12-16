# NetScope

Linux desktop network analyzer with a system-tray icon.

- **Tray icon**: live down/up bars, tooltip with speeds + latency, click to show/hide, right-click → Quit. Closing the window keeps it in the tray.
- **Overview**: download/upload, internet + router latency, jitter, packet loss, Wi-Fi signal/band/channel/link rate, 60 s graphs.
- **Processes**: bandwidth per process (grouped by name, sortable), live and per-session totals.
- **Wi-Fi**: nearby networks, channel, signal, and how many networks share each channel.
- **System**: CPU, memory and swap use, with 60 s graphs (collected only while the tab is open).
- **Temperature**: CPU and per-core temperature with a 60 s graph, plus fan speed where the kernel reports it (many mini PCs don't). Collected only while the tab is open.
- **Theme**: System, Light or Dark (top right of the window), remembered between runs.

## Run
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
sudo apt install libxcb-cursor0   # Wayland only: lets the window reopen where you left it
./scripts/grant-capture.sh        # once; builds and installs the capture helper (needs Rust and sudo)
.venv/bin/python -m netscope      # add --hidden to start in the tray, -i wlan0 to pick an interface
```
Without the capture permission everything works except the Processes tab (it tells you so).
To add an app-menu icon: `./scripts/install-desktop.sh` (add `--autostart` to also launch it in the tray at login).

## How per-process bandwidth works
Like `nethogs`: an `AF_PACKET` socket sniffs the interface and each packet's (proto, local ip, port) is
matched against the kernel socket table in `/proc` to find the owning PID. This is done by
`netscope-capture` (Rust, in `helper/`), the only part with extra privileges; the app itself has none.
It needs `CAP_NET_RAW`, which it drops once the socket is open. `scripts/grant-capture.sh --all-users`
also grants `CAP_SYS_PTRACE` to name other users' processes. Limitations: very short-lived
connections can land in "(other users / unknown)"; VPN/tunnel traffic is counted on whichever
interface you select. Re-run the script after changing the helper.

## Notes
- The window reopens where you left it, even after quitting. On Wayland this needs XWayland and `sudo apt install libxcb-cursor0`; without it the compositor picks the position.
- GNOME has no tray by default: install the *AppIndicator and KStatusNotifierItem* extension. KDE, XFCE, Cinnamon, MATE work out of the box. Without a tray the app behaves as a normal window.
- Wi-Fi details use `iw`; nearby-network scan uses `nmcli`; ping uses `ping` (falls back to TCP timing).
