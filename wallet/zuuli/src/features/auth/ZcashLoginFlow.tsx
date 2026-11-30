import { useTranslation, useTranslation as useUiTranslation } from "react-i18next";
import { MESSAGE_KEYS } from "@/i18n/messages";
// The showpiece — Login with Zcash, rendered as an animated stepper.
//
// One <ZcashLoginFlow> owns the whole primary panel and swaps its body by
// phase: an initial call-to-action, the four-step crypto stepper, the
// create-identity + seed-backup detour, and success / error terminals.

import {
  AlertCircle,
  Check,
  Fingerprint,
  Loader2,
  RotateCw,
  Sparkles,
  ShieldAlert,
} from "lucide-react";
import { useEffect, useState } from "react";
import { auth } from "@/lib/api/free2z";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { Callout } from "@/components/ui/callout";
import { Button } from "@/components/ui/button";
import { BidiIdentifier } from "@/components/common/BidiIdentifier";
import { cn } from "@/lib/utils";
import { SeedReveal } from "./SeedReveal";
import { RestoreIdentity } from "./RestoreIdentity";
import type { LoginDestination } from "@/lib/auth/login-destination";
import {
  STEP_META,
  STEP_ORDER,
  useZcashLogin,
  type StepStatus,
} from "./useZcashLogin";

function StepIcon({ status }: { status: StepStatus }) {
  if (status === "done") {
    return (
      <span className="grid h-8 w-8 place-items-center rounded-full bg-success/10 text-success">
        <Check className="h-4 w-4" aria-hidden />
      </span>
    );
  }
  if (status === "active") {
    return (
      <span className="grid h-8 w-8 place-items-center rounded-full bg-primary/15 text-primary">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
      </span>
    );
  }
  if (status === "error") {
    return (
      <span className="grid h-8 w-8 place-items-center rounded-full bg-destructive/15 text-destructive">
        <AlertCircle className="h-4 w-4" aria-hidden />
      </span>
    );
  }
  return (
    <span className="grid h-8 w-8 place-items-center rounded-full border border-border bg-background/60 text-muted-foreground">
      <span className="h-1.5 w-1.5 rounded-full bg-current" />
    </span>
  );
}

function UsernameChoice({ error, onSubmit }: { error: string | null; onSubmit: (value: string) => void }) {
  const { t } = useTranslation();
  const [value, setValue] = useState("");
  const [result, setResult] = useState<{ input: string; username: string | null; status: string } | null>(null);
  useEffect(() => {
    let current = true;
    setResult(null);
    if (!value.trim()) return () => { current = false; };
    const timer = window.setTimeout(() => {
      void auth.usernameAvailability(value).then((response) => {
        if (current) setResult({ input: value, ...response });
      }).catch(() => {
        if (current) setResult({ input: value, username: value, status: "unavailable" });
      });
    }, 300);
    return () => { current = false; window.clearTimeout(timer); };
  }, [value]);
  const takenMessage = t(MESSAGE_KEYS.usernameTaken);
  const invalidMessage = t(MESSAGE_KEYS.usernameInvalid);
  const status = result?.input === value ? result.status : value.trim() ? "checking" : error === takenMessage ? "taken" : error === invalidMessage ? "invalid" : null;
  return <div className="space-y-4">
    <h2 className="text-lg font-semibold">{t(MESSAGE_KEYS.usernameTitle)}</h2>
    <p>{t(MESSAGE_KEYS.usernameDescription)}</p>
    <label htmlFor="zcash-username">{t(MESSAGE_KEYS.usernameLabel)}</label>
    <Input id="zcash-username" value={value} maxLength={150} onChange={(event) => setValue(event.target.value)} autoComplete="username" />
    <p className="text-sm text-muted-foreground">{t(MESSAGE_KEYS.usernameRules)}</p>
    {status ? (
      <p role="status">
        {status === "checking"
          ? t(MESSAGE_KEYS.usernameChecking)
          : status === "available"
            ? t(MESSAGE_KEYS.usernameAvailable)
            : status === "taken"
              ? t(MESSAGE_KEYS.usernameTaken)
              : status === "invalid"
                ? t(MESSAGE_KEYS.usernameInvalid)
                : t(MESSAGE_KEYS.usernameUnavailable)}
      </p>
    ) : null}
    <Button className="w-full" disabled={status !== "available"} onClick={() => { if (result && result.input === value && result.status === "available" && result.username !== null) onSubmit(result.username); }}>{t(MESSAGE_KEYS.usernameContinue)}</Button>
    <Button variant="outline" className="w-full" onClick={() => onSubmit("")}>{t(MESSAGE_KEYS.usernameSkip)}</Button>
  </div>;
}

