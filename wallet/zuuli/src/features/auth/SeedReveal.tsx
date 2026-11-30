import { useTranslation as useUiTranslation } from "react-i18next";
import { MESSAGE_KEYS } from "@/i18n/messages";
// Recovery-phrase backup gate.
//
// The phrase is the identity — whoever holds it *is* the account. So we blur it
// until the user deliberately reveals it, surface a hard-to-miss warning, and
// only allow continuing after they confirm they have written it down. The
// phrase is never copied to the clipboard automatically and never logged.

import { useState } from "react";
import { AlertTriangle, Check, Eye, EyeOff, ShieldAlert } from "lucide-react";
import { Callout } from "@/components/ui/callout";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { cn } from "@/lib/utils";

interface SeedRevealProps {
  seedPhrase: string;
  onConfirm: () => void | Promise<void>;
  onDismiss: () => void;
  confirming?: boolean;
  error?: string | null;
}

export function SeedReveal({
  seedPhrase,
  onConfirm,
  onDismiss,
  confirming = false,
  error,
}: SeedRevealProps) {
  const { t: uiT } = useUiTranslation();

  const [revealed, setRevealed] = useState(false);
  const [acknowledged, setAcknowledged] = useState(false);
  const words = seedPhrase.trim().split(/\s+/);

  return (
    <div className="animate-slide-up space-y-5">
      <Callout
        icon={ShieldAlert}
        title={uiT(
          MESSAGE_KEYS.featuresAuthSeedRevealThisRecoveryPhraseIsYourIdentity,
        )}
      >
        <p className="text-muted-foreground">
          {uiT(
            MESSAGE_KEYS.featuresAuthSeedRevealWriteTheseWordsDownInOrderAnd,
            { count: words.length },
          )}
        </p>
      </Callout>

      <div className="relative">
        <ol
          className={cn(
            "grid grid-cols-2 gap-2 sm:grid-cols-3",
            !revealed && "pointer-events-none select-none blur-md",
          )}
          // Recovery words must never enter an accessibility snapshot or be
          // spoken aloud by assistive technology in a public setting.
          aria-hidden="true"
        >
          {words.map((word, i) => (
            <li
              key={`${i}-${word}`}
              className="flex items-center gap-2 rounded-md border border-border bg-background/60 px-3 py-2"
            >
              <span className="w-5 shrink-0 text-end font-mono text-xs text-muted-foreground">
                {i + 1}
              </span>
              <span className="wrap-anywhere min-w-0 font-mono text-sm">
                {word}
              </span>
            </li>
          ))}
        </ol>

        {!revealed && (
          <div className="absolute inset-0 grid place-items-center rounded-lg bg-background/40 backdrop-blur-[2px]">
            <button
              type="button"
              onClick={() => setRevealed(true)}
              className="min-tap inline-flex items-center gap-2 rounded-full border border-border bg-card px-4 py-2 text-sm font-medium transition-colors hover:bg-secondary focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
              aria-label={uiT(
                MESSAGE_KEYS.featuresAuthSeedRevealRevealRecoveryPhrase,
              )}
            >
              <Eye className="h-4 w-4" aria-hidden />
              {uiT(MESSAGE_KEYS.featuresAuthSeedRevealTapToReveal)}
            </button>
          </div>
        )}
      </div>

      {revealed && (
        <div className="flex items-center justify-between animate-fade-in">
          <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <AlertTriangle className="h-3.5 w-3.5 text-warning" aria-hidden />
            {uiT(MESSAGE_KEYS.featuresAuthSeedRevealNeverShareThisNoOneFrom2Z)}
          </p>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => {
              setRevealed(false);
              setAcknowledged(false);
              onDismiss();
            }}
          >
            <EyeOff className="h-4 w-4" aria-hidden />
            {uiT(MESSAGE_KEYS.featuresAuthSeedRevealHide)}
          </Button>
        </div>
      )}

      <Separator />

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      <label className="min-h-11 flex cursor-pointer items-start gap-3 text-sm">
        <input
          type="checkbox"
          checked={acknowledged}
          onChange={(e) => setAcknowledged(e.target.checked)}
          disabled={!revealed || confirming}
          className="mt-0.5 h-4 w-4 accent-[hsl(var(--primary))] disabled:opacity-40"
        />
        <span className={cn(!revealed && "text-muted-foreground")}>
          {uiT(
            MESSAGE_KEYS.featuresAuthSeedRevealIHaveWrittenDownMyRecoveryPhrase,
          )}
        </span>
      </label>

      <Button
        type="button"
        size="lg"
        className="w-full"
        disabled={!acknowledged || confirming}
        onClick={() => void onConfirm()}
      >
        <Check className="h-4 w-4" aria-hidden />
        {confirming
          ? uiT(MESSAGE_KEYS.featuresAuthSeedRevealSavingConfirmation)
          : uiT(MESSAGE_KEYS.featuresAuthSeedRevealISavedItContinue)}
      </Button>
    </div>
  );
}
