// Create / restore onboarding, shown when no wallet is initialized.
import { useTranslation } from "react-i18next";
import { MESSAGE_KEYS } from "@/i18n/messages";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Eye,
  EyeOff,
  Loader2,
  PlusCircle,
  RotateCcw,
  ShieldAlert,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatHeight } from "@/lib/format";
import { wallet } from "@/lib/wallet/bridge";
import { isSupportedBip39WordCount } from "@/lib/wallet/mnemonic";
import type { WalletCreated } from "@/lib/wallet/types";
import { useWallet } from "@/store/wallet";
import { cn } from "@/lib/utils";
import {
  SensitiveSeedSession,
  walletSensitiveSeedAuthority,
} from "@/lib/wallet/sensitive-seed";
import { useSensitiveMnemonicEntry } from "@/lib/wallet/sensitive-entry";

export function Onboarding() {
  const { t } = useTranslation();
  const bootstrap = useWallet((s) => s.bootstrap);
  const status = useWallet((s) => s.status);
  const activeWallet = useWallet((s) => s.activeWallet);
  const [created, setCreated] = useState<WalletCreated | null>(null);
  const resumableCreated =
    status?.backupRequired &&
    activeWallet?.id === status.activeWalletId &&
    activeWallet.birthdayHeight !== null
      ? {
          walletId: activeWallet.id,
          birthdayHeight: activeWallet.birthdayHeight,
        }
      : null;
  const backupWallet = created ?? resumableCreated;

  if (backupWallet) {
    return <SeedReveal created={backupWallet} onDone={() => void bootstrap()} />;
  }

  // Never offer another create/restore operation over a native wallet that
  // says its backup is pending but lacks a coherent active inventory entry.
  if (status?.backupRequired) {
    return (
      <Card className="mx-auto max-w-lg rounded-xl">
        <CardHeader>
          <CardTitle className="text-base">Wallet backup unavailable</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-sm text-muted-foreground">
            ZUULI could not verify which wallet needs backup. Reload the wallet
            identity before continuing.
          </p>
          <Button type="button" variant="outline" onClick={() => void bootstrap()}>
            Retry wallet identity
          </Button>
        </CardContent>
      </Card>
    );
  }

  // Create/restore authority is available only after a coherent native
  // snapshot positively proves that no wallet exists. A missing status is an
  // unknown identity, not an empty one, and an initialized status must never
  // reach setup even if a caller mounts this component directly.
  if (!status || status.initialized) {
    return (
      <Card className="mx-auto max-w-lg rounded-xl">
        <CardHeader>
          <CardTitle className="text-base">Wallet identity unavailable</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-sm text-muted-foreground">
            ZUULI could not verify whether a wallet already exists. Create and
            restore stay unavailable until the wallet identity is verified.
          </p>
          <Button type="button" variant="outline" onClick={() => void bootstrap()}>
            Retry wallet identity
          </Button>
        </CardContent>
      </Card>
    );
  }

  return (
    <div className="mx-auto max-w-lg space-y-6">
      <div className="space-y-2 text-center">
        <h1 className="text-2xl font-bold tracking-tight md:text-3xl">
          Set up your Zcash wallet
        </h1>
        <p className="text-sm text-muted-foreground">
          Create a brand-new shielded wallet, or restore one from a seed phrase.
          Your keys never leave this device.
        </p>
      </div>

      <a className="min-tap inline-flex text-link underline" href="/wallet/move">{t(MESSAGE_KEYS.phoneTitle)}</a>
      <Tabs defaultValue="create">
        <TabsList className="grid w-full grid-cols-2">
          <TabsTrigger value="create">Create new</TabsTrigger>
          <TabsTrigger value="restore">Restore</TabsTrigger>
        </TabsList>

        <TabsContent value="create">
          <CreatePane onCreated={setCreated} />
        </TabsContent>
        <TabsContent value="restore">
          <RestorePane onRestored={() => void bootstrap()} />
        </TabsContent>
      </Tabs>
    </div>
  );
}

function CreatePane({ onCreated }: { onCreated: (w: WalletCreated) => void }) {
  const [busy, setBusy] = useState(false);

  const onCreate = useCallback(async () => {
    setBusy(true);
    try {
      const w = await wallet.createWallet();
      onCreated(w);
      await useWallet.getState().refreshWalletIdentity(w.walletId);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Couldn't create wallet");
    } finally {
      setBusy(false);
    }
  }, [onCreated]);

  return (
    <Card className="rounded-xl">
      <CardHeader>
        <CardTitle className="text-base">Create a new wallet</CardTitle>
      </CardHeader>
      <CardContent className="space-y-5">
        <p className="text-sm text-muted-foreground">
          New wallets always use a 24-word recovery phrase generated by the
          native wallet engine.
        </p>

        <Button
          type="button"
          variant="zec"
          size="lg"
          className="w-full"
          onClick={onCreate}
          disabled={busy}
        >
          {busy ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <PlusCircle className="h-4 w-4" />
          )}
          Create wallet
        </Button>
      </CardContent>
    </Card>
  );
}

