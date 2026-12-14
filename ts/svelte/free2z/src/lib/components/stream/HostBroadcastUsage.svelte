<script lang="ts">
  /**
   * The broadcaster's own 2Z usage for the live broadcast (#1418). Mounted
   * only in the host dashboard while this tab holds the broadcast seat; the
   * endpoint is owner-only, so a viewer never sees it. All polling and
   * validation live in `$lib/utils/broadcast-usage`.
   */
  import { tStore as t, locale } from "$lib/i18n";
  import { dyteBroadcastUsageRetrieve } from "$lib/api/dyte/dyte";
  import { formatTuzisExact } from "$lib/utils/format-tuzis";
  import { formatDateTime } from "$lib/utils/date";
  import {
    broadcastRatePerMinute,
    pollBroadcastUsage,
    type BroadcastUsageView,
  } from "$lib/utils/broadcast-usage";

  let { username, viewers = 0 }: { username: string; viewers?: number } =
    $props();

  let view = $state<BroadcastUsageView>({ usage: null, error: false });

  $effect(() => {
    const owner = username;
    const handle = pollBroadcastUsage(
      (signal) =>
        dyteBroadcastUsageRetrieve(owner, { timeoutMs: null }, signal),
      (next) => (view = next),
    );
    return () => handle.stop();
  });

  let usage = $derived(view.usage);
  let amount = $derived(
    usage?.status === "available"
      ? formatTuzisExact(usage.amount, $locale)
      : null,
  );
  let updated = $derived(
    usage?.status === "available"
      ? formatDateTime(usage.asOf, $locale, {
          hour: "numeric",
          minute: "2-digit",
        })
      : null,
  );
  let rate = $derived(broadcastRatePerMinute(viewers));
</script>

<div
  data-testid="host-broadcast-usage"
  role="group"
  aria-label={$t("dashboard.stream.usage.label", "2Z used by this broadcast")}
  class="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 rounded-lg border border-white/10 bg-black/40 px-3 py-1.5 text-xs text-zinc-300"
  title={$t(
    "dashboard.stream.usage.hint",
    "Settled so far for this broadcast. Each viewer session is charged when it ends, so this is partial until the broadcast is over.",
  )}
>
  <span class="flex items-center gap-1 font-medium text-white">
    <span>{$t("dashboard.stream.usage.title", "Used")}</span>
    <span
      data-testid="host-broadcast-usage-amount"
      class="font-mono tabular-nums"
      aria-live="polite"
    >
      {#if amount !== null}
        {$t("dashboard.stream.usage.amount", "{amount} 2Z", { amount })}
      {:else if usage?.status === "unavailable"}
        {$t("dashboard.stream.usage.unavailable", "Not available yet")}
      {:else if view.error}
        {$t("dashboard.stream.usage.failed", "Could not load")}
      {:else}
        {$t("dashboard.stream.usage.loading", "Loading…")}
      {/if}
    </span>
  </span>
  <span class="text-zinc-500" data-testid="host-broadcast-usage-status">
    {#if amount !== null && view.error}
      {$t(
        "dashboard.stream.usage.stale",
        "Partial · last updated {time} · refresh failed",
        { time: updated ?? "" },
      )}
    {:else if amount !== null}
      {$t("dashboard.stream.usage.partial", "Partial · updated {time}", {
        time: updated ?? "",
      })}
    {/if}
  </span>
  <span class="text-zinc-400" data-testid="host-broadcast-usage-rate">
    {#if rate !== null}
      {$t(
        "dashboard.stream.usage.rateNow",
        "Rate: about {rate} 2Z/min now (1 2Z per 2 min per viewer)",
        { rate: formatTuzisExact(rate, $locale) },
      )}
    {:else}
      {$t("dashboard.stream.usage.rate", "Rate: 1 2Z per 2 min per viewer")}
    {/if}
  </span>
</div>
