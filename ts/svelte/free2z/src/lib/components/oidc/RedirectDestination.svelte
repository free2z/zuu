<script lang="ts">
  /**
   * Where the access goes if the person allows it. `host` comes from the
   * backend already written as a browser writes it (ASCII, lowercase) and is
   * shown whole, never shortened.
   */
  import { tStore as t } from "$lib/i18n";

  export let host: string;
  export let kind: string | null | undefined = undefined;
</script>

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
    data-testid="oauth-redirect-host"
  >
    {host}
  </strong>
</p>