export function RestorePane({ onRestored }: { onRestored: () => void }) {
  const [seed, setSeed] = useState("");
  const [birthday, setBirthday] = useState("");
  const [reveal, setReveal] = useState(false);
  const [busy, setBusy] = useState(false);
  const clearSeed = useCallback(() => {
    setSeed("");
    setReveal(false);
  }, []);
  const sensitiveEntry = useSensitiveMnemonicEntry(
    "zuuliRestore",
    true,
    clearSeed,
  );

  const wordCount = seed.trim() ? seed.trim().split(/\s+/).length : 0;
  const validWordCount = isSupportedBip39WordCount(wordCount);

  const onRestore = useCallback(async () => {
    const phrase = seed.trim().replace(/\s+/g, " ");
    if (!validWordCount) {
      toast.error("A recovery phrase must have 12, 15, 18, 21, or 24 words");
      return;
    }
    const height = birthday.trim() ? Number(birthday.trim()) : undefined;
    if (height !== undefined && (!Number.isFinite(height) || height < 0)) {
      toast.error("Birthday height must be a positive number");
      return;
    }
    setBusy(true);
    try {
      const res = await wallet.restoreWallet(phrase, height);
      if (res.success) {
        void sensitiveEntry.clear();
        await useWallet.getState().refreshWalletIdentity(res.walletId);
        toast.success("Wallet restored");
        onRestored();
      } else {
        toast.error("Restore failed");
      }
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Restore failed");
    } finally {
      setBusy(false);
    }
  }, [seed, birthday, validWordCount, onRestored, sensitiveEntry]);

  return (
    <Card className="rounded-xl">
      <CardHeader>
        <CardTitle className="text-base">Restore from seed phrase</CardTitle>
      </CardHeader>
      <CardContent className="space-y-5">
        <div className="space-y-1.5">
          <div className="flex items-center justify-between">
            <Label htmlFor="seed">Recovery phrase</Label>
            <button
              type="button"
              onClick={() => setReveal((r) => !r)}
              disabled={!sensitiveEntry.editable}
              className="min-tap inline-flex items-center gap-1 rounded-md text-xs text-muted-foreground hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
              aria-pressed={reveal}
            >
              {reveal ? (
                <>
                  <EyeOff className="h-3.5 w-3.5" /> Hide
                </>
              ) : (
                <>
                  <Eye className="h-3.5 w-3.5" /> Show
                </>
              )}
            </button>
          </div>
          <Textarea
            id="seed"
            value={seed}
            onChange={(e) => setSeed(e.target.value)}
            disabled={!sensitiveEntry.editable || busy}
            placeholder="Enter your recovery phrase, separated by spaces"
            spellCheck={false}
            autoComplete="off"
            autoCapitalize="none"
            autoCorrect="off"
            className={cn(
              "min-h-[104px] resize-none font-mono",
              !reveal &&
                seed &&
                "[-webkit-text-security:disc] [text-security:disc]",
            )}
          />
          {!sensitiveEntry.editable ? (
            <div className="flex items-center justify-between gap-3 text-xs text-muted-foreground">
              <span>
                {sensitiveEntry.error ?? "Securing recovery-phrase entry…"}
              </span>
              {sensitiveEntry.error ? (
                <button
                  type="button"
                  className="min-tap rounded-md underline"
                  onClick={() => void sensitiveEntry.retry()}
                >
                  Retry
                </button>
              ) : null}
            </div>
          ) : null}
          <div className="flex items-center justify-between text-xs">
            <span className="text-muted-foreground">
              Words are never sent anywhere but the local wallet engine.
            </span>
            {seed.trim() ? (
              <span
                className={cn(
                  "bidi-number tabular-nums",
                  validWordCount ? "text-success" : "text-muted-foreground",
                )}
              >
                {wordCount} words
              </span>
            ) : null}
          </div>
        </div>

        <div className="space-y-1.5">
          <Label htmlFor="birthday">
            Birthday height{" "}
            <span className="text-muted-foreground">(optional)</span>
          </Label>
          <Input
            id="birthday"
            value={birthday}
            onChange={(e) => setBirthday(e.target.value.replace(/[^\d]/g, ""))}
            inputMode="numeric"
            placeholder="e.g. 2600000"
            className="bidi-number tabular-nums"
          />
          <p className="text-xs text-muted-foreground">
            The block height the wallet was created at. Speeds up the initial
            scan — leave blank to scan from the sapling activation.
          </p>
        </div>

        <Button
          type="button"
          variant="secondary"
          size="lg"
          className="w-full"
          onClick={onRestore}
          disabled={busy || !sensitiveEntry.editable || !validWordCount}
        >
          {busy ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <RotateCcw className="h-4 w-4" />
          )}
          Restore wallet
        </Button>
      </CardContent>
    </Card>
  );
}

