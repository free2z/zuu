//! Which client address a server's per-source limits count.
//!
//! A service reached directly counts the TCP peer. A service behind a load
//! balancer sees the balancer as the peer of every connection, so it counts the
//! address the balancer reports instead, and only for peers an operator has
//! listed. [`TrustedProxies`] is that list. It is empty by default, and with an
//! empty list no header is ever read.
//!
//! # The header rule
//!
//! The rule is Google's external Application Load Balancer's, documented at
//! <https://docs.cloud.google.com/load-balancing/docs/https#x-forwarded-for_header>:
//! it appends `CLIENT_IP,LOAD_BALANCER_IP` to whatever `X-Forwarded-For` the
//! request arrived with, and does not verify what precedes those two. So the
//! client is the **second entry from the right**, and entries further left are
//! ignored.
//!
//! A request may carry several `X-Forwarded-For` lines, and they may arrive here
//! joined or separate, with the balancer's own two entries last. Both read the
//! same: the lines are one list, in the order they arrived, because field lines
//! with the same name mean the same as one line with their values joined by
//! commas (RFC 9110 §5.3).
//!
//! The Django API reads the same entry (`direct_gclb_client_ident` in
//! `py/free2z/dj/free2z/throttling.py`).
//!
//! A header from a trusted peer that is missing, or whose list does not end in
//! two IP addresses, yields the peer's own address.
//!
//! # IPv6 clients are counted by /64
//!
//! One subscriber is routinely assigned a whole /64 and privacy addressing
//! moves within it, so the /64 is the client. IPv4-mapped IPv6 addresses count
//! as the IPv4 address they carry.
//!
//! No I/O and no dependencies. Callers hand over header values as bytes, so
//! this links neither an HTTP library nor an async runtime.

#![cfg_attr(test, allow(clippy::unwrap_used))]

use std::fmt;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

/// The leading bits of an IPv6 address that name one client.
const IPV6_CLIENT_PREFIX: u32 = 64;

/// The widest network a list may name. No proxy fleet fills more than a /8, so
/// a shorter prefix is taken for a typing mistake.
const WIDEST_PREFIX: u32 = 8;

/// The networks whose `X-Forwarded-For` is believed.
///
/// For Google's external Application Load Balancer these are the "GFE proxy
/// ranges" at
/// <https://docs.cloud.google.com/load-balancing/docs/firewall-rules>.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct TrustedProxies(Vec<Network>);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Network {
    address: IpAddr,
    prefix: u32,
}

/// A configured entry that is not a usable network.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct InvalidNetwork(String);

impl fmt::Display for InvalidNetwork {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{:?} is not a proxy network; write an address or a CIDR such as \
             \"192.0.2.0/24\", with no host bits set and a prefix of at least {WIDEST_PREFIX}",
            self.0
        )
    }
}

impl std::error::Error for InvalidNetwork {}

impl TrustedProxies {
    /// Parse CIDR networks. A bare address is a network of one.
    ///
    /// # Errors
    ///
    /// [`InvalidNetwork`], naming the first entry that is not an address or
    /// CIDR, has host bits set, is wider than a /8, or is an IPv4-mapped IPv6
    /// network (write the IPv4 one).
    pub fn parse<I>(networks: I) -> Result<Self, InvalidNetwork>
    where
        I: IntoIterator,
        I::Item: AsRef<str>,
    {
        networks
            .into_iter()
            .map(|text| {
                let text = text.as_ref();
                Network::parse(text).ok_or_else(|| InvalidNetwork(text.to_owned()))
            })
            .collect::<Result<_, _>>()
            .map(Self)
    }

    /// Whether the list names no network, so that no header is ever read.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// Whether `peer` is in one of the networks.
    #[must_use]
    pub fn contains(&self, peer: IpAddr) -> bool {
        let peer = peer.to_canonical();
        self.0.iter().any(|network| network.contains(peer))
    }

    /// The address to count for a request that arrived from `peer`.
    ///
    /// `forwarded_for` is the value of **every** `X-Forwarded-For` line of the
    /// request, in the order they arrived. It is not consulted unless `peer` is
    /// trusted.
    pub fn client<'a, I>(&self, peer: IpAddr, forwarded_for: I) -> IpAddr
    where
        I: IntoIterator<Item = &'a [u8]>,
    {
        if self.contains(peer) {
            appended_client(forwarded_for).map_or_else(|| peer.to_canonical(), per_client)
        } else {
            per_client(peer)
        }
    }
}

