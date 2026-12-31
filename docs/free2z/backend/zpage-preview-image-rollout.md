# zPage preview image rollout

`zPage.body_image` stores the first eligible image in an article's body, used
as the preview when the creator set no featured image. A release that has the
column derives it on every save of the body. This page covers the first rollout
of that column (`g12f.0126` to `g12f.0128`), when releases with and without it
serve at the same time.

## What the migrations do

- `0126` adds the nullable column.
- `0127` does nothing. The backfill moved to `0128`.
- `0128` first changes the column's foreign key to `ON DELETE SET NULL`, then
  backfills.

With `ON DELETE SET NULL`, PostgreSQL clears a preview when its upload is
deleted, whichever release deletes it. The change needs a brief exclusive lock
on the page table and then the upload table. Page reads wait while an attempt
waits. There are 20 attempts, a second apart: the first ten wait up to 500 ms
for each lock and the rest up to 2 s. If all fail, `migrate` fails before any
pod is replaced and can be run again.

The backfill commits page by page. It writes a preview only if the page's body,
creator and stored preview are still what it read. If they are not, it reads
the page again. It touches no other column, so timestamps, feed order and
editor preconditions stay the same. An upload reference that cannot name a
stored file is skipped. If the backfill is stopped, run `migrate` again: pages
that already match are not written.

`0128` treats every database the same way, including one where an earlier form
of `0127` already stored previews.

## Rollout order

1. Run `migrate` while the previous release serves.
2. Roll out the website, API and every worker lane.
3. Confirm that no pod, job or host process of the previous release is left.
4. Run this once, as a detached job on the new release's image:

   ```sh
   python dj/free2z/manage.py reconcile_zpage_preview_images
   ```

   It prints `changed=<pages> contended=<pages>`. It exits unsuccessfully if
   some pages stayed locked or kept changing; run it again.
5. Run it a second time. `changed=0 contended=0` confirms that it converged.
   A creator who deletes an upload or changes its access between the two runs
   can leave a page to change, because a different image in the body becomes the
   first eligible one.

Step 4 is required. The previous release saves a body without updating the
preview, so a page it edits after the backfill has passed keeps the preview of
its old body, and a page it creates has none. Until step 4 such a card shows
the earlier picture or the default one. Every read still checks that the upload
is public, is an image and belongs to the page's creator, and that the page is
not for subscribers only.

After a rollback to a release without the column, repeat steps 3 to 5 once the
newer release is fully rolled out again. The migrations do not run a second
time.

Where the release being replaced already has the column, both releases keep the
preview up to date. Step 4 then changes only pages whose upload was deleted or
changed access, or pages saved under an earlier rule for reading image syntax.
