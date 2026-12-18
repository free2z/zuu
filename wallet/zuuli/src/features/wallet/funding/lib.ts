import { translate } from "@/i18n/translate";
import { MESSAGE_KEYS } from "@/i18n/messages";
// Shared constants + helpers for the 2Z platform-credit feature.
//
// 2Z ("Tuzi") is a prepaid platform credit, not a currency — it has a
// purchase price but no cash-out or exchange value. Real purchases take place
// on the Free2Z account website. This client reads
// the resulting account balance; it does not infer credit from a payment or
// browser return. Pack and quote helpers below support the explicit dev demo.

import { parseZecToZatoshis, TUZIS_PER_USD } from "@/lib/format";
import type { PricingQuote, TuziTransaction } from "@/lib/api/types";
import {
  CreditCard,
  Gift,
  Sparkles,
  Star,
  Video,
  Coins,
  type LucideIcon,
} from "lucide-react";
import type { BadgeProps } from "@/components/ui/badge";

/** Preset buy packs, in 2Z. */
export const BUY_PACKS = [500, 2_000, 5_000, 10_000] as const;

/** Preset tip amounts, in 2Z. */
export const TIP_PRESETS = [100, 500, 1_000, 2_500] as const;

/** Validate the backend's exact ZEC quote before balance checks or confirmation. */
export function zatoshisFromQuote(
  quote: Pick<PricingQuote, "zec_amount">,
): number | null {
  return parseZecToZatoshis(quote.zec_amount);
}

// ── Transaction presentation ────────────────────────────────────────────────

type Kind = NonNullable<TuziTransaction["kind"]>;

interface KindMeta {
  label: string;
  icon: LucideIcon;
  badge: NonNullable<BadgeProps["variant"]>;
}

const KIND_META: Record<Kind, KindMeta> = {
  buy: {
    get label() {
      return translate(MESSAGE_KEYS.featuresWalletFundingLibPurchase);
    },
    icon: CreditCard,
    badge: "success",
  },
  donate: {
    get label() {
      return translate(MESSAGE_KEYS.featuresWalletFundingLibTip);
    },
    icon: Gift,
    badge: "default",
  },
  ai: {
    get label() {
      return translate(MESSAGE_KEYS.fundingAi);
    },
    icon: Sparkles,
    badge: "default",
  },
  ppv: {
    get label() {
      return translate(MESSAGE_KEYS.fundingPayPerView);
    },
    icon: Video,
    badge: "ppv",
  },
  subscribe: {
    get label() {
      return translate(MESSAGE_KEYS.featuresWalletFundingLibSubscription);
    },
    icon: Star,
    badge: "sub",
  },
};

export function kindMeta(kind?: Kind): KindMeta {
  return (
    (kind && Object.prototype.hasOwnProperty.call(KIND_META, kind)
      ? KIND_META[kind as Kind]
      : undefined) ?? {
      label: translate(MESSAGE_KEYS.featuresWalletFundingLibActivity),
      icon: Coins,
      badge: "secondary" as const,
    }
  );
}

/** ai gets a distinct violet tone even though it shares the default badge slot. */
export function kindIconClass(kind?: Kind): string {
  switch (kind) {
    case "buy":
      return "bg-success/10 text-success";
    case "donate":
      return "bg-primary/10 text-link";
    case "ai":
      return "bg-secondary text-muted-foreground";
    case "ppv":
      return "bg-warning/10 text-warning";
    case "subscribe":
      return "bg-info/10 text-info";
    default:
      return "bg-secondary text-muted-foreground";
  }
}

// ── Card-purchase issuance proof ────────────────────────────────────────────

/**
 * Exact m2Z the backend proves was issued for a card purchase, or null when
 * issuance is unproven. Mirrors the website's billing history: only a row with
 * status "credited", credited === true and a digit-string credited_m2z counts.
 * The nominal `tuzis_credited` is never used as proof, so an unproven
 * historical purchase renders as unavailable — never as zero or a success.
 */
export function provenIssuedM2z(
  t: Pick<TuziTransaction, "status" | "credited" | "credited_m2z">,
): bigint | null {
  return t.status === "credited" &&
    t.credited === true &&
    typeof t.credited_m2z === "string" &&
    /^\d+$/.test(t.credited_m2z)
    ? BigInt(t.credited_m2z)
    : null;
}

/** m2Z (1/1000 2Z) → 2Z for display with `formatTuzis` (three decimals). */
export function m2zToTuzis(m2z: bigint): number {
  return Number(m2z / 1000n) + Number(m2z % 1000n) / 1000;
}

/** cents → whole 2Z. tuzis_credited is already in 2Z, but keep the unit clear. */
export const TUZIS_PER_CENT = TUZIS_PER_USD / 100; // === 1
