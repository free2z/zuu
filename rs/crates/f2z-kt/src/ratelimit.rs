//! Per-endpoint-class rate limiting.
//!
//! `KT.md` §9.3 makes one specific demand and this module exists to meet it:
//! *"`/kt/v1/audit` can return megabytes. It MUST be rate-limited separately
//! from every other endpoint."* Separately, because a shared bucket lets one
//! auditor pulling a 3.9 MB proof starve every lookup on the log.
//!
//! # Two layers
//!
//! The bucket per class is the **ceiling** on the whole log's work. It is what
//! protects the log's availability and its signing key from a flood, and it
//! applies to every request.
//!
//! Beneath it, a log that knows its load balancer
//! ([`RateLimiter::per_client`]) also gives each client address a
//! [share](Class::share) of every class, so that one client is refused while
//! there is still allowance for the others. A request refused by its client's
//! share does not spend anything from the ceiling.
//!
//! Which address that is, is `f2z_client_addr`'s decision, the same one the
//! relay and the AI gateway use: the client the load balancer reports, believed
//! from the configured proxy networks and from nobody else. TLS is terminated
//! ahead of this process, so without that list every request has the
//! terminator's address and there is nothing to share between. Then only the
//! ceiling applies.
//!
//! # The address is counted and not stored
//!
//! As in the relay: a client is a keyed hash of its address, under a key this
//! process draws at start and never shows. Once its share is whole again the
//! next request the log answers drops it.

use std::collections::HashMap;
use std::collections::hash_map::RandomState;
use std::hash::BuildHasher as _;
use std::net::{IpAddr, Ipv4Addr};
use std::sync::Mutex;

use f2z_client_addr::TrustedProxies;

/// The endpoint classes that get their own bucket.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
#[non_exhaustive]
pub enum Class {
    /// `/kt/v1/audit` — megabytes per response (`KT.md` §10). Its own bucket
    /// is §9.3's explicit requirement.
    Audit,
    /// `/kt/v1/lookup` and `/kt/v1/history`.
    Query,
    /// `/kt/v1/submit`. Cheap in bytes and expensive in signatures: every
    /// accepted submission costs an `fsync` and a receipt signature, and on a
    /// `kms`-backed log a process spawn.
    Submit,
    /// `/kt/v1/cosign`.
    Cosign,
}

impl Class {
    /// Every class, so a caller cannot configure a limiter that silently omits
    /// one.
    pub const ALL: [Self; 4] = [Self::Audit, Self::Query, Self::Submit, Self::Cosign];

    const fn index(self) -> usize {
        match self {
            Self::Audit => 0,
            Self::Query => 1,
            Self::Submit => 2,
            Self::Cosign => 3,
        }
    }

    /// What one client may spend of this class.
    ///
    /// At most a quarter of the ceiling's burst and an eighth of its rate, so
    /// that no one client is most of the log's work. Like the ceiling these are
    /// a starting point for measurement. An honest witness sends one audit and
    /// one cosignature per epoch; a wallet resolves the handles of the
    /// conversations it opens.
    #[must_use]
    pub const fn share(self) -> Share {
        match self {
            Self::Audit => Share {
                burst: 2,
                every_ms: 8_000,
            },
            Self::Query => Share {
                burst: 64,
                every_ms: 125,
            },
            Self::Submit => Share {
                burst: 8,
                every_ms: 2_000,
            },
            Self::Cosign => Share {
                burst: 16,
                every_ms: 1_000,
            },
        }
    }
}

/// One client's part of a [`Class`].
#[derive(Clone, Copy, Debug)]
pub struct Share {
    /// The most requests a client can spend at once.
    pub burst: u32,
    /// How long one spent request takes to come back.
    pub every_ms: u32,
}

/// Who a request is counted against. Made by [`RateLimiter::client`].
///
/// `None` when this limiter does not tell clients apart.
#[derive(Clone, Copy, PartialEq, Eq)]
pub struct Client(Option<u64>);

