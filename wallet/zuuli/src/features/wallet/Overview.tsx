import { useTranslation as useUiTranslation } from "react-i18next";
import { MESSAGE_KEYS } from "@/i18n/messages";
// Wallet overview: balance, sync, address, recent activity.
import { Link } from "react-router";
import { ArrowDownToLine, ArrowUpRight, History } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/common/EmptyState";
import { SectionLoadError } from "@/components/common/SectionLoadError";
import { useAsync } from "@/hooks/useAsync";
import { formatZecDisplay, splitZec } from "@/lib/format";
import { wallet } from "@/lib/wallet/bridge";
import type { TransactionEntry } from "@/lib/wallet/types";
import { useWallet } from "@/store/wallet";
import { AmountDisplay } from "./shared";
import { AddressCard, SyncBar, TxRow, ViewAllLink } from "./components";

import { Notifications } from "./Notifications";

export function Overview() {
  const { t: uiT } = useUiTranslation();

  const balance = useWallet((s) => s.balance);
  const sync = useWallet((s) => s.sync);
  const unifiedAddress = useWallet((s) => s.unifiedAddress);

  const {
    data: recent,
    loading: recentLoading,
    error: recentError,
    reload: reloadRecent,
  } = useAsync<TransactionEntry[]>(async () => {
    const transactions = await wallet.getTransactionHistory(0);
    return transactions.slice(0, 4);
  }, []);

  // Sync runs automatically and is polled by the wallet store, so there is no
  // manual start/stop here — the SyncBar below is a passive status indicator.

  const pending = balance ? balance.valuePending + balance.changePending : 0;

  return (
    <div className="space-y-6">
      <Notifications />
      <div className="grid gap-6 lg:grid-cols-3">
        {/* Balance hero */}
        <Card className="relative overflow-hidden rounded-xl lg:col-span-2">
          <CardContent className="relative space-y-6 p-6">
            <div className="space-y-2.5">
              <div className="eyebrow text-muted-foreground">
                {uiT(MESSAGE_KEYS.featuresWalletOverviewSpendableBalance)}
              </div>
              {balance ? (
                <AmountDisplay
                  whole={splitZec(balance.spendable).whole}
                  decimal={splitZec(balance.spendable).decimal}
                  size="lg"
                />
              ) : (
                <Skeleton className="h-14 w-64" />
              )}
            </div>

            {/* Secondary readouts sit on the same digit grid as the hero
                amount above, one hairline below it. */}
            <div className="flex flex-wrap gap-x-8 gap-y-3 border-t border-border pt-4">
              <div className="space-y-1">
                <div className="eyebrow text-muted-foreground">
                  {uiT(MESSAGE_KEYS.featuresWalletOverviewPending)}
                </div>
                {balance ? (
                  <div className="bidi-number numeral text-sm text-foreground">
                    {formatZecDisplay(pending)}
                  </div>
                ) : (
                  <Skeleton className="mt-1 h-5 w-24" />
                )}
              </div>
              <div className="space-y-1">
                <div className="eyebrow text-muted-foreground">
                  {uiT(MESSAGE_KEYS.featuresWalletOverviewTotalShielded)}
                </div>
                {balance ? (
                  <div className="bidi-number numeral text-sm text-foreground">
                    {formatZecDisplay(balance.totalShielded)}
                  </div>
                ) : (
                  <Skeleton className="mt-1 h-5 w-24" />
                )}
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2 pt-1 sm:flex sm:flex-wrap">
              <Button asChild variant="zec" size="lg">
                <Link to="/wallet/send">
                  <ArrowUpRight className="rtl:-scale-x-100 h-4 w-4" />
                  {uiT(MESSAGE_KEYS.featuresWalletOverviewSend)}
                </Link>
              </Button>
              <Button asChild variant="secondary" size="lg">
                <Link to="/wallet/receive">
                  <ArrowDownToLine className="h-4 w-4" />
                  {uiT(MESSAGE_KEYS.featuresWalletOverviewReceive)}
                </Link>
              </Button>
            </div>
          </CardContent>
        </Card>

        {/* Sync + address column */}
        <div className="space-y-6">
          <SyncBar sync={sync} />
          {unifiedAddress ? (
            <AddressCard address={unifiedAddress} compact />
          ) : (
            <Card className="rounded-xl p-4">
              <Skeleton className="h-20 w-full" />
            </Card>
          )}
        </div>
      </div>

      {/* Recent activity */}
      <Card className="rounded-xl">
        <CardHeader className="flex flex-row items-center justify-between space-y-0">
          <CardTitle className="text-base">
            {uiT(MESSAGE_KEYS.featuresWalletOverviewRecentActivity)}
          </CardTitle>
          {recent && recent.length > 0 ? <ViewAllLink /> : null}
        </CardHeader>
        <CardContent className="pt-0">
          {recentError ? (
            <SectionLoadError
              className="mb-3"
              title={
                recent === null
                  ? uiT(
                      MESSAGE_KEYS.featuresWalletOverviewCouldnTLoadRecentActivity,
                    )
                  : uiT(
                      MESSAGE_KEYS.featuresWalletOverviewCouldnTRefreshRecentActivity,
                    )
              }
              description={
                recent === null
                  ? uiT(
                      MESSAGE_KEYS.featuresWalletOverviewYourTransactionHistoryIsTemporarilyUnavailable,
                    )
                  : uiT(
                      MESSAGE_KEYS.featuresWalletOverviewShowingTheLastTransactionHistoryLoadedOn,
                    )
              }
              retry={reloadRecent}
              retrying={recentLoading}
              stale={recent !== null}
            />
          ) : null}
          {recentLoading && recent === null ? (
            <div className="space-y-2">
              {[0, 1, 2].map((i) => (
                <div key={i} className="flex items-center gap-3 px-3 py-3">
                  <Skeleton className="h-9 w-9 rounded-full" />
                  <div className="flex-1 space-y-2">
                    <Skeleton className="h-4 w-24" />
                    <Skeleton className="h-3 w-40" />
                  </div>
                  <Skeleton className="h-4 w-20" />
                </div>
              ))}
            </div>
          ) : recentError && recent === null ? null : recent?.length === 0 ? (
            <EmptyState
              icon={History}
              title={uiT(MESSAGE_KEYS.featuresWalletOverviewNoTransactionsYet)}
              description={uiT(
                MESSAGE_KEYS.featuresWalletOverviewOnceYouSendOrReceiveZECYour,
              )}
            />
          ) : recent ? (
            <div className="-mx-3 divide-y divide-border/60">
              {recent.map((tx) => (
                <TxRow key={tx.txid} tx={tx} />
              ))}
            </div>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}
