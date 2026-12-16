"""Per-process bandwidth accounting.

Same idea as `nethogs`: sniff packets on an interface with an AF_PACKET socket,
extract (protocol, local ip, local port) from each one, and look that up in the
kernel's socket table (via psutil) to find the owning process.

Needs CAP_NET_RAW to sniff. Seeing sockets that belong to *other users* also needs
CAP_SYS_PTRACE (or root); without it those packets land in "(other users / unknown)".
"""
from __future__ import annotations

import os
import socket
import struct
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Optional

import psutil

ETH_P_ALL = 0x0003
PACKET_OUTGOING = 4
UNKNOWN = -1  # pseudo-pid for traffic we could not attribute


@dataclass
class ProcRate:
    pid: int
    name: str
    down: float  # bytes/s
    up: float
    total_down: int
    total_up: int


class ProcessTraffic:
    def __init__(self, iface: str):
        self.iface = iface
        self.error: Optional[str] = None
        self._sock: Optional[socket.socket] = None
        self._lock = threading.Lock()
        self._bytes: dict[int, list[int]] = defaultdict(lambda: [0, 0])  # pid -> [rx, tx]
        self._prev: dict[int, tuple[int, int]] = {}
        # bytes we could not attribute yet, by socket key; re-tried once the socket table catches up
        self._pending: dict[tuple, list[int]] = {}
        self._prev_t = time.monotonic()
        self._names: dict[int, str] = {UNKNOWN: "(other users / unknown)"}
        self._socks: dict[tuple, int] = {}
        self._refresh_ev = threading.Event()
        self._last_refresh = 0.0
        self._stop = threading.Event()
        self._l2 = self._has_ethernet_header(iface)
        self._open()
        if self._sock:
            threading.Thread(target=self._capture, daemon=True).start()
            threading.Thread(target=self._refresh_loop, daemon=True).start()

    # ---- setup
    @staticmethod
    def _has_ethernet_header(iface: str) -> bool:
        try:
            with open(f"/sys/class/net/{iface}/type") as f:
                return int(f.read()) == 1  # ARPHRD_ETHER; tun/ppp/wireguard are raw IP
        except (OSError, ValueError):
            return True

    def _open(self) -> None:
        try:
            s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
            s.bind((self.iface, 0))
            s.settimeout(0.5)
            self._sock = s
        except PermissionError:
            self.error = "no-permission"
        except OSError as e:
            self.error = str(e)

    def close(self) -> None:
        self._stop.set()
        if self._sock:
            self._sock.close()

    # ---- socket table
    def _refresh_loop(self) -> None:
        while not self._stop.is_set():
            self._refresh_sockets()
            self._refresh_ev.wait(1.0)
            self._refresh_ev.clear()

    def _refresh_sockets(self) -> None:
        table: dict[tuple, int] = {}
        try:
            conns = psutil.net_connections(kind="inet")
        except (psutil.Error, OSError):
            return
        for c in conns:
            if not c.laddr or c.pid is None:
                continue
            proto = "tcp" if c.type == socket.SOCK_STREAM else "udp"
            table[(proto, _norm(c.laddr.ip), c.laddr.port)] = c.pid
        for pid in set(table.values()) - self._names.keys():
            try:
                self._names[pid] = psutil.Process(pid).name()
            except psutil.Error:
                self._names[pid] = f"pid {pid}"
        self._socks = table
        self._last_refresh = time.monotonic()

    def _lookup(self, proto: str, ip: str, port: int) -> Optional[int]:
        t = self._socks
        for key_ip in (ip, "0.0.0.0", "::"):
            pid = t.get((proto, key_ip, port))
            if pid is not None:
                return pid
        return None

    # ---- capture
    def _capture(self) -> None:
        sock = self._sock
        assert sock is not None
        l2 = self._l2
        while not self._stop.is_set():
            try:
                frame, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return
            outgoing = addr[2] == PACKET_OUTGOING
            parsed = _parse(frame, l2)
            if parsed is None:
                continue
            proto, src, sport, dst, dport = parsed
            ip, port = (src, sport) if outgoing else (dst, dport)
            pid = self._lookup(proto, ip, port)
            if pid is None:
                pid = UNKNOWN
                if time.monotonic() - self._last_refresh > 0.25:
                    self._refresh_ev.set()  # new/short-lived socket: re-read table soon
            with self._lock:
                self._bytes[pid][1 if outgoing else 0] += len(frame)
                if pid == UNKNOWN:
                    if len(self._pending) > 4096:
                        self._pending.clear()
                    self._pending.setdefault((proto, ip, port), [0, 0])[
                        1 if outgoing else 0] += len(frame)

    # ---- sampling
    def sample(self) -> list[ProcRate]:
        """Per-process rates since the previous call. Call ~1/s from the UI."""
        now = time.monotonic()
        dt = max(now - self._prev_t, 1e-3)
        self._prev_t = now
        with self._lock:
            self._resolve_pending()
            cur = {pid: (v[0], v[1]) for pid, v in self._bytes.items()}
        out = []
        for pid, (rx, tx) in cur.items():
            prx, ptx = self._prev.get(pid, (0, 0))
            name = self._names.get(pid) or self._resolve(pid)
            out.append(ProcRate(pid, name, (rx - prx) / dt, (tx - ptx) / dt, rx, tx))
        self._prev = cur
        return out

    def _resolve_pending(self) -> None:
        """Move earlier-unattributed bytes to their process (caller holds the lock)."""
        for key in list(self._pending):
            pid = self._lookup(*key)
            if pid is None:
                continue
            rx, tx = self._pending.pop(key)
            self._bytes[UNKNOWN][0] -= rx
            self._bytes[UNKNOWN][1] -= tx
            self._bytes[pid][0] += rx
            self._bytes[pid][1] += tx

    def _resolve(self, pid: int) -> str:
        try:
            self._names[pid] = psutil.Process(pid).name()
        except psutil.Error:
            self._names[pid] = f"pid {pid}"
        return self._names[pid]