// It stands for an address for as long as the process runs, so a log line
// carrying one could be matched with another.
impl core::fmt::Debug for Client {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.write_str("Client(<redacted>)")
    }
}

/// One bucket's shape.
#[derive(Clone, Copy, Debug)]
pub struct Bucket {
    /// The most requests that can be spent at once.
    pub burst: u32,
    /// How many tokens are added per second.
    pub per_second: u32,
}

#[derive(Debug)]
struct Live {
    burst: u32,
    per_second: u32,
    tokens: u32,
    last_ms: u64,
}

impl Live {
    fn take(&mut self, now_ms: u64) -> bool {
        let elapsed_ms = now_ms.saturating_sub(self.last_ms);
        if self.last_ms == 0 || elapsed_ms >= 1_000 {
            let seconds = elapsed_ms / 1_000;
            let refill = u64::from(self.per_second).saturating_mul(seconds);
            let refill = u32::try_from(refill).unwrap_or(u32::MAX);
            self.tokens = self.tokens.saturating_add(refill).min(self.burst);
            self.last_ms = now_ms;
        }
        if self.tokens == 0 {
            return false;
        }
        self.tokens = self.tokens.saturating_sub(1);
        true
    }
}

/// The shares clients have spent from.
#[derive(Default)]
struct Shares {
    /// When each share is whole again. One that is whole has no entry.
    whole_at_ms: HashMap<(Class, u64), u64>,
    swept_at_s: u64,
}

impl Shares {
    /// Forget the clients whose shares are whole, at most once a second.
    ///
    /// Only a request that also passed the ceiling adds an entry, and an entry
    /// lasts no longer than a share takes to fill, so the ceiling bounds the
    /// table however many addresses there are.
    fn sweep(&mut self, now_ms: u64) {
        let now_s = now_ms / 1_000;
        if self.swept_at_s != now_s {
            self.swept_at_s = now_s;
            self.whole_at_ms.retain(|_, whole_at| *whole_at > now_ms);
        }
    }
}

/// A token bucket per [`Class`], and optionally each client's share of it.
pub struct RateLimiter {
    state: Mutex<([Live; 4], Shares)>,
    /// Empty: clients are not told apart.
    proxies: TrustedProxies,
    /// Keyed at random, and the key is not reachable from outside.
    hasher: RandomState,
}

impl core::fmt::Debug for RateLimiter {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_struct("RateLimiter")
            .field("proxies", &self.proxies)
            .finish_non_exhaustive()
    }
}

impl RateLimiter {
    /// Build a limiter. The defaults are deliberately conservative and are a
    /// starting point for measurement, not a measured answer — `KT.md` §12
    /// leaves the operating numbers open and this is one of them.
    #[must_use]
    pub fn new(audit: Bucket, query: Bucket, submit: Bucket, cosign: Bucket) -> Self {
        let live = |bucket: Bucket| Live {
            burst: bucket.burst,
            per_second: bucket.per_second,
            tokens: bucket.burst,
            last_ms: 0,
        };
        Self {
            state: Mutex::new((
                [live(audit), live(query), live(submit), live(cosign)],
                Shares::default(),
            )),
            proxies: TrustedProxies::default(),
            hasher: RandomState::new(),
        }
    }

    /// Also give each client its [share](Class::share), as the proxies in this
    /// list report it. An empty list changes nothing.
    #[must_use]
    pub fn per_client(mut self, proxies: TrustedProxies) -> Self {
        self.proxies = proxies;
        self
    }