impl Network {
    fn parse(text: &str) -> Option<Self> {
        let (address, prefix) = match text.split_once('/') {
            Some((address, prefix)) => (address, Some(prefix)),
            None => (text, None),
        };
        let address: IpAddr = address.parse().ok()?;
        let width = if address.is_ipv4() { 32 } else { 128 };
        let prefix = match prefix {
            Some(digits) => digits.parse().ok()?,
            None => width,
        };
        let usable = (WIDEST_PREFIX..=width).contains(&prefix)
            && address.to_canonical() == address
            && network_address(address, prefix) == address;
        usable.then_some(Self { address, prefix })
    }

    fn contains(self, peer: IpAddr) -> bool {
        self.address.is_ipv4() == peer.is_ipv4()
            && network_address(peer, self.prefix) == self.address
    }
}

/// The client the load balancer appended, or `None` if the lines, read as one
/// list, are not the documented shape.
fn appended_client<'a>(forwarded_for: impl IntoIterator<Item = &'a [u8]>) -> Option<IpAddr> {
    let entries = forwarded_for
        .into_iter()
        .flat_map(|line| line.split(|byte| *byte == b','));
    let (client, load_balancer) =
        entries.fold((None, None), |(_, last), entry| (last, Some(entry)));
    address(load_balancer?)?;
    address(client?)
}

fn address(entry: &[u8]) -> Option<IpAddr> {
    std::str::from_utf8(entry.trim_ascii()).ok()?.parse().ok()
}

fn per_client(address: IpAddr) -> IpAddr {
    let address = address.to_canonical();
    if address.is_ipv6() {
        network_address(address, IPV6_CLIENT_PREFIX)
    } else {
        address
    }
}