function SeedReveal({
  created,
  onDone,
}: {
  created: WalletCreated;
  onDone: () => void;
}) {
  const [seedPhrase, setSeedPhrase] = useState<string | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // React state is not a synchronous exclusion primitive: two clicks in the
  // same render can both observe `busy === false`. Keep the native reveal and
  // acknowledgement ceremonies globally single-flight for this view.
  const operationInFlight = useRef(false);
  const session = useRef<SensitiveSeedSession | null>(null);
  if (!session.current) {
    session.current = new SensitiveSeedSession(
      walletSensitiveSeedAuthority,
      setSeedPhrase,
    );
  }
  const words = seedPhrase?.trim().split(/\s+/) ?? [];

  const hide = useCallback(() => {
    session.current?.clear();
    setConfirmed(false);
  }, []);

  useEffect(() => {
    const onVisibility = () => {
      if (document.visibilityState !== "visible") hide();
    };
    window.addEventListener("blur", hide);
    window.addEventListener("pagehide", hide);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("blur", hide);
      window.removeEventListener("pagehide", hide);
      document.removeEventListener("visibilitychange", onVisibility);
      session.current?.clear();
    };
  }, [hide]);

  const reveal = useCallback(async () => {
    if (operationInFlight.current) return;
    operationInFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      await session.current!.reveal((token) =>
        wallet.getBackupSeedPhrase(created.walletId, token),
      );
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : "Couldn't reveal recovery phrase",
      );
    } finally {
      operationInFlight.current = false;
      setBusy(false);
    }
  }, [created.walletId]);

  const finish = useCallback(async () => {
    if (!confirmed || operationInFlight.current) return;
    operationInFlight.current = true;
    hide();
    setBusy(true);
    try {
      await wallet.confirmWalletBackup(created.walletId);
      onDone();
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : "Couldn't save backup confirmation",
      );
    } finally {
      operationInFlight.current = false;
      setBusy(false);
    }
  }, [confirmed, created.walletId, hide, onDone]);

  return (
    <div className="mx-auto max-w-lg space-y-6">
      <div className="space-y-2 text-center">
        <div className="mx-auto grid h-12 w-12 place-items-center rounded-full bg-zec/10 text-zec">
          <ShieldAlert className="h-6 w-6" />
        </div>
        <h1 className="text-2xl font-bold tracking-tight">
          Back up your recovery phrase
        </h1>
        <p className="text-sm text-muted-foreground">
          Authenticate, then write the recovery words down in order and store
          them offline.
        </p>
      </div>

      <Card className="rounded-xl border-zec/40">
        <CardContent className="space-y-4 p-6">
          <div className="flex items-start gap-3 rounded-lg border border-zec/30 bg-zec/10 p-3 text-sm">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-zec" />
            <p className="text-foreground/90">
              This phrase is the <strong>only</strong> backup of your funds.
              Anyone who sees it can take your ZEC. ZUULI can never recover it
              for you.
            </p>
          </div>

          <div className="relative">
            <ol
              className="grid grid-cols-2 gap-2 sm:grid-cols-3"
              aria-hidden="true"
            >
              {words.map((word, i) => (
                <li
                  key={i}
                  className="flex items-center gap-2 rounded-lg border border-border bg-background/50 px-3 py-2"
                >
                  <span className="w-5 shrink-0 text-end text-xs bidi-number tabular-nums text-muted-foreground">
                    {i + 1}
                  </span>
                  <span className="font-mono text-sm">{word}</span>
                </li>
              ))}
            </ol>

            {!seedPhrase ? (
              <button
                type="button"
                onClick={() => void reveal()}
                disabled={busy}
                className="min-h-24 w-full rounded-lg border border-border bg-secondary/40 text-sm font-medium focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
              >
                <span className="flex items-center justify-center gap-2">
                  {busy ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Eye className="h-4 w-4" />
                  )}
                  {busy ? "Authenticating…" : "Authenticate to reveal phrase"}
                </span>
              </button>
            ) : null}
          </div>

          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span>Birthday height {formatHeight(created.birthdayHeight)}</span>
            {seedPhrase ? (
              <button
                type="button"
                onClick={hide}
                className="min-tap inline-flex items-center gap-1"
              >
                <EyeOff className="h-3.5 w-3.5" /> Hide phrase
              </button>
            ) : null}
          </div>

          {error ? (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          ) : null}

          <label className="min-h-11 flex cursor-pointer items-start gap-2.5 rounded-lg border border-border p-3 text-sm">
            <input
              type="checkbox"
              checked={confirmed}
              onChange={(e) => setConfirmed(e.target.checked)}
              disabled={!seedPhrase || busy}
              className="mt-0.5 h-4 w-4 accent-zec"
            />
            <span>
              I've written down my recovery phrase and stored it somewhere safe.
            </span>
          </label>

          <Button
            type="button"
            variant="zec"
            size="lg"
            className="w-full"
            disabled={!confirmed || busy}
            onClick={() => void finish()}
          >
            I've saved it — open my wallet
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}
