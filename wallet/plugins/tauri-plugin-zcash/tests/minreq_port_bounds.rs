//! The parameter downloader's HTTP client must reject a URL port it cannot
//! connect to, not reduce it modulo 65536.
//!
//! minreq 3.0.0 parses an explicit port as a `u32` and casts it to `u16` when
//! it opens the socket, so `http://host:65616/` connects to `host:80`. A URL
//! that names one port and reaches another is a destination mismatch for any
//! caller that checks the declared port, and a redirect can supply such a URL
//! without the caller ever writing it. `Cargo.toml`'s `[patch.crates-io]`
//! selects the registered minreq source that refuses those ports; this test
//! fails if the shipping graph ever resolves a minreq that truncates again.

use std::io::ErrorKind;
use std::net::TcpListener;

#[test]
fn an_out_of_range_url_port_is_rejected_not_truncated() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    listener.set_nonblocking(true).unwrap();
    let port = listener.local_addr().unwrap().port();
    // The same port plus 2^16: a truncating client lands on `listener`.
    let wrapped = u32::from(port) + 65_536;

    let result = minreq::get(format!("http://127.0.0.1:{wrapped}/"))
        .with_timeout(2)
        .send();

    match result {
        Err(minreq::Error::IoError(error)) => assert_eq!(error.kind(), ErrorKind::InvalidInput),
        other => panic!("port {wrapped} was not rejected as invalid input: {other:?}"),
    }
    // `send` connects before it returns, so a truncated connect would already
    // be waiting in the accept queue.
    assert_eq!(
        listener.accept().map(|_| ()).map_err(|error| error.kind()),
        Err(ErrorKind::WouldBlock),
        "port {wrapped} reached the listener on port {port}"
    );
}

#[test]
fn the_highest_valid_port_still_parses() {
    // 65535 is in range, so it must get as far as a connect attempt: whatever
    // happens on the wire, it is not refused as an invalid port.
    let result = minreq::get("http://127.0.0.1:65535/")
        .with_timeout(1)
        .send();
    if let Err(minreq::Error::IoError(error)) = &result {
        assert_ne!(error.kind(), ErrorKind::InvalidInput, "{error}");
    }
}

/// Port 65536 and port 0 are not TCP ports we will dial. The downloader checks
/// the URL before it builds a minreq request, so neither reaches a socket.
#[test]
fn port_65536_and_port_0_do_not_connect() {
    for port in ["65536", "0"] {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let url = format!("http://127.0.0.1:{port}/");

        let result = zcash_proofs::download_http_request(&url)
            .and_then(|request| request.with_timeout(2).send());

        match result {
            Err(minreq::Error::IoError(error)) => {
                assert_eq!(error.kind(), ErrorKind::InvalidInput);
                assert!(
                    error.to_string().contains("invalid URL port"),
                    "port {port} was not rejected before connect: {error}"
                );
            }
            other => panic!("port {port} was not rejected before connect: {other:?}"),
        }
        assert_eq!(
            listener.accept().map(|_| ()).map_err(|error| error.kind()),
            Err(ErrorKind::WouldBlock),
            "port {port} reached a listener"
        );
    }
}
