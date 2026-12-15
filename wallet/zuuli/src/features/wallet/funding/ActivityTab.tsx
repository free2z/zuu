import { useTranslation as useUiTranslation } from "react-i18next";
import { MESSAGE_KEYS } from "@/i18n/messages";
import { LogIn, Receipt, TrendingUp } from "lucide-react";
import { useNavigate } from "react-router";
import { Card, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/common/EmptyState";
import { SectionLoadError } from "@/components/common/SectionLoadError";
import { useAsync } from "@/hooks/useAsync";
import { tuzi } from "@/lib/api/free2z";
import type { TuziTransactionPage } from "@/lib/api/types";
import { cn } from "@/lib/utils";
import { formatTuzis, timeAgo } from "@/lib/format";
import { useSession } from "@/store/session";
import { kindMeta, kindIconClass, m2zToTuzis, provenIssuedM2z } from "./lib";

const EMPTY_PAGE: TuziTransactionPage = { results: [], count: 0 };

export function ActivityTab() {
  const { t: uiT } = useUiTranslation();

  const navigate = useNavigate();
  const user = useSession((state) => state.user);
  const sessionLoading = useSession((state) => state.loading);
  const {
    data: page,
    loading,
    error,
    reload,
  } = useAsync<TuziTransactionPage>(
    () => (user ? tuzi.transactions() : Promise.resolve(EMPTY_PAGE)),
    [user?.username],
  );
  const txns = page?.results ?? null;

  if (sessionLoading || (user && loading && txns === null && !error)) {
    return (
      <div className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <Skeleton className="h-20 rounded-xl" />
          <Skeleton className="h-20 rounded-xl" />
        </div>
        {Array.from({ length: 4 }).map((_, i) => (
          <Skeleton key={i} className="h-16 rounded-xl" />
        ))}
      </div>
    );
  }

  if (!user) {
    return (
      <EmptyState
        icon={Receipt}
        title={uiT(
          MESSAGE_KEYS.featuresWalletFundingActivityTabSignInToViewActivity,
        )}
        description={uiT(
          MESSAGE_KEYS.featuresWalletFundingActivityTabCardPurchaseHistoryBelongsToYourAccount,
        )}
        action={
          <Button
            onClick={() =>
              navigate("/login", {
                state: { returnTo: "/wallet/fund/activity" },
              })
            }
          >
            <LogIn className="rtl:-scale-x-100 h-4 w-4" aria-hidden />
            {uiT(MESSAGE_KEYS.featuresWalletFundingActivityTabSignIn)}
          </Button>
        }
      />
    );
  }

  if (error && txns === null) {
    return (
      <SectionLoadError
        title={uiT(
          MESSAGE_KEYS.featuresWalletFundingActivityTabCouldnTLoadPurchaseHistory,
        )}
        description={uiT(
          MESSAGE_KEYS.featuresWalletFundingActivityTabYourCardPurchaseHistoryIsTemporarilyUnavailable,
        )}
        retry={reload}
        retrying={loading}
      />
    );
  }

  if (!txns) return null;

  if (txns.length === 0) {
    return (
      <div className="space-y-3">
        {error ? (
          <SectionLoadError
            title={uiT(
              MESSAGE_KEYS.featuresWalletFundingActivityTabCouldnTRefreshPurchaseHistory,
            )}
            description={uiT(
              MESSAGE_KEYS.featuresWalletFundingActivityTabShowingTheLastCardPurchaseHistoryLoaded,
            )}
            retry={reload}
            retrying={loading}
            stale
          />
        ) : null}
        <EmptyState
          icon={Receipt}
          title={uiT(
            MESSAGE_KEYS.featuresWalletFundingActivityTabNoCardPurchasesYet,
          )}
          description={uiT(
            MESSAGE_KEYS.featuresWalletFundingActivityTabYourAvailableCardPurchaseHistoryWillShow,
          )}
        />
      </div>
    );
  }

  // Only proven issuance counts toward the total; an unproven historical
  // purchase is shown as unavailable and never added as if it were credited.
  const proven = txns.map(provenIssuedM2z);
  const boughtM2z = proven.reduce<bigint>((s, m2z) => s + (m2z ?? 0n), 0n);
  const unprovenCount = proven.filter((m2z) => m2z === null).length;
  const totalCount = Math.max(page?.count ?? 0, txns.length);

  return (
    <div className="space-y-4">
      {error ? (
        <SectionLoadError
          title={uiT(
            MESSAGE_KEYS.featuresWalletFundingActivityTabCouldnTRefreshPurchaseHistory,
          )}
          description={uiT(
            MESSAGE_KEYS.featuresWalletFundingActivityTabShowingTheLastCardPurchaseHistoryLoaded,
          )}
          retry={reload}
          retrying={loading}
          stale
        />
      ) : null}
      <div className="space-y-1.5">
        <SummaryChip
          icon={TrendingUp}
          label={uiT(MESSAGE_KEYS.featuresWalletFundingActivityTabTotalBought)}
          tuzis={m2zToTuzis(boughtM2z)}
        />
        {totalCount > txns.length ? (
          <p className="text-xs text-muted-foreground">
            {uiT(MESSAGE_KEYS.featuresWalletFundingActivityTabLatestOfTotal, {
              shown: txns.length,
              total: totalCount,
            })}
          </p>
        ) : null}
        {unprovenCount > 0 ? (
          <p className="text-xs text-muted-foreground">
            {uiT(
              MESSAGE_KEYS.featuresWalletFundingActivityTabUnprovenExcluded,
              { count: unprovenCount },
            )}
          </p>
        ) : null}
      </div>

      {/* Rows */}
      <Card>
        <CardContent className="divide-y divide-border p-0">
          {txns.map((t, index) => {
            const meta = kindMeta(t.kind);
            const Icon = meta.icon;
            const issuedM2z = proven[index];
            const label =
              t.counterparty ??
              (t.kind === "buy"
                ? uiT(MESSAGE_KEYS.featuresWalletFundingActivityTabAdded2Zs)
                : meta.label);
            return (
              <div key={t.id} className="flex items-center gap-3 px-4 py-3.5">
                <div
                  className={cn(
                    "grid h-10 w-10 shrink-0 place-items-center rounded-full",
                    kindIconClass(t.kind),
                  )}
                >
                  <Icon className="h-[18px] w-[18px]" />
                </div>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="min-w-0 break-words font-medium">
                      {t.counterparty ? `@${t.counterparty}` : label}
                    </span>
                    <Badge variant={meta.badge} className="shrink-0">
                      {meta.label}
                    </Badge>
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {timeAgo(t.timestamp)}
                  </div>
                </div>
                <div className="text-end">
                  {issuedM2z !== null ? (
                    <div className="font-semibold bidi-number tabular-nums text-success">
                      +{formatTuzis(m2zToTuzis(issuedM2z))}
                    </div>
                  ) : (
                    <div className="text-xs text-muted-foreground">
                      {uiT(
                        MESSAGE_KEYS.featuresWalletFundingActivityTabIssuanceUnavailable,
                      )}
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </CardContent>
      </Card>
    </div>
  );
}

function SummaryChip({
  icon: Icon,
  label,
  tuzis,
}: {
  icon: typeof TrendingUp;
  label: string;
  tuzis: number;
}) {
  return (
    <Card>
      <CardContent className="flex items-center gap-3 p-4">
        <div
          className={cn(
            "grid h-10 w-10 place-items-center rounded-full",
            "bg-success/10 text-success",
          )}
        >
          <Icon className="h-5 w-5" />
        </div>
        <div>
          <div className="text-xs text-muted-foreground">{label}</div>
          <div className="text-lg font-bold bidi-number tabular-nums">
            {formatTuzis(tuzis)}
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
