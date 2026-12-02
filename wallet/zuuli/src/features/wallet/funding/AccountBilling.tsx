import { useCallback, useEffect, useRef, useState } from "react";
import { Trans, useTranslation as useUiTranslation } from "react-i18next";
import { useNavigate } from "react-router";
import { ExternalLink, RefreshCw } from "lucide-react";
import {
  Card, CardContent, CardDescription, CardHeader, CardTitle,
} from "@/components/ui/card";
import { Callout } from "@/components/ui/callout";
import { useMock } from "@/lib/platform";
import { Button } from "@/components/ui/button";
import { BidiIdentifier } from "@/components/common/BidiIdentifier";
import { openAccountBilling, refreshBillingBalance } from "@/lib/account-billing";
import { useSession } from "@/store/session";
import { useAttemptLease } from "@/hooks/useAttemptLease";
import { MESSAGE_KEYS, type MessageKey } from "@/i18n/messages";

export function AccountBilling() {
  const { t: uiT } = useUiTranslation();
  const navigate = useNavigate();
  const user = useSession((s) => s.user);
  const loading = useSession((s) => s.loading);
  const [opening, setOpening] = useState(false);
  const [checking, setChecking] = useState(false);
  const [messageKey, setMessageKey] = useState<MessageKey | null>(null);
  const [openError, setOpenError] = useState(false);
  const openingRef = useRef(false);
  const reading = useRef<AbortController | null>(null);
  const openAttempt = useAttemptLease();
  const readAttempt = useAttemptLease();

  const checkBalance = useCallback(async () => {
    // Focus + visibility + a quick second tap must share one read.
    if (useMock() || reading.current || !useSession.getState().user) return;
    const controller = new AbortController();
    reading.current = controller;
    const current = readAttempt.begin();
    setChecking(true);
    setMessageKey(null);
    let timeout: ReturnType<typeof setTimeout> | undefined;
    try {
      await Promise.race([
        refreshBillingBalance(controller.signal),
        new Promise<never>((_, reject) => {
          timeout = setTimeout(() => {
            controller.abort();
            reject(new Error("balance-check-timeout"));
          }, 15_000);
        }),
      ]);
      if (current()) {
        setMessageKey(MESSAGE_KEYS.featuresWalletFundingAccountBillingRefreshed);
      }
    } catch {
      if (current()) {
        setMessageKey(MESSAGE_KEYS.featuresWalletFundingAccountBillingRefreshFailed);
      }
    } finally {
      clearTimeout(timeout);
      if (reading.current === controller) reading.current = null;
      if (current()) setChecking(false);
    }
  }, [readAttempt]);

  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState === "visible") void checkBalance();
    };
    window.addEventListener("focus", checkBalance);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.removeEventListener("focus", checkBalance);
      document.removeEventListener("visibilitychange", onVisible);
      reading.current?.abort();
    };
  }, [checkBalance]);

  async function openBilling() {
    if (!useSession.getState().user) {
      navigate("/login", { state: { returnTo: "/wallet/fund" } });
      return;
    }
    if (openingRef.current) return;
    openingRef.current = true;
    const current = openAttempt.begin();
    setOpening(true);
    setOpenError(false);
    try {
      await openAccountBilling();
      // Opening a browser is not payment evidence. Do not report success.
    } catch {
      if (current()) setOpenError(true);
    } finally {
      openingRef.current = false;
      if (current()) setOpening(false);
    }
  }

  if (useMock()) {
    return (
      <Callout title={uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingUnavailableTitle)}>
        {uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingUnavailableBody)}
      </Callout>
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingTitle)}</CardTitle>
        <CardDescription>
          {uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingDescription)}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {user && (
          <p className="break-words text-sm">
            <Trans
              i18nKey={MESSAGE_KEYS.featuresWalletFundingAccountBillingSignInAs}
              components={{
                part1: (
                  <BidiIdentifier value={user.username} className="break-all" />
                ),
              }}
            />
          </p>
        )}
        <p className="text-sm text-muted-foreground">
          {uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingPricing)}
        </p>
        <Button onClick={openBilling} disabled={loading || opening}>
          <ExternalLink className="h-4 w-4" aria-hidden />
          {user
            ? uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingOpen)
            : uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingLogIn)}
        </Button>
        {openError && (
          <Callout role="alert" tone="destructive">
            {uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingOpenFailed)}
          </Callout>
        )}
        <p className="text-sm text-muted-foreground">
          {uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingAfterConfirmations)}
        </p>
        {user && (
          <Button variant="outline" onClick={checkBalance} disabled={checking}>
            <RefreshCw className="h-4 w-4" aria-hidden />
            {checking
              ? uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingChecking)
              : uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingRefresh)}
          </Button>
        )}
        <p role="status" className="text-sm text-muted-foreground">
          {messageKey === MESSAGE_KEYS.featuresWalletFundingAccountBillingRefreshed
            ? uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingRefreshed)
            : messageKey === MESSAGE_KEYS.featuresWalletFundingAccountBillingRefreshFailed
              ? uiT(MESSAGE_KEYS.featuresWalletFundingAccountBillingRefreshFailed)
              : ""}
        </p>
      </CardContent>
    </Card>
  );
}
