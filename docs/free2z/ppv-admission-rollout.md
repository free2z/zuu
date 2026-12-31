# Pay-per-view admission and rollout

A viewer confirms the price and initial reservation before joining. Send
`expected_actor_id`, a stable `admission_idempotency_key` UUID, and the
approved `price_per_minute`. A new offer needs fresh confirmation. A missing
key, actor or rate requires a client update. An older client that supplies
only the actor and key receives HTTP 409 before any hold or provider call.
The server checks the approved rate against the live offer.

The web clients obtain the provider session ID from live status to keep their
retry keys separate across sessions. Never mint a replacement key after a
timeout. Once an admission exists, the same key returns
`livestream_provider_outcome_unknown` instead of issuing a second participant.
Check the original admission and its ledger state before attempting another
join. A failed token request releases the funds. An unconfirmed release or
abandoned token has a bounded ledger expiry.

## Reservation and final charge

For a rate of *p* credits per minute and *m* authorized minutes the hold is
`ceil(p × m) + floor(m / 2)` credits. Admission starts with 30 minutes.
At 1.23 credits per minute it reserves 52 credits. A signed, bound departure
after 61 seconds uses two minutes and costs four credits, three for the
creator and one for the platform. Settlement returns the other 48 credits.

Each window starts at the original admission time plus the duration already
reserved. Five minutes before the end of a window the live sweep attempts to
extend the same hold by 30 minutes. It requires a signed join for the bound
participant, the same live host session, an active viewer account and funds for
the cumulative amount at the original rate. The maximum is 23 hours 30 minutes
per admission. The ledger expires a hold one hour after creation or its latest
extension, subject to a 24-hour lifetime. The ledger expiry task releases stale
holds, including those with no confirmed delivery.

A failed renewal retains access through the reserved window. A signed departure
or the end of unrenewed access schedules removal of that exact participant.
The minute sweep runs producer recovery first. Paid renewals and removals take
at most 50 work items and start work for at most five seconds or a fifth of the
room probe budget, whichever is less. Room probes use the rest of the same
budget. Run the sweep in autocommit mode. An enclosing transaction defers
paid maintenance because each lease and claim must commit before external
work. Request timeouts shrink with the remaining budget. Provider delays,
backlogs and in-flight calls can delay disconnection. They cannot increase the
authorized charge. Removal retries back off to 15 minutes and stop after
12 attempts for manual review.

## Release prerequisites

1. Publish matching clients, API, callback reader and workers as a coordinated
   release. Keep paid joins closed during the transition. The
   [settings below](#keep-paid-joins-closed) close them in this release. The
   release it replaces ignores the settings and admits viewers until the pause.
   Drain active paid viewers and reconcile outstanding delivery evidence. Check
   the provider as well as local meeting state because legacy participants may
   lack an admission.
2. Pause all writers, including the callback reader, before applying
   `dyte.0025_ppv_reservations`. Verify this externally before migration.
   Protocol 2 describes the participant format. It does not prove support for
   reservations. A deployment that cannot enforce the pause must block this
   migration.
3. Verify the migration, the reader's reservation modules, the original
   webhook routes and the matching API and worker builds before resuming.
   Run both the live sweep and the ledger expiry task. Keep the credit
   observation recovery task enabled.
4. Restore captured older processes only before migration starts. After that
   point repair forward with compatible readers and writers. Reversal is
   refused once new reservations or reconciliation records exist.
5. Confirm that an account outside the operator list receives the closed answer.
   Join a paid stream with an operator account, watch for two minutes and leave.
   Confirm the hold, the charge and the returned balance. Then open paid joins.

## Keep paid joins closed

| Environment setting | Meaning |
|---|---|
| `PPV_PAID_JOINS_OPEN` | Paid joins are open when it is absent or `true`. `false`, an empty value and an unreadable value close them. |
| `PPV_PAID_JOIN_OPERATOR_IDS` | Comma-separated account IDs that may still join while closed. Other entries are ignored. |

Set both before the release starts. The API checks them on each join, and a
process reads its environment once, so restart the API pods after a change.

A closed join returns HTTP 409 with code `livestream_paid_joins_closed` before
any hold or provider call. A key refused this way still works after joins open.
A request that is refused for another reason first, such as an outdated client
or a changed price, keeps that answer.

Free and subscriber streams, hosts, and the renewal, removal and settlement of
viewers already admitted continue. A viewer who leaves cannot rejoin until paid
joins open. A visible web page retries about every 30 seconds. Once joins open
it joins at the price its viewer confirmed, and asks again if the session or
price changed.

## Reconciliation

Use the read-only admin views to match an admission, its participant, signed
observation and ledger hold ID. A terminal hold moves to the usage journal.
Only the original open hold can be collected. A missing canonical binding
requests provider redelivery without a financial claim. Investigate unresolved
bindings against the provider's participant records. A username is insufficient
to attribute a charge.

- Inspect incomplete observations and use the audited
  [recovery procedure](../../py/free2z/README.md#ppv-platform-credit-sharing)
  only for a verified original delivery.
- Review nonzero `PpvCreditDelivery.uncollected_m2z` with its
  `collection_reason` and original interval. Amounts are in thousandths of a
  credit. Late, unreserved or repeated service cannot draw fresh funds.
- Review `LivestreamChargeReview` for broadcast host shortfalls and unreserved
  legacy departures. A null request means there is no supported price for
  automatic collection. Historical cash admissions retain their own terms
  and payee. Compare against existing cash receipts before any correction.
- Check overdue `PpvParticipantRetirement` rows and any
  `review_required_at` marker. Confirm the exact provider participant has
  been removed before resolving the incident. No review row authorizes a debit.