/// `address` with every bit after the first `prefix` cleared.
fn network_address(address: IpAddr, prefix: u32) -> IpAddr {
    match address {
        IpAddr::V4(v4) => {
            let host = u32::MAX.checked_shr(prefix).unwrap_or(0);
            Ipv4Addr::from_bits(v4.to_bits() & !host).into()
        }
        IpAddr::V6(v6) => {
            let host = u128::MAX.checked_shr(prefix).unwrap_or(0);
            Ipv6Addr::from_bits(v6.to_bits() & !host).into()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Google's documented GFE proxy ranges.
    const GFE: [&str; 3] = ["35.191.0.0/16", "130.211.0.0/22", "2600:2d00:1:1::/64"];
    const GFE_PEER: &str = "35.191.10.20";
    const LOAD_BALANCER: &str = "198.51.100.5";

    fn ip(text: &str) -> IpAddr {
        text.parse().unwrap()
    }

    fn client(trusted: &[&str], peer: &str, lines: &[&str]) -> IpAddr {
        TrustedProxies::parse(trusted)
            .unwrap()
            .client(ip(peer), lines.iter().map(|line| line.as_bytes()))
    }

    /// A request from the load balancer whose header is `line`.
    fn via_gfe(line: &str) -> IpAddr {
        client(&GFE, GFE_PEER, &[line])
    }

    #[test]
    fn a_trusted_peer_names_the_client_it_appended() {
        assert_eq!(
            via_gfe(&format!("203.0.113.10,{LOAD_BALANCER}")),
            ip("203.0.113.10")
        );
        // Google's own example separates with a bare comma; optional space is
        // legal in any HTTP list.
        assert_eq!(
            via_gfe(&format!(" 203.0.113.10 ,\t{LOAD_BALANCER} ")),
            ip("203.0.113.10")
        );
    }

    #[test]
    fn entries_further_left_are_ignored() {
        for prefix in [
            "192.0.2.50",
            "192.0.2.50, 192.0.2.51",
            "not an address",
            "",
            ",,,",
            "\"quoted, text\"",
            &["10.0.0.1"; 64].join(","),
        ] {
            assert_eq!(
                via_gfe(&format!("{prefix},203.0.113.10,{LOAD_BALANCER}")),
                ip("203.0.113.10"),
                "{prefix:?}"
            );
        }
    }

    #[test]
    fn entries_further_left_need_not_be_text() {
        let trusted = TrustedProxies::parse(GFE).unwrap();
        let mut line = vec![0xff, 0x00, b','];
        line.extend_from_slice(b"203.0.113.10,198.51.100.5");
        assert_eq!(
            trusted.client(ip(GFE_PEER), [line.as_slice()]),
            ip("203.0.113.10")
        );
    }

    #[test]
    fn an_untrusted_peer_is_its_own_client_whatever_the_header_says() {
        let line = format!("203.0.113.10,{LOAD_BALANCER}");
        // Outside the list, just outside its edges, and an in-cluster peer.
        for peer in [
            "192.0.2.1",
            "35.190.255.255",
            "35.192.0.0",
            "130.211.4.0",
            "10.8.2.30",
        ] {
            assert_eq!(client(&GFE, peer, &[&line]), ip(peer), "{peer}");
        }
    }

    #[test]
    fn an_empty_list_trusts_nobody() {
        let trusted = TrustedProxies::default();
        assert!(trusted.is_empty());
        assert!(!TrustedProxies::parse(GFE).unwrap().is_empty());
        assert!(!trusted.contains(ip(GFE_PEER)));
        assert!(!trusted.contains(ip("127.0.0.1")));
        assert_eq!(
            client(&[], GFE_PEER, &[&format!("203.0.113.10,{LOAD_BALANCER}")]),
            ip(GFE_PEER)
        );
    }

    #[test]
    fn a_header_that_is_not_the_documented_shape_yields_the_peer() {
        for line in [
            "",
            ",",
            "203.0.113.10",
            "203.0.113.10,",
            ",198.51.100.5",
            "203.0.113.10,,198.51.100.5",
            "not-an-ip,198.51.100.5",
            "203.0.113.10,not-an-ip",
            "203.0.113.10:443,198.51.100.5",
            "[2001:db8::1],198.51.100.5",
            "203.0.113.010,198.51.100.5",
            "203.0.113.10;198.51.100.5",
            "192.0.2.1,unknown,198.51.100.5",
        ] {
            assert_eq!(via_gfe(line), ip(GFE_PEER), "{line:?}");
        }
        // Not UTF-8 where the client address belongs.
        let trusted = TrustedProxies::parse(GFE).unwrap();
        assert_eq!(
            trusted.client(ip(GFE_PEER), [b"\xff,198.51.100.5".as_slice()]),
            ip(GFE_PEER)
        );
    }

    #[test]
    fn a_missing_header_yields_the_peer() {
        assert_eq!(client(&GFE, GFE_PEER, &[]), ip(GFE_PEER));
    }

    /// The balancer's two entries end the last line, however many lines there
    /// are and whatever the others hold.
    #[test]
    fn repeated_lines_are_one_list() {
        let appended = format!("203.0.113.10,{LOAD_BALANCER}");
        let after_an_entry = format!("192.0.2.51,{appended}");
        for lines in [
            &["192.0.2.50", &appended][..],
            &["192.0.2.50", &after_an_entry],
            &["192.0.2.50", "192.0.2.51", &appended],
            &["192.0.2.50", "192.0.2.51", &after_an_entry],
            &["192.0.2.50, 192.0.2.51", &appended],
            &["192.0.2.50", "192.0.2.51, 192.0.2.52", &after_an_entry],
            &[&appended, &appended],
            &["", &appended],
            &["192.0.2.50", "", ",,", &appended],
            &["not an address", "\"quoted, text\"", &appended],
            &["2001:db8::1", "[2001:db8::2]:443", &appended],
        ] {
            assert_eq!(
                client(&GFE, GFE_PEER, lines),
                ip("203.0.113.10"),
                "{lines:?}"
            );
        }
        // The two entries may themselves be on lines of their own.
        assert_eq!(
            client(
                &GFE,
                GFE_PEER,
                &["192.0.2.50", "203.0.113.10", LOAD_BALANCER]
            ),
            ip("203.0.113.10")
        );
    }

    #[test]
    fn repeated_lines_need_not_be_text() {
        let trusted = TrustedProxies::parse(GFE).unwrap();
        assert_eq!(
            trusted.client(
                ip(GFE_PEER),
                [
                    b"\xff\x00".as_slice(),
                    b"\xfe,203.0.113.10,198.51.100.5".as_slice()
                ]
            ),
            ip("203.0.113.10")
        );
    }

    #[test]
    fn repeated_lines_that_do_not_end_in_two_addresses_yield_the_peer() {
        let appended = format!("203.0.113.10,{LOAD_BALANCER}");
        for lines in [
            &["", ""][..],
            &["192.0.2.50", ""],
            &[&appended, ""],
            &[&appended, "not an address"],
            &["192.0.2.50", "not an address,198.51.100.5"],
            &["not an address", LOAD_BALANCER],
            &[&appended, "", LOAD_BALANCER],
        ] {
            assert_eq!(client(&GFE, GFE_PEER, lines), ip(GFE_PEER), "{lines:?}");
        }
    }

    #[test]
    fn repeated_lines_name_an_ipv6_client_by_its_slash_64() {
        let appended = format!("2001:db8:1:2::9,{LOAD_BALANCER}");
        assert_eq!(
            client(&GFE, GFE_PEER, &["2001:db8:ffff::1", &appended]),
            ip("2001:db8:1:2::")
        );
        // And through an IPv6 proxy.
        assert_eq!(
            client(&GFE, "2600:2d00:1:1::7", &["192.0.2.50", &appended]),
            ip("2001:db8:1:2::")
        );
    }

    #[test]
    fn an_untrusted_peer_is_its_own_client_however_many_lines_it_sends() {
        let appended = format!("203.0.113.10,{LOAD_BALANCER}");
        for peer in ["192.0.2.1", "10.8.2.30", "35.192.0.0"] {
            for lines in [
                &["192.0.2.50", &appended][..],
                &["192.0.2.50", "192.0.2.51", &appended],
            ] {
                assert_eq!(client(&GFE, peer, lines), ip(peer), "{peer} {lines:?}");
            }
        }
    }

    #[test]
    fn ipv6_clients_are_counted_by_their_slash_64() {
        let first = via_gfe(&format!("2001:db8:1:2::1,{LOAD_BALANCER}"));
        let rotated = via_gfe(&format!("2001:db8:1:2:ffff:ffff:ffff:ffff,{LOAD_BALANCER}"));
        let neighbour = via_gfe(&format!("2001:db8:1:3::1,{LOAD_BALANCER}"));
        assert_eq!(first, ip("2001:db8:1:2::"));
        assert_eq!(first, rotated);
        assert_ne!(first, neighbour);
        // And the same for a client that connects directly.
        assert_eq!(client(&[], "2001:db8:1:2::9", &[]), first);
    }

    #[test]
    fn an_ipv4_mapped_address_is_the_ipv4_address() {
        assert_eq!(
            via_gfe(&format!("::ffff:203.0.113.10,{LOAD_BALANCER}")),
            ip("203.0.113.10")
        );
        // How an IPv4 peer appears on a dual-stack listener.
        assert_eq!(
            client(
                &GFE,
                "::ffff:35.191.10.20",
                &[&format!("203.0.113.10,{LOAD_BALANCER}")]
            ),
            ip("203.0.113.10")
        );
        assert_eq!(client(&[], "::ffff:192.0.2.1", &[]), ip("192.0.2.1"));
        assert_eq!(client(&GFE, "::ffff:35.191.10.20", &[]), ip(GFE_PEER));
    }

    #[test]
    fn a_trusted_ipv6_proxy_without_a_usable_header_is_one_address_not_a_slash_64() {
        assert_eq!(
            client(&GFE, "2600:2d00:1:1::7", &["nonsense"]),
            ip("2600:2d00:1:1::7")
        );
    }

    #[test]
    fn networks_match_exactly_their_own_addresses() {
        let trusted = TrustedProxies::parse(GFE).unwrap();
        for inside in [
            "35.191.0.0",
            "35.191.255.255",
            "130.211.0.0",
            "130.211.3.255",
            "2600:2d00:1:1::",
            "2600:2d00:1:1:ffff:ffff:ffff:ffff",
        ] {
            assert!(trusted.contains(ip(inside)), "{inside}");
        }
        for outside in [
            "35.190.255.255",
            "35.192.0.0",
            "130.211.4.0",
            "2600:2d00:1:2::",
            "2600:2d00:1::ffff",
        ] {
            assert!(!trusted.contains(ip(outside)), "{outside}");
        }
        let one = TrustedProxies::parse(["192.0.2.7", "2001:db8::7"]).unwrap();
        assert!(one.contains(ip("192.0.2.7")) && one.contains(ip("2001:db8::7")));
        assert!(!one.contains(ip("192.0.2.6")) && !one.contains(ip("2001:db8::6")));
    }

    #[test]
    fn an_unusable_network_is_an_error_that_names_it() {
        for text in [
            "",
            " ",
            "google",
            "35.191.0.0/",
            "35.191.0.0/33",
            "2600:2d00:1:1::/129",
            "35.191.0.0/-1",
            "35.191.0.1/16",
            "2600:2d00:1:1::1/64",
            "0.0.0.0/0",
            "0.0.0.0/1",
            "128.0.0.0/7",
            "::/0",
            "2000::/3",
            "::ffff:35.191.0.0/112",
            "35.191.0.0/16,130.211.0.0/22",
        ] {
            let error = TrustedProxies::parse([text]).unwrap_err();
            assert!(error.to_string().contains(&format!("{text:?}")), "{error}");
        }
    }
}