    /// Who to count a request against, from the address it arrived from and
    /// the value of each of its `X-Forwarded-For` lines.
    ///
    /// Requests without a peer address share one client between them.
    pub fn client<'a>(
        &self,
        peer: Option<IpAddr>,
        forwarded_for: impl IntoIterator<Item = &'a [u8]>,
    ) -> Client {
        if self.proxies.is_empty() {
            return Client(None);
        }
        let peer = peer.unwrap_or(IpAddr::V4(Ipv4Addr::UNSPECIFIED));
        let address = self.proxies.client(peer, forwarded_for);
        Client(Some(self.hasher.hash_one(address)))
    }

    /// The shipped defaults.
    #[must_use]
    pub fn defaults() -> Self {
        Self::new(
            // An audit range is the expensive one: a handful an hour is what an
            // honest witness needs at a 600 s cadence.
            Bucket {
                burst: 8,
                per_second: 1,
            },
            Bucket {
                burst: 256,
                per_second: 64,
            },
            Bucket {
                burst: 32,
                per_second: 4,
            },
            Bucket {
                burst: 64,
                per_second: 8,
            },
        )
    }

    /// Spend one request of `client`'s share and of the ceiling, or refuse and
    /// spend neither.
    ///
    /// `now_ms` is passed in rather than read so that a test can stand at an
    /// instant, and so that this module has no clock of its own.
    ///
    /// A poisoned lock refuses rather than panicking: the workspace denies
    /// `unwrap`/`panic` on the unauthenticated path for exactly this reason,
    /// and failing closed on a limiter is the safe direction.
    #[must_use]
    pub fn allow(&self, class: Class, client: Client, now_ms: u64) -> bool {
        let Ok(mut state) = self.state.lock() else {
            return false;
        };
        let (ceilings, shares) = &mut *state;
        let Some(ceiling) = ceilings.get_mut(class.index()) else {
            return false;
        };
        let Some(client) = client.0 else {
            return ceiling.take(now_ms);
        };

        let share = class.share();
        let every_ms = u64::from(share.every_ms);
        // An empty share is whole again this long from now.
        let empty_until = now_ms.saturating_add(every_ms.saturating_mul(share.burst.into()));
        let mut whole_at = now_ms;
        if let Some(stored) = shares.whole_at_ms.get_mut(&(class, client)) {
            // Later than that only if the clock was set back since.
            *stored = (*stored).min(empty_until);
            whole_at = whole_at.max(*stored);
        }
        let whole_at = whole_at.saturating_add(every_ms);
        if whole_at > empty_until || !ceiling.take(now_ms) {
            return false;
        }
        shares.sweep(now_ms);
        shares.whole_at_ms.insert((class, client), whole_at);
        true
    }
}

impl Default for RateLimiter {
    fn default() -> Self {
        Self::defaults()
    }
}

#[cfg(test)]
mod tests {
    use std::net::IpAddr;

    use f2z_client_addr::TrustedProxies;

    use super::{Bucket, Class, Client, RateLimiter};

    const PROXY: &str = "35.191.10.20";
    const LOAD_BALANCER: &str = "198.51.100.5";

    const fn bucket(burst: u32, per_second: u32) -> Bucket {
        Bucket { burst, per_second }
    }

    /// The shipped ceilings, for a log that knows its load balancer.
    fn behind_a_proxy() -> RateLimiter {
        RateLimiter::defaults()
            .per_client(TrustedProxies::parse(["35.191.0.0/16", "2600:2d00:1:1::/64"]).unwrap())
    }

    fn from(limiter: &RateLimiter, peer: &str, forwarded_for: &[&str]) -> Client {
        limiter.client(
            Some(peer.parse().unwrap()),
            forwarded_for.iter().map(|line| line.as_bytes()),
        )
    }

    /// A request the proxy forwarded for `client`.
    fn via(limiter: &RateLimiter, client: impl std::fmt::Display) -> Client {
        from(limiter, PROXY, &[&format!("{client},{LOAD_BALANCER}")])
    }

    /// How many requests in a row are allowed, up to 1,000.
    fn spend(limiter: &RateLimiter, class: Class, client: Client, now_ms: u64) -> usize {
        (0..1_000)
            .take_while(|_| limiter.allow(class, client, now_ms))
            .count()
    }

    #[test]
    fn a_burst_is_spent_then_refused_then_refilled() {
        let plenty = bucket(100, 100);
        let limiter = RateLimiter::new(bucket(2, 1), plenty, plenty, plenty);
        let anyone = Client(None);
        assert!(limiter.allow(Class::Audit, anyone, 1_000));
        assert!(limiter.allow(Class::Audit, anyone, 1_000));
        assert!(!limiter.allow(Class::Audit, anyone, 1_000));
        assert!(
            limiter.allow(Class::Audit, anyone, 2_500),
            "one token a second"
        );
    }

