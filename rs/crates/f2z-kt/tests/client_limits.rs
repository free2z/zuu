//! Each client's share of the rate limits, over a real socket.
//!
//! `src/ratelimit.rs` tests the counting. What only a running log can show is
//! that a configuration file reaches the limiter, that the listener hands it
//! the peer address, and that each of the limited endpoints asks it.

// An integration test is its own crate, so the workspace's denials of the
// panicking families do not reach it. A `.unwrap()` here is a failing test.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    clippy::indexing_slicing,
    clippy::arithmetic_side_effects
)]

use std::fmt::Write as _;
use std::net::SocketAddr;

use f2z_kt::config::Config;
use f2z_kt::server::{self, Server};
use f2z_kt::testing::temp_dir;
use tokio::io::{AsyncReadExt as _, AsyncWriteExt as _};
use tokio::net::TcpStream;

const LOAD_BALANCER: &str = "198.51.100.5";

/// A whole log, from a configuration file ending in `extra`.
async fn start(name: &str, extra: &str) -> Server {
    let dir = temp_dir(name);
    std::fs::create_dir_all(&dir).unwrap();
    let mut text = String::new();
    for (key, seed) in [("signing_key_file", "c1"), ("vrf_key_file", "c2")] {
        let path = dir.join(key);
        std::fs::write(&path, seed.repeat(32)).unwrap();
        writeln!(text, "{key} = {}", path.display()).unwrap();
    }
    writeln!(text, "data_dir = {}", dir.join("data").display()).unwrap();
    writeln!(text, "reset_authority_pk = {}", "03".repeat(32)).unwrap();
    writeln!(text, "{extra}").unwrap();
    let state = server::build(&Config::parse(&text).unwrap()).await.unwrap();
    Server::start(state, "127.0.0.1:0").await.unwrap()
}

/// Send a request once for each of these `X-Forwarded-For` values, all on one
/// connection as a load balancer does, and return the status codes.
async fn send(addr: SocketAddr, request: &str, forwarded_for: &[&str]) -> Vec<u16> {
    let mut stream = TcpStream::connect(addr).await.unwrap();
    let mut statuses = Vec::new();
    for value in forwarded_for {
        let one = format!(
            "{request} HTTP/1.1\r\nHost: localhost\r\nContent-Length: 1\r\n\
             X-Forwarded-For: {value}\r\n\r\n\0"
        );
        stream.write_all(one.as_bytes()).await.unwrap();
        let mut head = Vec::new();
        while !head.ends_with(b"\r\n\r\n") {
            head.push(stream.read_u8().await.unwrap());
        }
        let head = String::from_utf8(head).unwrap().to_ascii_lowercase();
        let length = head
            .lines()
            .find_map(|line| line.strip_prefix("content-length: "))
            .map_or(0, |value| value.parse().unwrap());
        stream.read_exact(&mut vec![0; length]).await.unwrap();
        statuses.push(head.split(' ').nth(1).unwrap().parse().unwrap());
    }
    statuses
}

/// The header of a request the load balancer forwarded for `client`.
fn via(client: &str) -> String {
    format!("{client},{LOAD_BALANCER}")
}

fn refused(statuses: &[u16]) -> usize {
    statuses.iter().filter(|status| **status == 429).count()
}

#[tokio::test]
async fn each_client_behind_a_listed_proxy_has_its_own_share_of_every_endpoint() {
    let server = start("client-limits", "trusted_proxies = 127.0.0.1").await;
    let (busy, other) = (via("203.0.113.10"), via("203.0.113.11"));
    let disguised = format!("192.0.2.77, {busy}");
    // Several header lines are one list.
    let repeated =
        format!("192.0.2.77\r\nX-Forwarded-For: 192.0.2.78, 192.0.2.79\r\nX-Forwarded-For: {busy}");
    // The burst of each, and room for what comes back while this runs.
    for (request, burst) in [
        ("GET /kt/v1/audit?from=0&to=1", 2),
        ("POST /kt/v1/submit", 8),
        ("POST /kt/v1/cosign", 16),
        ("POST /kt/v1/lookup", 64),
    ] {
        let statuses = send(server.addr(), request, &vec![&*busy; burst * 2]).await;
        assert_eq!(refused(&statuses[..burst]), 0, "{request}: {statuses:?}");
        assert!(refused(&statuses) > 0, "{request}: {statuses:?}");

        // Whatever that client writes in front, it is the same client.
        for same_client in [&*disguised, &*repeated] {
            let statuses = send(server.addr(), request, &vec![same_client; burst]).await;
            assert!(
                refused(&statuses) > 0,
                "{request} {same_client:?}: {statuses:?}"
            );
        }

        let statuses = send(server.addr(), request, &vec![&*other; burst]).await;
        assert_eq!(refused(&statuses), 0, "{request}: {statuses:?}");
    }
}

#[tokio::test]
async fn lookups_and_histories_are_one_share() {
    let server = start("client-limits-query", "trusted_proxies = 127.0.0.1").await;
    let client = via("203.0.113.10");
    let statuses = send(server.addr(), "POST /kt/v1/lookup", &vec![&*client; 64]).await;
    assert_eq!(refused(&statuses), 0, "{statuses:?}");
    // Far from the ceiling, which has 192 left.
    let statuses = send(server.addr(), "POST /kt/v1/history", &vec![&*client; 64]).await;
    assert!(refused(&statuses) > 0, "{statuses:?}");
}

#[tokio::test]
async fn clients_on_one_connection_are_told_apart() {
    let server = start("client-limits-shared", "trusted_proxies = 127.0.0.1").await;
    let (first, second) = (via("203.0.113.10"), via("203.0.113.11"));
    let mixed = [&*first, &*second].repeat(8);
    let statuses = send(server.addr(), "POST /kt/v1/submit", &mixed).await;
    assert_eq!(refused(&statuses), 0, "{statuses:?}");
}

#[tokio::test]
async fn a_peer_that_is_not_listed_is_one_client_whatever_its_header_says() {
    let server = start("client-limits-unlisted", "trusted_proxies = 192.0.2.0/24").await;
    let headers: Vec<_> = (1..=16)
        .map(|last| {
            format!(
                "192.0.2.77\r\nX-Forwarded-For: {}",
                via(&format!("203.0.113.{last}"))
            )
        })
        .collect();
    let headers: Vec<_> = headers.iter().map(String::as_str).collect();
    let statuses = send(server.addr(), "POST /kt/v1/submit", &headers).await;
    assert_eq!(refused(&statuses[..8]), 0, "{statuses:?}");
    assert!(refused(&statuses) > 0, "{statuses:?}");
}

#[tokio::test]
async fn without_the_setting_one_caller_may_use_the_whole_ceiling() {
    let server = start("client-limits-default", "").await;
    let client = via("203.0.113.10");
    let statuses = send(server.addr(), "POST /kt/v1/submit", &vec![&*client; 32]).await;
    assert_eq!(refused(&statuses), 0, "{statuses:?}");
}
