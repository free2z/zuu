<script lang="ts">
  // The join endpoint holds the quoted reserve. Only delivered time is billed.
  import { authStore } from "$lib/stores/auth";
  import { Button } from "$lib/components/ui/button";
  import * as Dialog from "$lib/components/ui/dialog";
  import InsufficientFunds from "$lib/components/InsufficientFunds.svelte";
  import {
    compareDecimalText,
    formatDecimalText,
    makeInsufficientFunds,
  } from "$lib/insufficient-funds";
  import { ppvJoinThreshold } from "$lib/ppv-join-threshold.js";
  import { locale, tStore as t } from "$lib/i18n";

  export let price: number | string | null;
  export let open = false;
  export let onOpenChange: (open: boolean) => void = () => {};
  export let onSuccess: () => void = () => {};

  $: user = $authStore.creator;
  $: balance = user?.tuzis ?? "0";
  $: priceText = price === null ? "" : String(price);
  $: validPrice = price !== null && compareDecimalText(priceText, "0") > 0;
  // The same reserve the server's join gate applies (dyte/views.py).
  $: reserve = validPrice ? ppvJoinThreshold(priceText) : null;
  $: reserveText = reserve === null ? "" : String(reserve);
  $: canJoin =
    reserve !== null && compareDecimalText(balance, reserveText) >= 0;

  function formatAmount(value: string | number | null) {
    return formatDecimalText(value ?? "0", $locale, 3);
  }

  function handleOpenChange(nextOpen: boolean) {
    open = nextOpen;
    onOpenChange(nextOpen);
  }

  function startWatching() {
    handleOpenChange(false);
    onSuccess();
  }
</script>

<Dialog.Root bind:open onOpenChange={handleOpenChange}>
  <Dialog.Content class="max-h-[90dvh] overflow-y-auto">
    <Dialog.Header>
      <Dialog.Title>
        {$t("stream.types.payPerView", "Pay per view")}
      </Dialog.Title>
      <Dialog.Description>
        {$t(
          "stream.ppv.description",
          "This is a Pay-Per-View stream. You will be charged per minute while watching.",
        )}
      </Dialog.Description>
    </Dialog.Header>

    <div class="py-4">
      <p class="mb-4 text-lg">
        {$t("stream.ppv.pricePerMinute", "Price: {amount} 2Z per minute", {
          amount: validPrice
            ? formatAmount(priceText)
            : $t("stream.ppv.priceUnavailable", "unavailable"),
        })}
      </p>

      {#if reserve !== null}
        <p class="mb-2 text-sm text-muted-foreground" data-testid="ppv-reserve">
          {$t(
            "stream.ppv.entryReserve",
            "Joining reserves {amount} 2Z for 30 minutes. Five minutes before each limit we try to reserve another 30 minutes automatically. If renewal fails, access ends when the reserved time runs out. The limit is 23 h 30 min per join. You pay for each minute started, rounded up to whole 2Z in total, plus 1 2Z per pair of minutes. Unused funds are released after your departure is processed or the hold expires.",
            { amount: formatAmount(reserveText) },
          )}
        </p>
      {/if}

      {#if user && reserve !== null}
        <p class="mb-2 text-sm text-muted-foreground">
          {$t("pageActions.donate.balance", "Your balance")}: {formatAmount(
            balance,
          )} 2Z
        </p>

        {#if !canJoin}
          <InsufficientFunds
            funds={makeInsufficientFunds(reserveText, balance, "stream_join")}
          />
        {/if}
      {:else if !user}
        <p class="text-sm text-muted-foreground">
          {$t("stream.ppv.loginRequired", "Please log in to unlock.")}
        </p>
      {/if}
    </div>

    <Dialog.Footer>
      <Button variant="outline" onclick={() => handleOpenChange(false)}>
        {$t("common.cancel", "Cancel")}
      </Button>
      {#if user && reserve !== null}
        <!-- The server checks available funds after refreshing the quote. -->
        {#if canJoin}
          <Button onclick={startWatching} data-testid="ppv-start-watching">
            {$t("stream.ppv.startWatching", "Start Watching")}
          </Button>
        {:else}
          <Button
            variant="secondary"
            onclick={startWatching}
            data-testid="ppv-retry-join"
          >
            {$t("creators.retry", "Try again")}
          </Button>
        {/if}
      {:else if !user}
        <Button href="/login">{$t("auth.logIn", "Log in")}</Button>
      {/if}
    </Dialog.Footer>
  </Dialog.Content>
</Dialog.Root>
