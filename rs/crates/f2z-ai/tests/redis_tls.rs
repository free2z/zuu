//! The shared Redis over TLS with a password, against a real server whose
//! certificate a private CA signed.
//!
//! `tests/redis-tls.sh` starts one and prints the two variables these tests
//! read. Without them the tests are skipped, and say so, unless
//! `F2Z_AI_REQUIRE_REDIS=1`; CI sets that.
#![allow(missing_docs, clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use f2z_ai::auth::store::{RedisStore, Store as _, StoreError};
use f2z_ai::config::Config;
use secrecy::SecretString;

/// Generous, so that only a refusal can fail a call here.
const TIMEOUT: Duration = Duration::from_secs(5);

struct Server {
    url: String,
    dir: std::path::PathBuf,
}

impl Server {
    fn from_env() -> Option<Self> {
        let var = |name: &str| std::env::var(name).ok();
        let (Some(url), Some(dir)) = (
            var("F2Z_AI_TEST_REDIS_TLS_URL"),
            var("F2Z_AI_TEST_REDIS_TLS_DIR"),
        ) else {
            assert!(
                var("F2Z_AI_REQUIRE_REDIS").as_deref() != Some("1"),
                "F2Z_AI_REQUIRE_REDIS=1 but there is no TLS Redis; run tests/redis-tls.sh"
            );
            eprintln!("SKIPPED: no TLS Redis; run tests/redis-tls.sh");
            return None;
        };
        Log::installed();
        Some(Self {
            url,
            dir: dir.into(),
        })
    }

    fn pem(&self, name: &str) -> String {
        std::fs::read_to_string(self.dir.join(name)).unwrap()
    }
}

/// What the stores log. One subscriber for the whole process, because the tests
/// run beside each other and `tracing` caches who listens per call site.
#[derive(Clone, Default)]
struct Log(Arc<Mutex<Vec<u8>>>);

impl Log {
    fn installed() -> &'static Self {
        static LOG: OnceLock<Log> = OnceLock::new();
        LOG.get_or_init(|| {
            let log = Self::default();
            tracing_subscriber::fmt()
                .with_writer(log.clone())
                .with_ansi(false)
                .init();
            log
        })
    }

    fn lines(&self) -> Vec<String> {
        let bytes = self.0.lock().unwrap().clone();
        let text = String::from_utf8(bytes).unwrap();
        text.lines().map(str::to_owned).collect()
    }
}

