# Decisions

Why things are built the way they are. Check here before "fixing" something
that's actually deliberate.

## 1. Backend and both frontends are separate repos

Three repos (`Desiconnect`, `front_end_desiconnect`, `jorna-website`), three
independent deploy targets (Railway, App Store/TestFlight, Cloudflare Pages).
This backend is the schema/business-logic source of truth for both clients —
see `CLAUDE.md`. Tradeoff: a booking/pricing/escrow change usually needs
coordinated PRs across repos, and client docs describing this API can drift
from what the code actually does (this is exactly what `docs/API.md`
existing here, as the canonical version, is meant to reduce).

## 2. SQLite for dev/test, Postgres for staging and production

**Update 2026-09-28:** a staging Railway environment with its own Postgres
now sits between CI and production (docs/STAGING.md), so every migration
runs against real Postgres before production. The rest of this entry is the
original reasoning for keeping tests on SQLite, which still holds.

`app/config.py` defaults `DATABASE_URL` to a local SQLite file when unset.
Tests (`server/tests/test_api.py`) hardcode `sqlite:///./test.db` rather than
requiring a running Postgres — keeps the suite fast (~9s for 700+ tests) and
runnable with zero setup, including in CI. The cost: migrations only ever get
tested by actually running against production Postgres on deploy (see
`CLAUDE.md`'s Railway auto-deploy warning) — there's no dry-run environment.
Treat any migration as higher-risk than an ordinary code change for this
reason.

## 3. Two `alembic` setups exist; only `server/alembic/` is live

The root `alembic.ini`/`migrations/` predate the code being organized under
`server/` and were never deleted. Deleting them now is safe (nothing
references them — `railway.toml` points at `server/`) but hasn't been done
so this note exists instead; feel free to delete them in a cleanup PR if
you're already touching this area, but don't assume they're wired up if you
see them.

## 4. Root `src/`/Vite files are a dead Figma-Make prototype, not the web app

Predates `jorna-website` (the real, deployed Next.js frontend) and was never
removed. Same as #3 — safe to delete, not yet done, don't assume it's live.

## 5. Access tokens are short-lived and held in memory only; refresh tokens are longer-lived and rotate on use

See `docs/API.md`'s Auth section for the mechanics. The asymmetry (60 min
memory-only vs 30 day persisted-but-rotating) is deliberate: it bounds how
much damage a stolen access token can do (short window, never touches disk)
while keeping the actual attack surface — the refresh token — single-use per
rotation, so a stolen-then-used refresh token is detectable (the legitimate
client's next refresh attempt fails).

## 6. `/auth/forgot-password` always returns 200

Prevents using the endpoint to enumerate registered email addresses. Don't
"fix" this to return 404 for unknown emails.

## 7. Escrow auto-releases after a deadline if the client never confirms

`auto_release_due` (daily sweep, `docs/ARCHITECTURE.md`) exists so a vendor
who did the work isn't held hostage by a client who simply never opens the
app again. It's idempotent by filtering on booking status, so running it
more or less often than daily wouldn't change behavior, only latency.

## 8. Chatbot state is entirely client-held

The bundle-builder backend has no session store — every `/chatbot/step`
response's `state` is round-tripped by the client on the next call. This
keeps the backend stateless and horizontally scalable with zero session
affinity concerns, at the cost of every request needing the full state
payload. Don't add server-side session storage for this without a specific
reason (e.g. state size becoming a bandwidth problem) — it was avoided
deliberately.

## 9. CI lints for errors only (`E9,F821,F822,F823`), not full ruff defaults

Full default ruff rules currently flag ~830 pre-existing issues, almost all
style (unused imports, f-strings without placeholders) — not bugs. Gating CI
on all of them on day one would make the check something people learn to
ignore rather than trust. The narrow selection (syntax errors + undefined
names) currently passes clean and catches the class of error most likely to
actually break something. Widening this (or adding a formatter) is a
reasonable follow-up once the existing style issues are cleaned up
separately — see `docs/TESTING.md`.

## 10. The old root-level `AUTH_FLOW.md`, `BOOKING_FLOW.md`, `CHATBOT_FRONTEND.md`, `CHATBOT_SUMMARY.md`, `VENDOR_CATEGORIES.md` are superseded, not deleted

Their still-accurate content was folded into `docs/API.md` (auth token
mechanics, chatbot endpoints, booking/bundle flow, vendor categories) and
this file. They're kept for history rather than deleted outright — each now
has a pointer at the top to where its content lives now. Don't treat them as
current; if one says something `docs/API.md` doesn't, the newer doc wins.

## 11. A cancelled booking's money splits on a linear ramp, not a flat cutoff

`stripe_service.cancel_booking`/`cancellation_split` replaced the old flat
`request_refund` (full refund within 24h of payment, nothing after). The
new shape: full refund for `GRACE_HOURS` (24h) after the *vendor accepts*,
then — instead of refunds simply stopping — the client's payment splits
between the platform and the vendor on a ramp from 99%/1% right after grace
to 1%/99% by the day before the event.

The ramp exists because a flat cutoff treats "cancelled an hour after the
window closed" the same as "cancelled the day before the wedding," and the
vendor's position in those two cases isn't remotely the same — the closer to
the event, the less realistic it is they can fill the date with other work,
so the policy shifts to protecting them rather than the platform's take as
the date approaches. The platform keeps the larger share early (when a
cancellation is still relatively low-cost for the vendor to absorb) and the
smaller share late (when it isn't).

Vendor-initiated cancellation of an already-accepted, paid booking is a
separate, deliberately asymmetric rule: always a full refund to the client,
at any point, no ramp — a vendor backing out of a commitment forfeits their
share entirely, unlike a client changing their mind.

The existing flat 90/10 reschedule-decline refund
(`RESCHEDULE_CANCELLATION_PCT`, `refund_after_failed_reschedule`) is
deliberately untouched by this — that's "the vendor can't meet a new date
the client asked for," not a cancellation, and doesn't reuse the ramp.

---

## 12. Escrow disabled for the MVP via an `ESCROW_ENABLED` flag, not deleted

For the leaner MVP, every vendor gets paid off-platform (Venmo/Zelle) — no
Stripe checkout, no held funds, no payout step. Rather than rip Stripe out,
`app.config.ESCROW_ENABLED` (defaults `true`) is a single switch, checked in
four places:

- `main.py`'s boot-time check no longer requires `STRIPE_SECRET_KEY`/
  `STRIPE_WEBHOOK_SECRET`, and skips scheduling the daily escrow-release
  sweep, when the flag is off.
- `booking_service.create_booking` forces every new booking's
  `payment_method` to `"manual"` regardless of what's stored on the vendor
  row — this is the actual kill switch, and it doesn't depend on vendor rows
  being migrated first (see below).
- `vendor_service.update_vendor` rejects setting `payment_method` back to
  `"stripe"` and requires at least a Venmo handle or Zelle contact, but only
  when the update actually touches a payment field — an unrelated save (e.g.
  bio during onboarding, before payment info is ever set) isn't blocked by a
  requirement it isn't trying to satisfy yet.
- `routers/payments.py`'s `_require_escrow` dependency 403s the endpoints
  with no manual-track equivalent: Connect onboarding/status, PaymentIntent/
  Checkout creation, payment sync, event-confirm (fund release), reschedule
  refund, disputes, and saved-card setup/sync/forget. Endpoints that already
  serve both tracks — `cancel`, `cancellation-preview`, `earnings`,
  `mark-paid`, `confirm-received` — are untouched; they already have correct
  manual-track branches (see `docs/DECISIONS.md` #7/#11 for the Stripe-track
  policy they still carry when the flag is back on).

Existing vendor rows with `payment_method="stripe"` are deliberately **not**
backfilled — the booking-time override above makes that unnecessary, and a
bulk UPDATE against production with no staging DB to test it on isn't worth
the risk for a value that's now unreachable anyway. `stripe_service.py`, the
Stripe columns on `Booking`, and the Stripe-only tests are left in place,
untested-in-CI-by-default but otherwise unchanged — flipping `ESCROW_ENABLED`
back to `true` is the entire rollback, no code or schema revert needed.

---

## 13. Guest/contract bookings: no account, ever — a deliberate lower-trust agreement

For the vendor-authored "Contracts" flow (a vendor creates the whole booking
— event, price, terms — for a client who has never used Jorna), the client
fills in their own details and e-signs via a public link with **no login,
no account, ever** — matching a design mockup the product decision was based
on. This is a deliberate tradeoff, not an oversight:

- `Booking.user_id` is nullable; a guest booking has `guest_name`/
  `guest_email`/`guest_phone` instead of a joinable `User`, and a
  `contract_token` (same pattern as `Guest.token` in the RSVP system —
  `secrets.token_urlsafe(24)`, unguessable, not derived from `booking_id`)
  as the public link's entire credential.
- **The token is the entire security boundary.** Anyone who obtains the
  link — forwarded, screenshotted, leaked in a group chat — can read it and,
  more importantly, **sign** it and self-attest payment, with no identity
  verification of any kind. There is no OTP/magic-link infrastructure
  anywhere in this codebase to add cheaply. The accepted mitigation is: a
  long random token, aggressive rate limits on the sign/attestation
  endpoints specifically, and the vendor's own off-platform follow-up
  (phone/text) as the real verification step — consistent with "you'll pay/
  coordinate directly," not an in-app guarantee.
- A guest booking supports **no negotiation, change requests, or
  client-side GPS check-in** (messaging it now has, through the link — #41;
  `open_booking_thread` lets its vendor in, as the thread's one member) — all of those assume two authenticated `User`
  rows. `message_service.send_message`, `conversation_service.open_booking_
  thread`, and `negotiation_service.start_negotiation` all refuse a
  `user_id IS NULL` booking explicitly (400, not a crash) — a vendor calling
  one of these on their own guest booking used to be let through by a
  `caller_user_id in (booking.user_id, vendor_user.user_id)`-style check
  that treats `None` as a valid match, then failed trying to create a
  message/conversation-member row with a null user id. Change requests need
  no such guard — they're keyed on `Bundle.user_id`, and a guest booking has
  no bundle at all, so `propose()` is already unreachable. Reviews, the
  client side of GPS check-in, and the client-authenticated manual-payment
  self-attestation (`mark_booking_paid`) all already fail closed for a null
  `user_id` for a subtler reason: every one of them compares
  `booking.user_id != caller_user_id` or `== caller_user_id`, and no real
  caller id ever equals `None` — confirmed with tests
  (`tests/test_guest_booking_guards.py`), not just reasoned about.
- *Since #17, a signed-in client's accepted request is also a contract and
  is signed on this same token link — see #17 for how that changed the
  boundary above.*
- **No account-claim / magic-link flow is in scope.** Once signed, a guest
  has no way to log back in and see or manage the booking again — all
  further coordination happens outside the app. This was an explicit,
  accepted product tradeoff, not a gap to quietly fill in later without
  re-raising it.
- Deposit self-attestation (`deposit_marked_paid_at`/
  `deposit_confirmed_received_at`) is a second pair alongside the existing
  `manual_payment_marked_at`/`manual_payment_confirmed_at`, which keep
  meaning "the full/remaining balance" — see `Booking.deposit_percent` and
  friends. A booking with no deposit configured never touches the new pair.

## 14. Package status instead of delete; add-ons as JSON; experience on the vendor (0063)

**Context.** A package (`Service`) was one price and free text. Deleting one
that any booking referenced failed outright (`bookings.service_id` is a
non-null FK), and there was no way to take a package off the listing
without deleting it. Years of experience was required on every package,
though it describes the vendor.

**Decision.**
- `Service.status` ∈ active / hidden / archived. *Active* is listed and
  bookable. *Hidden* is off every client-facing list (search, `GET
  /services`, AI bundles) and not bookable from the marketplace
  (`create_booking` → 409), but the vendor can still use it in a contract —
  a private package. *Archived* is retired: nowhere new, contracts refuse it,
  existing bookings keep their row. `service_service.listed()` is the
  single "a client can see this" filter; by-id lookups for an existing
  booking deliberately don't use it.
- `DELETE /services/{id}` archives instead of deleting when any booking
  references the package (still 204, so older clients see "gone").
- `GET /services?include_unlisted=true` returns hidden/archived packages
  only to the signed-in owner of `vendor_id` (`get_optional_user`).
- `add_ons` and `inclusions` are JSON on the row, not tables: a contract
  will snapshot the add-ons it uses (Phase 2), so nothing joins back to
  them. Each add-on gets a stable `id` so a snapshot can still say which one
  it was after a rename.
- Per-package `deposit_percent` / `cancellation_window_hours` /
  `overtime_rate_cents` override `Vendor.default_*` when set.
- `Vendor.years_experience` (backfilled from the leading number of the
  vendor's `Service.experience` text). `Service.experience` stays required
  in the table for older clients but is optional on create, filled from the
  vendor's years.

**Consequence.** Everything is additive — older iOS/web clients keep
working unchanged and simply don't see the new fields.

## 15. Contracts are offers: a tentative, expiring hold; hard block on signing (0064)

**Context.** A contract was created `APPROVED`, which is what the
double-booking guard counts, so it blocked its vendor's date from the
moment it was written — through being ignored, forgotten, or never sent —
until someone voided it. Nothing recorded whether it had been sent, opened
or turned down.

**Decision** (the user's, 2026-09-23).
- `Booking.contract_status`: draft / sent / viewed / signed / declined /
  voided, only on contract bookings. `Booking.status` stays `APPROVED` for
  a live contract so every existing "is this booking live" reader is
  unchanged; declined and voided are `REJECTED` with `CLIENT_DECLINED` /
  `VENDOR_WITHDREW`.
- A sent (or viewed) contract holds its date **tentatively** until
  `hold_expires_at`: `Vendor.contract_hold_days`, default 7, overridable per
  send (1–60). Signing is the hard block. A draft holds nothing and its
  link 404s. `booking_service.commits_vendor_date()` is the single SQL rule
  for "this booking takes the date", used by the conflict check, calendar
  availability and the bundle builder.
- **Expired is derived, not stored**: a sent/viewed contract past its hold.
  No sweeper, and a resend (`POST /contracts/{id}/send`) just moves the
  deadline — if the date is still free. An expired offer can't be signed:
  the hold lapsing is exactly when the date could have gone to someone else.
  Hold expiry and offer expiry are deliberately the same deadline — one
  date for the vendor to reason about.
- Signing re-runs the double-booking guard (409), catching anything the hold
  didn't — a pre-hold contract, or a hold restored by hand.
- "Viewed" is the client's first read of the link. The vendor's own "View
  as client" passes `?preview=true` so it doesn't count; a forged preview
  only leaves viewed unset, so it isn't a security boundary.
- Sending doesn't email the client — vendors share the link themselves,
  as before. That's for the Phase 2b builder's Send step.

**Migration.** Existing unsigned, un-voided contracts were backfilled as
`sent` with a fresh 7-day hold from deploy time, rather than an age-based
expiry that would have released a batch of vendor dates the moment it
shipped.

## 16. Contracts are proposals: line items, a payment schedule, clauses, a signed snapshot (0065)

**Context.** A contract was one package at one price with one optional
deposit and a couple of free-text terms. Vendors quote several packages,
add-ons and one-off extras, take payment in stages, and need to show later
exactly what a client agreed to.

**Decision.** (`services/contract_document.py` owns the shapes.)
- **Line items are snapshots.** `Booking.line_items` holds packages, add-ons
  and custom lines with the vendor's own price (the catalogue only fills a
  blank). Nothing joins back to `Service`, so renaming, repricing or
  archiving a package never changes a contract. The server computes totals;
  `amount_cents` stays the grand total so every existing reader works.
  `service_id` is the first package — the column can't be null. The old
  one-package create is stored as a one-line contract.
- **A schedule replaces the single deposit** on builder-made contracts.
  Installments must add up to the total to the cent, and are due on
  signing, on a date, or N days before the event. The single-deposit fields
  are **mirrored from the schedule** (`sync_legacy_payment_fields`: the
  first of two or more payments is "the deposit"; marked paid once every
  remaining one is; confirmed once all are), and the old deposit/payment
  endpoints act on installments — so the Bookings page, earnings, the
  pipeline and iOS needed no change. Contracts without a schedule behave
  exactly as before.
- **Clauses are sent text**, `[{key, title, body}]`. The key follows a clause
  across contracts; the text is what's agreed.
- **A signature is for one revision.** Every edit bumps `revision`; the
  client page sends the revision it showed, and signing a stale one is a
  409. Signing freezes `signed_snapshot` (everything agreed, plus signer and
  time) and its SHA-256 — the record to settle a dispute against, rather
  than the live row.
- **Templates are per account** (`contract_templates`), replacing browser
  storage. The body is the builder's own shape; the server never computes
  from it.
- **Timeline** (`contract_events`): created, sent/resent, emailed, viewed,
  edited, signed, declined, voided, payment marked/confirmed. Contracts from
  before this derive one from their timestamps; "expired" is appended on
  read, since it's never stored (#15).
- **Sending can email the client their link** (`email_client`), best
  effort. A vendor can still just share the link.

**Consequence.** Additive: no backfill, and older clients see a scheduled
contract through its deposit fields.

## 17. Marketplace requests become proposals, signed on the no-login link (Phase 4)

**Context.** Two ways to book, two models: a vendor-written contract (#13,
#15, #16) needed the client's signature and could carry a payment plan; a
signed-in client's marketplace request was final the moment the vendor
clicked Accept — no contract, no deposit, no signature, and the date locked
for good.

**Decision** (the user's, 2026-09-23 and 2026-09-27).
- **Accepting a request turns it into a proposal, in place.** The same row
  gets a contract token, line items, a payment schedule and clauses, and is
  sent with the usual tentative hold (#15); the client signs to make it
  final. Messages, bundle and event stay attached because it's the same
  booking.
- **Both ways of accepting do this.** A plain Accept (`PUT
  /bookings/{id}/status` approved — the web Bookings page and iOS) builds the
  proposal from the request and the vendor's usual terms
  (`contract_service.attach_proposal`: the package's own deposit/
  cancellation/overtime over the vendor defaults; deposit on signing and the
  balance 14 days before, or all on signing; default terms as clauses).
  `POST /bookings/{id}/propose` accepts with a document the vendor wrote in
  the builder. `booking_service.check_can_accept` is the one set of checks
  for both.
- A per-guest/per-hour request whose quantity isn't known has no total, so a
  plain Accept 409s and points to the builder.
- **The client signs on the same no-login link as a guest**
  (`/guest-bookings/{token}`), emailed to their account address. The user
  chose this over a signed-in screen knowingly: it works in every client
  app today without changes, and it means **#13's rule "never serve a real
  account's booking off a token" no longer holds** — the rule now is that
  only a booking that has become a contract (`contract_status` set) answers
  to a token. An account booking that never became one has no token.
- **Nothing is owed before signing.** The signed-in "I've paid" endpoints
  (`mark_booking_paid`, `mark_deposit_paid`) refuse an unsigned contract and
  act on the schedule once it's signed.
- A vendor backing out before it's signed voids the proposal, so the link
  says withdrawn.
- Requests accepted before this keep working as they were — no contract,
  nothing to sign.

**Known gap.** A date change (change request) on an accepted-but-unsigned
proposal moves the booking without bumping its revision.

## 18. Payment reminders: the client before and on the day, the vendor when overdue

**Context.** Contracts have payment schedules (#16) with due dates, but
nothing said those dates out loud again after signing. Jorna never holds the
money, so collecting it was the vendor chasing by text.

**Decision** (the user's, 2026-09-28: remind both sides).
- `services/payment_reminder_service.py`, an hourly sweep in `main.py`.
- **Client:** an email 3 days before a payment is due and on the due date,
  linking to their contract page to mark it sent. Nothing ahead of a "due
  when signed" payment — the signed receipt already said so.
- **Vendor:** a push + email (`notify_vendor_contract_event`) once a payment
  is 3 days past due and still not marked sent.
- A payment marked sent or confirmed gets nothing further.
- A date that passed before the contract was signed counts from the signing
  day (`contract_document.effective_due`) — a late-signed contract's
  balance is due, not overdue. Every schedule view carries it as
  `effective_due`, so the client app shows the same date the emails do.
- Each reminder is a `payment_reminder` timeline event, which is also the
  dedupe: the sweep can run any number of times. A sweep that finds a payment
  past several moments at once (a restart, a late signature) sends only the
  latest, not a burst.
- Days are UTC calendar days, like `due_on`.


## 19. A signed contract is never deleted by tidying a plan

- Removing a booking from a plan, swapping its package or deleting the whole
  plan used to delete the booking row outright — and with it the signed
  snapshot, its SHA-256 and the timeline (#16). Unpaid signed contracts
  weren't covered by the money guard (`MONEY_MOVED_STATUSES`), because on the
  Venmo/Zelle track no money "moves" through Jorna.
- `bundle_service._has_signed_contract` now refuses both client delete
  paths. Ending a signed booking is a cancellation, which keeps the record;
  a swap after one is cancelled adds the replacement and leaves it be.
- Deleting an account is refused too, while either side of it has a signed
  contract — cancelled or not — whose event isn't over yet
  (`user_service._contract_still_ahead`: its last day is behind us at the
  venue, the same "over" escrow release uses; no date yet counts as ahead).
  Mid-agreement, the contract is both parties' record, and one of them
  closing their account mustn't take it from the other. Once the event has
  passed, the account can go, and its contracts with it.
- Leads and the guest list don't cascade in Postgres, so `delete_user`
  clears them first (2026-12-02, #221): a vendor's own leads go with the
  account; a lead a client sent to another vendor stays that vendor's, with
  the client unlinked; the client's guests, invites and event functions go
  before their events. SQLite in the tests doesn't enforce these foreign
  keys, which is how the failure reached production.
- The check sits in those callers, not `_delete_booking_cascade`, so the
  duplicate cleanup (which already keeps the most progressed booking) can't
  be aborted halfway by one.

## 20. One leads pipeline: inquiries and negotiations, archived not deleted (0066)

**Context.** The vendor web app's redesign puts everything before a signed
contract on one Leads page. That list was spread over pending marketplace
requests, unsigned contracts and the informal `leads` table, each read by
the client with its own idea of what "needs you" meant.

**Decision.** `GET /leads/pipeline` (`pipeline_service.py`) owns the list
and its rules, so web and iOS show the same thing:

- **Inquiry** until the contract link has been sent; **Negotiation** from
  then until it's signed (sent, viewed, countered, declined, expired).
  Signed, voided, declined requests, converted and won/lost leads drop out.
- **Needs you**: a new request or lead, a draft not yet sent, a couple's
  counter, or a declined or expired offer. **Waiting**: sent or viewed, the
  vendor's counter outstanding, or a lead marked contacted/quoted.
- **Archive is not a status.** `bookings.vendor_archived_at` and
  `leads.archived_at` only hide an item from the vendor; an archived
  request is still pending to its couple, and unarchiving restores it.
- **Copying the contract link counts as sending it** — the web app calls the
  existing send endpoint without email, so the hold starts either way.
- `bookings.created_at` exists from 0066 on (null before; nothing on an old
  booking says when it was made), so "new this week" and "waiting since"
  work for new requests.
- "Add to leads" (`POST /conversations/{id}/lead`) links a lead to the
  thread and the client (`leads.conversation_id`, `user_id`), and is
  idempotent per thread. "Mark as unread" is per member
  (`conversation_members.marked_unread_at`), cleared by opening the thread.

## 21. The document editor's layout; addenda and cancellations as signed attachments (0067)

**Context.** The vendor web app's new contract editor reads like a written
agreement: a title, free-text terms sections, and structured blocks (parties,
event, line items, payment schedule, signature) in an order the vendor
chooses. Vendors also asked for an addendum and a cancellation agreement
after a booking is signed.

**Decision.**

- `bookings.document_title` and `bookings.document_layout` store the
  editor's title and block order. A terms block's text is kept once, in
  `terms_clauses` (key = block id); the layout holds only `{id, type}`, so
  the signing page and iOS, which read clauses, keep working unchanged.
  Each structured block may appear at most once. Both freeze into the signed
  snapshot.
- `contract_templates.kind` is `agreement` | `addendum` | `cancellation`.
- **Addenda and cancellations are text-only documents** (`contract_documents`,
  `document_service.py`), attached to an agreed booking: a signed contract, or
  an approved/paid marketplace booking. They carry no price, date or hold, and
  signing one changes nothing on the booking. Any change still goes
  through the normal booking flows. The couple signs on the same no-login page
  (`/booking-link?d=<token>`), with the same frozen snapshot plus SHA-256 as a
  contract. A draft's link 404s until it's sent; a signed document can't be
  voided; declining or voiding makes the link 410.
- Sends and signatures go on the booking's timeline (`document_created`, `document_edited`, `document_emailed`, `document_viewed`,
  `document_sent`, `document_signed`, `document_declined`, `document_voided`).

## 22. Contracts and attached documents download as PDFs, drawn server-side

**Context.** Couples and vendors want a file of what they signed, to keep,
forward or print, and the web page alone isn't one.

**Decision.** Four download routes, all rendered by `pdf_service.py` with
fpdf2:

- `GET /contracts/{id}/pdf` and `GET /contract-documents/{id}/pdf` for the vendor.
- `GET /guest-bookings/{token}/pdf` and `GET /guest-documents/{token}/pdf` for the couple, by their link.

- **A signed PDF is drawn from the frozen snapshot**, not the live booking.
  It prints the signer, the time and the SHA-256, so the file can be checked
  against the record. An unsigned one is the current version, labelled as
  not signed.
- **Server-side, not the browser's print dialog.** The same file comes out
  everywhere, and an email receipt can attach it later.
- **fpdf2, not an HTML renderer.** It's pure Python with no system packages
  on the Railway image.
- **DejaVu Sans is bundled** (`app/assets/fonts`, with its licence), because
  the built-in PDF fonts are Latin-1 only. It doesn't shape Indic scripts, so
  a name typed in Devanagari prints with its characters unjoined. Shaping
  would need HarfBuzz, which isn't worth it yet.
- A draft has no public PDF, the same as its link. Downloading doesn't mark
  anything as viewed.

## 23. The client proposes changes to the contract; the vendor accepts, declines or revises (0068)

**Context.** A client's request becomes an inquiry, and the vendor's
contract makes it a negotiation. Until now the only thing a client could
push back on was price, through a separate counter-offer on the request
(the Negotiation tables). Everything else meant messaging the vendor and
waiting for them to edit. The user wanted one place to negotiate: the
contract itself.

**Decision.**

- **The client suggests edits to any term**, by their link: event details,
  line items (quantity, price, removing one, asking for something extra),
  the payment schedule, the cancellation window and overtime rate, and the
  clause text. A proposal gets the same checks as a vendor's edit: the
  payments add up to the total, and every clause has a title and text.
- **The contract is always the vendor's position.** The vendor answers:
  - **Accept**: the client's terms become the next revision.
  - **Decline**: the current version stands, with a note.
  - **Revise**: `PATCH /contracts/{id}` with `proposal_id`; the vendor's own
    edit is the answer.

  Accept and Revise send the new version back with the hold restarted, as a
  resend does. Decline leaves the hold as it was. There is no counter-proposal
  object; the client always signs a version the vendor sent.
- **One open proposal per contract.** A new one replaces it (superseded).
  So does any change to the version it was based on: a vendor edit that
  doesn't answer it, or voiding. Signing withdraws it, because the client
  signed the version on the table. Declining the contract withdraws it too.
- **The date hold keeps running while a proposal is open.** Proposing
  isn't a way to hold a date indefinitely, and the vendor's answer restarts
  it anyway.
- **A changed date is checked for overlaps on Accept**, through the same
  edit path (`contract_service.apply_update`) as a vendor's edit. A clash is
  a 409, and the proposal stays open.
- **Every version is kept** in `contract_revisions` (from 0068 on, plus the
  version a client was reading when a proposal or edit first touches an
  older contract), so either side can see what changed between two.
- **Price-only counters are retired** (`negotiation_service.NEW_NEGOTIATIONS_OPEN`).
  Starting one is a 410. A counter already open can still be answered, and
  the endpoints stay, so older iOS builds keep working.
- **Leads pipeline:** an open proposal is `needs_you` / `changes_proposed`,
  ahead of everything else. A version sent back in answer is `waiting` /
  `revised`.

**Out of scope.** Changing a signed contract still goes through an
addendum or cancellation agreement (#21). iOS doesn't show or send
proposals yet.

## 24. The negotiation workspace saves drafts on the server (0069)

**Context.** The vendor app's negotiation workspace (from the Figma Make
design) shows the contract with the other side's changes in red, and lets
each side type the values they want to send back. It has a Save draft
button for both sides. A draft kept in the browser would be lost on another
device, and the user wants real data everywhere.

**Decision.**

- **One draft per contract per side**, in `contract_drafts` (`party` is
  `vendor` or `client`). Saving replaces it. Each side reads only its own,
  in the `draft` field of its proposals list.
- **A draft is checked for shape only.** It may name only terms fields and
  must stay under 100 KB. The real checks run when it's sent, as a proposal
  or as the vendor's revision.
- **Sending spends it.** A client's proposal drops the client's draft. A
  vendor's Accept, Decline, Revise or plain edit drops the vendor's.
- **A stale draft is kept and flagged**, not deleted, when the contract moves
  past the revision it was made against. The workspace asks the person to
  look again instead of laying old values over new terms.
- **The vendor's draft remembers the proposal it answers**
  (`proposal_id`), so Send knows whether it's a Revise.


## 25. A vendor's usual payment schedule (0070)

`Vendor.default_payment_plan` is `{"preset": "full" | "deposit_balance" |
"three", "balance_days_before": int}`, set from the web Contracts page's
Defaults panel. The builder starts new contracts from it, and "Send with my
usual terms" (`contract_service._default_schedule`) builds its schedule from
it: the vendor's usual deposit (else half) for a deposit plan, thirds for
three payments, and the final balance `balance_days_before` the event.

**Why one field, not a stored schedule.** Amounts depend on each contract's
total, so what a vendor really has is a habit (which preset, when the balance
falls due), not a list of payments. The builder's presets already turn that
into payments.

**Null keeps the old rule.** Deposit + balance two weeks out when the vendor
takes a deposit, otherwise pay in full on signing, so vendors who never open
Defaults see no change.

## 26. Contracts negotiate field by field, in strict turns (0072)

Replaces #23's whole-proposal model for new contracts, behind
`FIELD_NEGOTIATION` (off until the web workspace ships). Spec, with the
diagrams: "Contract Negotiation — Logic Spec" (2026-10-04).

- **A field is one value** with a stable key (`event.date`,
  `line:<id>.price`, `clause:<key>.included`, …), the same ids the web
  app's `lib/negotiation` uses. `negotiation_fields` holds only fields
  that aren't plainly agreed: waiting on the vendor, waiting on the client,
  or settled.
- **Each side answers each field**: accept, counter, or keep (a counter
  with the agreed value). Keep doesn't end the discussion; the other side
  can ask again.
- **Strict turns.** `negotiation_turn` says whose move it is, and a send
  must answer everything waiting on the sender. The client can't withdraw a
  send. No round limit; the page nudges from round 6.
- **The contract only holds agreed values.** Accepting writes the value in
  as a new revision through the vendor-edit path (overlap check, totals),
  so the signed copy is always one whole version. When the total moves, the
  schedule is rescaled in proportion.
- **What the client may change:** event details, items and prices,
  policies, and whether a clause is included. Not clause text and not the
  payment schedule. Nothing in a group the vendor locked
  (`Vendor.negotiation_locks`, copied onto the contract at its first send,
  so a later Defaults change doesn't move a live negotiation). New items
  only from the vendor's own packages and add-ons.
- **Settled fields lock**; only the vendor can reopen one, which starts a
  new round.
- **Signing** needs nothing waiting, or `as_is`, which takes the vendor's
  open changes and drops the client's own.

**Why one table of fields, not a proposal per side.** Answers are per
field and some settle while others stay open, so the open state has to
live per field. A send is still kept whole (`negotiation_sends`) for the
timeline.

**Rollout.** Contracts already mid-negotiation keep #23. Once none are
open, the flag becomes the default and the proposal routes go read-only.
iOS follows in its own release.


## 27. A signature by link carries its own evidence (0073)

A typed name on a token link is only as good as what we can show about it
later. Each signature, of a contract or an attached document, now records:

- **Where it came from.** IP address and user agent, from the request
  (`app/utils/request_meta.py`). uvicorn trusts Railway's
  `X-Forwarded-For` (`entrypoint.sh`); before that, every request looked
  like Railway's edge, which also made the rate limiter count all
  visitors as one.
- **Consent to electronic records** (ESIGN §7001(c)). The words live once,
  in `app/services/esign_consent.py`. The guest GETs return them
  (`esign_consent`), and the signature stores the exact text and its
  version. Change the words → bump the version; a page holding an older
  version is refused (409). The wording waits on counsel.
- **Proof of the email.** `POST …/signing-code` emails a 6-digit code to
  the email on the contract (`signing_codes`, 0073; HMAC hash only,
  10 minutes, 5 tries, a new code replaces the old). It's bound to that
  address, so changing the email voids it. The code is checked after every
  other check on the signature, so a refusal for another reason doesn't
  spend it.

All of it goes into the signed snapshot as `evidence`, so the SHA-256
covers it. The PDF gets a last page, a signing certificate: the evidence,
the consent text, and the history (sent, opened from, code sent, signed
from, copies emailed). Both sides are emailed the signed PDF, and each
send is a `copy_sent` event with its Resend id.

**Rollout.** `SIGNING_REQUIRE_CODE` is off until the web page that asks
for the code ships. While off, an older page still signs; whatever it sends
is checked, and the evidence records what was missing
(`email_verified_at: null`, `consent: null`). `SIGNING_TEST_CODE` lets the
staging E2E suite sign without reading email, and is ignored when
`RAILWAY_ENVIRONMENT_NAME` is production.

**Why a code and not sign-in.** Sign-in to sign (claim-by-link) waits on
legal. A code works on today's link, proves control of the email the
signed copy goes to, and stays useful after sign-in ships.

**The vendor sees the evidence only in the PDF.** Their app shows no client
IPs.

**The typed name is checked, not enforced** (2026-10-13). The evidence also
has `name_on_contract` and `name_matches` (`signing_evidence.name_check`):
case, punctuation and spacing don't count, and the same first and last word
is a match, so a middle name or initial passes. A mismatch still signs. A
partner, a parent or a nickname is a real signature, and the code already
shows who controls the email. It's recorded instead: in the snapshot, on the
`signed` / `document_signed` event (`name_on_contract`), and as a line on the
certificate. The page warns before signing.

**The signing form can't move the terms** (same day). `fill_details` lets
the client fill in a venue or guest count the vendor left blank. Changing a
set value is a 409; it goes through negotiation (#23, #26), where the vendor
answers it. A change to the client's own name, email or phone, where one was
already set, is a `details_updated` event on the timeline and the
certificate. Otherwise, renaming yourself just before signing would hide a
mismatch.

## 28. What a contract can say, and how leads end (0074)

From the Oct 5 staging walkthrough and the product review (2026-10-14).

**Payment dates.** A payment due before today is refused (400) when the
vendor writes or edits a schedule, accepts a request with one, or first
sends a draft (`contract_service._check_schedule`, one day of UTC slack like
`_check_dates`). "400 days before" an event 250 days out had been saved and
signed with a due date months gone. A payment due *after* the event is
allowed: a final balance on delivery is ordinary, and the editor only warns.
Moving the date alone doesn't re-check a schedule, and neither does a
resend: "days before" payments move with the date, a client's date ask has
no say over the schedule, and a payment whose day has slipped past is due on
signing (`effective_due`). The vendor's usual schedule counts back no further
than today, so a request for an event next week isn't born overdue.

**Holds end at the event.** `_start_hold` caps the hold at the event's start.

**Negotiation values.** A price of $0, or a send that would leave the total
at $0 or less once every open value is agreed, is refused (400). Guest
counts were already limited to 1–100,000.

**Leads' details are checked.** An email that isn't one, a phone that isn't
7–15 digits, or a past event date is a 422 on `POST/PATCH /leads`.

**Whose turn, in one field.** Contract and booking payloads carry
`negotiation` (`field_negotiation_service.summary`): the turn, the round and
how many changes wait on each side. The pipeline reads it, so a contract
with the client's asks waiting is "needs you" on Leads, the contract page and
Overview alike. Before this, only the proposal flow's `proposal_status` was
read, and a field-by-field ask showed as "waiting on client".

**A decline can say why** (0074, `vendor_decline_note`). The vendor's
optional note goes to the client in an email and on their plan. Declining
always emailed nothing before; the client saw "Not going ahead" with no
context.

**Closed leads are archived, not dropped.** A declined request, a request
the client cancelled, a declined contract and a lead marked lost stay in the
pipeline, archived, with an `outcome`. They had vanished, so a vendor
couldn't look back at what they lost. Voided contracts and converted leads
still leave: those are the vendor's own undo or a booking.

**A client cancelling a sent request keeps the row.** Removing a booking from
a plan that has been sent now marks it `rejected` / `client_cancelled` with
`cancelled_at`, and voids an unsigned contract's link, instead of deleting
it. The vendor sees it archived; the client's plan shows it ended. Removing
it again, or removing one from a draft plan, deletes it as before.

**Price haggling stays retired.** `POST /negotiations` was already 410
(`NEW_NEGOTIATIONS_OPEN`). The web apps stop offering "open to offers" and
the plan's price panel; `Service.negotiable` and the vendor's
`open_to_price_negotiation` columns stay, unused.

## 29. The client's link asks for an email first; a new one is told to the old (2026-10-15)

The client's contract link now runs as steps — email, details, review, sign — in the web app
(its DECISIONS entry of 2026-10-15). The link is still the only credential (#13), and the
signing code is still asked at signing, every time (#27). What the backend adds:

- **A different email is allowed.** `PATCH /guest-bookings/{token}` takes it, and the
  `details_updated` event names it (`email_to`), so the vendor's timeline and the signing
  certificate say where the client now is.
- **The old address is told.** Anyone with the link can change the email, and the signing code
  then goes to the new inbox. A short notice to the old address — the new one masked — means
  the real client hears about a change they didn't make. Best-effort, like every email here.
  A first email, or the same one again, sends nothing.
- **A malformed email is refused** (422), the same loose check a lead's email gets (#28).
- Sending changes already required an email (field negotiation and proposals both 400 without
  one), so the steps change nothing there.

## 30. A signed contract is new to the vendor until they open it (0075)

A lead becomes a booking the moment the client signs — the vendor does nothing, so it's easy
to miss. `bookings.vendor_seen_at` records the first time the vendor opens it on their Bookings
page (`POST /bookings/{id}/seen`), and `GET /bookings/vendor/new-count` is the Bookings tab's
badge: signed, not yet opened, not voided.

- **Signed, not accepted.** A marketplace request the vendor accepts was their own act; only a
  client's signature arrives on its own.
- **Kept on the booking, not the browser**, so opening it on a phone clears the badge on the
  laptop.
- **Bookings signed before 0075** are marked seen as of their signature, so the badge starts
  at zero instead of lighting up with every booking a vendor has had.

## 31. Every package has a contract template; the vendor's edit is stored against it (0076)

Most contracts start from one package. The vendor's "Send a contract" now asks which template to
start from, and every package has one by default (web DECISIONS, 2026-10-15).

- **Built, not stored, until edited.** A package's template is made by the web from the package
  (its price, hours and what's included) and the vendor's contract defaults, so a price change
  reaches it with nothing to sync and nothing to backfill for existing vendors.
- **The edit is stored.** Once the vendor edits and saves it, it's a `contract_templates` row with
  `service_id` set, and stops following the package. One per package (a unique constraint on
  vendor + package; ordinary templates have none). Reset to package deletes it.
- **Only the vendor's own package, and only an agreement.** An addendum or cancellation template
  isn't a package's.
- **A deleted package** leaves its edited copy as an ordinary template (`ON DELETE SET NULL`), so
  the vendor's wording isn't lost. Archived packages are the web's to hide.

## 32. Anyone can send a vendor an inquiry, and it lands in Leads (0077)

*"Anyone" is replaced by #45: an account with a confirmed email is needed now. The rest stands.*

`POST /vendors/{vendor_id}/inquiries` takes an inquiry with no account: from the vendor's Jorna
page or a link they share (user, 2026-10-17; backend #66). It makes a lead with
`source: inquiry_form`, status `new`, so it's "needs you" in the pipeline and counts on the Leads
badge with nothing else to wire up.

- **Same trust model as `/guest-bookings`**, but there's no token, so the guards are on the vendor
  and on abuse. A vendor with no package, or only archived ones, is a 404: still in setup, not
  taking inquiries. A hidden package counts.
- **Short form.** Name and email are required (the vendor has to be able to answer); phone, event
  date (blank is "not sure yet"), event type, rough guest count and a message are optional. The
  checks are the Add a client ones (#28), plus a guest count of 1–100,000. Leads gain
  `event_type`, `guest_count` and `source` (`manual` | `messages` | `inquiry_form`), which the
  vendor's own leads use too.
- **Spam: a honeypot, 5 a minute per IP, 50 a day per vendor.** A filled-in hidden `website` field
  gets the normal reply and nothing is saved or sent, so a bot learns nothing. The daily cap
  answers 429 "try again tomorrow". A CAPTCHA (Turnstile) waits until spam actually shows up.
- **The reply says nothing about the lead**: `{received, vendor_name}` only.
- **Both sides are emailed.** The vendor gets the inquiry with Reply-To set to the sender. The
  sender gets fixed wording and the vendor's name, never anything they typed (not even their own
  name), and at most once per address per vendor per day — otherwise the form would send any text
  to any inbox. Both are best effort; the lead is saved either way.
- **Not yet:** asking for a specific time (needs real availability), an embeddable widget, and a
  setting to turn the form off.

## 33. Earnings is a ledger: one row per payment, tied to its contract

The vendor's Earnings page becomes the record of every booking, past and present, and every
payment on it, each linked to the signed contract that set the amount (user, 2026-10-17; spec
https://claude.ai/artifact/3iXq72ZaidefdZZ2gbGvkm). `GET /vendors/me/ledger?year=` serves it
(`ledger_service.py`); no migration.

- **A row is a payment on a signed, unvoided contract.** A booking from before contracts (no
  `contract_token`, accepted by the vendor) is one "Full amount" row from its own payment fields,
  with no actions.
- **Status is decided once, on the server:** Received > Client says sent > Cancelled > Overdue >
  Due soon (7 days) > Scheduled, on `effective_due` and UTC days like the reminders (#18). A
  booking is cancelled when it has `cancelled_at`, status `rejected`, or a signed cancellation
  agreement; what was already received stays received.
- **A year is the payments due in it.** Totals add up the rows. `other_rows` carries the rest of
  each shown booking's schedule, so a by-booking view adds up.
- **How the client paid.** "I've sent this" takes an optional `paid_via` (venmo | zelle | other),
  kept on the payment in `payment_schedule` and in the `payment_marked` event.
- **Remind client, by hand:** overdue payments only, one a day per payment, an email to the client
  with the amount and the vendor's Venmo/Zelle (the automatic overdue notice goes to the vendor).
  Recorded as `payment_reminder` with `reminder: "manual"`.
- **Undo is one step at a time** (`…/not-received`). Client says sent → the mark is cleared and the
  client is emailed. Received → the confirmation is cleared; the client's mark stays only if they
  made one. A confirmation fills in `marked_paid_at` too, so "they made one" is read from the
  `payment_marked` events, not the field. Each step is a `payment_not_received` event, and the
  booking-level payment fields are re-synced through the same path as every other change.


## 34. The vendor countersigns after the client; it's booked only then (0078)

Until this, only the client signed: the PDF's vendor line was blank under "Provider — issued this
agreement", and sending the contract stood for the vendor's agreement (user, 2026-10-19). Now:

- **The client signs first, then the vendor.** The client's signature (`client_signed_at`,
  `signer_name`, the #27 evidence) freezes the contract and sets `contract_status`
  `awaiting_vendor`. `signed_at` now means *both* have signed: it's set by the vendor's
  countersignature, so everything that means "booked" — the date check, payments and their
  reminders, the ledger, Bookings, the deposit's "on signing" date — starts there, unchanged.
- **Frozen from the client's signature.** Nobody can edit, resend, void or archive it, or propose
  changes; the client can't change details, sign again or decline. Those checks read
  `client_signed_at`.
- **The date stays held, with no expiry.** `commits_vendor_date` counts a client-signed contract;
  `contract_state` never calls `awaiting_vendor` expired. Reminders go to the vendor a day and
  three days after the client signed (`countersign_reminder` events, from the payment-reminder
  sweep), then stop.
- **The vendor signs signed in:** typed full legal name, plus the e-records consent — asked once per
  wording (`vendors.esign_consent_version`) and copied into each signature — plus IP and browser.
  No emailed code: the account is the proof. `POST /contracts/{id}/countersign`.
- **Both signatures in one fingerprint.** The countersignature is added to the client's snapshot
  under `countersignature` (name, provider, time, evidence, and `client_sha256`, the fingerprint
  the vendor signed), and the snapshot is hashed again. The PDF shows both signature lines and a
  "Countersigned by the provider" block on the certificate.
- **The vendor may decline to sign**, with a reason (`POST /contracts/{id}/decline-signature`): the
  contract is voided (`rejected_reason` `vendor_declined_signature`, the reason in
  `vendor_decline_note`), the date is free, and the client is emailed the reason.
- **The signed PDF goes out once, when both have signed.** The client's signature gets them a
  "waiting for <vendor>" email with no attachment; the vendor gets a notification.
- **Addenda and cancellation agreements follow the same rule** (`contract_documents`, same columns,
  status `awaiting_vendor`, `POST /contract-documents/{id}/countersign` and `…/decline-signature`).
- **Contracts signed before this are left as they were.** The migration sets `client_signed_at =
  signed_at` and no vendor signature; their PDF keeps the "issued this agreement" line.
- A contract the vendor countersigns isn't "new" on the Bookings badge (#30): countersigning sets
  `vendor_seen_at`.

## 35. Pickers choose a service from a three-level taxonomy (no migration yet)

Category/subcategory meant different things per category ("DJ" was a subcategory, "Photographer" a
whole category; Attire's subcategories described the outfit), and every picker showed the raw list
(user, 2026-10-18/19; draft list https://claude.ai/code/artifact/3ec21a59-77f9-491a-9c84-b18f6e6bc0c6).

- **Group → service → attribute.** A group is for browsing. A service is what someone books, and
  every picker selects one. An attribute is a filter on a service and replaces free-form tags. The
  test: if a client would book it separately, it's a service.
- **Data in `app/taxonomy/data.py`, served by `GET /taxonomy`** (public, ETag). It holds 17 groups
  and 73 services. Keys are unique across groups and services and never change once shipped.
  `app/taxonomy` checks the data on import.
- **Decided while editing the list (2026-10-20):**
  - Instruments are separate services.
  - Music and Entertainment are separate groups, with DJ in Entertainment.
  - Venue type is an attribute of Venue, not its own service.
  - The bundle builder fills 11 services: today's slots with Floral & Decor split, plus Bar &
    bartending. The old Cultural Services slot becomes the Entertainment group.
  - A vendor saved as plain `planning` (or any category with several services) is asked to pick,
    not mapped.
- **Today's data maps on.** `from_legacy(category, subcategory)` gives a stored pair's service, or
  None where the vendor has to choose. `legacy_search` gives what an old `?category=` key now
  covers, so old links keep finding the same vendors. Tests check every category, subcategory and
  bundle slot in use today.
- **Step 1 changed nothing users see.** `/vendors/categories` keeps serving the old list for older
  clients.
- **Step 2 (0080) stores it.**
  - Vendors have `specialties` (service keys). Packages have `service_key` and `attributes`.
  - Writes take either shape: service keys derive the old category/subcategory pairs, and old pairs
    derive the keys. A package that names a service joins its vendor's specialties.
  - The backfill maps exact pairs first, then a vague category through the vendor's one specialty in
    it, with the mapping frozen in the migration. Anything still ambiguous stays null, and the vendor
    sees it in `service_picks_needed` ("Pick your services").
  - Search takes `?service=` (service or group keys).
  - Bundle slots match by service, with the old category as the fallback for packages with no
    service_key. So the Cultural Services slot now draws from the whole Entertainment group.
  - The slot keys in the API are unchanged until the web picker ships. That's also when Bar &
    bartending becomes a default slot.
  - 2026-11-03, with the web picker: `bar_beverage` (Bar & bartending) is a bundle slot, keyed
    by its service, so "recommend everything" now fills 11 slots. The `cultural_services` slot
    keeps its key for older clients but is labelled Entertainment, the group it searches.
  - A slot that stands for a whole group leaves out services another slot fills on its own
    (`taxonomy.slot_services`), so the Entertainment slot never suggests a DJ — DJ has its own.

## 36. No Instagram scraping; the handle is just a link

Vendors can still give an Instagram handle, and it's shown on their profile as a link. Nothing
fetches their profile any more (user, 2026-10-26).

- Removed `POST /admin/scraper/run` (Apify, unlocked by `SCRAPER_API_KEY` for a weekly
  cron-job.org call), `GET /vendors/instagram-linked`, `POST /vendors/{id}/instagram-enrich`, and
  the standalone `ig_scraper/`. `APIFY_API_TOKEN` and `SCRAPER_API_KEY` aren't read anywhere now.
- It had already stopped adding post photos to packages (Instagram's image links expire within
  days). It still wrote hashtags to `vendors.instagram_tags` and an empty bio.
- Tags it already wrote stay, and bundle scoring still reads them. The column and that data can go
  in a later migration if they're no longer wanted.

## 37. Contract trust fixes from the 2026-10-26 staging test

A full staging run of contracts turned up places where the client was misled
or signed something different from what was agreed. Fixed here (no migration):

- **Cancelling a signed booking takes a reason.** `PUT /bookings/{id}/status`
  to `rejected` on a booking both sides signed needs `note`. It's kept in
  `vendor_decline_note` and logged as a `cancelled` contract event, so the
  client's link can say who cancelled and why instead of "withdrew this offer,
  nothing was signed".
- **Keep means "mine" for both sides.** A `keep` re-sends that side's own last
  ask since the field was last settled, falling back to the contract's value
  only when they never asked. Before, a client's keep re-sent the contract's
  (the vendor's) value, so keeping their own ask gave it up.
- **Agreed values move only through the negotiation.** For a sent
  field-by-field contract, `PATCH /contracts/{id}` is refused (409) when it
  would change a negotiable value. Wording, the title and new sections still
  edit. With nothing waiting on the client, the vendor may send a round on the
  client's turn (`may_send` in the state), so changing an agreed value is
  always possible. The round-6 nudge shows only while something is open.
- **The vendor's countersignature is checked.** A name that doesn't match the
  vendor's account name (same first and last word, as for clients) is refused
  unless the request sets `name_confirmed`. The result is recorded in the
  signing evidence either way.
- **Documents can't be sent with blanks.** An addendum or cancellation
  agreement with `___` left in any section is refused on send.
- **A contract keeps a package.** A negotiation send that would leave no
  package once agreed is refused (400), so the client can't ask for what the
  vendor could never accept. With prices locked, the client can't leave out a
  package (403); add-ons and custom items can still go. Asking to change the
  price or quantity of an item left out in the same send is refused (400).
- **Drafts keep unfinished work.** Creating or editing a draft skips the
  send-time checks — a payment date already past, a date clash — and
  sending it runs them.
- **Only a signed date blocks (decision C).** A date another unsigned offer
  is holding gives a 409 naming who and until when ("… has this date held
  until Nov 2. Send anyway?"); `allow_held_clash: true` on create, send or
  edit sends anyway, and whoever signs first books it. A signed contract or
  an ordinary booking still blocks (`vendor_has_conflicting_booking(...,
  include_held=False)`).
- **The PDF prints the cancellation window in the Cancellation section**,
  ahead of the vendor's own wording, instead of under "Policies".
- **A client can take back their own "I've sent this"** until the vendor
  confirms it (`POST /guest-bookings/{token}/payments/{id}/unmark`, logged
  as `payment_unmarked`); after that it's the vendor's to correct.
- **The timeline names what each negotiation answer was**: the
  `negotiation_sent` event carries `answers: [{key, label, action, value}]`.
- **A refused document carries its reason** as `vendor_decline_reason`, read
  from its `document_signature_declined` event.

## 38. An addendum can change what's sold (0081)

Decision B (user, 2026-10-26): an addendum may carry priced changes, and once
both sides sign, the booking follows.

- `contract_documents.line_items` (custom items to add: name, price,
  quantity) and `removed_line_ids` (contract lines to take out); only an
  addendum takes them. Both nullable — every earlier document is text only.
- Nothing moves until the vendor countersigns. Then the booking's items and
  total change, and the difference lands on what's still unpaid, latest
  payment first. An addition with nothing left to pay becomes a new payment
  due the day it's signed. A reduction larger than what's still unpaid is
  refused (refund it directly), and removing the last package is refused.
  Payment marks are kept. `addendum_applied` goes on the timeline.
- The document returns `changes` ({added, removed, total_before,
  total_after}) for the client to see before signing; the signed snapshot and
  the PDF carry it. A text-only document's snapshot is unchanged.

## 39. A booking continues the client's question thread

A client who asks a vendor a question and then books them used to end up with
two threads: the question, and a new one the first time anyone opened the
booking's chat (the Message button, the first price offer or payment line).

- `open_booking_thread` returns the booking's own thread if it already has
  one (nothing that exists moves), else the client's question thread with
  that vendor, else creates a booking thread as before. No migration:
  threads that are already duplicated stay as they are.
- A reused question thread has no `booking_id` of its own, so price offers
  and event lines (`post_offer_message`, `post_system_message`) carry
  `booking_id` and `bundle_id` in their `meta`. The web apps' offer cards
  link from those (jorna-website #222), falling back to the thread's own
  booking for older messages. That PR ships first.
- The reverse order — booking first, then "Ask a question" — still opens a
  separate question thread; left for later.

## 40. A vendor's business name; recording terms acceptance (0082)

Vendors showed to clients as the account holder's own name (`f_name`/`l_name`)
because there was nowhere to put a business's name. Decided 2026-11-03,
before onboarding vendors:

- `vendors.business_name` (optional, up to 120 characters; blank clears it).
  Wherever someone other than the vendor sees them named — storefront and
  search results, bundles, the signing page, contract and document PDFs,
  emails to clients, message thread titles and pushes — it's the business
  name when set, else the person's name, through `services/names.py`. An
  email that greets the vendor themself still uses their first name. Vendor
  responses carry `business_name` beside `f_name`/`l_name`.
- A client's signature now freezes `vendor_name` into the signed snapshot
  (contracts and documents), and the PDF prefers it, so renaming the business
  later doesn't change what a signed contract says the vendor was called.
  The fingerprint covers it for new signatures; older snapshots have none and
  render the current name, as before.
- `users.terms_accepted_at`: set when `POST /auth/register` or
  `/auth/google/register` (on the call that creates the account) is sent
  `accept_terms: true` — the web sign-up form's "I agree to the Terms and
  Privacy Policy" box. Not required, so the iOS app, which doesn't show the
  box yet, can still register; its sign-ups record nothing.

## 41. The client on the contract link can message their vendor (0083)

Decided 2026-11-03 (issue #67). A client who has only the contract link — no
account — couldn't ask "can we start at 7:30?" without making one.

- They write into the booking's **ordinary thread**, which the vendor reads and
  answers in Messages like any other (unread counts, pushes, the digest), not a
  separate guest inbox. `GET/POST /guest-bookings/{token}/messages`; the link
  is the whole credential, as for everything on that router.
- Without an account there's no user to be: their messages have a null
  `group_messages.sender_id`, and the booking names them
  (`guest_message_service.client_label`). The thread's one member is the
  vendor; the client's read state is `bookings.guest_messages_read_at`.
- The vendor's text replies reach them by email, with a link to the thread on
  the signing page — one per stretch of unread replies
  (`bookings.guest_message_emailed_at`), not one per message. Offers and
  system lines don't email: the contract's own emails cover those.
- A client *with* an account who uses their link writes as themselves, into
  the same thread the app shows them.
- A declined or withdrawn contract's thread stays readable but takes no new
  messages, like everything else on the link (`_require_live`).

## 42. A client sees the label their vendor sees on a chat

The vendor web app's Messages labels each chat Inquiry, Negotiation, Booked or
Closed (jorna-website #221), working it out itself from the Leads pipeline and
its bookings. The client app has neither — Leads is vendor-only, and a
client's bookings are spread across their plans — so for the client the label
comes from here: `message_labels.client_labels`, returned as `label` on each
chat row and on `GET /conversations/{id}`.

- **One rule, not two.** The stage is the Leads page's own
  (`pipeline_service`: `_is_live_unsigned`, `_outcome`, `SENT_STATES`), and
  the order — the chat's own agreed booking, an upcoming one, an open
  request, a past booking, then Closed — is the vendor app's `relationFor`.
  A change to either needs the other.
- **Only for the client.** A vendor's chats get `label: null`; their app
  already has a richer answer (it links to the lead, and shows the side
  panel), and two sources for one pill would drift.
- **A vendor's own leads aren't used.** A lead typed in or added from a
  Messages thread shows Inquiry to the vendor but nothing to the client: it's
  the vendor's note, and the client hasn't asked for anything yet.
- **Nor is a request on a plan the client hasn't sent**, which the vendor
  hasn't seen either (`sent_to_vendor`).
- Two queries for the whole inbox, not one per chat. No migration.

## 43. The vendor's Overview in one request

The vendor web app's Overview opened with five requests — the vendor, their
bookings, leads, inbox and pipeline — each paying its own round trip and its
own token check and user lookup. `GET /vendors/me/overview`
(`vendor_overview.py`) answers all five at once.

- **Each section is its route's answer**, by calling the same service
  functions, so nothing about a section can drift from what its own route
  says; a test compares them one by one.
- **A failing section is `null`,** logged, and the session rolled back so the
  ones after it still read. Overview already shows each card on its own; a
  broken inbox shouldn't blank the dashboard. Only "not a vendor" fails the
  request (404, as `/vendors/me`).
- **The sections run one after another,** in one session, where the browser
  ran five requests side by side. Whether one request beats five depends on
  how long each section takes against the round trips saved, so each
  section's time comes back (`timings`, and a `Server-Timing` header) —
  measured on staging rather than assumed. Running them in parallel would
  take five pool connections per Overview load; not worth it unless the
  timings say so.
- **The separate routes stay.** Every other page still uses them, and an
  older web app never asks for this one.

## 44. Accounts prove their email with a code (0084)

Sign-up never checked the address, so an account said nothing about who can
read its email. The user chose (2026-11-06) that **every client confirms
their email with a code right after sign-up**: it's what lets the inquiry
form require an account and send the client a copy of what they asked (the
next step; #32 stays as-is until then).

- **`users.email_verified_at`**, set by `POST /auth/email/verify` with the
  latest code from `POST /auth/email/send-code` (`email_verification_service`).
  `GET /me` says `email_verified`.
- **Codes work like signing codes (#27):** six digits, only a hash kept, a new
  one retires the old, ten minutes, five wrong guesses and it's gone, bound to
  the address it went to. The staging test code (`SIGNING_TEST_CODE`) works
  here too, so the E2E suite can sign up; never in production.
- **Google counts as proved.** A Google sign-up, or a Google sign-in whose
  address is the account's own, sets it; 0084 marks every Google-linked
  account. Google has already checked the address.
- **A new email un-proves it.** `PATCH /me` with a different address clears
  `email_verified_at`, and a code sent to the old address no longer works.
- **Nothing is blocked here.** Which screens ask for the code is the client
  apps' call (the client web app asks right after sign-up; the vendor app and
  iOS don't yet). The inquiry form is the first thing that will require it.
  Accounts made before this are unverified until they enter a code.

## 45. An inquiry needs a client account, and opens the thread

Reverses the "no account" part of #32 (user, 2026-11-06).
`POST /vendors/{id}/inquiries` now takes a signed-in client whose email is
confirmed (#44).

- **Who it's from is the account.** Name, email and (unless typed) phone come
  from the user. A `name` or `email` in the body is ignored, so an older page
  still works.
- **A vendor account can't send one** (403 "Switch to a client account…"),
  not even to another vendor. An unconfirmed email is 403 "Confirm your email
  before sending an inquiry", which the client app answers with the code
  step.
- **It's a message too.** The inquiry is posted into the client's thread with
  the vendor (`open_enquiry`: one thread per pair, reused if they've already
  asked a question, with the same block check and first-question limits), so
  the vendor can answer in Messages and the client sees it in theirs. The
  lead carries `user_id` and `conversation_id`.
- **Asking again isn't a new lead.** If the client's lead on that thread is
  still open, it takes the new details and goes back to `new` ("needs you");
  a won, lost or converted one gets a fresh lead.
- **The confirmation repeats what they sent.** #32 kept it to fixed words
  because anyone could put any address on the form; the address is now the
  account's own, proved by a code. Still once per client per vendor per day.
- **Kept from #32:** the honeypot, 5 a minute per IP, 50 a day per vendor,
  the vendor email with Reply-To the client.

## 46. An inquiry can say where the event is and which package (0085)

The inquiry form asks two more optional things (user, 2026-11-06): **where
the event is** (free text, like the contract's location) and **which
package** — a pick from the vendor's packages, defaulting to "not sure yet".

- **Kept on the lead:** `leads.event_location` and `leads.service_id`. The
  lead and the pipeline item show them (`event_location`, `service_name`;
  the pipeline's `location` / `service_name`, which were always empty for
  leads). The vendor can edit the location like the other lead fields.
- **The package must be this vendor's and not archived** (422 otherwise). A
  hidden package is accepted, as #32 counts it; the form only lists the
  ones the client can see.
- **In the thread,** the place and package join the details line, and the
  package rides along as the message's reference card (`meta.service_id`),
  as "Ask a question" from a package does. Both emails list them; the
  vendor's says "Not sure yet" when no package was picked.
- A later inquiry fills in what it gives; it never clears a place or
  package an earlier one gave.

## 47. An inquiry needs a package and a date

Changes #46 (user, 2026-11-06): the client **must pick one of the vendor's
packages** — there's no "not sure yet" — and **must give the event date**.
422 "Pick the package you're asking about" / "Add your event date" otherwise.
Everything else on the form stays optional.

- **Why:** a lead with a package and a date is one the vendor can answer or
  turn into a contract straight away.
- **Which packages:** the form lists the vendor's active ones (what the
  client can see). The server still accepts any of theirs that isn't
  archived, as #46 did. A vendor whose packages are all hidden can't get
  inquiries from the form; the form says so.

## 48. Contracts are sent in the client's chat

The user, 2026-11-06: a contract goes out **in the chat**, and the client
reviews and signs it **in their app**, not through a link. The e-sign legal
review has cleared, which lifts the hold on the signed-in client view
(#13's no-login link stays only for contracts already sent that way).

- **Sending posts a contract card** (`kind: "contract"`, `meta.booking_id`)
  into the client's thread with the vendor, and emails the client a note
  pointing there — no signing link. Every path that sends: a new contract,
  Send on a draft, a resend ("an updated contract"), a lead converted, and a
  marketplace request accepted with a proposal or the usual terms.
- **A contract needs a client account to be sent.** The client comes from
  the thread it's started in (`conversation_id`), the lead's account, or the
  request. No account, no send (400); a draft can wait. Vendors can no
  longer email a link or copy one (the web apps drop both).
- **The contract is the client's booking** (`user_id`), so the client app
  reads it as theirs and opens the same review → changes → sign steps, with
  the same email code, consent and signed record (#27).
- **Older link contracts keep working**: their link still opens, and they
  can still be resent by email.


## 49. A contract draft saves before it's finished

2026-11-14. The vendor web editor saves contract drafts to the server as the vendor works,
instead of only when they press Save as draft. Before this, drafts were lost two ways: an early
Save as draft was refused (no date yet, or a line not named), and work that was never saved
lived only in that browser's local backup.

- **A draft takes what the editor has so far.** A blank date or time is stored as `"TBD"`, the
  word the rest of the backend already reads as "not decided" (calendar, availability, payment
  dates all skip it). Lines may be unnamed or unpriced, and payments may not add up yet.
  `normalize_line_items` and `normalize_schedule` take `draft=True` for this.
- **It still needs one of the vendor's packages.** `Booking.service_id` can't be null, and
  contracts keep requiring a package (the 2026-10-26 plan); the editor waits for one before its
  first save.
- **Sending checks everything** (`_check_ready` in `send_contract`, on the first send): date,
  hours, the strict line-item and schedule rules over what was kept, and a total above $0.
- **A draft stays one version.** Editing it doesn't bump `revision` or record `edited`; the
  current revision's snapshot is overwritten instead (`snapshot_revision(replace=True)`).
  Otherwise every autosave would have added a revision and a timeline line. Nobody has read a
  draft, so there's no earlier wording to keep.
- Sent contracts are unchanged: every edit is still checked strictly and versioned.

## 50. Availability is bookings only (2026-11-16)

`GET /vendors/{id}/availability` reports a vendor busy only for bookings that commit them
(`commits_vendor_date`). Weekly hours (`vendor_availability`) and Google Calendar busy blocks no
longer count, and Google isn't asked: the web app dropped both from the vendor side, and the
product owner chose to ignore the data rather than keep honouring settings vendors can no longer
see or change. The response keeps its shape for the iOS app, with `baseline_hours_map: {}`,
`google_busy_times: []` and `google_calendar_connected: false`.

Left in place, unused by availability: the hours table and its `/vendors/me/availability`
endpoints, the Google OAuth flow, the busy-cache sweeps, and write-back of approved bookings to a
vendor's already-connected Google Calendar. Removing those is a separate cleanup.

## 51. What has to be settled before the client signs (2026-11-16)

`sign_contract` refuses, and the client's contract view lists as `sign_blockers`:

- **`waiting_on_vendor`**: the client's own changes are unanswered, on either flow (a field
  waiting on the vendor, or an open proposal). This reverses part of #23 and #26: signing used to
  withdraw an open proposal, and signing "as it is" dropped the client's open asks. Once the
  client has sent changes, the answer is the vendor's to give first. Signing "as it is" still
  works when the open changes are the vendor's (taking them as they stand).
- **`location`**: the place is blank or "TBD". The client can fill a blank venue in themselves
  (`fill_details`), so the refusal asks them to.
- **`price`**: `amount_cents` is zero or missing.

Vendors can still send drafts without these. The client app words the codes itself.

## 52. An inquiry says what and where; its chat message knows its lead (2026-11-16)

`POST /vendors/{id}/inquiries` now requires `event_type` and a location, and a `guest_count` when
the package is priced per person. The location comes in parts: `location_kind` `"city"` (city and
state) or `"venue"` (street, city, state, ZIP). It's stored as the one `event_location` line the
lead and the contract already use ("Edison, NJ" / "12 Maple Ave, Evanston, IL 60201"), so there's
no migration. A request without `location_kind` still sends `event_location` as one line, which
must be non-empty. Phone stays accepted but the web form no longer asks for it.

The thread message's text is a bulleted list (package, event, date, where, guests, then the note)
for apps that show text only. Its `meta.inquiry` carries `lead_id` and the same fields, so the web
app draws a card with **View lead**. The lead is made after the message (it needs the thread), so
the meta is added once the lead exists.

**iOS:** an inquiry from an iOS build that omits the event type or location is now refused (422).

## 53. /me says what the account is (2026-11-18)

An account is a vendor when it has a vendors row, as before. The web apps used to find that out
with a second request (`GET /vendors/me`) after the page had drawn, and showed the client app while
they waited. That was the flash of the wrong app vendors and clients saw around signing in. `GET /me`
now carries `is_vendor`, so an app knows what the account is as soon as it knows who's signed in.

A vendor sign-up makes a plain user; the vendors row only appears at onboarding's first step. Someone
who signed up as a vendor and left before that looked exactly like a client, and signing in again
sent them to the client app. `users.signup_side` (0091) records which sign-up made the account:
`"vendor"`, `"client"`, or NULL for accounts made before it existed and for iOS, which doesn't send
it yet. It's set once, when the account is created, and never changes: a Google sign-in to an
existing account ignores `side`. It says which side someone meant to join, never what they are:
`is_vendor` decides that.

When a new Google identity uses the shared sign-in page, which doesn't know the side, the web app
looks it up with `/auth/google/lookup` (creates nothing), asks "Planning an event, or a vendor?",
then calls `/auth/google/register` with the answer.

## 54. Every contract starts from the client's inquiry (2026-11-18)

A chat with a vendor starts one of two ways: the client asks a question, or sends the inquiry form.
Both reuse the client's one thread with that vendor (`open_enquiry`), so an inquiry sent from a
question chat lands in that chat. A contract should be built from the form's answers (date, event,
where, guests, package), so the vendor's Send contract waits for one.

- **`has_inquiry`** on a thread: it has a lead with `source` `inquiry_form`. A lead the vendor typed
  in or added from the thread doesn't count; it's the vendor's notes, not the client's answers. When
  the client then sends the form, `inquiry_service._lead_for` updates that same open lead, which
  then counts. Any lead status counts: a won or lost inquiry still left its details.
- **`POST /conversations/{id}/inquiry-request`** is the vendor's Send inquiry form: a message of kind
  `inquiry_request` that the client app draws as a card opening the form. Only the thread's vendor,
  only with a client on the thread, never once `has_inquiry` is true, and at most once in 24 hours
  so it can't become a nag. It skips the flood count, which is for typed messages.
- Its `content` is a full sentence with a link to the client's chat, so an app that doesn't know the
  kind (iOS today) still shows something to act on.
- No migration: `kind` is a free string (`String(16)`) and the request is just a message.
- The request is emailed to the client too (2026-11-18): a chat message and a push are easy to miss,
  and there's no contract until they answer. Best effort, like the contract email.

## 55. Converting a lead twice updates its draft (2026-11-18)

Audit bug 2: a lead converted again failed with "This lead has already been converted". The editor
converts a lead on its first autosave, so a second tab, a retry after a dropped response, or Send
contract opened twice from the chat each made the vendor's own save fail. While the contract the
lead was converted to is still a draft, it's the same contract: `convert_lead` now updates it with
what was sent (the fields an update takes; `service_id` rides on the package line) and returns it,
then sends it unless the request asked for a draft. Once it has gone out, a second conversion is a
409 that sends the vendor to Contracts, where it's edited or resent. Nothing new is ever created.

## 56. A lead the vendor typed in can be sent the inquiry form (2026-11-18)

Clients join Jorna by making an account to send a vendor's inquiry form; that stays the only way.
A vendor who meets a client by phone or in person types them in as a lead, and until now had no
way to point them at it. `POST /leads/{id}/inquiry-link` emails that lead the vendor's
`/inquire/?vendor=` link, with the vendor as reply-to.

- **Once a day per lead** (`leads.inquiry_link_sent_at`, 0092). The address is whatever the vendor
  typed, so it's limited like the in-chat request. A failed send isn't counted.
- **Not for a lead with a chat**: the vendor asks there with Send inquiry form (#54).
- **One client, one lead.** When the inquiry arrives and its thread has no open lead,
  `_lead_for` looks for an open lead the vendor typed in with no chat and no account whose email
  matches the client's, case-insensitive, and takes that one: it gains the chat, the account and
  the form's answers. Any other client's inquiry makes its own lead as before.

## 57. Usage is counted, never content (2026-11-18)

Version 2 of Contract Builder from Chat holds the AI back until we know vendors use the chat
panel. `usage_events` (0093) counts named actions the web app reports: the panel opened, Use
clicked and on what kind, the inquiry form sent, the inquiry link shared. Each name has an allowed
list of fields, each a short fixed value or a small number, so nothing a person typed can be
stored. A ceiling of 500 a person a day keeps a page bug from filling the table; past it events are
dropped quietly. What the backend already knows (inquiry requests sent, inquiries that followed)
is counted from its own rows in `GET /admin/usage-summary`, not reported twice.

## 58. The inquiry can say when (2026-11-18)

Contracts start from the client's inquiry (#54), but the form had no times, so the start and end
only ever came from chat. `time_start` and `time_end` ("HH:MM") are now optional on the form and
kept on the lead (0094). Both or neither: half a range is a contract that can't be signed, so
it's refused. A second inquiry with times updates the lead, like its other fields.

## 59. A detail agreed in chat is exact (2026-11-18)

The "Mentioned in chat" panel can only show what was said; it can't know what was agreed. A
`detail_proposal` message is the agreement itself: one side proposes a date, the times, a guest
count or one of the vendor's add-ons, and the other taps Agree or Decline. Values are checked as
the contract checks them, so an agreed one always fits it. Either side can propose (the vendor
proposing "4 pm start" is as common as the client asking). Only the other side answers, once;
a newer proposal for the same field replaces the open one, so the latest is always the one to
answer. It's a message, not a table: the thread is the record, and no migration is needed.

## 60. A price can be agreed in chat too (2026-11-22)

Propose a detail (#59) gains `price`: an amount in dollars and a unit (event, person, hour, day
or item — the contract's units). The unit is optional; left out, it's the unit of the package
the chat is about, so "$2,400" in a chat about a per-event package means per event without
anyone picking it. The package is the one on the client's latest inquiry, else the one on the
thread's lead, else the vendor's only active package; with none of those the unit is "event"
and the proposal names no package. A package priced per performer counts as per item, as the
contract editor already treats it. The package goes on the card (`meta.package`) so the contract editor
knows which line the agreed price is for. One open price at a time, like any other field.

## 61. A chat belongs to an event (2026-12-03)

With a full wedding and a birthday, the client's Messages was one long list. It now opens on
the client's events, then the vendor categories in one, then the chats (the Jorna-Client
design). So every conversation names its event (`conversations.event_id`, 0095), and the
summary rows carry `event_id`, `event_name`, `event_date`, `event_date_end`,
`event_location` and `vendor_category`.

A client's question threads with a vendor are one per event, not one per pair (#39 kept them
one per pair). A caterer doing the wedding and the birthday is two jobs with two contracts,
and one thread for both put the birthday's messages inside the wedding. Without an event, a
question goes to the thread with no event, else the most recently active one, so asking from
the vendor's page continues the conversation already going. A question asked before any event
was named moves into the first event an inquiry names (the inquiry form and
`POST /conversations/enquiry` take `event_id`, one of the caller's own). A contract records the
thread it was written in (`bookings.conversation_id`), so its card goes back there; a plan's
booking goes to its event's thread. The labels (#42) are worked out per thread when a client has
two with one vendor, so the wedding chat isn't Booked because the birthday was signed.

A plan chat's event is its plan's, read at the time, so moving a plan to another event moves its
chat. The category is the booked package's, else the package the inquiry asked about, else the
vendor's own. Deleting an event keeps its chats, with no event.

## 62. Audio calls in a vendor–client chat (2026-12-03)

Vendors and clients can call each other from their chat, audio only, so a call's details can
later become contract suggestions (step 1 of the voice-calls plan; steps 3 and 5 add the
transcript and the findings). The audio goes browser to browser over WebRTC: every call has
exactly two people, so no media server is needed and calling costs nothing. The server rings
(a `call` card in the thread, updated as the call moves on, a push notification, and
`GET /calls/incoming`, which the apps poll so a call rings on any page while web push is off), keeps a
record of each call, relays the connection setup (`call_signal` frames on the conversation's
socket) and hands out short-lived Cloudflare TURN credentials for networks that block a
direct link, falling back to STUN when no key is set or Cloudflare doesn't answer.

Either side may call, and only once the client has sent the inquiry form in that thread (#54):
before it, a vendor could ring someone who only asked a question. One ringing or live call per
thread. Each person answers "this call will be recorded" before audio connects, the caller when
calling and the other side when answering, and each answer is stored with the wording's version
(`CALL_CONSENT_VERSION`). A call records only if both agreed; a decline still lets the call go
ahead, unrecorded. A call rings for a minute before it's missed, and one nobody hung up ends
after four hours; a sweep every 15 seconds does both. Off behind `CALLS_ENABLED` until the
legal review of recording consent is done.

## 63. Call recordings become private transcripts (2026-12-03)

Step 3 of voice calls. On a call both people agreed to record (#62), each browser records only
its own microphone and uploads it in pieces during the call (`POST /calls/{id}/chunks`), so
every line's speaker is exact without guessing who spoke. The audio waits in a private Supabase
Storage bucket (`CALL_AUDIO_BUCKET`, default `call-audio`). Once the call has ended and both
sides have said they're done, or three minutes have passed, a job sends each side to Groq's
hosted Whisper, puts the two sides' lines in order by when each recorder started, stores them as
numbered segments, and deletes the audio. Rate limits and outages back off and retry (eight
tries); anything else fails the transcript and still deletes the audio. Without `GROQ_API_KEY`
a recorded call waits.

No endpoint returns a transcript: it exists only to produce contract findings (step 5). Each
contract version sent in the thread deletes the thread's transcripts and any audio still
waiting, so a call between versions helps only with the next one. Deleting a booking's threads
or an account deletes their calls first, since calls point at both.

## 64. Call transcripts become contract findings, checked in code (2026-12-03)

Step 5 of voice calls. When a call's transcript is stored, a job reads every transcribed call
in the thread together with the client's inquiry, the details already agreed in chat and the
vendor's packages, and asks a model for findings: a flat list of contract details (date, times,
location, guests, package, add-on, hours, price, discount, deposit, cancellation days, overtime
rate, special request), each with agreed / proposed by client / proposed by vendor / turned down
/ unresolved, who said it, and the transcript lines it rests on, plus open questions. A flat
list is what a mid-sized model fills in reliably, and it can hold "could we do 200?" and "150
max" as two findings.

The model is Llama 3.3 70B through OpenRouter for now (`CALL_FINDINGS_MODEL`), behind
`FindingsModel` so it can be swapped. Requests send a JSON schema with
`provider.require_parameters`, so OpenRouter only uses providers that enforce it; `ref_id` is an
enum of the vendor's real package and add-on ids, so an invented item can't come back. A reply
that still doesn't fit is retried once with the error. Then code checks each finding on its own
(real future dates, times and numbers in range, ids from the vendor's list, lines that exist)
and drops the ones that fail. A price only the client said becomes a client proposal. Which value
wins against the inquiry or the chat is the editor's to show, never the model's to decide.

Findings replace the thread's previous ones on each run and are read only by the thread's
vendor (`GET /conversations/{id}/call-findings`), each with the few lines it cites, never the
whole transcript. They're deleted with the transcripts when a contract version is sent. Off
behind `CALL_FINDINGS_ENABLED` until the evaluation set (`server/eval/call_findings`,
`scripts/eval_call_findings.py`) scores well; until then transcripts wait as pending.

## 65. A fixed TURN relay with no card on file (2026-12-03)

Calls between two different networks often need a TURN relay: on staging, two devices on
different networks exchanged the whole connection setup and still dropped, because no relay
was set. Cloudflare's TURN is free up to 1,000 GB a month, then billed per GB, and its spending
limits don't cover TURN, so nothing guarantees a card on file is never charged. A relay whose
free tier needs no card (ExpressTURN, Metered Open Relay) can never bill: when its allowance
runs out it stops relaying, and calls fall back to connecting directly, which most networks
allow.

So the backend also takes a fixed relay: `TURN_URLS` (comma-separated), `TURN_USERNAME` and
`TURN_CREDENTIAL`, handed to both browsers next to STUN when no Cloudflare key is set (or when
Cloudflare doesn't answer). All three must be set, or there's no relay. These free tiers use
one long-lived username and password, so it reaches the browsers of people in a call. That's
how such relays work, and the most anyone can do with it is spend the free allowance.

## 66. A call that never connects doesn't block the chat (2026-12-03)

On staging, a call was answered but the two browsers never connected, and neither
hung it up on the server (a tab closed or refreshed mid-setup). The server kept it
live for the four-hour limit, and since a chat holds one call at a time, nobody
could call again. Now:

- Each browser reports when its audio connects (`POST /calls/{id}/connected`,
  stored as `calls.connected_at`).
- A call answered but not connected within two minutes is ended, by the
  15-second sweep or when anyone starts a new call in the chat.
- The apps give up on their own after 30 seconds of "Connecting…".
- A chat showing a call that this window isn't part of offers to end it and
  call again. There's no rejoin: a fresh call is simpler and as quick.

## 67. Call findings can run on Groq's free tier (2026-12-03)

Staging's OpenRouter key has a $0 limit and no credits, so every findings request was
refused ("Key limit exceeded"), and Llama 3.3 has no free version on OpenRouter any more.
Paying needs a card on file, which the user wants to avoid (as with the call relay,
#65). Groq's free tier needs no card and staging already has its key for
transcription. Groq no longer offers Llama 3.3, but it enforces strict JSON schemas for
`openai/gpt-oss-120b`, which is what the findings need (#64).

So `CALL_FINDINGS_PROVIDER` picks who runs the model: `openrouter` (the default, Llama
3.3) or `groq` (`openai/gpt-oss-120b` unless `CALL_FINDINGS_MODEL` says otherwise). On
the free tier a rate limit is a retry, never a bill. The checks in code (#64) are the
same whichever model answers. Each retry is now logged with its reason, so a refused key
shows in the logs at the first attempt instead of the last.

## 68. Calls are recorded by default, with a notice and an opt-out (2026-12-04)

Replaces the per-call consent question of #62. The owner chose, and treats as approved by
legal, that the Terms of Service and Privacy Policy say calls in Jorna chats are recorded
and transcribed to suggest contract details. Instead of asking each person before audio
connects:

- Calls are recorded unless someone opts out. `consent` on start and answer defaults to
  true; false is an opt-out.
- Every call shows the notice "This call is recorded and transcribed": on the incoming
  call before answering, and on the call bar while it rings and runs, beside a
  "Recording" label. Staying on the call after it is the consent the Terms describe;
  each person's consent row names the notice version (`CALL_CONSENT_VERSION`).
- Either person can stop recording at any time while it rings or runs
  (`POST /calls/{id}/stop-recording`). The call goes on unrecorded, audio already
  uploaded is deleted, there's no transcript, and recording doesn't restart.

The Terms and Privacy Policy are still drafts (`drafts/` in the web repo; /terms/ and
/privacy/ answer 404), so until they're published the per-call notice is the only notice
anyone gets.

## 69. One pricer, and included hours are priced (2026-12-03)

What a package costs for one function is worked out in one place,
`app/services/pricing.py` (PR 1 of the Suggest vendors v2 plan). `estimate_amount_cents`
and `resolve_total_cents` — and so checkout, change requests, the chatbot's bundles and a
contract started from a booking — and the marketplace's search estimate all call it; the
search estimate used to keep its own copy of the arithmetic. Suggestions will call it too.

A per-hour package with `included_hours` now prices them: the rate × the included hours
is a base a shorter function still pays, and hours past them go at the package's own
`overtime_rate_cents`, else the hourly rate ($350/h with 4 h included: $1,400 for 3 h or
4 h, $2,100 for 6 h, $2,200 for 6 h with a $400 overtime rate). Included hours on a flat,
per-day or per-person package still only describe what it covers. The vendor-wide default
overtime rate isn't used here: it's a contract term for unplanned overtime, not a price
the vendor set on the package. Hours still unknown means no total, as before.

`performer` was already a stored unit (`ck_services_price_unit`); only
`canonical_price_unit`'s docstring said four. Not covered yet: add-ons, travel fees,
tax and catering minimums.

## 70. Addresses are four fields, and a missing pin never fails a save (2026-12-05)

Functions, vendors (where they travel from) and venue packages store an address as street,
city, state and ZIP (`app/utils/address.py`, PR 2a of the Suggest vendors v2 plan) instead of
one typed line: each part can be checked as it's entered, and the Census geocoder places a
clean address reliably. `location` keeps the joined one-line form so every older reader,
including `plan_readiness`, goes on working; a `location`-only edit from an older client
clears the four fields so the two never disagree.

The pin is looked up only when the address changes. If the geocoder doesn't answer, a
function or vendor still saves — the function has no pin, the vendor keeps their old one —
and `scripts/backfill_pins.py` fills the gaps later. A venue is the exception only because
venues already required coordinates; that rule is unchanged. The vendor's street address is
private: only its pin is used, for distance. The address isn't required yet;
`address_complete` on `GET /vendors/me` lets the vendor app ask for it.

## 71. Vibe words are a short fixed list, and `vibe` stays as the first (2026-12-05)

Vendors and packages pick up to three vibe words, and vendors and events pick traditions
(PR 2b of the Suggest vendors v2 plan). Both lists are fixed in `app/taxonomy/data.py` and
served by `GET /taxonomy`, not free text: suggestions match a client's words against a
vendor's, which only works if both chose from the same list. The vibe words are the six a
package's single `vibe` (0086) already offered, so nothing a vendor picked is lost.

`services.vibe` stays, as the first of `vibes`, for clients that read only that; writing either
updates the other (`service_service._with_vibes`). `VIBE_GROUPS` names the groups where the
look is what a client is choosing — venues, photo and video, decor, beauty, attire — where
the suggestion score weighs vibe most.

## 72. The vibe board is seeded from a file, and a client's hearts live on the event (2026-12-05)

The board's photos (PR 3 of the Suggest vendors v2 plan) are reference data, loaded by
`scripts/seed_vibe_board.py` from `scripts/vibe_board.json`, so a change is a reviewed commit
and every environment gets the same board. The file is empty until the open question of which
photos, and whose written permission, is settled; the flow treats an empty board as skipped.

The client hearts up to three, once per event (`events.vibe_picks`), as the review asked. What
is stored is the photos, not their words: the words are read when suggesting
(`vibe_board_service.client_words`), each counted once per hearted photo that carries it. A
photo taken off the board is made inactive rather than deleted, so an event that hearted it
keeps its words.

## 73. Suggest vendors scores packages for one function and builds one plan (2026-12-05)

PR 4 of the Suggest vendors v2 plan, with the Dec 3 review's changes:
`app/services/suggestion_service.py`, behind `SUGGESTIONS_ENABLED`. The old bundle builder
(`POST /chatbot/bundles`) stays for the legacy `/plan` page.

- **Filters.** An active package of a service the slot takes; a vendor free on the function's
  date, where only a *confirmed* booking blocks (approved or paid, no contract or a signed one),
  so unlike the marketplace's date filter an unsigned contract's hold doesn't; and in range — a
  venue within `VENUE_MAX_DISTANCE_MILES` (50, unchanged) of where it stands, anyone else within
  their travel radius or open to long distance. A vendor or venue with no pin is left out (no
  0.5 fallback): PR 2a lets them add a street address. A slot with nobody in range is searched
  once more at 1.5× and the pick says it's a stretch.
- **Score.** Budget 0.38, access 0.30, vibe 0.17 in the look-led groups (0.05 catering, 0
  elsewhere, 0 when the client skipped the board), reviews 0.15; weight a slot doesn't give vibe
  is shared out in proportion. Budget is 1 at or under the slot's share, 0 at 30% over, 0.35 for
  a price on request. Vibe is the share of the client's word weight (from their hearts) the
  package's words cover — the vendor's words when the package has none. Reviews are the package's
  own rating, smoothed toward 4.0. A vendor who knows all the client's traditions gets +0.08,
  some +0.04.
- **Plan.** The best per slot (one vendor per plan); while more than 10% over budget, the swap
  that loses least; then, while money is left, the swap with the best gain per dollar, only if
  it gains at least 0.05 and fits. Three alternatives per slot. A price-on-request pick stays out
  of the total and is named in `unpriced_slots`.
- **Functions vs slots.** A vendor already on the event in a slot is offered first; in
  photography, videography, DJ and decor they are the only one offered, so a wedding keeps one
  photographer across its functions.
- **Shares.** Each slot's typical share of the budget is a starting value in
  `suggestion_config.BUDGET_SHARES`, not from the plan, which left them open.
- Each run is logged (`suggestion_runs`: inputs, what was shown in what order, what was added or
  taken off) to tune these from real choices.


## 74. A vendor can choose to take overlapping bookings, with no limit (2026-12-22)

A venue with several halls (Oasis Palace, six halls) rents them out at the same time, but one
approved, signed or held booking blocked the whole vendor for its hours. `vendors.allows_overlapping_bookings`
(0105, off by default, `PATCH /vendors/me`) turns that off for one vendor: `commits_vendor_date`
and Suggest vendors' `_confirmed` leave out every booking of such a vendor, so nothing blocks
them — approving, sending or changing a contract, checkout, guest bookings, the calendar, the
marketplace date filter, the bundle builder and Suggest vendors all treat them as free.

There is no limit and no per-package check, even for the same hall twice: the vendor turns a
clash down themselves. Chosen over blocking per package (each hall blocks only itself), a
count of events at once, and per-package blocking for every vendor (which would let a DJ with
two packages be booked twice for one night). Every other vendor is unchanged.

## 75. An inquiry keeps what the client said, and a first one makes their event (2026-12-22)

A staging walkthrough found an inquiry losing things on the way to the vendor (fix plan in the
"Staging walkthrough: fix plan" doc). Lead items in the pipeline now carry the inquiry's
`time_start`/`time_end`, an `estimated_value_cents` (the package's `service_total_cents` for
the lead's guests and hours) and the package's `capacity` as `package_capacity`, so the web app
can warn when the guests outnumber the room.

On a venue package's form with no place given, the event is at the package's own `location`
(venue packages always have one); a place the client did give still wins. An inquiry with no
`event_id` joins the client's event with the same date and event type; failing that, a client
with no events at all gets one made from the inquiry (name and type from `event_type`, plus
date, place and guests). A client who has events and picked "Not for an event yet" keeps that
choice. Before, a new client's inquiry, and the contract that followed, belonged to no event and
My Events stayed empty.

## 76. The vendor consents in their own words; a sent contract answers the thread (2026-12-22)

The countersignature asked the vendor to agree to the client's e-records consent, which ends
"I'll keep my email address up to date with my vendor". The vendor now gets
`esign_consent.VENDOR_TEXT` ("…up to date in my Jorna account"), versioned on its own as
`VENDOR_VERSION`, so each vendor is asked once more and clients are not asked again. Pending
counsel's review, like the client's text.

A contract sent in the chat marks everything before it in the thread read for the vendor:
sending it from Leads answers the client's inquiry, which was otherwise left unread because the
vendor never opened the chat. The chat card's meta also carries `amount_cents`, `date_iso` and
`date_end`, so the client's card can say what and when without opening the contract.

## 77. Directory listings: Jorna lists vendors before they join (2026-12-29)

Vendors see joining as a risk, so Jorna first lists them itself, from their own websites and
public pages, and shows clients their contact details instead of an inquiry. Contacts are
counted (PR 2) so a vendor can later be shown how many couples reached them. Plan: the
"Jorna directory listings plan" artifact; issues backend #251–#254, web #398–#401.

A listing is an ordinary `vendors` row with `listing_type = 'directory'` (0106), so search,
packages, saving, compare and suggestions need almost no change. Every vendor row needs an
account, so one house account (`directory@jorna.invalid`, no password, made on first use by
`services/directory.house_account`) owns them all. The .invalid domain can't receive mail or be
a Google account; login and password reset refuse it anyway. Because the account is shared:

- each listing has its own pin (`vendors.latitude/longitude`), which search, Suggest vendors and
  the bundle builder read before the account's (`directory.vendor_pin`);
- the public profile never returns the account's email or phone; the business's own
  (`public_phone`, `public_email`) go out only through the contact endpoint;
- admin package edits go through a vendor-scoped path (`create_service(vendor_id=…)`,
  `update_service/delete_service(as_admin=True)`), which reaches directory listings only.

Inquiries, enquiries, bookings, negotiations and sending a plan are refused with one 409
(`directory.refuse_if_directory`); bundle group chats and booking notifications skip listings.
A plan may still hold a listing's package as a pick. `hidden_at` keeps drafts out of every
client list (`directory.visible`, and `service_service.listed`). Business name is required.
Admin notes, checked date and per-fact `sources` are admins-only.

**Import, pins and typical prices (0107).** Listings come from web research as a batch file
(`POST /admin/listings/import`), never typed in. Each vendor becomes a hidden draft; approving
(`/approve`, or unhiding) is refused without a pin. Pins: an explicit pin, else the Census
geocoder for a street address, else that address's ZIP center flagged `check_pin`, else the
town's center; with none, `needs_town`. Town and ZIP centers come from the Census Gazetteer
files, kept as `app/assets/geo/*.tsv.gz` and loaded in memory (`services/places.py`), not a
table: 80,000 fixed rows nobody edits needed no migration against production, and tests get
them for free. NJ townships (Edison, Woodbridge) are county subdivisions, so those are merged in.
Prices: the pilot found only 5 of 25 vendors publish one, so a package's `price_source` is
`published` (with `price_checked_on`), `typical` (the admin-set range for its service and metro
in `typical_prices`; `price` stores the middle, `price_low/high` the range, and a range change
reprices them) or `on_request` (no range: `price` 0, left out of search price filters, Suggest
vendors' budget and the bundle builder). Member packages are `vendor`. Duplicates are flagged
by website, phone or name and town; the same name on the same site or phone is skipped.

**Contact tracking (0108).** `listing_contacts` records views, reveals and taps
(`services/listing_contacts.py`). A view counts once per visitor id (or signed-in client) per
vendor per UTC day, for member vendors too, so their dashboards can use it later; the vendor's
own visits don't count. A reveal (`POST /vendors/{id}/contact`, signed in, directory listings
only) is the only way out for `public_phone`/`public_email`, and counts once per client per
listing per day. "Contacts" in every total are reveals plus website and Instagram taps: a call,
text or email tap follows a reveal already counted. An event id is kept only if it is the
caller's own. Admin stats are counts only. Deleting an account clears its `user_id` and keeps
the counts; deleting a listing or vendor removes its rows. "Is this your business?" requests
(`listing_owner_requests`) take a honeypot and a per-address limit like the inquiry form.

**Contacted and Booked outside Jorna (0109).** A listing takes no booking, so the event board
learns about it two ways. Every listing the client revealed or tapped *for this event* sits in
the Inquiry column labelled Contacted (`source: "contacted"`), not a fourth column, so the
board's layout doesn't change. A client marks a vendor booked in `outside_bookings`: a
directory listing (member vendors are refused: they take bookings on Jorna) or a vendor not on
Jorna, typed in by name. It fills its service slot as Booked (`source: "outside"`) and its price
counts in `committed_cents`. A directory plan pick's action is `contact`, not `send_inquiry`.
Outside bookings go with their event; listing contacts keep their counts without it.

## 78. A business claims its directory listing with a link an admin sends (2026-12-31)

Stage 2 of the directory (#77): a listed business takes over its listing and becomes a member
vendor, with its contact history as the welcome (`services/listing_claims.py`, 0110).

- **An admin vouches, a link carries it.** After checking the owner is real (usually by calling
  the listed number), an admin makes a claim link (`POST /admin/listings/{id}/claims`), and can
  have it emailed. Whoever opens it signed in gets the listing. Jorna doesn't try to prove
  ownership in software: the admin's check is the proof, and the link only delivers it. Links
  are single use, last 30 days, are stored as a SHA-256 hash, and a new one revokes the
  listing's open ones. The claim page posts the token in a body, so it stays out of logs.
- **The row moves; nothing is copied.** Claiming sets the vendor's `user_id` to the claimer and
  `listing_type` to `member`, and stamps `vendors.claimed_at`. The same `vendor_id` keeps its
  packages, `listing_contacts` and outside bookings, so the numbers follow it. Review flags are
  cleared; a hidden draft goes live if it has a pin and an active package. Open "claim" owner
  requests for it are marked handled.
- **One vendor profile per account.** Thirty-odd lookups find "my vendor" by `user_id` and take
  the first, so an account that already has one is refused (409) rather than given a second.
  Combining two is done by hand if it ever comes up.
- **Prices become theirs by setting them.** A claimed listing keeps Jorna's `published`,
  `typical` or `on_request` labels until the vendor sets a price; any vendor edit with a `price`
  makes it `vendor` and drops the range (resending the same price confirms it). Typical-range
  changes already reprice directory listings only, so a claimed one is never repriced.
  `GET /vendors/me/stats` gives the vendor the admin stats for their own listing, plus how many
  prices are left to confirm.