    #[test]
    fn exhausting_audit_does_not_touch_lookup() {
        // This is the whole reason §9.3 asks for separate limits: one auditor
        // pulling megabytes must not be able to stop anyone resolving a handle.
        let limiter = RateLimiter::new(bucket(1, 0), bucket(4, 0), bucket(4, 0), bucket(4, 0));
        let anyone = Client(None);
        assert!(limiter.allow(Class::Audit, anyone, 1_000));
        assert!(!limiter.allow(Class::Audit, anyone, 1_000));
        assert!(limiter.allow(Class::Query, anyone, 1_000));
        assert!(limiter.allow(Class::Submit, anyone, 1_000));
        assert!(limiter.allow(Class::Cosign, anyone, 1_000));
    }

    #[test]
    fn every_class_has_a_bucket() {
        let limiter = RateLimiter::defaults();
        for class in Class::ALL {
            assert!(
                limiter.allow(class, Client(None), 1_000),
                "{class:?} has no bucket"
            );
        }
    }

    #[test]
    fn without_a_proxy_list_only_the_ceiling_applies() {
        for limiter in [
            RateLimiter::defaults(),
            RateLimiter::defaults().per_client(TrustedProxies::default()),
        ] {
            let client = via(&limiter, "203.0.113.10");
            assert!(client == from(&limiter, "192.0.2.1", &[]));
            // The shipped bursts, all of them for one caller.
            for (class, burst) in Class::ALL.into_iter().zip([8, 256, 32, 64]) {
                assert_eq!(spend(&limiter, class, client, 1_000), burst, "{class:?}");
            }
        }
    }

    #[test]
    fn one_client_leaves_an_allowance_for_the_others() {
        for class in Class::ALL {
            let limiter = behind_a_proxy();
            let busy = via(&limiter, "203.0.113.10");
            let burst: usize = class.share().burst.try_into().unwrap();
            assert_eq!(spend(&limiter, class, busy, 1_000), burst, "{class:?}");
            // Refusals cost the others nothing.
            assert_eq!(spend(&limiter, class, busy, 1_000), 0, "{class:?}");
            for last in 11..14 {
                let other = via(&limiter, format_args!("203.0.113.{last}"));
                assert_eq!(spend(&limiter, class, other, 1_000), burst, "{class:?}");
            }
        }
    }

    #[test]
    fn a_share_is_per_class() {
        let limiter = behind_a_proxy();
        let client = via(&limiter, "203.0.113.10");
        assert_eq!(spend(&limiter, Class::Audit, client, 1_000), 2);
        assert_eq!(spend(&limiter, Class::Submit, client, 1_000), 8);
    }

    #[test]
    fn a_share_comes_back_one_request_at_a_time() {
        let limiter = behind_a_proxy();
        let client = via(&limiter, "203.0.113.10");
        assert_eq!(spend(&limiter, Class::Audit, client, 10_000), 2);
        assert_eq!(spend(&limiter, Class::Audit, client, 17_999), 0);
        assert_eq!(spend(&limiter, Class::Audit, client, 18_000), 1);
        assert_eq!(spend(&limiter, Class::Audit, client, 1_000_000), 2);
    }

    #[test]
    fn the_ceiling_still_holds_for_many_clients() {
        let limiter = behind_a_proxy();
        let allowed: usize = (1..=200)
            .map(|last| {
                let client = via(&limiter, format_args!("203.0.113.{last}"));
                spend(&limiter, Class::Query, client, 1_000)
            })
            .sum();
        assert_eq!(allowed, 256);
        // A client the ceiling refused has not spent its share.
        let refused = via(&limiter, "203.0.113.200");
        assert_eq!(spend(&limiter, Class::Query, refused, 2_000), 64);
    }

