//! The timeout contract `HttpTransport` relies on from `ureq`.
//!
//! `HttpTransport` hands `ureq` one total budget (`timeout_global`) and
//! promises its caller nothing longer. That promise is only as good as ureq's
//! accounting, and before 3.6 two paths renewed the budget instead of spending
//! it:
//!
//!   * a TCP connect to a host with several addresses gave each attempt a share
//!     of the *original* budget and never looked at the clock after a refused
//!     address, so attempts that each fit their share could add up to more
//!     than the whole; and
//!   * an HTTP `CONNECT` proxy's response was read with the full budget on
//!     every read, so a proxy dribbling its reply a fragment at a time could
//!     hold a request open for as long as it kept dribbling.
//!
//! Both tests below fail against ureq 3.4 and pass against 3.6. They pin the
//! behaviour, not the version, so a future downgrade or a regression upstream
//! goes red here rather than in a caller that hung.
#![cfg(feature = "http")]
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    clippy::indexing_slicing,
    clippy::arithmetic_side_effects
)]

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::thread;
use std::time::{Duration, Instant};

use ureq::unversioned::resolver::{DefaultResolver, Resolver};
use ureq::unversioned::transport::time::{Duration as UreqDuration, Instant as UreqInstant};
use ureq::unversioned::transport::{
    ConnectionDetails, Connector, NextTimeout, TcpConnector, Transport,
};
use ureq::{Error, Timeout};

/// A loopback port nothing listens on, so a connect is refused at once.
fn refused_port() -> u16 {
    let listener = TcpListener::bind("127.0.0.1:0").expect("bind loopback");
    let port = listener.local_addr().expect("local addr").port();
    drop(listener);
    port
}

/// Every address is refused immediately, but the injected clock says each
/// look at it costs 60 ms of a 100 ms budget. Before 3.6, a refusal never
/// consulted the clock, so all four addresses were tried and the connect
/// reported `ConnectionRefused` however much time had gone. Now the remaining
/// budget is checked around every attempt and the connect stops with the
/// caller's own timeout.
#[test]
fn tcp_address_attempts_spend_one_deadline() {
    let resolver = DefaultResolver::default();
    let mut addrs = resolver.empty();
    for _ in 0..4 {
        addrs.push(SocketAddr::from(([127, 0, 0, 1], refused_port())));
    }

    let start = Instant::now();
    let clock_reads = Arc::new(AtomicU64::new(0));
    let clock = Arc::clone(&clock_reads);
    let config = ureq::Agent::config_builder().build();
    let uri: ureq::http::Uri = "http://deadline.test/".parse().expect("uri");
    let details = ConnectionDetails {
        uri: &uri,
        addrs,
        config: &config,
        request_level: false,
        resolver: &resolver,
        now: UreqInstant::Exact(start),
        timeout: NextTimeout {
            after: UreqDuration::from_millis(100),
            reason: Timeout::Global,
            ..NextTimeout::default()
        },
        current_time: Arc::new(move || {
            let reads = clock.fetch_add(1, Ordering::SeqCst);
            UreqInstant::Exact(start + Duration::from_millis(60 * reads))
        }),
        run_connector: Arc::new(
            |_: &ConnectionDetails| -> Result<Box<dyn Transport>, Error> {
                unreachable!("a direct TCP connect never runs the connector chain")
            },
        ),
        register_shutdown: Arc::new(|_| Ok(())),
    };

    let result = Connector::<()>::connect(&TcpConnector::default(), &details, None);

    assert!(
        matches!(result, Err(Error::Timeout(Timeout::Global))),
        "expected the caller's global timeout once the budget was spent, got {:?}",
        result.err()
    );
    assert!(
        clock_reads.load(Ordering::SeqCst) > 0,
        "the connect never consulted the clock"
    );
}

/// A real loopback proxy that answers `CONNECT` one fragment every 100 ms.
/// The whole reply takes 500 ms; the request's budget is 150 ms. Before 3.6
/// each read got a fresh 150 ms and the request ran past 500 ms. Now the reads
/// share what is left of the one budget, so the request fails near 150 ms.
/// The 350 ms ceiling leaves room for a slow CI runner while staying well
/// under the renewed-budget behaviour.
#[test]
fn connect_proxy_response_reads_spend_one_deadline() {
    let listener = TcpListener::bind("127.0.0.1:0").expect("bind loopback");
    let proxy = listener.local_addr().expect("local addr");
    let server = thread::spawn(move || {
        let (mut stream, _) = listener.accept().expect("accept");
        stream
            .set_read_timeout(Some(Duration::from_secs(2)))
            .expect("read timeout");
        let mut request = Vec::new();
        while !request.ends_with(b"\r\n\r\n") {
            let mut byte = [0];
            stream.read_exact(&mut byte).expect("read request");
            request.push(byte[0]);
            assert!(request.len() < 8192, "unterminated CONNECT request");
        }
        assert!(request.starts_with(b"CONNECT deadline.test:80 HTTP/1.1\r\n"));
        for fragment in [
            &b"HTTP/1.1 200"[..],
            b" Connection",
            b" established\r\n",
            b"X-Slow: 1",
            b"\r\n\r\n",
        ] {
            thread::sleep(Duration::from_millis(100));
            if stream.write_all(fragment).is_err() {
                break;
            }
        }
    });

    let agent = ureq::Agent::config_builder()
        .proxy(Some(
            ureq::Proxy::new(&format!("http://{proxy}")).expect("proxy"),
        ))
        .timeout_global(Some(Duration::from_millis(150)))
        .build()
        .new_agent();
    let start = Instant::now();
    let result = agent.get("http://deadline.test/").call();
    let elapsed = start.elapsed();
    server.join().expect("proxy thread");

    assert!(result.is_err(), "a 500 ms proxy reply fit a 150 ms budget");
    assert!(
        elapsed < Duration::from_millis(350),
        "CONNECT response reads renewed the deadline: {elapsed:?} for a 150 ms budget"
    );
}