impl std::io::Write for Log {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.0.lock().unwrap().extend_from_slice(bytes);
        Ok(bytes.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

impl tracing_subscriber::fmt::MakeWriter<'_> for Log {
    type Writer = Self;

    fn make_writer(&self) -> Self {
        self.clone()
    }
}

/// One round trip on a new store.
async fn read(url: &str, ca: Option<&str>) -> Result<[Option<String>; 2], StoreError> {
    RedisStore::new(&SecretString::from(url.to_owned()), ca, TIMEOUT)
        .unwrap()
        .counters(["f2z-ai-tls:a", "f2z-ai-tls:b"])
        .await
}

const EMPTY: Result<[Option<String>; 2], StoreError> = Ok([None, None]);

#[tokio::test]
async fn a_server_signed_by_the_configured_ca_is_used() {
    let Some(server) = Server::from_env() else {
        return;
    };
    assert_eq!(read(&server.url, Some(&server.pem("ca.pem"))).await, EMPTY);
    // Several certificates, as a CA being replaced publishes them.
    let both = server.pem("other-ca.pem") + &server.pem("ca.pem");
    assert_eq!(read(&server.url, Some(&both)).await, EMPTY);
}

#[tokio::test]
async fn both_ways_to_configure_the_ca_reach_the_server() {
    let Some(server) = Server::from_env() else {
        return;
    };
    let path = server.dir.join("ca.pem").display().to_string();
    for (name, value) in [
        ("F2Z_AI_REDIS_TLS_CA", server.pem("ca.pem")),
        ("F2Z_AI_REDIS_TLS_CA_FILE", path),
    ] {
        let env = [
            ("F2Z_AI_REDIS_URL".to_owned(), server.url.clone()),
            (name.to_owned(), value),
        ];
        let auth = Config::load(None, env).unwrap().auth;
        let store = RedisStore::new(
            auth.redis_url.as_ref().unwrap(),
            auth.redis_tls_ca.as_deref(),
            TIMEOUT,
        )
        .unwrap();
        assert_eq!(store.counters(["f2z-ai-tls:a", "b"]).await, EMPTY, "{name}");
    }
}

#[tokio::test]
async fn a_server_the_configuration_does_not_vouch_for_is_refused() {
    let Some(server) = Server::from_env() else {
        return;
    };
    let ca = server.pem("ca.pem");
    let other = server.pem("other-ca.pem");
    let by_name = server.url.replace("@127.0.0.1:", "@localhost:");
    assert_ne!(by_name, server.url);
    // Only this test meets a certificate it refuses, so it can count the lines
    // that say so: each failure is the certificate, and not something else.
    let log = Log::installed();
    let refusals = |reason: &str| {
        log.lines()
            .iter()
            .filter(|line| line.contains("redis call failed") && line.contains(reason))
            .count()
    };
    for (url, ca, reason) in [
        (&server.url, Some(other.as_str()), "UnknownIssuer"),
        // Mozilla's roots did not sign it either.
        (&server.url, None, "UnknownIssuer"),
        // The right CA, by a name the certificate does not carry.
        (&by_name, Some(ca.as_str()), "not valid for name"),
    ] {
        let before = refusals(reason);
        assert_eq!(read(url, ca).await, Err(StoreError));
        assert_eq!(refusals(reason), before + 1, "{:#?}", log.lines());
    }
    let password = server.url.split([':', '@']).nth(2).unwrap();
    let password = password.strip_suffix("%2F").unwrap();
    assert!(log.lines().iter().all(|line| !line.contains(password)));
}

#[tokio::test]
async fn the_password_in_the_url_is_required_and_decoded() {
    let Some(server) = Server::from_env() else {
        return;
    };
    let ca = server.pem("ca.pem");
    let (_, address) = server.url.split_once('@').unwrap();
    assert!(server.url.contains("%2F@"), "the password needs decoding");
    for url in [
        format!("rediss://{address}"),
        format!("rediss://:wrong@{address}"),
        // The server speaks TLS only.
        server.url.replace("rediss://", "redis://"),
    ] {
        assert_eq!(read(&url, Some(&ca)).await, Err(StoreError));
    }
    // What the README tells an operator to look for.
    let refused = |line: &String| line.contains("kind=AuthenticationFailed");
    assert!(Log::installed().lines().iter().any(refused));
}

#[tokio::test]
async fn a_dropped_connection_is_made_again() {
    let Some(server) = Server::from_env() else {
        return;
    };
    let ca = server.pem("ca.pem");
    // A database of its own is how this store's connection is told from those
    // of the tests running beside it.
    let own = format!("{}/7", server.url.strip_suffix("/1").unwrap());
    let store = RedisStore::new(&SecretString::from(own), Some(&ca), TIMEOUT).unwrap();
    assert_eq!(store.counters(["a", "b"]).await, EMPTY);

    let mut admin = f2z_ai::auth::store::client(&SecretString::from(server.url.clone()), Some(&ca))
        .unwrap()
        .get_multiplexed_async_connection()
        .await
        .unwrap();
    let clients: String = redis::cmd("CLIENT")
        .arg("LIST")
        .query_async(&mut admin)
        .await
        .unwrap();
    let ids: Vec<&str> = clients
        .lines()
        .filter(|line| line.contains(" db=7 "))
        .filter_map(|line| line.strip_prefix("id=")?.split(' ').next())
        .collect();
    assert_eq!(ids.len(), 1, "{clients}");
    let dropped: i64 = redis::cmd("CLIENT")
        .arg(&["KILL", "ID", ids.first().unwrap()])
        .query_async(&mut admin)
        .await
        .unwrap();
    assert_eq!(dropped, 1);

    tokio::time::timeout(Duration::from_secs(20), async {
        while store.counters(["a", "b"]).await != EMPTY {
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
    })
    .await
    .expect("the store reconnects");
}