    #[test]
    fn the_header_counts_only_from_a_listed_proxy() {
        let limiter = behind_a_proxy();
        let named = format!("203.0.113.10,{LOAD_BALANCER}");
        let client = from(&limiter, PROXY, &[&named]);
        assert!(client != from(&limiter, PROXY, &[]));

        // Another peer is itself, whatever it writes.
        let direct = from(&limiter, "192.0.2.1", &[]);
        assert!(direct == from(&limiter, "192.0.2.1", &[&named]));
        assert!(direct != client);
        let spent: usize = (1..=20)
            .map(|last| {
                let line = format!("203.0.113.{last},{LOAD_BALANCER}");
                let client = from(&limiter, "192.0.2.1", &[&line]);
                spend(&limiter, Class::Submit, client, 1_000)
            })
            .sum();
        assert_eq!(spent, 8);

        // What the client itself sent stands left of what the proxy appended.
        for own in ["192.0.2.50", "192.0.2.50, 192.0.2.51", "nonsense"] {
            assert!(client == from(&limiter, PROXY, &[&format!("{own},{named}")]));
        }
        // An unusable header is the proxy's own address, a client like others.
        assert!(from(&limiter, PROXY, &["nonsense"]) == from(&limiter, PROXY, &[]));
    }

    #[test]
    fn an_ipv6_client_is_its_slash_64() {
        let limiter = behind_a_proxy();
        let client = via(&limiter, "2001:db8:1:2::1");
        assert!(client == via(&limiter, "2001:db8:1:2:ffff::9"));
        assert!(client != via(&limiter, "2001:db8:1:3::1"));
        assert!(client == from(&limiter, "2001:db8:1:2::7", &[]));
    }

    #[test]
    fn requests_without_a_peer_share_one_client() {
        let limiter = behind_a_proxy();
        let unknown = limiter.client(None, []);
        assert!(unknown == limiter.client(None, [b"203.0.113.10,198.51.100.5".as_slice()]));
        assert_eq!(spend(&limiter, Class::Audit, unknown, 1_000), 2);
    }

    #[test]
    fn the_table_holds_only_clients_with_something_to_wait_for() {
        let limiter = behind_a_proxy();
        let entries = || limiter.state.lock().unwrap().1.whole_at_ms.len();
        let mut most = 0;
        for request in 0..200_000u32 {
            // A new address every millisecond, for 200 seconds.
            let client = via(
                &limiter,
                IpAddr::from((0xCB00_0000 + request).to_be_bytes()),
            );
            let _ = limiter.allow(Class::Query, client, 1_000 + u64::from(request));
            most = most.max(entries());
        }
        assert!(most <= 256, "{most}");
        // And after a quiet while, only the one that asks.
        let client = via(&limiter, "203.0.113.10");
        assert!(limiter.allow(Class::Audit, client, 10_000_000));
        assert_eq!(entries(), 1);
    }

    #[test]
    fn a_clock_set_back_holds_a_client_no_longer_than_its_share() {
        // Under a ceiling with room, which has its own clock.
        let plenty = bucket(1_000, 1_000);
        let limiter = RateLimiter::new(plenty, plenty, plenty, plenty)
            .per_client(TrustedProxies::parse(["35.191.0.0/16"]).unwrap());
        let client = via(&limiter, "203.0.113.10");
        assert_eq!(spend(&limiter, Class::Audit, client, 9_000_000), 2);
        assert_eq!(spend(&limiter, Class::Audit, client, 1_000_000), 0);
        assert_eq!(spend(&limiter, Class::Audit, client, 1_008_000), 1);
        assert_eq!(spend(&limiter, Class::Audit, client, 1_024_000), 2);
    }

    #[test]
    fn a_client_does_not_print_its_address() {
        let limiter = behind_a_proxy();
        let client = via(&limiter, "203.0.113.10");
        assert_eq!(format!("{client:?}"), "Client(<redacted>)");
        assert!(limiter.allow(Class::Audit, client, 1_000));
        assert!(!format!("{limiter:?}").contains("203.0.113"));
        // Nor does another process agree on what stands for it.
        assert!(client != via(&behind_a_proxy(), "203.0.113.10"));
    }
}