export function ZcashLoginFlow({
  loginDestination = "/",
  onBusyChange,
}: {
  loginDestination?: LoginDestination;
  onBusyChange?: (busy: boolean) => void;
}) {
  const { t: uiT } = useUiTranslation();
  const flow = useZcashLogin(loginDestination);
  const {
    phase,
    steps,
    address,
    seedPhrase,
    error,
    start,
    showRestoreIdentity,
    cancelRestoreIdentity,
    restoreIdentity,
    createIdentity,
    revealSeedBackup,
    confirmSeedSaved,
    submitUsername,
    hideSeedBackup,
    retry,
  } = flow;

  useEffect(() => {
    const busy =
      phase === "running" ||
      phase === "restoring" ||
      phase === "creating" ||
      phase === "loadingSeed" ||
      phase === "confirmingBackup" ||
      phase === "success";
    onBusyChange?.(busy);
  }, [onBusyChange, phase]);

  // ── Initial call-to-action ────────────────────────────────────────────────
  if (phase === "idle") {
    return (
      <div className="space-y-4">
        <div className="flex items-center gap-3 rounded-lg border border-border bg-background/40 p-3">
          <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-secondary text-muted-foreground">
            <Fingerprint aria-hidden />
          </span>
          <p className="text-sm text-muted-foreground">
            {uiT(
              MESSAGE_KEYS.featuresAuthZcashLoginFlowYourKeySignsAOneTimeChallenge,
            )}
          </p>
        </div>
        <Button
          size="lg"
          className="w-full"
          onClick={() => {
            onBusyChange?.(true);
            start();
          }}
        >
          <Sparkles className="h-5 w-5" aria-hidden />
          {uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowContinue)}
        </Button>
      </div>
    );
  }

  if (phase === "backupRequired" || phase === "loadingSeed") {
    const loading = phase === "loadingSeed";
    return (
      <div className="animate-slide-up space-y-5">
        <Callout
          icon={ShieldAlert}
          title={uiT(
            MESSAGE_KEYS.featuresAuthZcashLoginFlowBackUpYourRecoveryPhrase,
          )}
        >
          <p className="text-muted-foreground">
            {uiT(
              MESSAGE_KEYS.featuresAuthZcashLoginFlowThisIdentityWasCreatedButItsRequired,
            )}
          </p>
        </Callout>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        <Button
          size="lg"
          className="w-full"
          disabled={loading}
          onClick={() => {
            onBusyChange?.(true);
            void revealSeedBackup();
          }}
        >
          {loading ? (
            <Loader2 className="h-5 w-5 animate-spin" aria-hidden />
          ) : (
            <Fingerprint className="h-5 w-5" aria-hidden />
          )}
          {loading
            ? uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowOpeningSecureBackup)
            : uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowRevealRecoveryPhrase)}
        </Button>
      </div>
    );
  }

  if (phase === "restoreIdentity" || phase === "restoring") {
    return (
      <RestoreIdentity
        restoring={phase === "restoring"}
        error={error}
        onCancel={cancelRestoreIdentity}
        onRestore={(...args) => {
          onBusyChange?.(true);
          return restoreIdentity(...args).finally(() => onBusyChange?.(false));
        }}
      />
    );
  }

  // ── No wallet yet — separate recovery from new identity creation ─────────
  if (phase === "needsWallet" || phase === "creating") {
    const creating = phase === "creating";
    return (
      <div className="animate-slide-up space-y-4">
        <div className="rounded-lg border border-border bg-background/40 p-3">
          <p className="text-sm font-medium">
            {uiT(
              MESSAGE_KEYS.featuresAuthZcashLoginFlowNoZcashIdentityOnThisDevice,
            )}
          </p>
          <p className="mt-1 text-sm text-muted-foreground">
            {uiT(
              MESSAGE_KEYS.featuresAuthZcashLoginFlowRestoreTheKeyAlreadyLinkedToYour,
            )}
          </p>
        </div>
        <Button
          size="lg"
          className="w-full"
          onClick={showRestoreIdentity}
          disabled={creating}
        >
          <Fingerprint className="h-5 w-5" aria-hidden />
          {uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowUseExistingIdentity)}
        </Button>

        <div className="flex items-center gap-3" aria-hidden>
          <span className="h-px flex-1 bg-border" />
          <span className="eyebrow text-muted-foreground">
            {uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowOr)}
          </span>
          <span className="h-px flex-1 bg-border" />
        </div>

        <div className="space-y-3 rounded-lg border border-warning/30 bg-warning/10 p-3">
          <p className="text-sm text-warning">
            {uiT(
              MESSAGE_KEYS.featuresAuthZcashLoginFlowANewKeyCreatesADistinctIdentity,
            )}
          </p>
          <Button
            size="lg"
            variant="outline"
            className="w-full"
            onClick={() => {
              onBusyChange?.(true);
              void createIdentity();
            }}
            disabled={creating}
          >
            {creating ? (
              <Loader2 className="h-5 w-5 animate-spin" aria-hidden />
            ) : (
              <Sparkles className="h-5 w-5" aria-hidden />
            )}
            {creating
              ? uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowCreatingIdentity)
              : uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowCreateNewIdentity)}
          </Button>
        </div>
      </div>
    );
  }

  // ── Freshly created — back up the recovery phrase before continuing ───────
  if ((phase === "seedReveal" || phase === "confirmingBackup") && seedPhrase) {
    return (
      <SeedReveal
        seedPhrase={seedPhrase}
        confirming={phase === "confirmingBackup"}
        error={error}
        onDismiss={hideSeedBackup}
        onConfirm={() => {
          onBusyChange?.(true);
          return confirmSeedSaved();
        }}
      />
    );
  }

  if (phase === "usernameChoice") {
    return <UsernameChoice error={error} onSubmit={submitUsername} />;
  }

  // ── Success terminal ──────────────────────────────────────────────────────
  if (phase === "success") {
    return (
      <div className="animate-fade-in space-y-4 py-6 text-center">
        <span className="mx-auto grid h-14 w-14 place-items-center rounded-full bg-success/10 text-success">
          <Check className="h-7 w-7" aria-hidden />
        </span>
        <div>
          <p className="text-lg font-semibold">
            {uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowIdentityVerified)}
          </p>
          <p className="text-sm text-muted-foreground">
            {uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowLoggingYouInToZUULI)}
          </p>
        </div>
      </div>
    );
  }

  // ── Running / error: the four-step stepper ────────────────────────────────
  return (
    <div className="animate-slide-up space-y-5">
      {address && (
        <div className="flex items-center justify-between rounded-lg border border-border bg-background/40 px-4 py-2.5">
          <span className="eyebrow text-muted-foreground">
            {uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowSigningAs)}
          </span>
          <BidiIdentifier
            value={address}
            shorten
            className="mono-id font-mono text-xs text-foreground"
          />
        </div>
      )}

      <ol
        className="space-y-1"
        aria-label={uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowLoginProgress)}
      >
        {STEP_ORDER.map((key, i) => {
          const status = steps[key];
          const meta = STEP_META[key];
          const isLast = i === STEP_ORDER.length - 1;
          return (
            <li key={key} className="relative flex gap-3 pb-4">
              {!isLast && (
                <span
                  className={cn(
                    "absolute start-4 top-9 h-[calc(100%-1.5rem)] w-px transition-colors ltr:-translate-x-1/2 rtl:translate-x-1/2",
                    status === "done" ? "bg-success/40" : "bg-border",
                  )}
                  aria-hidden
                />
              )}
              <StepIcon status={status} />
              <div className="min-w-0 flex-1 pt-1">
                <p
                  className={cn(
                    "text-sm font-medium transition-colors",
                    status === "pending" && "text-muted-foreground",
                    status === "error" && "text-destructive",
                  )}
                >
                  {meta.title}
                </p>
                {(status === "active" || status === "error") && (
                  <p className="mt-0.5 text-xs text-muted-foreground animate-fade-in">
                    {status === "error" ? error : meta.detail}
                  </p>
                )}
              </div>
              {status === "active" && (
                <Badge variant="default" className="h-fit self-start">
                  {uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowWorking)}
                </Badge>
              )}
            </li>
          );
        })}
      </ol>

      {phase === "error" && (
        <div className="space-y-3 animate-fade-in">
          <div
            role="alert"
            className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-sm text-destructive"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
            <span>
              {error === uiT(MESSAGE_KEYS.usernameSessionChanged)
                ? uiT(MESSAGE_KEYS.usernameSessionChanged)
                : (error ??
                    uiT(
                      MESSAGE_KEYS.featuresAuthZcashLoginFlowTheLoginCouldNotBeCompleted,
                    ))}
            </span>
          </div>
          <Button
            className="w-full"
            onClick={() => {
              onBusyChange?.(true);
              retry();
            }}
          >
            <RotateCw className="h-4 w-4" aria-hidden />
            {uiT(MESSAGE_KEYS.featuresAuthZcashLoginFlowTryAgain)}
          </Button>
        </div>
      )}
    </div>
  );
}
