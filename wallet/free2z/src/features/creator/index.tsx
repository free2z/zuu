import { digitalPurchasesUnavailable } from "@/lib/purchases/availability";
import { PurchaseUnavailable } from "@/components/common/PurchaseUnavailable";
import {
  BlockedContent,
  ModerationControls,
} from "@/features/moderation/Moderation";
import { useLiveGate } from "./useLiveGate";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import {
  ArrowLeft,
  ArrowRight,
  BadgeCheck,
  Check,
  Clock,
  FileText,
  Heart,
  Loader2,
  Radio,
  UserX,
} from "lucide-react";
import { toast } from "sonner";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/common/EmptyState";
import { Markdown } from "@/components/common/Markdown";
import { RemoteMedia } from "@/components/common/RemoteMedia";
import { SectionLoadError } from "@/components/common/SectionLoadError";
import { discover, tuzi } from "@/lib/api/free2z";
import { getTokenSnapshot } from "@/lib/api/http";
import { ApiError } from "@/lib/api/http";
import { membershipAttempt, clearMembershipAttempt, markMembershipAttemptUncertain } from "@/features/live/membership";
import {
  formatTuzis,
  formatZecDisplay,
  initials,
  MAX_TIP_ZEC,
  MAX_TUZIS,
  MAX_ZEC_INPUT_LENGTH,
  timeAgo,
  truncateAddress,
  tuziInputExample,
  tuziInputMaxLength,
  validateTuzis,
  validateZec,
} from "@/lib/format";
import { coverTone } from "@/lib/cover";
import { cn } from "@/lib/utils";
import { parseBioFrontmatter } from "@/lib/utils/bio";
import {
  currentResourceData,
  isConfirmedNotFound,
  type KeyedRemoteData,
} from "@/lib/remote-data";
import { useAsync } from "@/hooks/useAsync";
import { usePaidIntent } from "@/hooks/usePaidIntent";
import { useSession } from "@/store/session";
import type {
  Article,
  CreatorDetail,
  SubscribeResult,
  Subscription,
} from "@/lib/api/types";
import { paidActionGate } from "@/lib/auth/paid-action";
import { preservePaidIntent, type PaidIntent } from "@/lib/auth/paid-intent";
import { requestCreatorTipPayment } from "@/lib/bridge/creator-tip";
import { creatorTipCopy } from "./tip-copy";
import { CreatorSocialLinks } from "./SocialLinks";
import { useCreatorCatalog } from "./catalog";
import { MESSAGE_KEYS } from "@/i18n/messages";
import { StartChatButton } from "./StartChatButton";

/**
 * Every paid intent this page can resume. A module constant, not an inline
 * array: `usePaidIntent` lists it as an effect dependency.
 */
const CREATOR_INTENTS: readonly PaidIntent["kind"][] = [
  "creator-subscription",
  "creator-tip",
  "start-encrypted-chat",
];

export default function CreatorFeature() {
  const { t } = useTranslation();
  const { username = "" } = useParams<{ username: string }>();
  const { data, loading, error, reload } = useAsync<
    KeyedRemoteData<string, CreatorDetail>
  >(
    async () => ({
      key: username,
      value: await discover.creator(username),
    }),
    [username],
  );
  const creator = currentResourceData(data, username);

  if (loading && creator === null && !error) return <CreatorSkeleton />;

  if (error && creator === null) {
    if (!isConfirmedNotFound(error)) {
      return (
        <div className="animate-slide-up">
          <BackLink />
          <SectionLoadError
            className="mt-6"
            title="Couldn't load this creator"
            description="The profile may still be available. Check your connection and try again."
            retry={reload}
            retrying={loading}
          />
        </div>
      );
    }

    return (
      <div className="animate-slide-up">
        <BackLink />
        <EmptyState
          className="mt-6"
          icon={UserX}
          title="Creator not found"
          description={`We couldn't find a creator at @${username}. The profile may have been removed.`}
          action={
            <Button asChild variant="outline">
              <Link to="/articles">Back to Articles</Link>
            </Button>
          }
        />
      </div>
    );
  }

  if (!creator) {
    return (
      <div className="animate-slide-up">
        <BackLink />
        <SectionLoadError
          className="mt-6"
          title="Couldn't load this creator"
          description={t(MESSAGE_KEYS.commonTryAgain)}
          retry={reload}
          retrying={loading}
        />
      </div>
    );
  }

  return (
    <CreatorProfile
      key={creator.username}
      creator={creator}
      refreshError={error}
      refresh={reload}
      refreshing={loading}
    />
  );
}

