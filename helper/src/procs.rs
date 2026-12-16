//! Which process owns each local (protocol, address, port), read from /proc.

use std::collections::HashMap;
use std::fs;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

use crate::parse::{TCP, UDP};

pub type Key = (u8, IpAddr, u16);

/// An address as /proc/net prints it: hex of native-endian 32-bit words.
fn parse_addr(hex: &str) -> Option<IpAddr> {
    if !hex.is_ascii() || (hex.len() != 8 && hex.len() != 32) {
        return None;
    }
    let mut b = [0u8; 16];
    for (i, out) in b[..hex.len() / 2].chunks_mut(4).enumerate() {
        let word = u32::from_str_radix(&hex[i * 8..i * 8 + 8], 16).ok()?;
        out.copy_from_slice(&word.to_ne_bytes());
    }
    Some(if hex.len() == 8 {
        IpAddr::V4(Ipv4Addr::new(b[0], b[1], b[2], b[3]))
    } else {
        Ipv6Addr::from(b).to_canonical()
    })
}

/// inode -> local endpoint
fn inodes() -> HashMap<u64, Key> {
    let mut map = HashMap::new();
    for (file, proto) in [("tcp", TCP), ("tcp6", TCP), ("udp", UDP), ("udp6", UDP)] {
        let Ok(text) = fs::read_to_string(format!("/proc/net/{file}")) else {
            continue;
        };
        for line in text.lines().skip(1) {
            let cols: Vec<&str> = line.split_whitespace().collect();
            let (Some(local), Some(inode)) = (cols.get(1), cols.get(9)) else {
                continue;
            };
            let Some((ip, port)) = local.split_once(':') else {
                continue;
            };
            if let (Some(ip), Ok(port), Ok(inode)) =
                (parse_addr(ip), u16::from_str_radix(port, 16), inode.parse())
            {
                if inode != 0 {
                    map.insert(inode, (proto, ip, port));
                }
            }
        }
    }
    map
}

/// local endpoint -> pid. Other users' processes are only visible with CAP_SYS_PTRACE.
pub fn socket_table() -> HashMap<Key, u32> {
    let inodes = inodes();
    let mut table = HashMap::new();
    let Ok(proc) = fs::read_dir("/proc") else {
        return table;
    };
    for entry in proc.flatten() {
        let Some(pid) = entry.file_name().to_str().and_then(|s| s.parse::<u32>().ok()) else {
            continue;
        };
        let Ok(fds) = fs::read_dir(entry.path().join("fd")) else {
            continue;
        };
        for fd in fds.flatten() {
            let Ok(link) = fs::read_link(fd.path()) else {
                continue;
            };
            let inode = link
                .to_str()
                .and_then(|s| s.strip_prefix("socket:["))
                .and_then(|s| s.strip_suffix(']'))
                .and_then(|s| s.parse::<u64>().ok());
            if let Some(key) = inode.and_then(|i| inodes.get(&i)) {
                table.insert(*key, pid);
            }
        }
    }
    table
}

/// Process name, safe to put in a tab-separated line.
pub fn name(pid: u32) -> String {
    let comm = fs::read(format!("/proc/{pid}/comm")).unwrap_or_default();
    let mut name = String::from_utf8_lossy(&comm).trim_end_matches('\n').to_string();
    // the kernel cuts comm at 15 bytes; recover the full name from argv[0]
    if comm.len() >= 16 {
        if let Ok(cmd) = fs::read(format!("/proc/{pid}/cmdline")) {
            let argv0 = String::from_utf8_lossy(cmd.split(|&c| c == 0).next().unwrap_or(&[])).into_owned();
            let base = argv0.rsplit('/').next().unwrap_or("");
            if base.starts_with(&name) {
                name = base.to_string();
            }
        }
    }
    if name.is_empty() {
        return format!("pid {pid}");
    }
    name.chars().map(|c| if c.is_control() { '?' } else { c }).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_our_own_sockets() {
        let me = std::process::id();
        let v4 = std::net::UdpSocket::bind("127.0.0.1:0").unwrap();
        let v6 = std::net::TcpListener::bind("[::1]:0").unwrap();
        let t = socket_table();
        let a = v4.local_addr().unwrap();
        let b = v6.local_addr().unwrap();
        assert_eq!(t.get(&(UDP, a.ip(), a.port())), Some(&me));
        assert_eq!(t.get(&(TCP, b.ip(), b.port())), Some(&me));
    }
}
