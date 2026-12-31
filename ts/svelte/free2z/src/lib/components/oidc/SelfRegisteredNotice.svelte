<script lang="ts">
  /**
   * The consent-screen notice for an app that registered itself through the
   * open registration endpoint: nobody has checked its name or developer, so
   * the page says so and shows where the access goes.
   *
   * `host` comes from the backend already written as a browser writes it
   * (ASCII, lowercase) and is shown whole, never shortened.
   */
  import { tStore as t } from "$lib/i18n";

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
    <p>
      {kind === "https"
        ? $t(
            "oauth.selfRegistered.site",
            "If you allow access, it is sent to this site:",
          )
        : $t(
            "oauth.selfRegistered.device",
            "If you allow access, it is sent to an app on this device:",
          )}
      <strong
        class="block font-mono break-all"
        dir="ltr"
        data-testid="oauth-self-registered-host"
      >
        {host}
      </strong>
    </p>
    <p>
      {$t(
        "oauth.selfRegistered.check",
        "Continue only if you started this connection yourself and recognize where it goes.",
      )}
    </p>
  {/if}
</div>