# --------------------------------------------------------------------------- parsing
def _norm(ip: str) -> str:
    ip = ip.split("%")[0]
    if ip.startswith("::ffff:"):
        return ip[7:]
    return ip


def _parse(frame: bytes, l2: bool):
    """Return (proto, src_ip, sport, dst_ip, dport) for TCP/UDP over IPv4/IPv6."""
    off = 0
    if l2:
        if len(frame) < 14:
            return None
        ethertype = struct.unpack_from("!H", frame, 12)[0]
        off = 14
        while ethertype in (0x8100, 0x88A8) and len(frame) >= off + 4:  # VLAN tags
            ethertype = struct.unpack_from("!H", frame, off + 2)[0]
            off += 4
    else:
        ethertype = 0x0800 if frame[:1] and frame[0] >> 4 == 4 else 0x86DD

    if ethertype == 0x0800:
        if len(frame) < off + 20:
            return None
        ihl = (frame[off] & 0x0F) * 4
        nxt = frame[off + 9]
        src = socket.inet_ntoa(frame[off + 12:off + 16])
        dst = socket.inet_ntoa(frame[off + 16:off + 20])
        l4 = off + ihl
    elif ethertype == 0x86DD:
        if len(frame) < off + 40:
            return None
        nxt = frame[off + 6]
        src = socket.inet_ntop(socket.AF_INET6, frame[off + 8:off + 24])
        dst = socket.inet_ntop(socket.AF_INET6, frame[off + 24:off + 40])
        l4 = off + 40
    else:
        return None

    if nxt == 6:
        proto = "tcp"
    elif nxt == 17:
        proto = "udp"
    else:
        return None
    if len(frame) < l4 + 4:
        return None
    sport, dport = struct.unpack_from("!HH", frame, l4)
    return proto, src, sport, dst, dport
