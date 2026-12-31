# API

This is the canonical contract — both client repos' own `docs/API.md`
describe this from the outside and can lag. For the full, always-current
endpoint list with request/response schemas, run the server locally and open
`/docs` (Swagger UI, FastAPI's auto-generated docs) or `/redoc`; this file
covers the conventions and the flows that aren't obvious from the schema
alone. For which router owns which resource, see `docs/MODULE_MAP.md`.

## Auth

- `POST /auth/register`, `/auth/login`, `/auth/google/lookup`,
  `/auth/google/register` return `{ access_token, refresh_token, ... }`.
- **`access_token`**: JWT, 60 min lifetime (`ACCESS_TOKEN_EXPIRE_MINUTES`).
  Sent as `Authorization: Bearer <token>` on every authenticated request.
  Clients should hold this in memory only, never persist it — it's
  short-lived by design so a leak (XSS, disk access) has a small blast
  radius.
- **`refresh_token`**: 30 days (`REFRESH_TOKEN_EXPIRE_DAYS`), used against
  `POST /auth/refresh` to get a new access token (and a rotated refresh
  token — the old one is invalidated on use). Longer-lived, so clients
  persist this one (e.g. iOS Keychain, web `localStorage`) — but a leaked
  refresh token is a bigger deal than a leaked access token, since it's
  usable until logout/expiry, hence rotation on every use.
- `/auth/google/lookup` vs `/auth/google/register`: `lookup` never creates an
  account (a client showing a "complete your profile" form after a lookup
  miss must keep calling `lookup`, not switch to `register`, or it will try
  to create an account that already exists mid-flow); `register` creates the
  account on first use if one doesn't exist, for a one-tap sign-up flow with
  no separate form. Both answer a bad Supabase token (bad signature, wrong
  audience, or a key id the project's JWKS doesn't have) with `401`, and
  `503` when Supabase's JWKS can't be fetched.
- `POST /auth/forgot-password` always returns `200` regardless of whether the
  email exists — an intentional anti-enumeration measure, not a bug.
- `POST /auth/email/send-code` and `POST /auth/email/verify {code}` (Bearer
  JWT): prove the account reads its email with a 6-digit code (DECISIONS
  #44). Both answer `{email_verified: true, email}` once it's proved;
  send-code otherwise answers `{email_verified: false, sent_to,
  expires_in_minutes}` (`sent_to` masked). Wrong / expired / too many tries
  are `400` with a readable `detail`; a failed send is `502`. `GET /me`
  carries `email_verified`; changing the email in `PATCH /me` clears it.
- **What the account is (0091, DECISIONS #53).** `POST /auth/register` and
  `POST /auth/google/register` take an optional `side`, `"client"` or
  `"vendor"` (anything else is 422), stored as `users.signup_side`; Google
  stores it only when that call creates the account. `GET /me` and
  `PATCH /me` return `is_vendor` (the account has a vendor profile) and
  `signup_side` (`null` for older accounts and iOS). `is_vendor: false`
  with `signup_side: "vendor"` is a vendor who hasn't finished onboarding.
- `POST /auth/logout` invalidates all access tokens; pass `refresh_token` in
  the body to log out only that device, or omit it to invalidate every
  refresh token for the user (all devices).

## Error shape

Handled errors (`AuthError` and similar per-domain exceptions) map to
`HTTPException` with a real status code and a `detail` string. Unhandled
exceptions in `/auth/register` are caught, logged via
`logger.exception(...)`, rolled back, and mapped to a generic 400 (unique
constraint violation → "Email or username already taken") or 500 — this
pattern (catch domain errors specifically, log-and-rollback-and-generic-500
for the rest) is the convention to follow in new routes, not per-route ad hoc
error handling.

## Chatbot / bundle builder

Stateless — see `docs/ARCHITECTURE.md`. The client owns and round-trips the
`state` object; nothing is persisted server-side until a bundle is actually
selected/booked.

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /chatbot/start` | none | Begin a session, returns the opening prompt + empty state |
| `POST /chatbot/step` | Bearer JWT | Advance one step; returns next prompt + updated state. `current_step` in the request is the step being *answered* — i.e. the `next_step` from the response you're replying to |
| `POST /chatbot/bundle` | none | Single-shot bundle from all inputs at once; **not persisted**, just a preview the user can refine via `/chatbot/step` |
| `POST /chatbot/bundles` | Bearer JWT | Generates and **persists** three draft bundles (Budget, Top Rated, Balanced) as pending bookings with vendor notifications held |
| `POST /bundles/{bundle_id}/select` | Bearer JWT | Keep one bundle from a `/chatbot/bundles` comparison, discard the other two |

## Bookings & bundles

Every booking belongs to a bundle (a bundle groups one or more per-vendor
bookings under one event; each is negotiated/paid/checked-in independently —
changing one never affects siblings in the same bundle). Three entry points
create bookings: `POST /bookings` (direct, single-booking bundle unless
`bundle_id` given), the chatbot step flow, and the 3-bundle compare flow
above. See `docs/ARCHITECTURE.md` for what happens to a booking's payment
after it's created.

New bookings for the vendor (DECISIONS #30): a booking dict carries `vendor_seen_at`.
`GET /bookings/vendor/new-count` → `{count}` counts the signed-in vendor's signed bookings
they haven't opened (voided ones excluded); `POST /bookings/{id}/seen` (vendor on the
booking only, else 403) sets it the first time and returns `{booking_id, vendor_seen_at}`.

## Leads pipeline (vendor)

`GET /leads/pipeline` returns everything before a signed contract in one
list (`pipeline_service.py`, DECISIONS #20): marketplace requests, unsigned
contracts and informal leads. Each item has `stage` (`inquiry` until the
contract link is sent, then `negotiation`), `source` (`request` | `contract`
| `lead`), `attention` (`needs_you` | `waiting` | null) with an
`attention_reason` (`changes_proposed`, `new_request`, `new_lead`, `draft`,
`counter_offer`, `declined`, `expired`; `sent`, `viewed`, `revised`,
`counter_sent`, or the lead's own status while waiting), `archived`, and `created_at`/`updated_at`. `counts`
summarises the unarchived items. A request on a plan the client hasn't sent yet isn't listed or
counted — the vendor can't answer it until it's sent — the same rule `GET
/bookings/vendor/{id}` follows (`booking_service.sent_to_vendor`).

Closed leads stay in the list, archived (DECISIONS #28). `outcome` says how
each ended: `declined` (the vendor declined the request), `cancelled_by_client`
(the client took a sent request off their plan), `contract_declined`, or
`not_going_ahead` (a lead marked `lost`); null for an open one.
`outcome_note` is the vendor's decline note or the client's decline reason.
Booking items also carry `client_note`, `time_start`, `time_end` and
`guest_count`, so the drawer can show what the client sent.

- `PUT /bookings/{id}/status` takes an optional `note` (≤500) with
  `rejected`: the vendor's reason, stored as `vendor_decline_note`, returned
  on the vendor's and the client's booking payloads, and emailed to the
  client. Cancelling a booking both sides signed requires it (400 without),
  and logs a `cancelled` contract event with `{reason}`.
- `POST /leads` and `PATCH /leads/{id}` return 422 for an email that doesn't
  look like one, a phone that isn't 7–15 digits, an event date in the past,
  or a `guest_count` outside 1–100,000. Leads carry `event_type`,
  `guest_count` and `source` (`manual` | `messages` | `inquiry_form`), plus
  `event_location`, `service_id` and `service_name` (#46; the vendor can
  PATCH `event_location`); lead items in the pipeline have them as
  `event_name`, `guest_count`, `lead_source`, `location`,
  `service_name` and `service_id`, plus `time_start`/`time_end`,
  `estimated_value_cents` (the package priced for the lead's guests and
  hours; null for a rate whose quantity isn't known) and `package_capacity`
  (a venue package's `capacity` attribute, or null) (DECISIONS #75).
- `POST /vendors/{vendor_id}/inquiries` — Bearer JWT, the inquiry form
  (DECISIONS #32, #45). The sender is a client account with a confirmed email
  (#44); name and email come from it (a `name`/`email` in the body is
  ignored). Body: `service_id` and `event_date_iso` **required** (#47; 422 "Pick the
  package you're asking about" / "Add your event date"; the package must be
  the vendor's and not archived), and optional `phone` (else the
  account's), `event_type`, `event_location` (≤255), `guest_count`, `note` (≤2000), and `website` (a honeypot;
  leave it empty). 201 `{received: true, vendor_name, conversation_id}` —
  the client's thread with the vendor, which the inquiry is posted into.
  401 signed out; 403 "Confirm your email before sending an inquiry", 403
  "Switch to a client account to send inquiries", or 403 when either side
  has blocked the other; 404 for an unknown vendor or one with no package;
  422 with a plain message for a bad field; 429 at 5/minute per IP, 50/day
  per vendor, or the thread limits (3 vendors unanswered, 10 new a day).
  Makes a `new` lead with `source: inquiry_form`, `user_id` and
  `conversation_id` (or brings the client's open lead on that thread back
  to `new`), emails the vendor (Reply-To the client) and sends the client a
  copy of what they sent, once per vendor per day.
- Removing a sent request from a plan (`DELETE /bundles/{id}/bookings/{booking_id}`
  while the plan isn't a draft) keeps the booking: `status: rejected`,
  `rejected_reason: client_cancelled`, `cancelled_at` set. Removing it again
  deletes it.

- `POST /bookings/{id}/archive` `{archived: bool}` hides or restores a
  request or unsigned contract. It declines, voids and notifies nothing;
  signed bookings 400. Leads archive via `PATCH /leads/{id}` `{archived}`.
- `POST /conversations/{id}/lead` makes a lead for the couple in a
  two-person thread — 201 new, 200 when the thread already has an open lead.
- `GET /conversations/unread-count?include_plan_chats=false` leaves plan
  group chats out of the count, for the vendor app, whose Messages doesn't
  list them. Defaults to `true`.
- `POST /conversations/{id}/unread` counts the thread as unread for the
  caller until they next open it (`GET …/messages` at offset 0).
- `POST /conversations/booking/{booking_id}` returns the booking's own
  thread if it has one, else the thread its contract was written in (or its
  lead's), else the client's question (`enquiry`) thread with that vendor
  for the booking's event, else a new booking thread (DECISIONS #39, #61) —
  so the returned thread's `booking_id` can be null.
- **Calls (DECISIONS #62; 404 unless `CALLS_ENABLED`).** `POST /conversations/{id}/calls`
  `{consent}` rings the other person in a vendor–client thread (400 for any other thread, 409
  before the client's inquiry or while a call is ringing or live) and returns `{call,
  ice_servers, message}`; `message` is the `call` card (`meta`: `call_id`, `status`,
  `recording`, `duration_seconds`), updated in place as the call moves on.
  `GET /conversations/{id}/calls/active` → `{call}` or `{call: null}`. `GET /calls/incoming` →
  `{calls}` ringing for the caller of the request, each with `caller_name`; the apps poll it,
  since web push is off. `GET /calls/{id}`.
  `POST /calls/{id}/answer` `{consent}` (the person being called) → `{call, ice_servers}`;
  `recording` is true only if both agreed. `POST /calls/{id}/decline`, `POST /calls/{id}/end`
  (hanging up while it rings leaves it `missed`). `POST /calls/{id}/signal` `{data}` relays an
  offer, answer or ICE candidate (413 over 64 KB, 409 once the call is over). The
  conversation socket carries `{type: "call", event, call}` (ringing, accepted, declined,
  ended, missed) and `{type: "call_signal", call_id, from_user_id, data}`; each browser
  ignores its own signals. A call `status` is ringing, live, ended, declined or missed.
- **Call recordings (DECISIONS #63).** `POST /calls/{id}/chunks` (multipart: `seq`,
  `started_at_ms` — when this browser's recorder started, the same on every piece — `final`,
  and `file`, an audio piece up to 5 MB) uploads the caller's own microphone. 409 unless both
  agreed to record, the call is live or ended under ten minutes ago, and the transcript is
  still pending; 413 too large, 415 not audio. `final` with no file just says this side is
  done. Transcripts are never returned to either app.
- **Call findings (DECISIONS #64).** `GET /conversations/{id}/call-findings` (the thread's vendor
  only; 403 for the client) → `{findings: [{finding_id, field, value, ref_id, status, said_by,
  lines: [{speaker, at, text}]}], open_questions, pending}`. `field` is one of date, end_date,
  times, location, guests, package, addon, hours, price, discount, deposit, cancellation_days,
  overtime_rate, special_request; `status` is agreed, proposed_by_client, proposed_by_vendor,
  turned_down or unresolved. Values: "YYYY-MM-DD", "HH:MM-HH:MM", whole numbers, a package or
  add-on's name (its id in `ref_id`), price as "dollars/unit". `POST /calls/{id}/findings/rerun`
  (the vendor; 409 without a transcript) reads the thread again.
- **Chats by event (DECISIONS #61).** `GET /conversations` rows and
  `GET /conversations/{id}` carry `event_id`, `event_name`, `event_date`,
  `event_date_end`, `event_location` (all null for a chat with no event) and
  `vendor_category` (null for a plan chat). `POST /conversations/enquiry` and
  `POST /vendors/{id}/inquiries` take an optional `event_id`, one of the
  caller's events (404 otherwise): question threads are one per client,
  vendor and event, and a thread with no event yet takes the first event an
  inquiry names. Offer and `system` messages carry
  `meta.booking_id` and `meta.bundle_id`.
- `GET /conversations` rows and `GET /conversations/{id}` carry `label`:
  for the client in a chat with one vendor, `{stage, booking_id,
  service_name}` with `stage` one of `inquiry`, `negotiation`, `booked`,
  `closed` — the label that vendor sees on the chat (DECISIONS #42). Null
  for the vendor (their app works out its own), for plan chats, and when
  nothing's been requested.
- **Inquiry first (DECISIONS #54).** `GET /conversations` rows and
  `GET /conversations/{id}` carry `has_inquiry`: the thread has a lead the
  client sent through the inquiry form (`source` = `inquiry_form`); a lead the
  vendor added doesn't count. `POST /conversations/{id}/inquiry-request`
  (the thread's vendor only) posts a message with `kind` `inquiry_request`
  and `meta.vendor_id`, asking the client to fill in the form; its `content`
  says so with a link to the client's chat. 201 with the message; 403 for
  anyone but the thread's vendor, 400 on a thread with no client, 409 once
  `has_inquiry` is true, 429 within 24 hours of the last one.
- **Propose a detail (DECISIONS #59).** `POST /conversations/{id}/details` `{field, value}`: `field`
  is `date` ("YYYY-MM-DD", not past), `times` ("HH:MM-HH:MM"), `guests` (1–100,000), `addon` (an
  add-on id from the vendor's packages) or `price` (dollars, "2400" or "2400.50", with an optional
  `unit`: event/person/hour/day/item, defaulting to the unit of the package the chat is about —
  DECISIONS #60; `meta` then adds `unit` and, when a package was found, `package: {service_id, name}`).
  `unit` on any other field is a 422. Either side of a client–vendor thread (403 otherwise);
  422 for a value the contract couldn't take. 201 with a message of kind `detail_proposal`,
  `meta: {field, value, label, status: "open", proposed_by, addon?}`; an open proposal for the
  same field becomes `replaced`. `POST /conversations/{id}/details/{message_id}/agree|decline`:
  the other side only (403 for the proposer), while open (409 after); returns the message with
  `status` `agreed`/`declined`, `answered_by`, `answered_at`, broadcast so open chats update it.
- **Inquiry link for a lead (DECISIONS #56).** `POST /leads/{lead_id}/inquiry-link` emails a lead the
  vendor typed in the link to their inquiry form (`{CLIENT_WEB_APP_URL}/inquire/?vendor=…`), with
  the vendor as reply-to. 200 `{sent, link, sent_to}`; 400 with no email or a closed lead; 409 when
  the lead already has a chat (ask there); 429 within 24 hours (`leads.inquiry_link_sent_at`,
  0092); 502 when the email fails (not counted). The client's inquiry then attaches to that lead
  by email instead of making a second one.
- **Times on the inquiry (DECISIONS #58).** `POST /vendors/{id}/inquiries` takes optional
  `time_start` and `time_end` ("HH:MM", 24-hour), both or neither (422 otherwise). They're kept on
  the lead (`leads.time_start`/`time_end`, 0094, also on `GET /leads`), in `meta.inquiry`, as a
  "• Time: 4:00 PM – 10:30 PM" line in the message and in the vendor's email.
  It also emails the client "{vendor} asked for your event details" with a link to the chat
  (best effort: the card is posted either way).
- Vendor booking payloads now carry `created_at` (null before 0066),
  `sent_at` and `vendor_archived_at`.

## Vendor overview (vendor, DECISIONS #43)

- `GET /vendors/me/overview` — what the vendor web app's Overview opens with, in one request:
  `{vendor, bookings, leads, conversations, pipeline, timings}`. Each section is exactly what its
  own route returns (`GET /vendors/me`, `GET /bookings/vendor/{vendor_id}?limit=100`,
  `GET /leads`, `GET /conversations`, `GET /leads/pipeline`), or `null` if that section failed —
  the rest still come. `timings` is each section's milliseconds, repeated as a `Server-Timing`
  header. 404 when the caller has no vendor profile, as `/vendors/me`.

## Earnings ledger (vendor, DECISIONS #33)

- `GET /vendors/me/ledger?year=` — every payment on the vendor's signed bookings, due in `year`
  (2000–2100; omitted means all time). Returns `{year, today, rows, other_rows, totals,
  payment_methods}`. A row has `row_id`, `booking_id`, `installment_id` (null for a "Full amount"
  row from before contracts), `label`, `sequence`/`count`, `amount_cents`, `due_on`, `due_type`,
  `due_days`, `status` (`received` | `client_says_sent` | `cancelled` | `overdue` | `due_soon` |
  `scheduled`), `marked_paid_at`, `marked_by_client`, `paid_via`, `confirmed_at`, `reminded_at`,
  `can_remind`, `can_undo`, `events` (`payment_marked`, `payment_confirmed`, `payment_reminder`,
  `payment_not_received`, with `paid_via` / `reminder` / `step`), and `booking` (client name,
  event name and dates, location, `state` upcoming | done | cancelled, `total_cents`,
  `has_contract`, `contract_title`, `signed_at`, `signed_by`, `addenda_count`,
  `cancellation_document_id`). `totals` has received / to come / overdue / waiting, each in
  cents with a count. `other_rows` is the rest of each shown booking's schedule. 403 for a
  non-vendor.
- `POST /contracts/{id}/payments/{installment_id}/remind` — emails the client about an overdue
  payment. 400 if it isn't overdue or there's no client email, 429 if already reminded today.
  Returns the row.
- `POST /contracts/{id}/payments/{installment_id}/not-received` — undoes one step: the client's
  "sent" (and emails them), or the vendor's "received". 400 on a cancelled booking or when
  there's nothing to undo. Returns the row.
- `POST /guest-bookings/{token}/payments/{installment_id}/mark-paid` takes an optional
  `{paid_via: "venmo" | "zelle" | "other"}` (422 otherwise); payment schedules include `paid_via`.

## Contract templates (vendor)

`GET/POST /contract-templates`, `PATCH/DELETE /contract-templates/{id}` — the vendor's saved
templates (0065). The body is the web builder's own shape and the server never reads it. `kind`
is `agreement` | `addendum` | `cancellation`; up to 50 per vendor.

`service_id` (0076, DECISIONS #31) marks the vendor's edited copy of a package's template. Every
package has a template, built by the web from the package and the vendor's defaults until it's
edited; saving the edit is a POST with `service_id` (the vendor's own package, agreements only —
404 / 400 otherwise; 409 if that package already has one, which is then a PATCH). Deleting it is
"Reset to package". The list returns `service_id` (null for ordinary templates).

## Contract documents (vendor + public)

Contracts (`POST/PATCH /contracts`, and `POST /bookings/{id}/propose`) also take `document_title` (≤200) and
`document_layout`: up to 40 blocks `{id?, type}`, where type is `parties`,
`event`, `items`, `schedule` or `signature` (each at most once), or `terms`
with `title`/`body`. Terms blocks become `terms_clauses`. The guest payload carries both. Templates take
`kind` (`agreement` default, `addendum`, `cancellation`). DECISIONS #21.

Addenda and cancellations attached to an agreed booking:

- `GET /contracts/{booking_id}/documents` → `{items, total}`.
- `POST /contracts/{booking_id}/documents` `{kind, title?, sections:[{title, body}], send?, email_client?}` → 201.
- `PATCH /contract-documents/{id}` `{title?, sections?}`; this is refused once signed, declined or voided.
- `POST /contract-documents/{id}/send` `{email_client?}`. 400 while any section still has a `___` blank (also on create with `send: true`).
- `POST /contract-documents/{id}/void`; a signed document gets a 400.
- Public routes (no auth, rate-limited):
  - `GET /guest-documents/{token}?preview=`: a draft gets a 404, and the first open marks it viewed.
  - `POST …/sign` `{signer_name}`.
  - `POST …/decline` `{reason?}`.
  - Voided or declined documents get a 410; an already-signed document gets a 400 on sign.

## Sending a contract: in the client's chat (DECISIONS #48)

A contract goes out in the client's chat. `POST /contracts`, `POST /leads/{lead_id}/convert`,
`POST /contracts/{id}/send`, `POST /bookings/{id}/propose` and accepting a request with the
vendor's usual terms (`PUT /bookings/{id}/status` to `approved`) post a `kind: "contract"` message
(`meta.booking_id`, `meta.contract_status`) into the client's thread with the vendor, and email
the client a note pointing to it (`{CLIENT_WEB_APP_URL}/conversation/?id=…`). The email has **no
signing link**. `email_client` is ignored.

- **Which client:** `conversation_id` on `POST /contracts` / convert (one of the vendor's threads;
  400 otherwise), else the lead's account (`leads.user_id`), else the marketplace request's.
  Sending without one is 400 "Send contracts from your client's chat on Jorna — start it from
  Messages or their lead". A draft can be saved without one.
- **Converting a lead again** (DECISIONS #55): while the contract it was converted to is still a
  draft, `POST /leads/{lead_id}/convert` updates that draft with the body's fields and returns it
  (201, same `booking_id`), sending it too unless `draft` is true. Once it has gone out it's 409
  "This lead already has a contract. Open it from Contracts to edit or resend it." (was 400).
- The contract's `user_id` is that client, so it's in their bookings (`GET /bookings/{id}` gives
  them `contract_token`), and they open it in their app.
- `email_sent` is `true`/`false` for whether the provider took the email. The timeline records
  `posted_to_chat` and `emailed` or `email_failed`. A resend says "an updated contract".

**Unfinished drafts (DECISIONS #49).** With `draft: true` (and `PATCH /contracts/{id}` on a draft):
- Blank `date_iso` / `time_start` / `time_end` are kept as `"TBD"`; typed dates must still be
  YYYY-MM-DD (a past date is allowed). Blank `date_end` is null.
- Line items may have a blank name (kept `""`), no price (0) or a bad quantity (1). At least one of
  the vendor's packages is still required (400 otherwise).
- A payment schedule may be partial or not add up; an empty one is stored as none.
- Editing a draft keeps its `revision` and adds no `edited` timeline event.
- `POST /contracts/{id}/send` on a never-sent contract checks all of it first (400): "Pick the event
  date before sending", "Add a start and end time before sending", the strict line-item and
  schedule messages, and "The total has to be more than $0 before sending".
- A contract sent by link before #48 (no `user_id`) can still be resent with `email_client`,
  the old way.

## Change proposals (vendor + public)

The client suggests edits to an unsigned contract; the vendor accepts,
declines or revises (DECISIONS #23). Each list endpoint returns
`{current_revision, open_proposal, proposals[], revisions[]}`:

- A **proposal** is `{proposal_id, base_revision, status, message,
  response_note, result_revision, created_at, responded_at, proposed}`.
  `proposed` is the whole set of proposed terms. `status` is `open`,
  `accepted`, `declined`, `revised`, `superseded` or `withdrawn`.
- A **revision** is `{revision, created_at, terms}`.
- `terms` and `proposed` share one shape: `date_iso`, `date_end`,
  `time_start`, `time_end`, `location`, `guest_count`, `line_items`,
  `discount_cents`, `amount_cents`, `payment_schedule` (without payment
  marks), `terms_clauses`, `cancellation_window_hours` and
  `overtime_rate_cents`.

Public routes, by the contract's token:

- `GET /guest-bookings/{token}/messages` (30/minute) → `{vendor_name, items: [{message_id, from: "you"|"vendor",
  sender_name, content, kind, created_at}]}`, oldest first; reading marks them read. Since 0083 (DECISIONS #41).
- `POST /guest-bookings/{token}/messages` `{content}` (≤4000) → 201 with the same shape (10/minute); 410 once the
  contract is declined or withdrawn. The vendor sees it in the booking's thread in `/conversations`, where a
  message from the link client has `sender_id: null`, `from_link_client: true` and the client's name.
- `GET /guest-bookings/{token}/proposals` (30/minute).
- `POST /guest-bookings/{token}/proposals` `{base_revision, changes, message?}` → 201 (10/minute).
  - `changes` holds any of the terms fields except `amount_cents`, which is
    derived. Anything left out stays as it is.
  - Errors:
    - 400 if it changes nothing, fails a check, or names an unknown field.
    - 400 if there's no `guest_email` yet, or the contract is signed.
    - 409 if `base_revision` isn't the current one.
    - 410 if the contract is expired, voided or declined.
  - It replaces the client's open proposal, and the vendor gets a push and
    an email.
- `POST /guest-bookings/{token}/proposals/{id}/withdraw`. A 400 once it's
  been answered.

Vendor routes, which return 403 for another vendor's contract:

- `GET /contracts/{booking_id}/proposals`.
- `POST /contracts/{booking_id}/proposals/{id}/accept` `{note?}` → the contract.
  - The proposed terms become the next revision, and the contract is resent
    with its hold restarted.
  - 409 if the new date overlaps another booking (the proposal stays open)
    or the proposal is no longer open.
- `POST /contracts/{booking_id}/proposals/{id}/decline` `{note?}` → the
  contract, unchanged.
- `PATCH /contracts/{booking_id}` with `proposal_id` (and an optional
  `proposal_note` for the client) revises: the edit is
  the answer, and it's resent like Accept. A `PATCH` without `proposal_id`
  while a proposal is open marks it `superseded`.

The client hears about Accept, Decline and Revise by email.

**Drafts** (DECISIONS #24). Each side can save what it's about to send.
Each list endpoint also returns `draft`, the caller's side's draft or null:
`{base_revision, changes, message, proposal_id, updated_at, stale}`.
`stale` is true once the contract has moved past `base_revision`.

- `PUT /guest-bookings/{token}/proposals/draft` `{base_revision, changes, message?}` (60/minute).
- `DELETE /guest-bookings/{token}/proposals/draft` → 204 (30/minute).
- `PUT /contracts/{booking_id}/proposals/draft` `{base_revision, changes, message?, proposal_id?}`.
- `DELETE /contracts/{booking_id}/proposals/draft` → 204.

A draft isn't validated beyond its shape, since it can be half done:
`changes` may hold only terms fields (400 otherwise) and must stay under
100 KB (413). Saving is refused once the contract is signed (400), or on a
voided, declined or expired link (410). Proposing drops the client's draft. Any
vendor answer or edit drops the vendor's.

Contract payloads (`GET /contracts/{id}`, the guest payload, the vendor's
booking list and bundle bookings) carry `proposal_status`: the latest
proposal's status on an unsigned contract, or null. Pipeline items carry it
too, with the attention reasons `changes_proposed` (needs you) and
`revised` (waiting).

They also carry `negotiation`, for a contract negotiating field by field
(DECISIONS #26, #28): `{turn, round, waiting_vendor, waiting_client}`, the
counts of changes waiting on each side; null on the proposal flow. A
pipeline item with changes waiting on the vendor is `needs_you` /
`changes_proposed`; after the vendor's answer it's `waiting` / `revised`.

`PATCH /contracts/{id}`: a field left out doesn't change. Sending `null`
clears `date_end`, `guest_name`, `guest_email`, `guest_phone`, `location`,
`guest_count`, `cancellation_window_hours`, `overtime_rate_cents` or
`document_title`; for any other field a null is ignored, as before.

A field-by-field send (`POST …/negotiation/send`, either side) returns the
state plus `email_sent`: whether the client was emailed about the vendor's
answer (`false` with no email on the contract), null on a client's send.
Each field in the state carries `your_last_ask`: the reader's own latest
change or counter for it, or null.

Payment dates (DECISIONS #28): creating or editing a schedule, accepting a
request with a schedule, or first sending a draft returns 400 when a
payment would be due before today (one day of UTC slack). A payment due
after the event is accepted. A field-by-field send is refused (400) when a
price is $0 or the total would be $0 or less once everything open is agreed.
A hold never outlasts the start of the event.

`POST /negotiations` (starting a price counter) now returns 410. Open
counters can still be answered.


## Field-by-field negotiation (vendor + public)

Contracts with `negotiation_mode: "fields"` negotiate one field at a time,
in strict turns (DECISIONS #26). New contracts get it when
`FIELD_NEGOTIATION=true`; the proposal routes above refuse these contracts
with 409, and these routes refuse the others with 409.

**Field keys:** `event.date` `{date_iso, date_end}`, `event.time`
`{time_start, time_end}`, `event.location`, `event.guests`,
`line:<id>.quantity`, `line:<id>.price` (cents), `line:<id>.included`,
`line:new:<tag>` `{service_id, addon_id?, quantity, unit_price_cents?}`,
`discount` (cents), `policy.cancellation` (hours), `policy.overtime`
(cents), `clause:<key>.included`, `schedule` (vendor only).

**State** (`GET`, and every `send`):
`{mode, side, round, turn, revision, locks[], nudge, can_sign,
waiting_count, terms, previous_terms, original_terms, fields[], last_send,
packages[], draft}`. `packages` is what the reader may add as a new item on
their turn (`[{service_id, name, price_cents, price_unit, add_ons:[{id, name,
price_cents}]}]`): the vendor's public packages for the client, every
non-archived one for the vendor, and empty on the other side's turn. A
client's `line:new` must name one of them (400 otherwise). Each field is `{key, group, label, value, state, proposed,
proposed_by, round, note, locked, can_change}`; `state` is `agreed`,
`waiting_vendor`, `waiting_client` or `settled`. `nudge` is true from
round 6.

**Send** `{base_round, answers: [{key, action, value?, note?}], message?}`:

| `action` | On | Result |
| --- | --- | --- |
| `accept` | a field waiting on you | settled; written into the contract |
| `counter` | a field waiting on you | waiting on the other side at `value` |
| `keep` | a field waiting on you | waiting on the other side at the agreed value |
| `change` | an agreed field you may change | waiting on the other side at `value` |
| `reopen` | a settled field (vendor only) | waiting on the client at `value` |

- 409: not your turn, or `base_round` isn't the current round; a settled
  date that overlaps another booking.
- 403: the client changing `schedule` or a group in `locks`; a client
  `reopen`.
- 400: an answer missing for a field waiting on you, an unknown key, a value
  that fails its check, or a change to a field already being negotiated.
- Settling writes a new revision; when the total moves, the payment
  schedule is rescaled to it. A vendor send restarts the hold.

Public routes, by the contract's token:

- `GET /guest-bookings/{token}/negotiation` (30/minute).
- `POST /guest-bookings/{token}/negotiation/send` (10/minute). 400 without
  a `guest_email`; 410 once expired, voided or declined.
- `PUT|DELETE /guest-bookings/{token}/negotiation/draft` `{answers, message?}`.
  Saving is 410 once the offer has expired, like sending.
- `POST /guest-bookings/{token}/sign` takes `as_is`: with fields still
  waiting it's a 409 unless `as_is` is true, which takes the vendor's open
  changes and drops the client's.

Vendor routes (403 for another vendor's contract):

- `GET /contracts/{booking_id}/negotiation`.
- `POST /contracts/{booking_id}/negotiation/send`.
- `PUT|DELETE /contracts/{booking_id}/negotiation/draft`.
- `PATCH /contracts/{booking_id}` is a 409 while any field is waiting, and,
  once the contract is sent, whenever it would change a negotiable value
  (change it through `negotiation/send` instead). The vendor may send when
  nothing waits on the client, even on the client's turn: `may_send` in the
  state says so. `nudge` is true only from round 6 while something is open.
- `keep` re-sends the sender's own last ask on that field since it was last
  settled; the contract's value only if they never asked.
- `PATCH /vendors/me` `{negotiation_locks: ["prices"|"event"|"policies"|"clauses"]}`;
  copied onto each contract when it's first sent.
- `PATCH /vendors/me` `{allows_overlapping_bookings: bool}` (default false; `GET /vendors/me`
  returns it): when true, none of the vendor's bookings block a date, so overlapping bookings
  are allowed with no limit (a venue renting several halls at once). DECISIONS #74.

## PDF downloads

`application/pdf`, sent as an attachment with a filename built from the title and date (DECISIONS #22).
A signed record is drawn from its snapshot and includes the SHA-256.

- `GET /contracts/{booking_id}/pdf` (vendor). Another vendor gets 403.
- `GET /contract-documents/{document_id}/pdf` (vendor). Drafts are included.
- `GET /guest-bookings/{token}/pdf` (public, 10/minute). A draft gets 404.
- `GET /guest-documents/{token}/pdf` (public, 10/minute). A draft gets 404.

A signed record with signing evidence ends with a signing-certificate page (DECISIONS #27).

## Signing evidence (DECISIONS #27)

- `GET /guest-bookings/{token}` and `GET /guest-documents/{token}` return
  `esign_consent: {version, text}`, which the page shows next to the consent box, and
  `signing_code_required`.
- `POST /guest-bookings/{token}/signing-code` and `POST /guest-documents/{token}/signing-code`
  (public, 3/minute) email a 6-digit code to the email on the contract and return
  `{sent_to, expires_in_minutes}`. `sent_to` is masked. 400 with no email on file, 502 if the
  send failed. A new code replaces the last one.
- `POST /guest-bookings/{token}/sign` and `POST /guest-documents/{token}/sign` also take
  `code`, `consent` and `consent_version`. Refusals:
  - 400 for a wrong, expired or superseded code
  - 400 once the email has changed since the code was sent
  - 400 after 5 wrong codes
  - 409 for an out-of-date `consent_version`
  - 409 when `signer_name` isn't the vendor's account name (same first and last word) and
    `name_confirmed` isn't true; `name_on_contract` / `name_matches` go in the evidence
  - with `SIGNING_REQUIRE_CODE` on, 400 without a code or without `consent: true`
- A signature whose name doesn't match the client's name still signs. The snapshot's evidence
  has `name_on_contract` and `name_matches`, and the signed event's detail has
  `name_on_contract` when they differ.
- `PATCH /guest-bookings/{token}` returns 409 when it would change a venue or guest count the
  vendor already set; the same value, or filling in a blank one, is fine. Changing an
  already-set name, email or phone records a `details_updated` event (`{fields: [...]}`). An
  email change adds `email_to` (the new address) and emails the old address a notice with the
  new one masked. An email that isn't `x@y.z`-shaped is 422.

## Countersigning (DECISIONS #34)

A contract or attached document the client has signed waits on the vendor's signature;
it's booked (and `signed_at` set) only once the vendor countersigns.

- Contract, booking and bundle responses carry `client_signed_at` (the client's
  signature), `vendor_signer_name` and `vendor_signed_at`. `signed_at` is the
  vendor's countersignature: set only when both have signed. Documents carry the same
  fields.
- `contract_status` (and a document's `status`) is `awaiting_vendor` between the two
  signatures. The leads pipeline shows it as `needs_you` / `countersign`.
- `GET /contracts/{booking_id}` (and a vendor's document) returns
  `vendor_esign_consent: {version, text, given}`. When `given` is false, the countersign
  call must send `consent: true` with that `version`.
- `POST /contracts/{booking_id}/countersign` and
  `POST /contract-documents/{document_id}/countersign` (vendor) take
  `{signer_name, consent?, consent_version?, name_confirmed?}` and return the contract /
  document, signed. Refusals:
  - 400 before the client has signed, once already signed, for a blank name, or without consent when it's needed
  - 409 for an out-of-date `consent_version`
  - 404 for another vendor's contract
- `POST /contracts/{booking_id}/decline-signature` and
  `POST /contract-documents/{document_id}/decline-signature` (vendor) take `{reason}`
  (required) and void it; the client is emailed the reason. `GET /guest-bookings/{token}`
  then carries `rejected_reason: "vendor_declined_signature"` and the reason as
  `vendor_decline_note`.
- While `awaiting_vendor`, editing, sending, voiding and archiving the contract are 400, as
  are the client's details, signing again and declining. Marking a payment sent is 400
  until the vendor signs.

## Service taxonomy (DECISIONS #35)

`GET /taxonomy` (public) returns `{version, groups: [{key, label, bundle, services: [{key, label,
synonyms, popular, bundle, attributes: [attribute keys]}]}], attributes: {key: {key, label, type:
single|multi|number|bool, options?: [{key, label}], unit?}}}`, in browse order. It sends `ETag:
"<version>"` and `Cache-Control: public, max-age=300`; send the ETag back as `If-None-Match` to get
a 304. `popular` is the order of the chips a picker shows before typing (null = not shown).

Since 0103 (Suggest vendors v2; 404 until `SUGGESTIONS_ENABLED=true`):

- `POST /events/{id}/suggestions` (owner, 20/minute) `{function_id, budget (dollars), slots:
  [slot keys, e.g. "venue", "photography"], slot_budgets?: {slot: dollars}, performer_count?}` →
  `{run_id, budget_cents, total_cents, over_cents, unpriced_slots, slots: [{slot, share_cents,
  pick, alternatives}]}`. `pick` (null when nobody fits) and each alternative is `{service_id,
  service_name, vendor_id, vendor_name, price, price_unit, price_cents (null: priced on request),
  image_url, rating, num_reviews, score, matched_vibes, distance_miles, stretched,
  usual_radius_miles, on_event}`. 400 when the function has no pin and the event no venue or
  address pin, or for an unknown slot; 404 for someone else's event or function.
- `POST /events/{id}/suggestions/accept` `{function_id, run_id?, add: [service_id], remove:
  [booking_id], performer_count?}` → `{added: [{service_id, booking_id}], removed}`. Added
  packages become draft bookings (not sent) on a draft plan named "<function> · suggested",
  dated, timed and sized from the function. A removed draft is deleted; one already sent is
  cancelled, as removing it from its plan does.

Since 0102 (the vibe board):

- `GET /vibe-board` (public) → `{images: [{image_id, image_url, words, credit}]}`, in board
  order. Empty until the photos are loaded (`python -m scripts.seed_vibe_board --apply`, from
  `scripts/vibe_board.json`).
- `PATCH /events/{id}` takes `vibe_picks`: up to 3 `image_id`s the client hearted (more is a
  422; one not on the board is a 400; duplicates are dropped). `[]` means they skipped the board;
  `null`, not asked. Event responses include it.

Since 0101 (vibe words and traditions):

- `GET /taxonomy` adds `vibe_words` and `traditions` (`[{key, label}]`) and `vibe_groups` (the
  group keys whose look a client picks, where vibe words count in suggestions).
- **Vendors** (`PATCH /vendors/me`) take `vibes` (up to 3 vibe words) and `traditions`; vendor
  responses include both (`[]` when none). **Packages** (`POST /services`, `PATCH
  /services/{id}`) take `vibes` (up to 3); `vibe` becomes the first of them, and a `vibe` alone
  (older clients) becomes the whole list. **Events** (`POST /events`, `PATCH /events/{id}`) take
  `traditions`. Keys are case-insensitive in; an unknown one or a fourth vibe word is a 422;
  `null` or `[]` clears.

Since 0100 (addresses as four fields):

- An address is `{line1, city, state, zip}`: all four required, `state` a US code
  (case-insensitive in, stored upper), `zip` 5 digits or ZIP+4. A bad or missing part is a 422
  naming it. Saving one also sets the row's one-line `location` ("12 Maple Ave, Edison, NJ
  08817") and looks up its pin with the Census geocoder, only when the address changed.
- **Functions** (`POST /events/{id}/functions`, `PATCH /functions/{id}`) take `address` and
  `guest_count` (1–100,000); `null` clears either. Responses add `address`, `guest_count`,
  `latitude`, `longitude`. A geocoder that doesn't answer leaves the pin null; the save still
  succeeds. A `location` edit alone (older clients) clears the four fields and the pin.
- **Vendors** (`PATCH /vendors/me`) take `address`, where they travel from. It moves their pin
  (`users.latitude/longitude`, which search uses); if the geocoder doesn't answer the old pin
  stays. Private: `GET /vendors/me` adds `address` and `address_complete`; public vendor
  responses don't include it.
- **Packages** (`POST /services`, `PATCH /services/{id}`) take `address` and return it. For a
  venue the looked-up pin fills `venue_latitude/venue_longitude` unless the request sent both;
  one that can't be placed is the existing 400 about map coordinates. `location` alone still
  works and clears the four fields.
- `python -m scripts.backfill_pins [--apply]` looks up pins the geocoder missed at save time.

Since 0082:

- **Vendors** (`POST /vendors`, `PATCH /vendors/me`) take an optional `business_name` (≤120
  characters, trimmed; blank or `null` clears it). Vendor responses (`/vendors/{id}`, `/vendors/me`,
  `GET /vendors`, search rows) include it beside `f_name`/`l_name`; every `vendor_name` /
  `vendor_display_name` the API returns is the business name when set, else the person's name.
- `POST /auth/register` and `POST /auth/google/register` take `accept_terms` (bool, default false);
  true records when the account accepted the Terms and Privacy Policy (`users.terms_accepted_at`).

Since 0080:

- **Vendors** (`POST /vendors`, `PATCH /vendors/me`) take `specialties` (service keys, at most 20,
  400 on an unknown key). When given, the old `specializations` and `category`/`subcategory` are
  derived from it; old pairs alone still work and derive `specialties`. Vendor responses add
  `specialties` and `service_picks_needed: [{category, choices: [service keys]}]`, the old
  categories that don't say which service yet.
- **Packages** (`POST /services`, `PATCH /services/{id}`) take `service_key` and `attributes`
  (`{attribute key: option key | [option keys] | number | bool}`, checked against that service).
  Responses add both. A null `service_key` is a package saved under a vague category.
- **Package vibe** (`POST /services`, `PATCH /services/{id}`): `vibe` is one of `elegant`,
  `traditional`, `modern`, `fusion`, `playful`, `minimal` (case-insensitive in; stored lowercase),
  or null for none picked. Anything else is a 422. Responses always include it.
- **Search**: `GET /vendors/search?service=dj,dhol` filters packages by service. Group keys stand for
  all of their services. `category`/`subcategory` still work.

## Vendor categories

Some categories require a subcategory at vendor registration (e.g. `music_entertainment`
→ `dj`, `dhol`, `tabla`, `sitar`, `vocalist`, `mc`, …); others rely on tags +
price filters for discovery instead of a fixed subcategory list. Check
`app/models/schemas.py`'s `VendorCategory` enum and `app/services/vendor_service.py`
for the current authoritative list rather than hand-maintaining one here —
categories get added often enough that a prose copy would drift immediately.

- Contracts: `POST /contracts`, `POST /contracts/{id}/send` and `PATCH /contracts/{id}` take
  `allow_held_clash` (bool). Without it, a date another unsigned offer is holding is a 409
  whose detail contains "has this date held"; a signed booking is always a 409. A draft
  (`draft: true`, or editing one) skips the clash and past-payment checks until it's sent.
- `POST /guest-bookings/{token}/payments/{installment_id}/unmark` (client, 10/minute): takes
  back their own "sent" mark; 400 once the vendor confirmed it or if it isn't marked.
- Documents return `vendor_decline_reason` when the vendor refused to countersign.
- The `negotiation_sent` timeline event's detail has `answers: [{key, label, action, value}]`.
- Vendor bookings carry `last_activity_at`: the latest contract timeline event (null without a contract).
- Documents (`POST /contracts/{id}/documents`, `PATCH /contract-documents/{id}`) take
  `line_items: [{name, unit_price_cents, quantity}]` and `removed_line_ids` on an addendum,
  and return `changes`, `total_before`, `total_after` (DECISIONS #38).

## Events: end date (0087)

`POST /events` and `PATCH /events/{id}` take `date_end` (YYYY-MM-DD), the last day of a celebration
that runs across several; responses include it. Null, blank or the same day as `date_iso` is a
one-day event (stored null). An end before the start, or not a date, is 400. Moving `date_iso` past
the stored end clears the end.

## Event vendors (0104)

`POST /vendors/{vendor_id}/inquiries` accepts `event_id` or null. A supplied
event must belong to the signed-in client. The inquiry lead stores the event,
and converting that lead to a contract carries the same ID to the booking.
Contracts created directly from an event chat inherit that chat's event.
Older inquiries and standalone contracts are linked by migration 0104 when
exactly one event has the same owner and start date.

`GET /events/{event_id}/vendors` returns 404 for a missing or unowned event.
The response has `event_id`, `vendors`, `open_categories`, `category_count`,
`booked_category_count`, and `committed_cents`. Plan picks, event-linked leads,
and bookings share one row per vendor and service category. The most advanced
record wins, with `stage` set to `inquiry`, `negotiation`, or `booked`. Distinct
vendors can still appear in the same category. Unsent vendor contracts are
private, and closed bookings do not count toward category coverage or totals.

Each row includes the vendor and service IDs and names, category, source,
price in cents (or a rate and unit when a total cannot be calculated), and the
IDs needed to open the plan pick, conversation, inquiry, or booking. Signed
manual bookings include the vendor's payment handles. `next_action` is null
when the client is waiting, or has a `kind` of `send_inquiry`, `reply`,
`review_contract`, `review_changes`, or `pay` with the corresponding target
and any available deadline or installment details.

## Saved vendors (0088)

A signed-in client's shortlist, for Explore's hearts and Compare.

- `GET /saved-vendors` → `{items: [{vendor_id, name, category, subcategory, pfp_url, location, rating,
  num_reviews, years_experience, starting_price, saved_at}]}`, newest first. `starting_price` is the
  cheapest active package's rate (null with none listed).
- `PUT /saved-vendors/{vendor_id}` → 204. Idempotent; 404 for an unknown vendor; 400 past 50 saved.
- `DELETE /saved-vendors/{vendor_id}` → 204, whether or not it was saved.

## Registry (0089)

An event's gift registry, for its owner only (anyone else gets 404). Tracking only: no money moves
through Jorna. Every write returns the whole registry, the shape `GET` returns.

- `GET /events/{event_id}/registry` → `{event_id, funds: [{fund_id, name, goal_cents, raised_cents,
  gifts: [{gift_id, from_name, amount_cents, thanked, created_at}]}], total_cents, gift_count,
  thanked_count}`.
- `POST /events/{event_id}/registry/funds` `{name, goal_cents?}` (up to 20 funds).
- `PATCH /registry/funds/{fund_id}` `{name?, goal_cents?}` (null clears the goal) · `DELETE` removes
  the fund and its gifts.
- `POST /registry/funds/{fund_id}/gifts` `{from_name, amount_cents, thanked?}`.
- `PATCH /registry/gifts/{gift_id}` `{from_name?, amount_cents?, thanked?}` · `DELETE`.

## Usage events (DECISIONS #57)

- `POST /usage-events` `{name, props}` (signed in) counts one use of a feature. Names and their
  allowed fields: `mention_panel_opened {count}`, `mention_used {kind}`, `inquiry_form_sent
  {from: messages|editor}`, `inquiry_link_shared {how: email|copy}`. Any other name, field or
  value is 422; free text can't be stored. Over 500 a person a day, `{recorded: false}`.
- `GET /admin/usage-summary?days=30` (admin) returns counts by name, `mention_used` by kind, how
  many people, and `inquiry_requests: {threads_asked, threads_answered}`: threads with an
  `inquiry_request` in the window, and of those, how many then got a client inquiry.


## Directory listings (0106, DECISIONS #77)

Vendors Jorna lists from public information before they join. A listing is a vendor with
`listing_type: "directory"`; every client payload that names a vendor carries `listing_type`
(`"member"` for everyone who signed up): `GET /vendors`, `/vendors/search`, `/vendors/{id}`,
`/services`, `/services/{id}`, suggestion options and `GET /events/{event_id}/vendors` rows.

- `GET /vendors/{id}` for a listing: `email` and `phone` are null (the business's own come from
  the contact endpoint, PR 2), `location` is the listing's "City, ST", plus `website_url` and
  `contact_available: {phone, email, website, instagram}` (booleans, no values).
- A hidden listing (`hidden_at` set) is 404 on its profile and package pages and absent from
  search, `GET /vendors`, `GET /services`, Suggest vendors and the bundle builder.
- Search and suggestions measure a traveling vendor from the vendor's own pin
  (`vendors.latitude/longitude`), else the account's, as before.
- `POST /vendors/{id}/inquiries`, `POST /conversations/enquiry`, `POST /bookings`,
  `POST /negotiations` and `POST /bundles/{id}/select` (a plan holding a listing's package)
  return 409: "This vendor isn't taking inquiries on Jorna yet. Use their contact details
  instead." Suggest vendors may still add a listing's package to an event as a plan pick.
- `GET /me` carries `is_admin`.

Admin only (403 otherwise):

- `GET /admin/listings` → every listing, hidden ones included: `{vendor_id, listing_type,
  business_name, bio, specialties, city, state, address, latitude, longitude,
  travel_radius_miles, public_phone, public_email, website_url, instagram_username, metro,
  hidden, hidden_at, admin_notes, info_checked_on, sources, package_count, …}`.
- `POST /admin/listings` `{business_name, bio?, services?, city?, state?, address?, latitude?,
  longitude?, travel_radius_miles?, public_phone?, public_email?, website_url?,
  instagram_username?, metro?, hidden?, admin_notes?, info_checked_on?, sources?}` → 201, the
  listing with `packages`. Hidden unless `hidden: false`. `services` are taxonomy service keys.
  A full `address` is geocoded to the pin; an explicit `latitude`/`longitude` wins.
- `GET /admin/listings/{vendor_id}` · `PATCH` (same fields; `hidden` true/false hides or
  unhides) · `DELETE` → 204, or 409 once a client has it in an event (hide it instead).
- `POST /admin/listings/{vendor_id}/packages` → 201, the same body as `POST /services`.
- `PATCH /admin/packages/{service_id}` (the `PATCH /services/{id}` body) · `DELETE` → 204.
  Both 403 for a member vendor's package.
  Both also take `price_source` (`published`, `typical` or `on_request`) and
  `price_checked_on`; a new admin package without one is `published`.
- `POST /admin/listings/import` `{metro?, checked_on?, vendors: [{…the listing fields, flags?,
  packages?: [{name?, service_key, price?, price_unit?, checked_on?, description?, inclusions?,
  included_hours?}]}]}` → `{created: [{vendor_id, business_name, review_flags, has_pin,
  packages}], flagged: [same, those with flags], skipped: [{business_name, reason}]}`. Every
  vendor is a hidden draft. A package with a `price` is published; one without takes the metro's
  typical range, or is on request. A vendor with no `packages` gets one per service.
  `review_flags`: `check_pin`, `needs_town`, `possible_duplicate:<vendor_id>`, `instagram_taken`,
  plus the batch's own notes.
- `POST /admin/listings/{vendor_id}/approve` → the listing, unhidden, flags cleared; 409 without
  a pin or an active package. `PATCH hidden: false` is also 409 without a pin.
- `GET /admin/typical-prices` → `[{metro, service_key, service_label, price_unit, low, high, note,
  updated_at}]`. `PUT /admin/typical-prices` `{metro, service_key, low, high, price_unit?, note?}`
  sets one range (both null clears it) and returns it with `packages_repriced`.
- `GET /admin/typical-prices/published` → `[{metro, service_key, prices: [{price, price_unit,
  checked_on, business_name}]}]`: the published directory prices to set ranges from.
- Packages everywhere (`/services/…`, search rows, suggestion options) carry `price_source`,
  `price_checked_on`, `price_low`, `price_high`; event board rows carry them under `price`
  (`source`, `low`, `high`). An `on_request` package has no `estimated_total` and no amount.
- `GET /admin/listings` rows also carry `views_30d`, `contacts_30d`, `views_total`,
  `contacts_total`, `open_owner_requests`.
- `GET /admin/listings/{vendor_id}/stats` → `{views, contacts, clients, contacts_with_event,
  monthly: [{month, views, contacts}], taps: {call, text, email, website, instagram},
  by_event_type, by_event_month, by_guest_count, by_budget}`. Counts only.
- `GET /admin/owner-requests?open=true` → `[{request_id, vendor_id, business_name, name, email,
  phone, action, message, created_at, handled_at}]`. `PATCH /admin/owner-requests/{id}`
  `{handled}` → the request.

### Listing views and contacts (0108, DECISIONS #77)

- `POST /listings/{vendor_id}/views` `{visitor_id?, service_id?, event_id?, surface?}` → `{counted}`.
  Anyone (bearer optional), 60/min. Once per visitor or client per vendor per day; member
  vendors too. 404 for a hidden listing.
- `POST /vendors/{vendor_id}/contact` `{event_id?, service_id?, surface?}` → `{vendor_id, phone,
  email, website_url, instagram_username}`. Signed in, 30/min; 409 for a member vendor. Records a
  reveal once per client per listing per day.
- `POST /listings/{vendor_id}/taps` `{method: call|text|email|website|instagram, visitor_id?,
  service_id?, event_id?, surface?}` → `{recorded}`. Anyone, 60/min; directory listings only.
- `POST /listings/{vendor_id}/owner-requests` `{name, email, phone?, action: claim|remove,
  message?, website (honeypot)}` → 201 `{received: true}`. 3/min per address.
- `surface` is one of `vendor_page`, `package_page`, `card`, `suggestions`, `event_board`.

### Claiming a listing (0110, DECISIONS #78)

- `POST /admin/listings/{vendor_id}/claims` `{email?, request_id?, send_email?}` → 201
  `{claim_id, vendor_id, email, request_id, status, created_at, expires_at, claimed_at,
  claim_url, email_sent}`. Admins. `claim_url` (`{WEB_APP_URL}/claim?token=…`) is returned
  only here. Revokes the listing's open links. With `request_id` and no `email`, the request's
  email is used; `send_email` without an email is a 400.
- `GET /admin/listings/{vendor_id}/claims` → the same rows without `claim_url`, newest first;
  `status` is `open`, `claimed`, `revoked` or `expired`. `DELETE /admin/claims/{claim_id}` →
  the row, revoked (409 once used).
- `POST /claims/preview` `{token}` → `{vendor_id, business_name, city, state, services,
  website_url, package_count, expires_at}`. Anyone, 20/min. 404 unknown or revoked, 410 used or
  expired.
- `POST /claims` `{token}` → `{vendor_id, business_name, claimed_at, prices_to_confirm}`.
  Signed in, 10/min. The listing becomes the caller's member vendor; 409 if the account already
  has a vendor profile.
- `GET /vendors/me/stats` → the admin stats shape plus `claimed_at` and `prices_to_confirm`
  (packages whose `price_source` is still `published`, `typical` or `on_request`). 404 without a
  vendor profile. `GET /vendors/me` carries `claimed_at`.
- A vendor's `PATCH /services/{id}` with a `price` sets `price_source: "vendor"` and clears
  `price_low`, `price_high` and `price_checked_on`; resending the same price confirms it.

### Booked outside Jorna (0109, DECISIONS #77)

The event's owner only; 404 otherwise.
- `GET /events/{event_id}/outside-bookings` → `[{outside_booking_id, event_id, vendor_id,
  vendor_name, service_key, price_cents, note}]`.
- `POST /events/{event_id}/outside-bookings` `{vendor_id? | vendor_name?, service_key?,
  price_cents?, note?}` → 201. `vendor_id` must be a directory listing (409 for a member);
  without it, `vendor_name` is required. `service_key` defaults to the listing's first service.
- `PATCH /events/{event_id}/outside-bookings/{id}` `{vendor_name?, service_key?, price_cents?,
  note?}` · `DELETE` → 204.
- `GET /events/{event_id}/vendors` rows: `source: "contacted"` (stage `inquiry`, `label:
  "Contacted"`, `contacted_at`, `next_action: {kind: "contact", vendor_id}`) for listings the
  client contacted for the event; `source: "outside"` (stage `booked`, `outside_booking_id`,
  `note`, `price.amount_cents`) for outside bookings, whose prices add to `committed_cents`. A
  name-only one has `vendor_id: null`, `listing_type: "outside"`. A directory listing's plan pick
  has `next_action: {kind: "contact", vendor_id}`.
