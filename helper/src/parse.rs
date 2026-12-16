//! Pull (protocol, addresses, ports) out of the first bytes of a captured frame.
//! The input comes straight off the network: every access is bounds-checked.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

pub const TCP: u8 = 6;
pub const UDP: u8 = 17;

#[derive(Debug, PartialEq)]
pub struct Packet {
    pub proto: u8,
    pub src: (IpAddr, u16),
    pub dst: (IpAddr, u16),
}

fn be16(b: &[u8], off: usize) -> Option<u16> {
    Some(u16::from_be_bytes(b.get(off..off + 2)?.try_into().ok()?))
}

/// `ethernet` is false for raw-IP interfaces (tun, ppp, wireguard).
pub fn parse(f: &[u8], ethernet: bool) -> Option<Packet> {
    let mut off = 0;
    let ethertype = if ethernet {
        let mut t = be16(f, 12)?;
        off = 14;
        while t == 0x8100 || t == 0x88A8 {
            t = be16(f, off + 2)?;
            off += 4;
        }
        t
    } else if f.first()? >> 4 == 4 {
        0x0800
    } else {
        0x86DD
    };

    let (proto, src, dst, l4) = match ethertype {
        0x0800 => {
            let h = f.get(off..off + 20)?;
            let ihl = usize::from(h[0] & 0x0F) * 4;
            // later fragments carry no ports
            if ihl < 20 || be16(h, 6)? & 0x1FFF != 0 {
                return None;
            }
            let src = Ipv4Addr::from(<[u8; 4]>::try_from(&h[12..16]).ok()?);
            let dst = Ipv4Addr::from(<[u8; 4]>::try_from(&h[16..20]).ok()?);
            (h[9], IpAddr::V4(src), IpAddr::V4(dst), off + ihl)
        }
        0x86DD => {
            let h = f.get(off..off + 40)?;
            let src = Ipv6Addr::from(<[u8; 16]>::try_from(&h[8..24]).ok()?);
            let dst = Ipv6Addr::from(<[u8; 16]>::try_from(&h[24..40]).ok()?);
            (h[6], src.to_canonical(), dst.to_canonical(), off + 40)
        }
        _ => return None,
    };
    if proto != TCP && proto != UDP {
        return None;
    }
    Some(Packet {
        proto,
        src: (src, be16(f, l4)?),
        dst: (dst, be16(f, l4 + 2)?),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ipv4_udp() -> Vec<u8> {
        let mut f = vec![0u8; 12];
        f.extend([0x08, 0x00]);
        f.extend([0x45, 0, 0, 28, 0, 0, 0, 0, 64, UDP, 0, 0, 10, 0, 0, 1, 10, 0, 0, 2]);
        f.extend([0x04, 0xD2, 0x00, 0x35, 0, 8, 0, 0]);
        f
    }

    #[test]
    fn parses_ipv4() {
        let p = parse(&ipv4_udp(), true).unwrap();
        assert_eq!(p.proto, UDP);
        assert_eq!(p.src, ("10.0.0.1".parse().unwrap(), 1234));
        assert_eq!(p.dst, ("10.0.0.2".parse().unwrap(), 53));
        assert_eq!(parse(&ipv4_udp()[14..], false), Some(p));
    }

    #[test]
    fn parses_vlan() {
        let mut f = ipv4_udp();
        f.splice(12..12, [0x81, 0x00, 0x00, 0x05]);
        assert_eq!(parse(&f, true), parse(&ipv4_udp(), true));
    }

    #[test]
    fn skips_later_fragments() {
        let mut f = ipv4_udp();
        f[21] = 1;
        assert_eq!(parse(&f, true), None);
    }

    #[test]
    fn truncated_or_garbage_never_panics() {
        let f = ipv4_udp();
        for n in 0..f.len() {
            parse(&f[..n], true);
            parse(&f[..n], false);
        }
        for b in 0..=255u8 {
            parse(&[b; 128], true);
            parse(&[b; 128], false);
        }
    }
}
