<script lang="ts">
  import { QueryClientProvider } from "@tanstack/svelte-query";
  import type { QueryClient } from "@tanstack/svelte-query";
  import LiveIndicator from "$lib/components/stream/LiveIndicator.svelte";
  import type { LiveStatusResponse } from "$lib/services/stream";
  import { registerSsrQueryClientRelease } from "$lib/query-client";

  export let client: QueryClient;
  export let initialStatus: LiveStatusResponse;
  registerSsrQueryClientRelease(client);
</script>

<QueryClientProvider {client}>
  <LiveIndicator username="alice" {initialStatus} />
</QueryClientProvider>
