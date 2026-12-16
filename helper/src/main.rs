//! netscope-capture: the only privileged part of NetScope.
//!
//! Usage: netscope-capture <interface>
//!
//! Sniffs the interface and writes cumulative per-process byte counts to stdout once a
//! second: `pid \t rx \t tx \t name` lines followed by a line holding just `.`.
//! pid -1 is traffic that could not be attributed. The first line is `ok`,
//! `no-permission` or `error <message>`. Exits when stdin or stdout closes.
//! It takes no other input and writes no files.

mod parse;
mod procs;

use std::collections::HashMap;
use std::ffi::CString;
use std::io::{self, Write};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::process::ExitCode;
use std::time::{Duration, Instant};

use procs::Key;

const UNKNOWN: i64 = -1;

fn open_socket(iface: &str) -> io::Result<OwnedFd> {
    let name = CString::new(iface)?;
    // SAFETY: `name` is a valid C string.
    let index = unsafe { libc::if_nametoindex(name.as_ptr()) };
    if index == 0 {
        return Err(io::Error::new(io::ErrorKind::NotFound, "no such interface"));
    }
    let proto = (libc::ETH_P_ALL as u16).to_be();
    // SAFETY: plain socket(2); protocol 0 so nothing is queued before bind.
    let fd = unsafe { libc::socket(libc::AF_PACKET, libc::SOCK_RAW | libc::SOCK_CLOEXEC, 0) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: `fd` is a fresh descriptor that we own.
    let sock = unsafe { OwnedFd::from_raw_fd(fd) };
    let size: libc::c_int = 4 * 1024 * 1024;
    // SAFETY: option value and length describe `size`.
    unsafe {
        libc::setsockopt(fd, libc::SOL_SOCKET, libc::SO_RCVBUF, (&size as *const libc::c_int).cast(),
                         size_of_val(&size) as libc::socklen_t);
    }
    // SAFETY: an all-zero sockaddr_ll is valid.
    let mut addr: libc::sockaddr_ll = unsafe { std::mem::zeroed() };
    addr.sll_family = libc::AF_PACKET as u16;
    addr.sll_protocol = proto;
    addr.sll_ifindex = index as i32;
    // SAFETY: address and length describe `addr`.
    let rc = unsafe {
        libc::bind(fd, (&addr as *const libc::sockaddr_ll).cast(),
                   size_of_val(&addr) as libc::socklen_t)
    };
    if rc < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(sock)
}

/// Give up CAP_NET_RAW once the socket is open; keep only CAP_SYS_PTRACE (if we have it).
fn drop_capabilities() -> io::Result<()> {
    const VERSION_3: u32 = 0x2008_0522;
    const CAP_SYS_PTRACE: u32 = 19;
    #[repr(C)]
    struct Header { version: u32, pid: i32 }
    #[repr(C)]
    #[derive(Clone, Copy)]
    struct Data { effective: u32, permitted: u32, inheritable: u32 }

    let mut header = Header { version: VERSION_3, pid: 0 };
    let mut data = [Data { effective: 0, permitted: 0, inheritable: 0 }; 2];
    // SAFETY: both pointers match the layout capget(2) expects for version 3.
    if unsafe { libc::syscall(libc::SYS_capget, &mut header, data.as_mut_ptr()) } != 0 {
        return Err(io::Error::last_os_error());
    }
    let keep = data[0].permitted & (1 << CAP_SYS_PTRACE);
    data = [Data { effective: 0, permitted: 0, inheritable: 0 }; 2];
    data[0] = Data { effective: keep, permitted: keep, inheritable: 0 };
    // SAFETY: as above.
    if unsafe { libc::syscall(libc::SYS_capset, &mut header, data.as_ptr()) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

#[derive(Default)]
struct Counters {
    sockets: HashMap<Key, u32>,
    names: HashMap<i64, String>,
    bytes: HashMap<i64, [u64; 2]>, // pid -> [rx, tx]
    pending: HashMap<Key, [u64; 2]>, // unattributed so far; retried after each refresh
}

impl Counters {
    fn lookup(&self, (proto, ip, port): Key) -> Option<u32> {
        let any4 = std::net::Ipv4Addr::UNSPECIFIED.into();
        let any6 = std::net::Ipv6Addr::UNSPECIFIED.into();
        [ip, any4, any6].into_iter().find_map(|ip| self.sockets.get(&(proto, ip, port)).copied())
    }

    fn add(&mut self, key: Key, outgoing: bool, len: u64) {
        let pid = self.lookup(key).map_or(UNKNOWN, i64::from);
        let dir = usize::from(outgoing);
        self.bytes.entry(pid).or_default()[dir] += len;
        if pid == UNKNOWN {
            if self.pending.len() > 4096 {
                self.pending.clear();
            }
            self.pending.entry(key).or_default()[dir] += len;
        }
    }

    fn refresh(&mut self) {
        self.sockets = procs::socket_table();
        for &pid in self.sockets.values() {
            self.names.entry(pid.into()).or_insert_with(|| procs::name(pid));
        }
        let found: Vec<(Key, i64)> = self
            .pending
            .keys()
            .filter_map(|&k| Some((k, self.lookup(k)?.into())))
            .collect();
        for (key, pid) in found {
            let Some([rx, tx]) = self.pending.remove(&key) else { continue };
            if let Some(u) = self.bytes.get_mut(&UNKNOWN) {
                u[0] -= rx;
                u[1] -= tx;
            }
            let b = self.bytes.entry(pid).or_default();
            b[0] += rx;
            b[1] += tx;
        }
    }

    fn report(&self, out: &mut impl Write) -> io::Result<()> {
        for (pid, [rx, tx]) in &self.bytes {
            let name = self.names.get(pid).map_or("(other users / unknown)", String::as_str);
            writeln!(out, "{pid}\t{rx}\t{tx}\t{name}")?;
        }
        writeln!(out, ".")?;
        out.flush()
    }
}

fn run(sock: OwnedFd, ethernet: bool) -> io::Result<()> {
    let mut out = io::BufWriter::new(io::stdout().lock());
    writeln!(out, "ok")?;
    out.flush()?;

    let mut c = Counters::default();
    c.refresh();
    let mut refreshed = Instant::now();
    let mut reported = Instant::now();
    let mut unknown_seen = false;
    let mut buf = [0u8; 128]; // headers only; MSG_TRUNC still gives the real length
    let mut fds = [
        libc::pollfd { fd: sock.as_raw_fd(), events: libc::POLLIN, revents: 0 },
        libc::pollfd { fd: 0, events: libc::POLLIN, revents: 0 },
    ];
    loop {
        // SAFETY: `fds` is a valid array of the given length.
        if unsafe { libc::poll(fds.as_mut_ptr(), fds.len() as libc::nfds_t, 100) } < 0 {
            let e = io::Error::last_os_error();
            if e.kind() == io::ErrorKind::Interrupted {
                continue;
            }
            return Err(e);
        }
        if fds[1].revents != 0 {
            let mut b = [0u8; 64];
            // SAFETY: reads at most `b.len()` bytes into `b`.
            if unsafe { libc::read(0, b.as_mut_ptr().cast(), b.len()) } <= 0 {
                return Ok(()); // the app closed the pipe or died
            }
        }
        // bounded batch, so a flood cannot starve reporting
        for _ in 0..4096 {
            // SAFETY: an all-zero sockaddr_ll is valid.
            let mut from: libc::sockaddr_ll = unsafe { std::mem::zeroed() };
            let mut from_len = size_of_val(&from) as libc::socklen_t;
            // SAFETY: buffer and address pointers come with their true sizes.
            let n = unsafe {
                libc::recvfrom(sock.as_raw_fd(), buf.as_mut_ptr().cast(), buf.len(),
                               libc::MSG_DONTWAIT | libc::MSG_TRUNC,
                               (&mut from as *mut libc::sockaddr_ll).cast(), &mut from_len)
            };
            if n < 0 {
                let e = io::Error::last_os_error();
                match e.kind() {
                    io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted => break,
                    _ => return Err(e),
                }
            }
            let len = n as usize;
            let Some(p) = parse::parse(&buf[..len.min(buf.len())], ethernet) else { continue };
            let outgoing = from.sll_pkttype == libc::PACKET_OUTGOING as u8;
            let (ip, port) = if outgoing { p.src } else { p.dst };
            let key = (p.proto, ip, port);
            unknown_seen |= c.lookup(key).is_none();
            c.add(key, outgoing, len as u64);
        }
        // every second, or sooner when a new or short-lived socket shows up
        let age = refreshed.elapsed();
        if age >= Duration::from_secs(1) || (unknown_seen && age >= Duration::from_millis(250)) {
            c.refresh();
            refreshed = Instant::now();
            unknown_seen = false;
        }
        if reported.elapsed() >= Duration::from_secs(1) {
            c.report(&mut out)?;
            reported = Instant::now();
        }
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [iface] = args.as_slice() else {
        eprintln!("usage: netscope-capture <interface>");
        return ExitCode::from(2);
    };
    // IFNAMSIZ is 16; also keeps the /sys path below inside /sys/class/net
    if iface.is_empty() || iface.len() > 15 || iface.contains('/') || iface.starts_with('.') {
        println!("error invalid interface name");
        return ExitCode::FAILURE;
    }
    let sock = match open_socket(iface).and_then(|s| drop_capabilities().map(|()| s)) {
        Ok(s) => s,
        Err(e) if e.kind() == io::ErrorKind::PermissionDenied => {
            println!("no-permission");
            return ExitCode::FAILURE;
        }
        Err(e) => {
            println!("error {e}");
            return ExitCode::FAILURE;
        }
    };
    // 1 = ARPHRD_ETHER, 772 = loopback; tun/ppp/wireguard are raw IP
    let kind = std::fs::read_to_string(format!("/sys/class/net/{iface}/type")).unwrap_or_default();
    let ethernet = matches!(kind.trim(), "1" | "772" | "");
    match run(sock, ethernet) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) if e.kind() == io::ErrorKind::BrokenPipe => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("netscope-capture: {e}");
            ExitCode::FAILURE
        }
    }
}
