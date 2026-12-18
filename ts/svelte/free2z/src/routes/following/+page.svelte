<script lang="ts">
  import { tStore as t } from "$lib/i18n";
  import PageHeader from "$lib/components/PageHeader.svelte";
  import SeoHead from "$lib/components/SeoHead.svelte";
  import ZpageCard from "$lib/components/ZpageCard.svelte";
  import { Button } from "$lib/components/ui/button";
  import { followingHref } from "$lib/following.js";

  export let data;
</script>

<!-- A personal feed: never indexable, whatever page of it this is. -->
<SeoHead
  title="Following on Free2Z"
  description="New pages from the creators you follow and support."
  path={followingHref()}
  robots="noindex, nofollow"
/>

<PageHeader
  title={$t("following.title", "Following")}
  titleSuffix="."
  subtitle={$t(
    "following.subtitle",
    "New pages from the creators you follow and support.",
  )}
/>

<main
  class="container mx-auto max-w-7xl px-4 py-10"
  data-testid="following-feed"
>
  {#if data.stories.length}
    <div class="grid gap-x-8 gap-y-4 sm:grid-cols-2 sm:gap-y-12 lg:grid-cols-3">
      {#each data.stories as story (story.free2zaddr)}
        <ZpageCard {story} compactOnMobile={true} />
      {/each}
    </div>

    {#if data.isContinuation || data.nextHref}
      <nav
        class="mt-12 flex flex-wrap items-center justify-between gap-y-4 border-t border-dashed border-border pt-8"
        aria-label={$t("following.pagination", "Following pagination")}
      >
        {#if data.isContinuation}
          <Button
            variant="outline"
            href={followingHref()}
            class="min-h-11 sm:min-h-9"
          >
            {$t("following.newest", "← Newest")}
          </Button>
        {:else}
          <span></span>
        {/if}
        {#if data.nextHref}
          <Button
            variant="outline"
            href={data.nextHref}
            class="min-h-11 sm:min-h-9"
          >
            {$t("following.older", "Older →")}
          </Button>
        {/if}
      </nav>
    {/if}
  {:else}
    <div
      class="rounded-2xl border border-dashed border-border py-20 text-center"
      data-testid="following-empty"
    >
      <p class="text-lg text-muted-foreground">
        {#if data.failed}
          {$t(
            "following.unavailable",
            "Your feed is unavailable right now. Please try again shortly.",
          )}
        {:else if data.isContinuation}
          {$t("following.end", "You're all caught up.")}
        {:else}
          {$t(
            "following.empty",
            "Nothing here yet. Follow creators or become a member, and their new pages will show up here.",
          )}
        {/if}
      </p>
      <Button
        variant="outline"
        href="/creators"
        class="mt-6 min-h-11 sm:min-h-9"
      >
        {$t("following.findCreators", "Find creators")}
      </Button>
    </div>
  {/if}
</main>