function CreatorProfile({
  creator,
  refreshError,
  refresh,
  refreshing,
}: {
  creator: CreatorDetail;
  refreshError: unknown | null;
  refresh: () => void;
  refreshing: boolean;
}) {
  const name = creator.display_name || creator.username;
  const location = useLocation();
  const restoredPaidIntent = usePaidIntent(location.pathname, CREATOR_INTENTS);
  const pages = useCreatorCatalog(creator.username);
  const pageCount = pages.count ?? creator.zpages;
  const { body: bio, socials } = useMemo(
    () => parseBioFrontmatter(creator.bio),
    [creator.bio],
  );
  // The live marker must only appear when this creator is ACTUALLY live right
  // now. Gate it on the server-computed `is_live` from the creator payload so
  // it renders instantly with NO probe on mount. See `useLiveGate` for the
  // graceful fallback (older backend) and the light poll that keeps it accurate.
  const isLive = useLiveGate(creator.username, creator.is_live);

  return (
    <>
      <ModerationControls
        username={creator.username}
        kind="creator"
        targetId={creator.username}
      />
      <BlockedContent username={creator.username}>
        <div
          className="creator-profile animate-slide-up pb-6"
          data-creator-profile
        >
          <BackLink />

          {refreshError ? (
            <SectionLoadError
              className="mt-4"
              title="Couldn't refresh this profile"
              description="Showing the last version loaded on this device."
              retry={refresh}
              retrying={refreshing}
              stale
            />
          ) : null}

          {/* Banner */}
          <div
            className="creator-profile-banner relative mt-4 h-40 w-full overflow-hidden rounded-xl border border-border"
            style={
              creator.banner
                ? undefined
                : { backgroundImage: coverTone(creator.username) }
            }
          >
            {creator.banner ? (
              <img
                src={creator.banner}
                alt=""
                className="h-full w-full object-cover"
              />
            ) : null}
            <div className="absolute inset-0 bg-gradient-to-t from-background/70 to-transparent" />
          </div>

          {/* Header */}
          <div
            className="creator-profile-header relative -mt-12 flex flex-col gap-4 px-1"
            data-creator-profile-header
          >
            <div className="flex min-w-0 items-end gap-4" data-creator-identity>
              <Avatar className="h-24 w-24 border-4 border-background shadow-md">
                {creator.image ? (
                  <AvatarImage src={creator.image} alt={name} />
                ) : null}
                <AvatarFallback className="bg-secondary text-2xl text-muted-foreground">
                  {initials(name)}
                </AvatarFallback>
              </Avatar>
              <div className="min-w-0 pb-1">
                <div className="flex items-center gap-2">
                  <h1 className="creator-profile-name min-w-0 break-words text-2xl font-bold tracking-tight">
                    {name}
                  </h1>
                  {creator.is_verified ? (
                    <BadgeCheck
                      className="h-6 w-6 shrink-0 text-primary"
                      aria-label="Verified creator"
                    />
                  ) : null}
                </div>
                <div className="text-sm text-muted-foreground">
                  @{creator.username}
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted-foreground">
                  <span className="bidi-number tabular-nums">
                    <span className="font-semibold text-foreground">
                      {pageCount}
                    </span>{" "}
                    {pageCount === 1 ? "page" : "pages"}
                  </span>
                  <span className="bidi-number tabular-nums">
                    <span className="font-semibold text-foreground">
                      {creator.total.toLocaleString()}
                    </span>{" "}
                    score
                  </span>
                  {/* `can_stream` is an INTERNAL streaming-eligibility flag we track
                  server-side — it is deliberately NOT surfaced to fans. Whether
                  a creator is *currently* live is a separate signal, handled by
                  the live-status probe on the live marker below. */}
                </div>
              </div>
            </div>

            {/* Actions */}
            <div
              className="creator-profile-actions flex min-w-0 flex-wrap items-center gap-2 pb-1"
              data-creator-actions
            >
              {/* ZUULI links this straight to `/live/{username}`. `features/live`
              has not moved to this surface yet (#904), so there is no room to
              send a fan to and a 404 is worse than no destination. The
              live-status probe is unchanged and still tells the reader the
              creator is on air right now; only the navigation waits for the
              feature. */}
              {isLive ? (
                <Badge variant="live" data-creator-live>
                  <Radio className="me-1.5 h-3.5 w-3.5" aria-hidden />
                  Live now
                </Badge>
              ) : null}
              <TipButton creator={creator} restored={restoredPaidIntent} />
              <SubscribeButton
                creator={creator}
                restored={restoredPaidIntent}
              />
              <StartChatButton
                creator={creator}
                restored={restoredPaidIntent}
              />
            </div>
          </div>

          {/* Bio */}
          {bio ? (
            <div className="creator-profile-inset mt-8">
              <div className="rounded-xl border border-border/60 bg-card/40 p-5">
                <Markdown>{bio}</Markdown>
              </div>
            </div>
          ) : null}

          {/* Links / socials — parsed from a frontmatter block at the top of the
          bio (e.g. `---\nsocials:\n  twitter: handle\n---`). */}
          <CreatorSocialLinks creatorName={name} socials={socials} />

          {/* Pages */}
          <div className="creator-profile-inset mt-10" data-creator-pages>
            <div className="mb-4 flex flex-wrap items-baseline justify-between gap-2">
              <h2 className="text-lg font-semibold tracking-tight">
                Pages by {name}
              </h2>
              <span
                className="text-sm bidi-number tabular-nums text-muted-foreground"
                aria-live="polite"
              >
                {pages.items.length} of {pageCount}
              </span>
            </div>
            {pages.error ? (
              <SectionLoadError
                className="mb-4"
                title={
                  pages.items.length === 0
                    ? "Couldn't load this creator's pages"
                    : "Couldn't load more of this creator's pages"
                }
                description={
                  pages.items.length === 0
                    ? "The published pages are temporarily unavailable."
                    : "The pages already loaded are still available."
                }
                retry={pages.retry}
                retrying={pages.loading}
                stale={pages.items.length > 0}
              />
            ) : null}
            {pages.loading && !pages.initialized && pages.items.length === 0 ? (
              <div className="creator-pages-grid grid grid-cols-1 gap-4">
                {Array.from({ length: 3 }).map((_, i) => (
                  <PageCardSkeleton key={i} />
                ))}
              </div>
            ) : pages.error &&
              pages.items.length === 0 ? null : pages.initialized &&
              pages.count === 0 ? (
              <EmptyState
                icon={FileText}
                title="No pages yet"
                description={`${name} hasn't published any pages yet.`}
              />
            ) : pages.items.length > 0 ? (
              <>
                <div className="creator-pages-grid grid grid-cols-1 gap-4">
                  {pages.items.map((p) => (
                    <PageCard key={String(p.id)} article={p} />
                  ))}
                </div>
                {pages.next !== null && !pages.error ? (
                  <div className="mt-5 flex justify-center">
                    <Button
                      type="button"
                      variant="outline"
                      onClick={pages.loadMore}
                      disabled={pages.loading}
                    >
                      {pages.loading ? (
                        <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                      ) : null}
                      {pages.loading ? "Loading pages" : "Load more pages"}
                    </Button>
                  </div>
                ) : null}
              </>
            ) : null}
          </div>
        </div>
      </BlockedContent>
    </>
  );
}

// ─── Subscribe ────────────────────────────────────────────────────────────────
/** "Aug 14" style short date for a membership renewal/expiry. */
function formatMembershipDate(iso?: string): string {
  if (!iso) return "";
  return new Date(iso).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });
}

