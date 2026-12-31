<script lang="ts">
  /**
   * The consent-screen notice for an app that registered itself through the
   * open registration endpoint: nobody has checked its name or developer, so
   * the page says so and shows where the access goes.
   */
  import { tStore as t } from "$lib/i18n";
  import RedirectDestination from "$lib/components/oidc/RedirectDestination.svelte";

  /** Omitted where approving sends nothing to the app directly. */
  export let host: string | null | undefined = undefined;
  export let kind: string | null | undefined = undefined;
</script>

<div
  class="space-y-2 rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm"
  role="note"
  data-testid="oauth-self-registered"
>
  <p class="font-semibold">
    {$t("oauth.selfRegistered.title", "Unverified app")}
  </p>
  <p>
    {$t(
      "oauth.selfRegistered.body",
      "This app registered itself. Free2Z has not checked its name or who made it.",
    )}
  </p>
  {#if host}
    <RedirectDestination {host} {kind} />
    <p>
      {$t(
        "oauth.selfRegistered.check",
        "Continue only if you started this connection yourself and recognize where it goes.",
      )}
    </p>
  {/if}
</div>
