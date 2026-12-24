# Creator page reindex rollout

## Release 1: register only

`g12f.reindex_creator_pages` and its reclaim policy shipped in #1515. The task
processes stable primary-key batches and carries the creator account epoch in
every continuation. Each batch locks the creator row while validating the
epoch and deletion state.

The task is classified `NEVER` for automatic reclaim. Its downstream search
jobs can make paid OpenAI calls, so replaying a batch that already committed
can repeat charges. The database and queue operations also have no enforced
whole-task deadline. This does not claim exactly-once indexing, deduplicated
paid calls, or bounded retry cost.

## Release 2: the keep producer

`keep_account` transactionally defers that task with the creator id and the
`kt_account_epoch` the keep just bumped, and no longer stops after
`KEEP_REINDEX_LIMIT` pages. Each batch commits its successor job in the same
transaction as that batch's index jobs. A crash after a committed batch
leaves the successor queued, so the rest of the pages are not dropped.
Visibility and epoch checks are unchanged. A failure before that commit rolls
the batch back; automatic reclaim stays off so a replay cannot repeat paid
index calls.

Renewal re-arm is unchanged (#1837). Renewal metrics and deployment ordering
on #1305 stay open. The truncation log is gone because the keep no longer
truncates.