export function SubscribeButton({
  creator,
  restored,
}: {
  creator: CreatorDetail;
  restored: PaidIntent | null;
}) {
  const name = creator.display_name || creator.username;
  const { t } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const user = useSession((s) => s.user);
  const freeFollowIdentity = `${creator.username.toLowerCase()}:${user?.username.toLowerCase() ?? "anonymous"}`;
  const freeFollowIdentityRef = useRef(freeFollowIdentity);
  freeFollowIdentityRef.current = freeFollowIdentity;
  const sessionLoading = useSession((s) => s.loading);
  const balance = useSession((s) => s.tuzis);
  const setTuzis = useSession((s) => s.setTuzis);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const subscribeLock = useRef(false);
  // Set the instant `subscribe()` succeeds so the button reflects the new
  // state immediately, even before `reloadSubscriptions` below lands (and
  // even if that refetch fails) — see the comment on `tuzi.mySubscriptions`
  // for why this is the only backend source of subscription status.
  const [justSubscribed, setJustSubscribed] = useState<Subscription | null>(
    null,
  );
  // Cancelling / resuming only flips auto-renew server-side (DELETE sets
  // `max_price` to 0; a fresh POST restores it) — the membership ROW lives on
  // until `expires`, so `mySubscriptions` keeps returning it either way. These
  // two optimistic overrides let the dialog reflect the user's latest action
  // instantly, before the background `reloadSubscriptions` refetch lands.
  const [renewOverride, setRenewOverride] = useState<boolean | null>(null);
  const [freeFollowSnapshot, setFreeFollowSnapshot] = useState({
    identity: "",
    following: null as boolean | null,
    busy: false,
    loading: true,
    needsRead: false,
  });
  const freeFollowGeneration = useRef(0);
  const activeFreeFollow =
    freeFollowSnapshot.identity === freeFollowIdentity
      ? freeFollowSnapshot
      : {
          identity: freeFollowIdentity,
          following: null,
          busy: false,
          loading: Boolean(user),
          needsRead: false,
        };

  useEffect(() => {
    if (
      restored?.kind === "creator-subscription" &&
      restored.subject === creator.username
    ) {
      setOpen(true);
    }
  }, [creator.username, restored]);

  const rawPrice = creator.member_price;
  const freeTier =
    rawPrice === null || rawPrice === undefined || rawPrice === 0;
  const priceValid =
    freeTier ||
    (typeof rawPrice === "number" && Number.isFinite(rawPrice) && rawPrice > 0);
  const price = priceValid && !freeTier ? Number(rawPrice) : 0;
  const gate = paidActionGate({
    sessionLoading,
    user,
    balance,
    cost: price,
  });

  function signInToSubscribe() {
    const returnTo = preservePaidIntent(location.pathname, {
      kind: "creator-subscription",
      subject: creator.username,
    });
    navigate("/login", { state: { returnTo } });
  }

  const { data: subscriptions, reload: reloadSubscriptions } = useAsync<
    Subscription[]
  >(
    () => (user ? tuzi.mySubscriptions() : Promise.resolve([])),
    [user?.username, creator.username],
  );
  const remoteSub = subscriptions?.find(
    (s) => s.star.username.toLowerCase() === creator.username.toLowerCase(),
  );
  const sub = remoteSub ?? justSubscribed;
  const subscribed = Boolean(sub);
  // `max_price === 0` means the fan cancelled auto-renew (DELETE
  // /api/tuzis/subscribe/{username}) — access still runs to `expires`, it
  // just won't recur. `renewOverride` reflects a just-issued cancel/resume
  // before the refetch confirms it.
  const renewing =
    renewOverride ?? (sub ? Number(sub.max_price ?? 0) > 0 : true);

  useEffect(() => {
    const generation = ++freeFollowGeneration.current;
    const identity = freeFollowIdentity;
    const current = () =>
      freeFollowGeneration.current === generation &&
      freeFollowIdentityRef.current === identity;
    const shouldRead = Boolean(user && freeTier);
    setFreeFollowSnapshot({
      identity,
      following: null,
      busy: shouldRead,
      loading: shouldRead,
      needsRead: false,
    });
    if (!user || !freeTier) return;
    void tuzi
      .creatorFollow(creator.username, "state")
      .then((state) => {
        if (current()) {
          setFreeFollowSnapshot({
            identity,
            following: state.following,
            busy: false,
            loading: false,
            needsRead: false,
          });
        }
      })
      .catch(() => {
        if (current()) {
          setFreeFollowSnapshot({
            identity,
            following: null,
            busy: false,
            loading: false,
            needsRead: true,
          });
        }
      });
    return () => {
      freeFollowGeneration.current += 1;
    };
  }, [creator.username, freeFollowIdentity, freeTier, user?.username]);

  async function changeFreeFollow() {
    if (!user) {
      navigate("/login", { state: { returnTo: location.pathname } });
      return;
    }
    const { following, busy, loading, needsRead } = activeFreeFollow;
    if (following === null || needsRead || busy || loading) return;
    const wantedFollowing = !following;
    const generation = ++freeFollowGeneration.current;
    const identity = freeFollowIdentity;
    const current = () =>
      freeFollowGeneration.current === generation &&
      freeFollowIdentityRef.current === identity;
    setFreeFollowSnapshot({
      ...activeFreeFollow,
      busy: true,
    });
    try {
      await tuzi.creatorFollow(
        creator.username,
        following ? "unfollow" : "follow",
      );
      if (!current()) return;
      const state = await tuzi.creatorFollow(creator.username, "state");
      if (!current()) return;
      setFreeFollowSnapshot({
        identity,
        following: state.following,
        busy: false,
        loading: false,
        needsRead: false,
      });
      if (state.following === wantedFollowing) {
        toast.success(
          state.following
            ? t(MESSAGE_KEYS.creatorFollowSuccess, { name })
            : t(MESSAGE_KEYS.creatorUnfollowSuccess, { name }),
        );
      } else {
        toast.error(t(MESSAGE_KEYS.creatorFollowMutationError));
      }
    } catch {
      if (!current()) return;
      try {
        const state = await tuzi.creatorFollow(creator.username, "state");
        if (!current()) return;
        setFreeFollowSnapshot({
          identity,
          following: state.following,
          busy: false,
          loading: false,
          needsRead: false,
        });
        if (state.following === wantedFollowing) {
          toast.success(
            state.following
              ? t(MESSAGE_KEYS.creatorFollowSuccess, { name })
              : t(MESSAGE_KEYS.creatorUnfollowSuccess, { name }),
          );
        } else {
          toast.error(t(MESSAGE_KEYS.creatorFollowMutationError));
        }
      } catch {
        if (!current()) return;
        setFreeFollowSnapshot({
          identity,
          following: null,
          busy: false,
          loading: false,
          needsRead: true,
        });
        toast.error(t(MESSAGE_KEYS.creatorFollowUnknown));
      }
    } finally {
      if (current()) {
        setFreeFollowSnapshot((snapshot) =>
          snapshot.identity === identity
            ? { ...snapshot, busy: false }
            : snapshot,
        );
      }
    }
  }

  async function refreshFreeFollow() {
    if (activeFreeFollow.loading || activeFreeFollow.busy) return;
    const identity = freeFollowIdentity;
    const generation = ++freeFollowGeneration.current;
    const current = () =>
      freeFollowGeneration.current === generation &&
      freeFollowIdentityRef.current === identity;
    setFreeFollowSnapshot({
      ...activeFreeFollow,
      busy: true,
      loading: true,
    });
    try {
      const state = await tuzi.creatorFollow(creator.username, "state");
      if (!current()) return;
      setFreeFollowSnapshot({
        identity,
        following: state.following,
        busy: false,
        loading: false,
        needsRead: false,
      });
    } catch {
      if (current()) {
        setFreeFollowSnapshot({
          identity,
          following: null,
          busy: false,
          loading: false,
          needsRead: true,
        });
        toast.error(t(MESSAGE_KEYS.creatorFollowReadError));
      }
    } finally {
      if (current()) {
        setFreeFollowSnapshot((snapshot) =>
          snapshot.identity === identity
            ? { ...snapshot, busy: false }
            : snapshot,
        );
      }
    }
  }

  // Paid subscribe and resume share one confirmed purchase. One idempotency
  // key is reused, a stale account switch is ignored, and the balance is set
  // from the receipt. They differ only in the copy and whether the dialog
  // stays open. A free follow never enters this runner.
  async function runSubscribe(mode: "subscribe" | "resume") {
    if (subscribeLock.current) return;
    const currentUser = useSession.getState().user;
    if (!currentUser || gate === "sign-in") {
      signInToSubscribe();
      return;
    }
    if (gate !== "ready") return;
    subscribeLock.current = true;
    const actor = currentUser.username.toLowerCase();
    const creatorIdentity = creator.username.toLowerCase();
    const tokenSnapshot = getTokenSnapshot();
    const isCurrent = () =>
      useSession.getState().user?.username.toLowerCase() === actor &&
      getTokenSnapshot().generation === tokenSnapshot.generation &&
      creator.username.toLowerCase() === creatorIdentity;
    const setBusyIfCurrent = (value: boolean) => {
      if (isCurrent()) setBusy(value);
    };
    setBusy(true);
    try {
      // Free follow uses creatorFollow. It must not call the paid subscribe API.
      if (!(price > 0)) return;
      const attempt = membershipAttempt(
        currentUser.username,
        creator.username,
        price,
      );
      const before = await tuzi.subscriptionStatus(creator.username);
      if (
        useSession.getState().user?.username.toLowerCase() !==
          currentUser.username.toLowerCase() ||
        getTokenSnapshot().generation !== tokenSnapshot.generation
      ) {
        throw new Error("Account changed during membership check.");
      }
      if (!isCurrent()) return;
      if (before.active) {
        await useSession.getState().refresh();
        if (!isCurrent()) return;
        setJustSubscribed({
          fan: {
            username: currentUser.username,
            free2zaddr: currentUser.free2zaddr ?? currentUser.username,
          },
          star: { username: creator.username, free2zaddr: creator.free2zaddr },
          expires: before.expires ?? undefined,
          max_price: before.max_price ?? "0",
        });
        clearMembershipAttempt(
          currentUser.username,
          creator.username,
          attempt.key,
        );
        void reloadSubscriptions();
        return;
      }
      if (!isCurrent()) return;
      let receipt: SubscribeResult;
      try {
        receipt = await tuzi.subscribeConfirmed(
          creator.username,
          attempt.key,
          price,
        );
      } catch (error) {
        if (
          error instanceof ApiError &&
          [400, 409, 412].includes(error.status)
        ) {
          clearMembershipAttempt(
            currentUser.username,
            creator.username,
            attempt.key,
          );
        } else {
          markMembershipAttemptUncertain(
            currentUser.username,
            creator.username,
            price,
          );
        }
        throw error;
      }
      if (!isCurrent()) return;
      const balanceValue = Number(receipt.balance);
      if (
        !Number.isFinite(balanceValue) ||
        balanceValue < 0 ||
        !Number.isFinite(Date.parse(receipt.expires)) ||
        !receipt.subscription
      ) {
        throw new Error(
          "Malformed membership receipt; retry to reconcile safely.",
        );
      }
      setTuzis(balanceValue);
      clearMembershipAttempt(
        currentUser.username,
        creator.username,
        attempt.key,
      );
      const expires = receipt.expires;
      if (!isCurrent()) return;
      if (mode === "resume") setRenewOverride(true);
      setJustSubscribed({
        fan: {
          username: currentUser.username,
          free2zaddr: currentUser.free2zaddr ?? currentUser.username,
        },
        star: { username: creator.username, free2zaddr: creator.free2zaddr },
        expires,
        max_price: String(price),
      });
      if (mode === "resume") {
        toast.success(`Auto-renew resumed for ${name}`, {
          description:
            price > 0
              ? `Your membership renews monthly · ${formatTuzis(price)}.`
              : `Your membership will keep renewing.`,
        });
        // Keep the dialog open so it re-renders into the resumed state.
      } else {
        toast.success(`Subscribed to ${name}`, {
          description:
            price > 0
              ? `Renews monthly · ${formatTuzis(price)}. You've unlocked ${name}'s subscriber posts and livestreams.`
              : `You've unlocked ${name}'s subscriber posts and livestreams.`,
        });
        setOpen(false);
      }
      void reloadSubscriptions();
    } catch {
      if (isCurrent()) toast.error(
        mode === "resume"
          ? "Couldn't resume auto-renew. Please try again."
          : "Couldn't complete the subscription. Please try again.",
      );
    } finally {
      setBusyIfCurrent(false);
      subscribeLock.current = false;
    }
  }

  const subscribe = () => runSubscribe("subscribe");
  const resumeRenewal = () => runSubscribe("resume");

  // Paid tier: cancel auto-renew. Access continues to `expires`; only renewal
  // stops. The dialog stays open so it re-renders into the "Resume renewal"
  // state.
  async function cancelRenewal() {
    if (!useSession.getState().user) {
      signInToSubscribe();
      return;
    }
    setBusy(true);
    try {
      await tuzi.unsubscribe(creator.username);
      setRenewOverride(false);
      setJustSubscribed(null);
      toast.success("Membership won't renew", {
        description: sub?.expires
          ? `You'll keep access to ${name}'s subscriber posts and livestreams until ${formatMembershipDate(sub.expires)}.`
          : undefined,
      });
      void reloadSubscriptions();
    } catch {
      toast.error("Couldn't update your membership. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  if (!priceValid) {
    return (
      <Button variant="secondary" disabled>
        {t(MESSAGE_KEYS.creatorFollowUnavailable)}
      </Button>
    );
  }

  if (freeTier) {
    if (!user) {
      return (
        <Button
          onClick={changeFreeFollow}
          aria-label={t(MESSAGE_KEYS.creatorFollowActionAccessible, { name })}
        >
          {t(MESSAGE_KEYS.creatorFollowAction)}
        </Button>
      );
    }
    if (activeFreeFollow.needsRead) {
      return (
        <Button
          variant="secondary"
          onClick={refreshFreeFollow}
          disabled={activeFreeFollow.busy}
          aria-label={t(MESSAGE_KEYS.creatorFollowRetry)}
        >
          {t(MESSAGE_KEYS.creatorFollowRetry)}
        </Button>
      );
    }
    if (activeFreeFollow.loading || activeFreeFollow.following === null) {
      return (
        <Button
          disabled
          aria-label={t(MESSAGE_KEYS.creatorFollowActionAccessible, { name })}
        >
          {t(MESSAGE_KEYS.creatorFollowAction)}
        </Button>
      );
    }
    return (
      <Button
        variant={activeFreeFollow.following ? "secondary" : "default"}
        onClick={changeFreeFollow}
        disabled={activeFreeFollow.busy}
        aria-label={
          activeFreeFollow.following
            ? t(MESSAGE_KEYS.creatorFollowUnfollow, { name })
            : t(MESSAGE_KEYS.creatorFollowActionAccessible, { name })
        }
      >
        {activeFreeFollow.busy ? (
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
        ) : activeFreeFollow.following ? (
          <Check className="h-4 w-4" aria-hidden />
        ) : null}
        {activeFreeFollow.following
          ? t(MESSAGE_KEYS.creatorFollowFollowing)
          : t(MESSAGE_KEYS.creatorFollowAction)}
      </Button>
    );
  }

  if (digitalPurchasesUnavailable() && !subscribed) return <PurchaseUnavailable />;

  if (subscribed) {
    return (
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogTrigger asChild>
          <Button
            variant="secondary"
            className="border border-primary/30 bg-primary/10 text-primary hover:bg-primary/15"
            aria-label={`Manage your ${name} membership`}
          >
            <Check className="h-4 w-4" aria-hidden />
            Member
          </Button>
        </DialogTrigger>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Your membership to {name}</DialogTitle>
            <DialogDescription>
              {renewing
                ? "Unlocks subscriber posts and livestreams. Renews automatically each month."
                : "Auto-renew is off — you'll keep access until it expires."}
            </DialogDescription>
          </DialogHeader>

          <div className="rounded-xl border border-border bg-card/50 p-4">
            <div className="flex items-baseline justify-between">
              <span className="text-sm text-muted-foreground">
                Membership price
              </span>
              <span className="text-xl font-bold bidi-number tabular-nums">
                {formatTuzis(price)}
                <span className="text-sm font-normal text-muted-foreground">
                  /mo
                </span>
              </span>
            </div>
            <p className="mt-2 text-xs text-muted-foreground">
              {renewing ? "Renews" : "Access ends"}{" "}
              {sub?.expires ? formatMembershipDate(sub.expires) : "soon"}
            </p>
          </div>

          <DialogFooter>
            <Button
              variant="ghost"
              onClick={() => setOpen(false)}
              disabled={busy}
            >
              Close
            </Button>
            {gate === "loading" ? (
              <Button disabled>
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                Checking account
              </Button>
            ) : gate === "sign-in" ? (
              <Button onClick={signInToSubscribe}>Sign in to manage</Button>
            ) : renewing ? (
              <Button
                variant="outline"
                onClick={cancelRenewal}
                disabled={busy}
                aria-label={`Turn off auto-renew for your ${name} membership`}
              >
                {busy ? (
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                ) : null}
                Cancel membership
              </Button>
            ) : digitalPurchasesUnavailable() ? (
              <PurchaseUnavailable />
            ) : gate === "ready" ? (
              <Button
                onClick={resumeRenewal}
                disabled={busy}
                aria-label={`Resume auto-renew for your ${name} membership`}
              >
                {busy ? (
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                ) : null}
                Resume renewal
              </Button>
            ) : (
              <Button
                variant="outline"
                onClick={() => {
                  setOpen(false);
                  navigate("/fund");
                }}
              >
                Not enough 2Z — buy more
                <ArrowRight className="rtl:-scale-x-100 h-4 w-4" aria-hidden />
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    );
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button aria-label={`Subscribe to ${name} · ${formatTuzis(price)}/mo`}>
          Subscribe · {formatTuzis(price)}/mo
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Subscribe to {name}</DialogTitle>
          <DialogDescription>
            This is {name}'s membership price — what it costs you to become a
            subscriber. It unlocks their subscriber posts and livestreams for 30
            days.
          </DialogDescription>
        </DialogHeader>

        <div className="rounded-xl border border-border bg-card/50 p-4">
          <div className="flex items-baseline justify-between">
            <span className="text-sm text-muted-foreground">
              Membership · monthly
            </span>
            <span className="text-xl font-bold bidi-number tabular-nums">
              {formatTuzis(price)}
            </span>
          </div>
          {user ? (
            <p className="mt-2 text-xs text-muted-foreground bidi-number tabular-nums">
              Your balance: {formatTuzis(balance)}
            </p>
          ) : null}
        </div>

        <DialogFooter>
          <Button
            variant="ghost"
            onClick={() => setOpen(false)}
            disabled={busy}
          >
            Cancel
          </Button>
          {gate === "loading" ? (
            <Button disabled>
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
              Checking account
            </Button>
          ) : gate === "sign-in" ? (
            <Button onClick={signInToSubscribe}>Sign in to subscribe</Button>
          ) : gate === "ready" ? (
            <Button onClick={subscribe} disabled={busy}>
              {busy ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                  Subscribing
                </>
              ) : (
                <>Subscribe · {formatTuzis(price)}</>
              )}
            </Button>
          ) : (
            <Button
              variant="outline"
              onClick={() => {
                setOpen(false);
                navigate("/fund");
              }}
            >
              Not enough 2Z — buy more
              <ArrowRight className="rtl:-scale-x-100 h-4 w-4" aria-hidden />
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ─── Tip ──────────────────────────────────────────────────────────────────────
const TIP_PRESETS = [50, 100, 250, 500];

/**
 * ZEC tip presets, as the exact decimal strings the input carries.
 *
 * Strings, not numbers: `parseZecToZatoshis` is the one conversion and it reads
 * text, so a preset that arrived as `0.05` the float would be converted by a
 * second, different path. Every one of these is a whole number of zatoshis.
 */
const ZEC_TIP_PRESETS = ["0.001", "0.01", "0.05", "0.1"];

function TipButton({
  creator,
  restored,
}: {
  creator: CreatorDetail;
  restored: PaidIntent | null;
}) {
  const { t } = useTranslation();
  const name = creator.display_name || creator.username;
  const navigate = useNavigate();
  const location = useLocation();
  const user = useSession((s) => s.user);
  const sessionLoading = useSession((s) => s.loading);
  const balance = useSession((s) => s.tuzis);
  const adjustTuzis = useSession((s) => s.adjustTuzis);
  const restoredTip =
    restored?.kind === "creator-tip" && restored.subject === creator.username
      ? restored
      : null;
  const [open, setOpen] = useState(false);
  const [currency, setCurrency] = useState<"zec" | "tuzi">("tuzi");
  const [amount, setAmount] = useState("100");
  const [zecAmount, setZecAmount] = useState("0.01");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!restoredTip) return;
    setCurrency("tuzi");
    setAmount(restoredTip.amount);
    setOpen(true);
  }, [restoredTip]);

  const amountResult = validateTuzis(amount, {
    minimum: 1,
    maximum: MAX_TUZIS,
  });
  const parsedAmount = amountResult.value;
  const validAmount = amountResult.error === null;
  const gate = paidActionGate({
    sessionLoading,
    user,
    balance,
    cost: validAmount ? parsedAmount : null,
  });
  const canSend = validAmount && gate === "ready" && !busy;

  const zecResult = validateZec(zecAmount);
  const zatoshis = zecResult.zatoshis;
  const validZec = zecResult.error === null && zatoshis !== null;
  const canSendZec = validZec && Boolean(creator.p2paddr) && !busy;

  function signInToTip() {
    const returnTo = preservePaidIntent(location.pathname, {
      kind: "creator-tip",
      subject: creator.username,
      amount,
    });
    navigate("/login", { state: { returnTo } });
  }

  async function send() {
    if (!useSession.getState().user || gate === "sign-in") {
      signInToTip();
      return;
    }
    if (!canSend || parsedAmount === null) return;
    setBusy(true);
    try {
      await tuzi.donate(creator.username, parsedAmount);
      adjustTuzis(-parsedAmount);
      toast.success(`Sent ${formatTuzis(parsedAmount)} to ${name}`);
      setOpen(false);
    } catch {
      toast.error("Could not send your tip. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  // ZUULI hands this to `/wallet/send/creator-tip`. This surface has no wallet
  // route and no signer, so it builds the `execute-payment` intent (#790, #905)
  // and hands it to the ONE transport seam — the verified App Link to ZUULI in
  // the iOS and Android apps, and a refusal on desktop and in a browser, where
  // no association exists. Every outcome maps to its own copy in `tip-copy.ts`,
  // and a txid only ever comes from `kind === "sent"`: this surface must never
  // claim a payment it cannot show a correlated response for.
  async function continueWithZec() {
    if (!canSendZec || zatoshis === null) return;
    const amountLabel = formatZecDisplay(zatoshis);
    setBusy(true);
    try {
      const outcome = await requestCreatorTipPayment(
        {
          username: creator.username,
          label: name,
          recipient: creator.p2paddr ?? "",
        },
        zatoshis,
      );
      setOpen(false);
      // One exhaustive map, in `./tip-copy`, rather than a chain of `if`s here.
      // The chain is what let `unsendable` and `transport-failed` fall through
      // to "the wallet did not complete this payment" — a statement that is
      // false when the wallet was never contacted at all.
      const copy = creatorTipCopy(outcome);
      const notify =
        copy.tone === "success"
          ? toast.success
          : copy.tone === "error"
            ? toast.error
            : toast.info;
      notify(t(copy.titleKey), {
        description: t(copy.bodyKey, {
          amount: amountLabel,
          creator: name,
          // An opaque identifier, so it shortens in the middle and keeps its
          // tail — never a CSS clip on top (see `truncateAddress`). Only the
          // `sent` message reads it, and only a `sent` outcome carries one.
          txid: outcome.kind === "sent" ? truncateAddress(outcome.txid) : "",
        }),
      });
    } catch {
      toast.error("This creator doesn't have a usable ZEC tip address.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" aria-label={`Tip ${name}`}>
          <Heart className="h-4 w-4" aria-hidden />
          Tip
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Tip {name}</DialogTitle>
          <DialogDescription>
            Choose ZEC from your wallet or 2Z from your platform credit balance.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div
            className="grid grid-cols-2 gap-2"
            role="group"
            aria-label="Tip currency"
          >
            <button
              type="button"
              onClick={() => setCurrency("zec")}
              aria-pressed={currency === "zec"}
              className={cn(
                "min-tap rounded-lg border px-3 py-2 text-start text-sm transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring",
                currency === "zec"
                  ? "border-zec/50 bg-zec/10 text-foreground"
                  : "border-border text-muted-foreground hover:bg-secondary",
              )}
            >
              <span className="block font-semibold text-zec">ZEC</span>
              <span className="block text-xs">Zcash wallet</span>
            </button>
            <button
              type="button"
              onClick={() => setCurrency("tuzi")}
              aria-pressed={currency === "tuzi"}
              className={cn(
                "min-tap rounded-lg border px-3 py-2 text-start text-sm transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring",
                currency === "tuzi"
                  ? "border-primary bg-primary/15 text-foreground"
                  : "border-border text-muted-foreground hover:bg-secondary",
              )}
            >
              <span className="block font-semibold text-tuzi">2Z</span>
              <span className="block text-xs">Platform credits</span>
            </button>
          </div>
          {currency === "zec" ? (
            <div className="space-y-4">
              <div className="space-y-1 rounded-xl border border-border bg-card/50 p-4">
                <p className="font-medium">Send ZEC from your wallet</p>
                <p className="text-sm text-muted-foreground">
                  Choose the amount here. ZUULI holds the key, re-derives this
                  payment from its own wallet, and shows you the destination,
                  fee and network before it signs anything.
                </p>
              </div>
              {creator.p2paddr ? (
                <>
                  <div
                    className="grid grid-cols-4 gap-2"
                    role="group"
                    aria-label="ZEC tip presets"
                  >
                    {ZEC_TIP_PRESETS.map((preset) => (
                      <button
                        key={preset}
                        type="button"
                        onClick={() => setZecAmount(preset)}
                        aria-pressed={zecAmount === preset}
                        className={cn(
                          "min-tap rounded-lg border px-2 py-2 text-sm font-medium bidi-number tabular-nums transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring",
                          zecAmount === preset
                            ? "border-zec/50 bg-zec/10 text-zec"
                            : "border-border bg-transparent text-muted-foreground hover:bg-secondary",
                        )}
                      >
                        {preset}
                      </button>
                    ))}
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="creator-tip-zec-amount">Amount (ZEC)</Label>
                    <Input
                      id="creator-tip-zec-amount"
                      type="text"
                      inputMode="decimal"
                      maxLength={MAX_ZEC_INPUT_LENGTH}
                      value={zecAmount}
                      onChange={(e) => setZecAmount(e.target.value)}
                      className="bidi-number tabular-nums"
                      aria-describedby="creator-tip-zec-error creator-tip-zec-destination"
                      aria-invalid={zecAmount.length > 0 && !validZec}
                    />
                    <p
                      id="creator-tip-zec-destination"
                      className="text-xs text-muted-foreground"
                    >
                      Paid to {name}'s creator address, which ZUULI shows you in
                      full before it signs.
                    </p>
                    <p
                      id="creator-tip-zec-error"
                      className="min-h-[1rem] text-xs text-destructive"
                    >
                      {zecResult.error === "tooLarge"
                        ? `Max ${MAX_TIP_ZEC.toLocaleString()} ZEC per tip.`
                        : zecAmount.length > 0 && zecResult.error !== null
                          ? "Enter a ZEC amount above zero, using a period, with up to 8 decimals."
                          : null}
                    </p>
                  </div>
                </>
              ) : (
                <p className="text-sm text-warning" role="status">
                  {name} hasn't added a ZEC tip address yet.
                </p>
              )}
            </div>
          ) : digitalPurchasesUnavailable() ? <PurchaseUnavailable /> : (
            <>
              <div className="grid grid-cols-4 gap-2">
                {TIP_PRESETS.map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    onClick={() => setAmount(String(preset))}
                    aria-pressed={parsedAmount === preset}
                    className={cn(
                      "min-tap rounded-lg border px-3 py-2 text-sm font-medium bidi-number tabular-nums transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring",
                      parsedAmount === preset
                        ? "border-primary bg-primary/15 text-primary"
                        : "border-border bg-transparent text-muted-foreground hover:bg-secondary",
                    )}
                  >
                    {preset}
                  </button>
                ))}
              </div>
              <div className="space-y-2">
                <Label htmlFor="creator-tip-amount">Amount (2Z)</Label>
                <Input
                  id="creator-tip-amount"
                  type="text"
                  inputMode="numeric"
                  maxLength={tuziInputMaxLength(MAX_TUZIS)}
                  value={amount}
                  onChange={(e) => setAmount(e.target.value)}
                  className="bidi-number tabular-nums"
                  aria-describedby={
                    user
                      ? "creator-tip-error creator-tip-balance"
                      : "creator-tip-error"
                  }
                  aria-invalid={amount.length > 0 && !validAmount}
                />
                {user ? (
                  <p
                    id="creator-tip-balance"
                    className="text-xs text-muted-foreground bidi-number tabular-nums"
                  >
                    Balance: {formatTuzis(balance)}
                  </p>
                ) : null}
                <p
                  id="creator-tip-error"
                  className="min-h-[1rem] text-xs text-destructive"
                >
                  {amountResult.error === "tooLarge"
                    ? `Max ${MAX_TUZIS.toLocaleString()} 2Z per tip.`
                    : amount.length > 0 && amountResult.error !== null
                      ? `Enter a positive whole 2Z amount, e.g. ${tuziInputExample()}.`
                      : null}
                </p>
              </div>
            </>
          )}
        </div>

        <DialogFooter>
          <Button
            variant="ghost"
            onClick={() => setOpen(false)}
            disabled={busy}
          >
            Cancel
          </Button>
          {currency === "zec" ? (
            <Button
              variant="zec"
              onClick={() => void continueWithZec()}
              disabled={!canSendZec}
            >
              {busy ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                  Asking ZUULI
                </>
              ) : (
                <>
                  Continue with ZEC
                  <ArrowRight
                    className="rtl:-scale-x-100 h-4 w-4"
                    aria-hidden
                  />
                </>
              )}
            </Button>
          ) : digitalPurchasesUnavailable() ? (
            <PurchaseUnavailable />
          ) : gate === "loading" ? (
            <Button disabled>
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
              Checking account
            </Button>
          ) : gate === "sign-in" ? (
            <Button onClick={signInToTip}>Sign in to tip</Button>
          ) : validAmount && gate === "low-balance" ? (
            <Button
              variant="outline"
              onClick={() => {
                setOpen(false);
                navigate("/fund");
              }}
            >
              Not enough 2Z — buy more
              <ArrowRight className="rtl:-scale-x-100 h-4 w-4" aria-hidden />
            </Button>
          ) : (
            <Button onClick={send} disabled={!canSend}>
              {busy ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                  Sending
                </>
              ) : (
                <>
                  Send{" "}
                  {parsedAmount !== null ? formatTuzis(parsedAmount) : "2Zs"}
                </>
              )}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ─── Page card ────────────────────────────────────────────────────────────────
function PageCard({ article }: { article: Article }) {
  return (
    <BlockedContent username={article.author.username}>
      <div
        className="group flex flex-col overflow-hidden rounded-xl border border-border/60 bg-card/60 transition-colors hover:border-primary/40"
        data-creator-page-card
      >
        <div className="aspect-[16/9] w-full overflow-hidden bg-secondary">
          {article.image ? (
            <RemoteMedia
              source={article.image}
              kind="image"
              className="h-full min-h-0 rounded-none border-0 p-0"
            >
              {({ url }) => (
                <Link
                  to={`/articles/${article.slug ?? article.id}`}
                  aria-label={`Read “${article.title}”`}
                  className="block h-full focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <img
                    src={url}
                    alt=""
                    referrerPolicy="no-referrer"
                    className="h-full w-full object-cover transition-transform duration-500 group-hover:scale-105"
                  />
                </Link>
              )}
            </RemoteMedia>
          ) : (
            <div className="grid h-full w-full place-items-center text-muted-foreground">
              <FileText className="h-6 w-6" aria-hidden />
            </div>
          )}
        </div>
        <Link
          to={`/articles/${article.slug ?? article.id}`}
          aria-label={`Read “${article.title}”`}
          className="flex flex-1 flex-col gap-2 rounded-md p-4 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
        >
          <h3
            className="line-clamp-2 font-semibold leading-snug group-hover:text-primary"
            data-user-content
          >
            {article.title}
          </h3>
          {article.subtitle ? (
            <p
              className="line-clamp-2 text-sm text-muted-foreground"
              data-user-content
            >
              {article.subtitle}
            </p>
          ) : null}
          <div className="mt-auto flex items-center gap-3 pt-2 text-xs text-muted-foreground">
            {typeof article.reading_minutes === "number" ? (
              <span className="inline-flex items-center gap-1">
                <Clock className="h-3 w-3" aria-hidden />
                {article.reading_minutes} min
              </span>
            ) : null}
            {article.published_at ? (
              <span>{timeAgo(article.published_at)}</span>
            ) : null}
          </div>
        </Link>
        {article.free2zaddr ? (
          <div className="p-4 pt-0">
            <ModerationControls
              username={article.author.username}
              kind="zpage"
              targetId={article.free2zaddr}
            />
          </div>
        ) : null}
      </div>
    </BlockedContent>
  );
}

function PageCardSkeleton() {
  return (
    <div className="flex flex-col overflow-hidden rounded-xl border border-border/60 bg-card/40">
      <Skeleton className="aspect-[16/9] w-full rounded-none" />
      <div className="space-y-2 p-4">
        <Skeleton className="h-5 w-3/4" />
        <Skeleton className="h-4 w-full" />
      </div>
    </div>
  );
}

/**
 * Context-aware back link: reaching a creator profile from an article byline
 * (or anywhere else in the app) should return to where the visitor came from,
 * not dump them on /search. `location.key === "default"` only for the very
 * first entry in the history stack (a direct link / fresh load), so that's
 * the one case with nowhere real to go back to.
 */
function BackLink() {
  const navigate = useNavigate();
  const location = useLocation();
  const hasHistory = location.key !== "default";

  if (hasHistory) {
    return (
      <button
        type="button"
        onClick={() => navigate(-1)}
        className="min-tap inline-flex items-center gap-2 rounded-md text-sm text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ArrowLeft className="rtl:-scale-x-100 h-4 w-4" aria-hidden />
        Back
      </button>
    );
  }

  // ZUULI falls back to Search here. That feature has not moved to this surface
  // yet (#904), so the fallback is Articles — the only other destination a
  // reader can have arrived from.
  return (
    <Link
      to="/articles"
      className="min-tap inline-flex items-center gap-2 rounded-md text-sm text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
    >
      <ArrowLeft className="rtl:-scale-x-100 h-4 w-4" aria-hidden />
      Articles
    </Link>
  );
}

function CreatorSkeleton() {
  return (
    <div className="animate-slide-up">
      <Skeleton className="h-4 w-20" />
      <Skeleton className="mt-4 h-40 w-full rounded-xl md:h-56" />
      <div className="relative -mt-12 flex items-end gap-4 px-1 md:px-4">
        <Skeleton className="h-24 w-24 rounded-full border-4 border-background" />
        <div className="space-y-2 pb-2">
          <Skeleton className="h-7 w-40" />
          <Skeleton className="h-4 w-24" />
        </div>
      </div>
      <div className="mt-8 space-y-3 md:px-4">
        <Skeleton className="h-4 w-full" />
        <Skeleton className="h-4 w-2/3" />
      </div>
    </div>
  );
}
