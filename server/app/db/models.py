"""SQLAlchemy table definitions for User, Vendor, Service, Booking, Tag."""
import uuid
from datetime import datetime
from sqlalchemy import BigInteger, Column, String, Integer, Float, Text, ForeignKey, JSON, Table, Boolean, DateTime, UniqueConstraint, CheckConstraint, Index, false
from sqlalchemy.orm import relationship

from .database import Base


def uuid_str():
    return str(uuid.uuid4())


class User(Base):
    __tablename__ = "users"

    user_id = Column(String(36), primary_key=True, default=uuid_str)
    username = Column(String(255), unique=True, nullable=False)
    email = Column(String(255), unique=True, nullable=False)
    phone = Column(String(50), nullable=True)
    # NULL = no password has ever been set, i.e. a Google-only account. Readers
    # must guard on it (see login_user / change_password) rather than assume a
    # hash is present.
    password = Column(String(255), nullable=True)
    f_name = Column(String(255), nullable=False)
    l_name = Column(String(255), nullable=False)
    age = Column(Integer, nullable=True)
    location = Column(String(100), nullable=True)
    gender = Column(String(50), nullable=True)
    language = Column(String(50), nullable=True)
    pfp_url = Column(String(512), nullable=True)

    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    city = Column(String(100), nullable=True)
    state = Column(String(50), nullable=True)

    # Push device tokens live in the push_tokens table (one user → many devices:
    # a phone plus one or more browsers). See PushToken.

    # Supabase Auth user id (UUID) when this Jorna account is linked to Google sign-in
    supabase_user_id = Column(String(36), unique=True, nullable=True)

    # Incremented on logout or password change to invalidate all previously issued tokens
    token_version = Column(Integer, nullable=False, default=0)

    is_admin = Column(Boolean, nullable=False, default=False)

    # When this account ticked "I agree to the Terms and Privacy Policy" at
    # sign-up (0082). NULL for accounts made before the box existed, and for
    # sign-ups from clients that don't send it yet (the iOS app).
    terms_accepted_at = Column(DateTime, nullable=True)
    # When this account proved it can read its email: a 6-digit code entered
    # after sign-up, or a Google sign-in, whose address Google has checked
    # (0084, DECISIONS #44). Cleared when the email changes. NULL for older
    # password accounts until they enter a code.
    email_verified_at = Column(DateTime, nullable=True)
    # Which sign-up made this account: "vendor" (the vendor sign-up) or
    # "client" (the client sign-up), so a vendor who quit onboarding before
    # their profile existed is still sent back to it (0091). NULL for accounts
    # made before it was recorded, and from clients that don't send it (iOS).
    # Whether the account IS a vendor is still a vendors row, never this.
    signup_side = Column(String(10), nullable=True)

    # The card kept for this client, and the Stripe Customer it belongs to.
    # Collected once when a plan is sent and charged when a vendor accepts —
    # money moves at the same moment it always did, but nobody has to come back
    # for it. Null until they send their first plan.
    stripe_customer_id = Column(String(255), nullable=True)
    stripe_payment_method_id = Column(String(255), nullable=True)
    # Shown back to the client so they know which card is on file. Stripe holds
    # the card itself; these two are all we keep.
    card_brand = Column(String(40), nullable=True)
    card_last4 = Column(String(4), nullable=True)

    open_to_price_negotiation = Column(Boolean, nullable=False, default=False)
    flexible_on_location = Column(Boolean, nullable=False, default=False)

    # Where the message-digest sweep left off — a message is only ever in one
    # digest, the next one after it arrives, so the sweep needs to know per
    # user what "since last time" means. Null until their first digest.
    last_message_digest_at = Column(DateTime, nullable=True)


class PushToken(Base):
    """A device's FCM registration token for one user.

    One user has many — a phone and one or more browsers — so notifications fan
    out to every registered device. FCM tokens are the same string shape for
    native and web (FCM for Web), so a single send path (utils.notifications)
    delivers to all. Replaces the old single users.fcm_token column.
    """
    __tablename__ = "push_tokens"

    id = Column(String(36), primary_key=True, default=uuid_str)
    # A device belongs to one user at a time; a token is globally unique, so
    # re-registering a device (e.g. after a re-login) reassigns it.
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    token = Column(String(512), unique=True, nullable=False)
    platform = Column(String(20), nullable=False, default="ios")  # ios | web | android
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    last_used_at = Column(DateTime, nullable=False, default=datetime.utcnow)


# Many-to-many join table: one vendor has many tags, one tag belongs to many vendors.
vendor_tags = Table(
    "vendor_tags",
    Base.metadata,
    Column("vendor_id", String(36), ForeignKey("vendors.vendor_id"), primary_key=True),
    Column("tag_id",    String(36), ForeignKey("tags.tag_id"),    primary_key=True),
)


class Tag(Base):
    __tablename__ = "tags"

    tag_id = Column(String(36), primary_key=True, default=uuid_str)
    # Normalized (lowercase, stripped) tag name — unique across the whole table.
    name = Column(String(100), unique=True, nullable=False, index=True)


class Vendor(Base):
    __tablename__ = "vendors"
    __table_args__ = (
        CheckConstraint("listing_type IN ('member', 'directory')", name="ck_vendors_listing_type"),
    )

    vendor_id = Column(String(36), primary_key=True, default=uuid_str)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    bio = Column(Text, nullable=False)
    category = Column(String(50), nullable=False, default="other")
    subcategory = Column(String(100), nullable=True)
    # Every category(+subcategory) a vendor sells under, not just one — the
    # frontend has offered a multi-select here for a while, but this is what
    # actually persists it. category/subcategory above still mirror the first
    # entry, since search and the older list endpoints filter on those, not
    # this. A list of {"category": ..., "subcategory": ...} dicts, or null for
    # a vendor created before this column existed.
    specializations = Column(JSON, nullable=True)
    # The service keys this vendor sells (0080, docs/DECISIONS.md #35) — what
    # pickers now set. specializations and category/subcategory above are
    # kept in step for older clients (taxonomy.pairs_from_specialties).
    specialties = Column(JSON, nullable=True)
    # What clients see the vendor called (0082). Optional: unset, the
    # account holder's own name stands in — see services/names.py.
    business_name = Column(String(120), nullable=True)
    rating = Column(Float, nullable=False)
    num_events = Column(Integer, nullable=False)

    travel_radius_miles = Column(Integer, default=30)
    open_to_long_distance = Column(Boolean, nullable=False, default=False)
    open_to_price_negotiation = Column(Boolean, nullable=False, default=False)
    open_to_location_negotiation = Column(Boolean, nullable=False, default=False)
    # Where the vendor travels from (0100), as four fields
    # (app/utils/address.py). Private — often a home — so only the vendor's
    # own profile returns it. Its pin goes on the account's latitude and
    # longitude, which search already measures travel radius from.
    address_line1 = Column(String(200), nullable=True)
    address_city = Column(String(100), nullable=True)
    address_state = Column(String(2), nullable=True)
    address_zip = Column(String(10), nullable=True)
    # Up to three vibe words and the traditions the vendor knows well (0101,
    # app/taxonomy/data.py). Shown on the profile; suggestions match on them.
    vibes = Column(JSON, nullable=True)
    traditions = Column(JSON, nullable=True)
    google_access_token = Column(String(512), nullable=True)
    google_refresh_token = Column(String(512), nullable=True)
    calendar_id = Column(String(255), nullable=True)
    # Space-separated scope string Google actually granted on the OAuth
    # callback — not assumed from what was requested. Google doesn't
    # silently widen a standing grant when the app starts asking for more,
    # so a vendor who connected before a scope existed has this missing it;
    # every write path checks for "calendar.events" here before attempting
    # anything; a connect since then reads this as the source of truth.
    google_granted_scopes = Column(Text, nullable=True)
    # A cached copy of this vendor's Google busy blocks (list of {start, end}
    # ISO strings), covering roughly the next several months — kept fresh by
    # a push-notification channel plus a periodic sweep, rather than fetched
    # live from Google on every /availability request the way it used to be.
    # Null/stale is never fatal to a read: get_vendor_availability falls back
    # to a live fetch when the cache is empty or the request reaches past it.
    google_busy_cache = Column(JSON, nullable=True)
    google_busy_synced_at = Column(DateTime, nullable=True)
    # Google Calendar push-notification channel bookkeeping. google_channel_id
    # doubles as the channel's bearer credential, not just its identifier —
    # high-entropy and never exposed anywhere else, so a webhook POST quoting
    # it back is itself sufficient proof it came from the channel this vendor
    # owns (see calendar_service.watch_calendar). resource_id is what Google's
    # API needs to address the specific watched resource; expires_at is when
    # the channel needs renewing (~7 days, Google's own cap for this resource
    # type).
    google_channel_id = Column(String(64), nullable=True, unique=True)
    google_channel_resource_id = Column(String(255), nullable=True)
    google_channel_expires_at = Column(DateTime, nullable=True)

    # Stripe Connect — set during vendor onboarding
    stripe_account_id = Column(String(255), nullable=True)
    stripe_onboarding_complete = Column(Boolean, nullable=False, default=False)

    # Payment track the vendor has chosen — "stripe" keeps the existing
    # card-charge/escrow flow; "manual" means the vendor is paid directly via
    # Venmo/Zelle and Jorna never touches the money. Defaults to "stripe" so
    # every existing vendor's behavior is unchanged until they opt in.
    payment_method = Column(String(20), nullable=False, default="stripe")
    venmo_handle = Column(String(255), nullable=True)
    zelle_contact = Column(String(255), nullable=True)

    # Instagram integration
    instagram_username = Column(String(100), nullable=True, unique=True)
    # Auto-populated by the scraper — kept separate from user-inputted tags
    instagram_tags = Column(JSON, nullable=True)

    # Contract defaults — pure seed values read once by the frontend
    # Contracts builder when a vendor starts a new booking/contract; nothing
    # here is consumed by backend logic beyond being returned on GET
    # /vendors/me. Same shape/purpose as Booking.contract_terms above.
    default_deposit_percent = Column(Integer, nullable=True)
    default_cancellation_window_hours = Column(Integer, nullable=True)
    default_overtime_rate_cents = Column(Integer, nullable=True)
    default_addon_rate_cents = Column(Integer, nullable=True)
    default_contract_terms = Column(JSON, nullable=True)
    # "required" | "optional" | "not_applicable"
    default_guest_count_mode = Column(String(20), nullable=True)
    # The payment schedule they usually offer (0070): {"preset": "full" |
    # "deposit_balance" | "three", "balance_days_before": int}. Unlike the
    # seeds above, the backend reads it: "Send with my usual terms" builds
    # its schedule from it (contract_service._default_schedule).
    default_payment_plan = Column(JSON, nullable=True)
    # Groups of contract fields clients can't ask to change (0072): any of
    # "prices", "event", "policies", "clauses". Copied onto each contract
    # when it's first sent (Booking.negotiation_locks).
    negotiation_locks = Column(JSON, nullable=True)

    # Years in business — a fact about the vendor, not about any one package.
    # Service.experience (free text, required) predates this and is kept for
    # older clients; new packages copy this into it (see create_service).
    years_experience = Column(Integer, nullable=True)

    # How many days a sent-but-unsigned contract holds its date before the
    # hold lapses and the date opens up again. Null means the default
    # (contract_service.DEFAULT_HOLD_DAYS). See docs/DECISIONS.md #15.
    contract_hold_days = Column(Integer, nullable=True)

    # The vendor can run several events at once — a venue with more than one
    # hall. When on, none of their bookings take a date away from another
    # client: overlapping bookings are allowed, even for the same package, and
    # turning a clash down is the vendor's call (0105, DECISIONS #74).
    allows_overlapping_bookings = Column(Boolean, nullable=False, default=False, server_default=false())

    # The e-records consent this vendor gave when they first countersigned
    # (0078, DECISIONS #34): asked once per wording (esign_consent.VERSION),
    # then copied into each countersignature's evidence.
    esign_consent_version = Column(String(20), nullable=True)
    esign_consent_at = Column(DateTime, nullable=True)

    # Directory listings (0106, DECISIONS #77): a vendor Jorna lists from
    # public information before they join. "member" is every vendor who signed
    # up; "directory" rows are owned by the house account
    # (services/directory.py), take no inquiries, messages or contracts, and
    # show their own contact details instead.
    listing_type = Column(String(20), nullable=False, default="member", server_default="member")
    # The business's own phone and email, for a directory listing. Handed out
    # only through the contact endpoint, never on the public profile.
    public_phone = Column(String(50), nullable=True)
    public_email = Column(String(255), nullable=True)
    website_url = Column(String(512), nullable=True)
    # The vendor's own pin. Search and suggestions read it before the
    # account's (services/directory.vendor_pin): every directory listing
    # shares one account, so the account's pin can't place them.
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    # A hidden listing drops out of search, suggestions and its own page.
    # Admins hide drafts until they're reviewed.
    hidden_at = Column(DateTime, nullable=True)
    # Admins only: where the facts came from, when they were last checked,
    # and each fact's source link and date ([{"field", "url", "checked_on"}]).
    admin_notes = Column(Text, nullable=True)
    info_checked_on = Column(String(10), nullable=True)  # YYYY-MM-DD
    sources = Column(JSON, nullable=True)
    # The metro the listing belongs to ("nj", "bay_area"), for typical prices.
    metro = Column(String(40), nullable=True)
    # Import flags an admin clears by reviewing (0107): ["check_pin",
    # "needs_town", "possible_duplicate:<vendor_id>", and the research
    # review sheet's own notes]. Admins only.
    review_flags = Column(JSON, nullable=True)
    # When the business took over its directory listing (0110): the listing
    # became a member vendor on that account. Null for every other vendor.
    claimed_at = Column(DateTime, nullable=True)

    tags = relationship("Tag", secondary=vendor_tags, backref="vendors")


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        # The column used to be free text, and two functions read it with
        # different ideas of what counted as per person — see 0039. Declared on
        # the model as well as in the migration so the schema the tests build
        # from Base.metadata is the schema production runs, and a value that
        # would be refused in production is refused in a test too.
        CheckConstraint(
            "price_unit IS NULL OR price_unit IN ('person', 'hour', 'day', 'event', 'performer')",
            name="ck_services_price_unit",
        ),
        CheckConstraint(
            "status IN ('active', 'hidden', 'archived')",
            name="ck_services_status",
        ),
        CheckConstraint(
            "price_source IN ('vendor', 'published', 'typical', 'on_request')",
            name="ck_services_price_source",
        ),
    )

    service_id = Column(String(36), primary_key=True, default=uuid_str)
    name = Column(String(255), nullable=False)
    price = Column(Float, nullable=False)
    duration_minutes = Column(Integer, nullable=True)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id"), nullable=False, index=True)
    experience = Column(Text, nullable=False)
    media = Column(JSON, nullable=True)
    category = Column(String(50), nullable=True)
    subcategory = Column(String(50), nullable=True)
    # The one service this package is (0080, DECISIONS #35), and its filters
    # ({attribute: value}, taxonomy.clean_attributes). category/subcategory
    # above are kept in step for older clients; null service_key = a package
    # saved under a category that doesn't say which service (it's flagged).
    service_key = Column(String(50), nullable=True, index=True)
    attributes = Column(JSON, nullable=True)
    price_unit = Column(String(50), nullable=True)
    description = Column(Text, nullable=True)
    # This listing's own reviews, averaged. Kept alongside the vendor's rating
    # rather than replacing it: a decorator who is excellent at mandap work and
    # ordinary at florals has two honest numbers, and showing the blended one on
    # both pages tells a client something untrue about the one they're reading.
    # Denormalised the way Vendor.rating is, and recomputed by the same two
    # writers (create_review, delete_review) — there is no third way in.
    #
    # num_reviews counts reviews, and is named for what it counts. Vendor calls
    # the same quantity num_events, which it is not.
    rating = Column(Float, nullable=False, default=0.0)
    num_reviews = Column(Integer, nullable=False, default=0)
    # Whether the vendor allows price negotiation on THIS service (default off).
    # Replaces the vendor-wide open_to_price_negotiation for booking negotiation.
    negotiable = Column(Boolean, nullable=False, default=False)
    # Physical venue location — required for venue-category services (enforced in
    # the router). A booked venue anchors the event's venue and supplies the GPS
    # coordinates traveling vendors check in against.
    location = Column(String(255), nullable=True)
    venue_latitude = Column(Float, nullable=True)
    venue_longitude = Column(Float, nullable=True)
    # A venue's address as four fields (0100, app/utils/address.py). When set,
    # `location` above is its one-line form and the pin comes from it.
    address_line1 = Column(String(200), nullable=True)
    address_city = Column(String(100), nullable=True)
    address_state = Column(String(2), nullable=True)
    address_zip = Column(String(10), nullable=True)
    # Opt-in extras: a vendor can demand a guest/performer count even when the
    # price unit itself doesn't need one to compute a total (e.g. a flat-rate
    # caterer who still wants a headcount before deciding to accept). Additive
    # only — booking_gaps() ORs these with the price-unit-driven requirement,
    # never loosens it.
    require_guest_count = Column(Boolean, nullable=False, default=False)
    require_performer_count = Column(Boolean, nullable=False, default=False)

    # Where this package can be seen and booked (0063):
    #   active   — listed publicly and bookable (every package before 0063).
    #   hidden   — off the public listing, search and bundles, but the vendor
    #              can still put it in a contract: a private/custom package.
    #   archived — retired. Nowhere new; bookings that already reference it
    #              keep working. A package with bookings is archived instead
    #              of deleted, since those bookings can't lose their row.
    status = Column(String(20), nullable=False, default="active", server_default="active")
    # Where the price came from (0107, DECISIONS #77): "vendor" (the vendor
    # set it; every member package), "published" (a directory listing's own
    # website, checked on price_checked_on), "typical" (the metro's typical
    # range from typical_prices; price holds its middle, price_low and
    # price_high the range) or "on_request" (no price; price is 0, and
    # search filters, budgets and suggestions leave it out).
    price_source = Column(String(20), nullable=False, default="vendor", server_default="vendor")
    price_checked_on = Column(String(10), nullable=True)  # YYYY-MM-DD
    price_low = Column(Float, nullable=True)
    price_high = Column(Float, nullable=True)
    # What the price covers, so a client isn't left to guess from free text.
    included_hours = Column(Float, nullable=True)
    inclusions = Column(JSON, nullable=True)        # list[str]
    # Optional extras on top of the base price: [{id, name, price, price_unit}]
    # with price_unit one of event/person/hour. JSON rather than a table: a
    # contract snapshots the ones it uses, so nothing joins back to these.
    add_ons = Column(JSON, nullable=True)
    # Per-package contract terms. Null means "use the vendor's default_*".
    deposit_percent = Column(Integer, nullable=True)
    cancellation_window_hours = Column(Integer, nullable=True)
    overtime_rate_cents = Column(Integer, nullable=True)
    # The vendor's own ordering of their packages; null sorts last.
    sort_order = Column(Integer, nullable=True)
    # "Most popular" badge on the public listing (0071). At most one per
    # vendor; service_service clears the others when one is marked.
    is_popular = Column(Boolean, nullable=False, default=False, server_default=false())
    # The package's feel (0086): one of PACKAGE_VIBES in routers/services.py,
    # or null until the vendor picks one.
    vibe = Column(String(20), nullable=True)
    # Up to three vibe words (0101). `vibe` above is kept as the first of
    # them, for clients that read only that.
    vibes = Column(JSON, nullable=True)


class Booking(Base):
    __tablename__ = "bookings"

    booking_id = Column(String(36), primary_key=True, default=uuid_str)
    # Nullable: a guest/contract booking (see guest_name/contract_token
    # below) has no client account at all.
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=True, index=True)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id"), nullable=False, index=True)
    service_id = Column(String(36), ForeignKey("services.service_id"), nullable=False, index=True)
    time_start = Column(String(50), nullable=False)
    time_end = Column(String(50), nullable=False)
    location = Column(String(255), nullable=False)
    date_iso = Column(String(50), nullable=False)
    date_end = Column(String(50), nullable=True)   # null means single-day event
    # Number of guests for the event. Persisted so a per-person service's total
    # (rate x guests) can be (re)computed and audited at booking + checkout time
    # instead of silently falling back to the bare per-person rate.
    guest_count = Column(Integer, nullable=True)
    # Same idea as guest_count, for a per-performer service (entertainment
    # groups charging by how many performers they're asked to provide).
    performer_count = Column(Integer, nullable=True)
    # Free text the client leaves when requesting the booking ("Anything the
    # vendor should know?"), shown to the vendor alongside the request before
    # they accept/decline. Optional; most bookings carry none.
    client_note = Column(Text, nullable=True)
    status = Column(String(50), nullable=False, default="pending")

    bundle_id = Column(String(36), ForeignKey("bundles.bundle_id"), nullable=True, index=True)
    # Direct contracts carry the event from their inquiry or chat. Plan
    # bookings can still resolve the event through their bundle.
    event_id = Column(String(36), ForeignKey("events.event_id", ondelete="SET NULL"), nullable=True, index=True)

    venue_latitude = Column(Float, nullable=True)
    venue_longitude = Column(Float, nullable=True)
    client_checked_in_at = Column(String(50), nullable=True)
    vendor_checked_in_at = Column(String(50), nullable=True)

    # Payment — populated when the customer pays after booking is confirmed
    payment_intent_id = Column(String(255), nullable=True, index=True)
    # Stripe Checkout Session id — stored so the app can reconcile payment status
    # straight from Stripe on return from checkout (safety net for a delayed or
    # misconfigured payment_intent.succeeded webhook). See sync_booking_payment.
    checkout_session_id = Column(String(255), nullable=True)
    # unpaid | processing | paid | released | refunded | cancelled | disputed
    #   | marked_paid | confirmed_paid | deposit_marked_paid | deposit_confirmed_paid
    # 'cancelled' is distinct from 'refunded': it's a post-grace client
    # cancellation split between the platform and the vendor, not a 100%
    # refund — see cancelled_at / refund_cents / vendor_cancellation_cents.
    # marked_paid/confirmed_paid are the manual-track's own lifecycle (see
    # manual_payment_marked_at/manual_payment_confirmed_at below) — kept
    # distinct from 'paid', which specifically means Stripe processed a
    # charge and Jorna is holding funds. Reusing 'paid' for a self-report
    # would wrongly enable the held-funds release UI for money Jorna never
    # touched. deposit_marked_paid/deposit_confirmed_paid are that same
    # self-report idea applied to just the deposit — see
    # deposit_marked_paid_at/deposit_confirmed_received_at below.
    payment_status = Column(String(50), nullable=False, default="unpaid")
    amount_cents = Column(Integer, nullable=True)       # total charged to customer
    platform_fee_cents = Column(Integer, nullable=True) # Desiconnect's cut
    currency = Column(String(10), nullable=False, default="usd")
    confirmed_at = Column(DateTime, nullable=True)      # when the vendor approved the request — the 24h cancellation grace window runs from here (see stripe_service.cancellation_split)
    paid_at = Column(DateTime, nullable=True)           # when Stripe payment succeeded
    customer_confirmed_at = Column(DateTime, nullable=True)
    vendor_confirmed_at = Column(DateTime, nullable=True)
    funds_released_at = Column(DateTime, nullable=True)
    # When the vendor was emailed their half-hour warning. The sweep passes
    # through the window several times, so the send is recorded and the window
    # filters on it — otherwise a vendor gets the same email every five minutes
    # for half an hour.
    checkin_reminder_sent_at = Column(DateTime, nullable=True)
    # When the client last asked for that email to go again. Deliberately not
    # the column above: the sweep sends only where that one is null, so writing
    # a manual resend into it would mean a client nudging a vendor early had
    # switched off the real reminder by doing them a favour.
    checkin_reminder_resent_at = Column(DateTime, nullable=True)
    # This booking's event on the vendor's own Google Calendar, if one has
    # been written back — null until approval creates it, cleared again once
    # the booking ends (declined, cancelled, refunded). The one field
    # calendar_service needs to tell "create" from "update" from "nothing to
    # delete."
    google_event_id = Column(String(255), nullable=True)
    # The client's thread this contract was written in (0095, DECISIONS #61):
    # a client has one thread per vendor per event, so the contract card goes
    # back to the one it came from rather than whichever is newest.
    conversation_id = Column(
        String(36), ForeignKey("conversations.conversation_id", ondelete="SET NULL"), nullable=True
    )

    # Set only by stripe_service.cancel_booking — a client cancelling a paid,
    # accepted booking. Kept apart from platform_fee_cents (the ordinary
    # transaction fee) because a cancellation splits the money on its own
    # schedule: refund_cents is what went back to the client (0, or the full
    # amount_cents, never in between — see cancellation_split), and
    # vendor_cancellation_cents is what was transferred to the vendor as
    # their share of a booking that didn't get a full refund. Whatever's left
    # of amount_cents after both is the platform's share, implicitly (never
    # transferred anywhere, so not worth its own column).
    cancelled_at = Column(DateTime, nullable=True)
    refund_cents = Column(Integer, nullable=True)
    vendor_cancellation_cents = Column(Integer, nullable=True)

    # Why `status` became "rejected" — that one value covers a vendor
    # declining outright, a vendor withdrawing after already approving, and a
    # failed reschedule's refund, with nothing before this to tell them apart
    # (a client-initiated cancellation is already distinguishable via
    # cancelled_at above). Nullable, and left null on every row written
    # before this column existed rather than guessed at after the fact — see
    # RejectionReason in app/models/schemas.py.
    rejected_reason = Column(String(30), nullable=True)

    # Snapshot of the vendor's payment_method at the moment this booking was
    # created, so a vendor changing tracks later never rewrites the terms of
    # a booking already in flight. Null for any booking created before this
    # column existed — treated as "stripe" everywhere it's read, since every
    # such booking predates the manual track entirely.
    payment_method = Column(String(20), nullable=True)

    # The manual track's own two-sided attestation — set by
    # stripe_service.mark_booking_paid / confirm_payment_received. Neither
    # is proof of anything; Jorna never touches this money, so these are
    # just what each side told the app happened, timestamped for the record.
    manual_payment_marked_at = Column(DateTime, nullable=True)
    manual_payment_confirmed_at = Column(DateTime, nullable=True)

    # user_id is nullable to support a guest/contract booking: a vendor
    # authors the whole thing (event, price, terms) for a client who has
    # never signed up for Jorna, and that client fills in their own contact
    # info and e-signs via a public link with no login at all. These three
    # are that client's own words, not a User row's — see guest_name/email/
    # phone below and contract_token for the link's credential. See
    # docs/DECISIONS.md's guest-booking entry for what a guest booking can't
    # do (negotiation, change requests, GPS check-in) and why — messaging it
    # can, through the link (DECISIONS #41).
    guest_name = Column(String(255), nullable=True)
    guest_email = Column(String(255), nullable=True)
    guest_phone = Column(String(50), nullable=True)
    # The public link's whole credential, same pattern as Guest.token
    # (guest_service._token()) — unguessable, not derived from booking_id,
    # only ever set on a guest/contract booking.
    contract_token = Column(String(64), unique=True, index=True, nullable=True)
    # The link client's side of the booking's message thread (0083): when they
    # last read it on the link, and when we last emailed them that the vendor
    # wrote — at most one email per stretch of unread replies.
    guest_messages_read_at = Column(DateTime, nullable=True)
    guest_message_emailed_at = Column(DateTime, nullable=True)

    # Contract terms, snapshotted at creation from the vendor's own defaults
    # (Vendor.default_* below) or overridden per booking — never recomputed
    # later, same "snapshot the deal" discipline as payment_method above.
    # Typed columns for anything ever compared/computed against; free-form
    # prose terms (equipment/power, travel, custom clauses) live in
    # contract_terms instead rather than one column per clause.
    deposit_percent = Column(Integer, nullable=True)
    deposit_amount_cents = Column(Integer, nullable=True)
    cancellation_window_hours = Column(Integer, nullable=True)
    overtime_rate_cents = Column(Integer, nullable=True)
    addon_rate_cents = Column(Integer, nullable=True)
    contract_terms = Column(JSON, nullable=True)

    # Presence of signed_at *is* "signed" — both sides, since 0078 (docs/
    # DECISIONS.md #34): the client signs first (client_signed_at, and the
    # contract waits as "awaiting_vendor"), then the vendor countersigns,
    # which sets signed_at. Everything that means "booked" reads signed_at;
    # the contract is immutable from client_signed_at (contract_service's
    # guard). signer_name is the client's typed name.
    signer_name = Column(String(255), nullable=True)
    signed_at = Column(DateTime, nullable=True)
    client_signed_at = Column(DateTime, nullable=True)
    vendor_signer_name = Column(String(255), nullable=True)
    vendor_signed_at = Column(DateTime, nullable=True)
    vendor_sign_evidence = Column(JSON, nullable=True)

    # Where a contract stands as an offer — only ever set on a contract
    # (contract_token) booking. draft / sent / viewed / signed / declined /
    # voided. "expired" is never stored: it's a sent or viewed contract whose
    # hold_expires_at has passed, derived on read (contract_service.
    # contract_state) so nothing has to sweep it. Only sent/viewed with a
    # future hold_expires_at — or signed — commits the vendor's date (see
    # booking_service.commits_vendor_date). docs/DECISIONS.md #15.
    contract_status = Column(String(20), nullable=True)
    sent_at = Column(DateTime, nullable=True)        # the most recent send
    viewed_at = Column(DateTime, nullable=True)      # first time the client opened it
    hold_expires_at = Column(DateTime, nullable=True)
    declined_at = Column(DateTime, nullable=True)
    decline_reason = Column(String(500), nullable=True)
    # The vendor's optional note when declining a request (0074). The client's
    # reason for declining a contract is decline_reason, above.
    vendor_decline_note = Column(String(500), nullable=True)
    voided_at = Column(DateTime, nullable=True)
    # The first time the vendor opened it on their Bookings page (0075). A
    # signed booking without it is new to them — the Bookings tab's badge.
    vendor_seen_at = Column(DateTime, nullable=True)

    # What the agreement says (0065, docs/DECISIONS.md #16), all snapshots —
    # nothing here joins back to the package it came from, so editing or
    # archiving a package never rewrites a contract. See contract_document.
    #   line_items: [{id, kind: package|addon|custom, service_id, addon_id,
    #                 name, description, unit, unit_price_cents, quantity,
    #                 total_cents}]; amount_cents stays the grand total.
    #   payment_schedule: [{id, label, amount_cents, due_type: on_signing|
    #                 date|before_event, due_date, due_days, marked_paid_at,
    #                 confirmed_at}]. Null on a contract written before
    #                 schedules — those keep the single deposit fields.
    #   terms_clauses: [{key, title, body}], the clause text as sent.
    line_items = Column(JSON, nullable=True)
    discount_cents = Column(Integer, nullable=True)
    payment_schedule = Column(JSON, nullable=True)
    terms_clauses = Column(JSON, nullable=True)
    # Bumped by every edit to a contract that's already been sent, so a
    # signature can say which version it was for (sign 409s on a mismatch).
    revision = Column(Integer, nullable=True)
    # Field-by-field negotiation (0072, docs/DECISIONS.md #26). mode
    # "fields" opts this contract in; null keeps the 0068 proposal flow.
    # round counts sends (1 = the vendor's contract); turn is whose move it
    # is. locks: the vendor's not-negotiable groups as of the first send.
    negotiation_mode = Column(String(10), nullable=True)
    negotiation_round = Column(Integer, nullable=True)
    negotiation_turn = Column(String(10), nullable=True)
    negotiation_locks = Column(JSON, nullable=True)
    # Exactly what was signed, frozen at signing, and its SHA-256.
    signed_snapshot = Column(JSON, nullable=True)
    signed_snapshot_sha256 = Column(String(64), nullable=True)

    # A second self-attestation pair, alongside manual_payment_marked_at/
    # manual_payment_confirmed_at above — that existing pair keeps meaning
    # "the full/remaining balance"; these two mean "the deposit
    # specifically." A booking with deposit_percent unset skips this pair
    # entirely and behaves exactly as before this column existed.
    deposit_marked_paid_at = Column(DateTime, nullable=True)
    deposit_confirmed_received_at = Column(DateTime, nullable=True)

    # When the request or contract was made (0066). Null on every booking
    # from before the column existed — nothing on those says when.
    created_at = Column(DateTime, nullable=True, default=datetime.utcnow)
    # The vendor hid it from their active leads (0066). Not a status: an
    # archived request is still pending to its client, and unarchiving puts
    # it back exactly as it was. Only ever set on something not yet signed.
    vendor_archived_at = Column(DateTime, nullable=True)

    # The document editor's view of the agreement (0067): its title, and its
    # blocks in order — terms sections with their text, and where the
    # structured blocks (event, items, schedule, signature) sit. Terms are
    # also mirrored into terms_clauses, which the signing page reads.
    document_title = Column(String(200), nullable=True)
    document_layout = Column(JSON, nullable=True)


class ContractTemplate(Base):
    """A vendor's reusable starting point for a contract — items, schedule
    rule, clauses, terms. Stored per account (0065) instead of per browser.
    The body is the builder's own shape, opaque here: nothing on the server
    computes from a template, it only hands it back."""

    __tablename__ = "contract_templates"

    template_id = Column(String(36), primary_key=True, default=uuid_str)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    body = Column(JSON, nullable=False)
    # agreement | addendum | cancellation (0067) — which gallery card it is.
    kind = Column(String(20), nullable=False, default="agreement", server_default="agreement")
    # Set on the vendor's edited copy of a package's template (0076,
    # DECISIONS #31); one per package. Unedited package templates aren't
    # stored — the web builds them from the package.
    service_id = Column(String(36), ForeignKey("services.service_id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("vendor_id", "service_id", name="uq_contract_templates_vendor_service"),)


class ContractDocument(Base):
    """An addendum or cancellation agreement attached to a signed booking
    (0067, docs/DECISIONS.md #21). Text only — it never changes the
    booking's price, date or hold (that's v2) — with its own no-login link
    and typed signature, frozen and hashed at signing like a contract."""

    __tablename__ = "contract_documents"

    document_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id", ondelete="CASCADE"), nullable=False, index=True)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id"), nullable=False)
    kind = Column(String(20), nullable=False)  # addendum | cancellation
    title = Column(String(200), nullable=False)
    sections = Column(JSON, nullable=False)  # [{key, title, body}]
    # An addendum's priced changes (0081, DECISIONS #38): lines to add, and
    # contract line ids to take out. Applied to the booking once both sign.
    line_items = Column(JSON, nullable=True)
    removed_line_ids = Column(JSON, nullable=True)
    token = Column(String(64), unique=True, index=True, nullable=False)
    # draft | sent | viewed | awaiting_vendor | signed | declined | voided.
    # Signed by both, like a contract (0078): the client first
    # (client_signed_at, awaiting_vendor), then the vendor (signed_at).
    status = Column(String(20), nullable=False, default="draft", server_default="draft")
    sent_at = Column(DateTime, nullable=True)
    viewed_at = Column(DateTime, nullable=True)
    signed_at = Column(DateTime, nullable=True)
    signer_name = Column(String(255), nullable=True)
    client_signed_at = Column(DateTime, nullable=True)
    vendor_signer_name = Column(String(255), nullable=True)
    vendor_signed_at = Column(DateTime, nullable=True)
    vendor_sign_evidence = Column(JSON, nullable=True)
    declined_at = Column(DateTime, nullable=True)
    decline_reason = Column(String(500), nullable=True)
    voided_at = Column(DateTime, nullable=True)
    signed_snapshot = Column(JSON, nullable=True)
    signed_snapshot_sha256 = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ContractRevision(Base):
    """One version of a contract's terms (0068): what the booking said at
    that revision number, so a change proposal or a revision can be shown
    side by side with the version before it. Written whenever the revision
    changes; contracts from before 0068 have rows only from then on."""

    __tablename__ = "contract_revisions"
    __table_args__ = (UniqueConstraint("booking_id", "revision", name="uq_contract_revisions_booking_revision"),)

    revision_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id", ondelete="CASCADE"), nullable=False, index=True)
    revision = Column(Integer, nullable=False)
    terms = Column(JSON, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ContractProposal(Base):
    """A client's suggested edits to an unsigned contract (0068,
    docs/DECISIONS.md #23): the whole proposed terms, based on one revision.
    The vendor accepts (the terms become the next revision), declines (the
    current one stands) or revises (they send their own next revision). The
    contract is always the vendor's position — there's no counter-proposal.

    status: open | accepted | declined | revised | superseded | withdrawn.
    At most one is open per contract."""

    __tablename__ = "contract_proposals"

    proposal_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id", ondelete="CASCADE"), nullable=False, index=True)
    base_revision = Column(Integer, nullable=False)
    proposed = Column(JSON, nullable=False)
    message = Column(String(2000), nullable=True)
    status = Column(String(20), nullable=False, default="open", server_default="open")
    response_note = Column(String(1000), nullable=True)
    result_revision = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    responded_at = Column(DateTime, nullable=True)


class ContractDraft(Base):
    """One side's unsent changes to an unsigned contract (0069,
    docs/DECISIONS.md #24): the client's proposal before they send it, or
    the vendor's revised values before they answer. Saved as typed — only
    checked properly when sent. One per contract per party; dropped when
    that party sends something.

    party: vendor | client. proposal_id: the open proposal a vendor's
    draft answers, if any. base_revision is the contract revision the draft
    was made against — except on a field-by-field contract (0072), where it
    holds the negotiation round instead (field_negotiation_service.save_draft)."""

    __tablename__ = "contract_drafts"
    __table_args__ = (UniqueConstraint("booking_id", "party", name="uq_contract_drafts_booking_party"),)

    draft_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id", ondelete="CASCADE"), nullable=False, index=True)
    party = Column(String(10), nullable=False)
    base_revision = Column(Integer, nullable=False)
    changes = Column(JSON, nullable=False)
    message = Column(String(2000), nullable=True)
    proposal_id = Column(String(36), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class NegotiationField(Base):
    """One contract field that isn't plainly agreed (0072, DECISIONS #26).

    state: waiting_vendor | waiting_client | settled. agreed_value is the
    contract's value when the field opened; proposed_value is what the side
    in proposed_by wants. A settled field's value is in the contract itself
    and only the vendor can reopen it."""

    __tablename__ = "negotiation_fields"
    __table_args__ = (UniqueConstraint("booking_id", "field_key", name="uq_negotiation_fields_booking_key"),)

    field_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id", ondelete="CASCADE"), nullable=False, index=True)
    field_key = Column(String(120), nullable=False)
    state = Column(String(20), nullable=False)
    agreed_value = Column(JSON, nullable=True)
    proposed_value = Column(JSON, nullable=True)
    proposed_by = Column(String(10), nullable=True)
    round = Column(Integer, nullable=False)
    note = Column(String(1000), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class NegotiationSend(Base):
    """One side's send in a field-by-field negotiation (0072): the round it
    made, and each answer — {key, action, value?, note?}. Append-only."""

    __tablename__ = "negotiation_sends"

    send_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id", ondelete="CASCADE"), nullable=False, index=True)
    round = Column(Integer, nullable=False)
    side = Column(String(10), nullable=False)
    message = Column(String(2000), nullable=True)
    answers = Column(JSON, nullable=False)
    sent_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ContractEvent(Base):
    """One line of a contract's timeline — sent, viewed, edited, signed, a
    payment marked or confirmed. Append-only. Contracts from before 0065 have
    none; their timeline is derived from the booking's own timestamps
    (contract_document.timeline)."""

    __tablename__ = "contract_events"

    event_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id", ondelete="CASCADE"), nullable=False, index=True)
    at = Column(DateTime, nullable=False, default=datetime.utcnow)
    kind = Column(String(40), nullable=False)
    actor = Column(String(20), nullable=False)  # vendor | client | system
    detail = Column(JSON, nullable=True)


class SigningCode(Base):
    """A one-time code emailed to the client before they sign a contract or
    a document by link (0073, docs/DECISIONS.md #27): proof that whoever
    signs can read the email the agreement goes to. Only a hash is kept.
    Bound to the address it went to — change the email and it no longer
    signs."""

    __tablename__ = "signing_codes"

    code_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id", ondelete="CASCADE"), nullable=False, index=True)
    # Null for the contract itself; set for an addendum or cancellation.
    document_id = Column(String(36), ForeignKey("contract_documents.document_id", ondelete="CASCADE"), nullable=True)
    email = Column(String(255), nullable=False)
    code_hash = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    # Set when the code signs; a superseded code gets used_at with no signature.
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class EmailCode(Base):
    """A one-time code emailed to an account to prove it can read its email
    (0084, DECISIONS #44). Only a hash is kept. Bound to the address it went
    to, so changing the email first makes it useless."""

    __tablename__ = "email_codes"

    code_id = Column(String(36), primary_key=True, default=uuid_str)
    user_id = Column(String(36), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    email = Column(String(255), nullable=False)
    code_hash = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    # Set when the code is entered; a superseded code gets used_at too.
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class RegistryFund(Base):
    """Something an event is collecting toward (0089) — a honeymoon, a first
    home — with an optional goal. The host records gifts against it; Jorna
    tracks them and moves no money."""
    __tablename__ = "registry_funds"

    fund_id = Column(String(36), primary_key=True, default=uuid_str)
    event_id = Column(String(36), ForeignKey("events.event_id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    goal_cents = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class RegistryGift(Base):
    """A gift the host recorded, and whether they've thanked the giver."""
    __tablename__ = "registry_gifts"

    gift_id = Column(String(36), primary_key=True, default=uuid_str)
    fund_id = Column(String(36), ForeignKey("registry_funds.fund_id", ondelete="CASCADE"), nullable=False, index=True)
    from_name = Column(String(120), nullable=False)
    amount_cents = Column(Integer, nullable=False)
    thanked = Column(Boolean, nullable=False, default=False, server_default=false())
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class SavedVendor(Base):
    """A vendor a client hearted in Explore (0088), kept on the account so the
    shortlist and its side-by-side comparison follow them across devices."""
    __tablename__ = "saved_vendors"
    __table_args__ = (UniqueConstraint("user_id", "vendor_id", name="uq_saved_vendors_user_vendor"),)

    id = Column(String(36), primary_key=True, default=uuid_str)
    user_id = Column(String(36), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class SavedPackage(Base):
    """A package a client hearted in Explore (0090) — what Compare lays side by
    side. Replaces SavedVendor for the web app: a vendor's packages differ too
    much (a $38-a-head dinner and an $8,000 buffet) for "the vendor" to be the
    thing compared."""
    __tablename__ = "saved_packages"
    __table_args__ = (UniqueConstraint("user_id", "service_id", name="uq_saved_packages_user_service"),)

    id = Column(String(36), primary_key=True, default=uuid_str)
    user_id = Column(String(36), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    service_id = Column(String(36), ForeignKey("services.service_id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class Lead(Base):
    """An informal, off-platform prospect a vendor wants to track before it
    becomes a real Booking — no client account, no committed date/price yet.
    A Booking requires a service_id/date/time/location; a lead usually has
    none of that ("might be October, no venue yet"), so it isn't shoehorned
    into Booking with everything nullable. Converting a lead creates a real
    Booking and sets converted_booking_id — the lead row is kept afterward
    as CRM history of how that client was won, not deleted.
    """
    __tablename__ = "leads"
    # The inquiry form's per-vendor daily cap counts these (0077).
    __table_args__ = (Index("ix_leads_vendor_source_created", "vendor_id", "source", "created_at"),)

    lead_id = Column(String(36), primary_key=True, default=uuid_str)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    phone = Column(String(50), nullable=True)
    email = Column(String(255), nullable=True)
    # Free-text, not date_iso's strict format — a lead often doesn't have a
    # real date yet ("fall 2026", "TBD").
    event_date_iso = Column(String(50), nullable=True)
    note = Column(Text, nullable=True)
    # new | contacted | quoted | won | lost — vendor-set, purely descriptive
    status = Column(String(20), nullable=False, default="new")
    converted_booking_id = Column(String(36), ForeignKey("bookings.booking_id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    # Hidden from the vendor's active leads (0066); see Booking.vendor_archived_at.
    archived_at = Column(DateTime, nullable=True)
    # Set when the lead came from a Messages thread ("Add to leads", 0066):
    # the client it's about, and where the conversation is.
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=True)
    conversation_id = Column(String(36), ForeignKey("conversations.conversation_id"), nullable=True, index=True)
    event_id = Column(String(36), ForeignKey("events.event_id", ondelete="SET NULL"), nullable=True, index=True)
    # What the event is and roughly how many guests, as the client gave them
    # on the inquiry form or the vendor typed them (0077).
    event_type = Column(String(50), nullable=True)
    guest_count = Column(Integer, nullable=True)
    # manual | messages | inquiry_form — where the lead came from (0077).
    source = Column(String(20), nullable=False, default="manual", server_default="manual")
    # Where the event is, as the client wrote it, and the package they asked
    # about, from the inquiry form (0085). Both optional.
    event_location = Column(String(255), nullable=True)
    service_id = Column(String(36), ForeignKey("services.service_id", ondelete="SET NULL"), nullable=True)
    service = relationship("Service", lazy="joined")
    # When the vendor last emailed this lead their inquiry form link (0092,
    # DECISIONS #56): at most once a day, since the address is typed in.
    inquiry_link_sent_at = Column(DateTime, nullable=True)
    # When the event starts and ends, "HH:MM", if the inquiry form said (0094,
    # DECISIONS #58). Optional on the form.
    time_start = Column(String(5), nullable=True)
    time_end = Column(String(5), nullable=True)


class Bundle(Base):
    __tablename__ = "bundles"

    bundle_id = Column(String(36), primary_key=True, default=uuid_str)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    event_id = Column(String(36), ForeignKey("events.event_id"), nullable=True, index=True)
    name = Column(String(255), nullable=False)
    event_name = Column(String(255), nullable=True)
    # draft | active | completed | cancelled
    status = Column(String(20), nullable=False, default="draft")
    # Set when 3 comparison bundles are generated together — used to delete the unchosen ones
    bundle_group_id = Column(String(36), nullable=True, index=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)


class Negotiation(Base):
    __tablename__ = "negotiations"

    negotiation_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id"), nullable=False, unique=True, index=True)
    # open | accepted | rejected
    status = Column(String(20), nullable=False, default="open")
    current_offer_cents = Column(Integer, nullable=False)
    proposed_by = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)


class NegotiationOffer(Base):
    __tablename__ = "negotiation_offers"

    offer_id = Column(String(36), primary_key=True, default=uuid_str)
    negotiation_id = Column(String(36), ForeignKey("negotiations.negotiation_id"), nullable=False, index=True)
    proposed_by = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    # offer | counter | accept | reject
    action = Column(String(20), nullable=False)
    amount_cents = Column(Integer, nullable=True)   # None for accept/reject
    message = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False)


class ChangeRequest(Base):
    """A proposal to move a booking that has already been agreed.

    Once a request reaches a vendor, plan_readiness.COMMITTED_FIELDS freezes what
    they were told — correctly, since that is what they agreed to. But events
    move, and a paid booking had no route to a new date at all: no cancel button,
    and remove_booking_from_bundle refuses once money is involved. The only exits
    were a dispute, which is adversarial and wrong for "the venue flooded", or
    nothing, which leaves a vendor turning up on a dead date.

    Turn-based, like a negotiation: the client proposes, the vendor answers, and
    only a resolution touches the booking. Escrow does not move on a proposal —
    so a client cannot free their money by proposing an impossible date, and a
    vendor cannot strand it by ignoring one.

    There is no plan_id. A proposal is n rows created in one transaction, one per
    live booking, read back by joining on the bundle those bookings already
    belong to. Nothing new owns the grouping.
    """

    __tablename__ = "change_requests"

    change_request_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(
        String(36), ForeignKey("bookings.booking_id"), nullable=False, index=True
    )
    # Always the client in v1. The column allows the other direction — a vendor
    # who needs to move asks in the chat for now.
    proposed_by = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    # pending | accepted | declined | withdrawn | expired
    status = Column(String(20), nullable=False, default="pending", index=True)

    # What is being asked for. Null means "leave this as it is" — a proposal may
    # move only the date, only the hours, or both.
    date_iso = Column(String(10), nullable=True)
    date_end = Column(String(10), nullable=True)
    time_start = Column(String(5), nullable=True)
    time_end = Column(String(5), nullable=True)

    # Set when the vendor accepted and the new dates cost more than the old ones.
    # The move is held here until the client agrees to the difference — nobody
    # should be charged more by a flow they started to solve a scheduling
    # problem.
    repriced_amount_cents = Column(Integer, nullable=True)
    client_consented_at = Column(DateTime, nullable=True)

    message = Column(Text, nullable=True)
    # What the vendor said when declining, or why the server refused.
    response_message = Column(Text, nullable=True)

    created_at = Column(DateTime, nullable=False)
    resolved_at = Column(DateTime, nullable=True)


class StripeWebhookEvent(Base):
    """Tracks processed Stripe webhook event IDs to prevent duplicate processing."""

    __tablename__ = "stripe_webhook_events"

    event_id = Column(String(255), primary_key=True)  # Stripe's evt_... ID
    processed_at = Column(DateTime, nullable=False)


class VendorAvailability(Base):
    __tablename__ = "vendor_availability"

    availability_id = Column(String(36), primary_key=True, default=uuid_str)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id"), nullable=False, index=True)
    day_of_week = Column(Integer, nullable=False)
    start_time = Column(String(5), nullable=False)
    end_time = Column(String(5), nullable=False)


class Message(Base):
    __tablename__ = "messages"

    message_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id"), nullable=False, index=True)
    sender_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    receiver_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False)
    is_read = Column(Boolean, nullable=False, default=False)


class Conversation(Base):
    __tablename__ = "conversations"

    conversation_id = Column(String(36), primary_key=True, default=uuid_str)
    # What this conversation is about: bundle | booking | enquiry. Exactly one
    # of the three ids below is set, and which one is decided by this.
    subject_type = Column(String(16), nullable=False, default="bundle")
    # Nullable since 0042. A conversation used to need a plan to exist, which
    # is why a client could not ask a vendor a question before making one.
    bundle_id = Column(String(36), ForeignKey("bundles.bundle_id"), nullable=True, index=True)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id"), nullable=True, index=True)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id"), nullable=True, index=True)
    # The client half of a two-person thread, denormalised so an enquiry can be
    # found — and constrained to one per pair — without walking the membership
    # table. Null on a bundle chat, which has no single client-shaped side.
    client_user_id = Column(String(36), ForeignKey("users.user_id"), nullable=True)
    # The event this chat is about (0095, DECISIONS #61): the client's Messages
    # groups by it, and a client's question threads with one vendor are one per
    # event. Null for a question asked before any event was named.
    event_id = Column(
        String(36), ForeignKey("events.event_id", ondelete="SET NULL"), nullable=True, index=True
    )
    # vendors_only | all_parties | direct
    type = Column(String(20), nullable=False)
    name = Column(String(255), nullable=False)
    created_at = Column(DateTime, nullable=False)


class Call(Base):
    """An audio call between the two people in a vendor–client thread (0096,
    DECISIONS #62). The audio goes browser to browser; the server only rings,
    relays the connection setup and keeps this record."""
    __tablename__ = "calls"

    call_id = Column(String(36), primary_key=True, default=uuid_str)
    conversation_id = Column(String(36), ForeignKey("conversations.conversation_id"), nullable=False, index=True)
    caller_user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    callee_user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    # ringing | live | ended | declined | missed
    status = Column(String(16), nullable=False, default="ringing")
    # Both people agreed to recording. Decided when the call is answered and
    # never changed after: a recording either has both agreements or doesn't exist.
    recording = Column(Boolean, nullable=False, default=False, server_default=false())
    # The call card in the thread, updated as the call moves on.
    message_id = Column(String(36), nullable=True)
    created_at = Column(DateTime, nullable=False)
    answered_at = Column(DateTime, nullable=True)
    # When either browser reported the audio connected (0099). Answered but
    # never connected: ended after NEVER_CONNECTED (DECISIONS #66).
    connected_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
    ended_by_user_id = Column(String(36), nullable=True)
    # The transcript (0097): none (not recorded) | pending | done | failed |
    # deleted. Pending waits for both sides' uploads, then a job transcribes.
    transcript_status = Column(String(16), nullable=False, default="none", server_default="none")
    transcript_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    transcript_next_at = Column(DateTime, nullable=True)
    caller_upload_done_at = Column(DateTime, nullable=True)
    callee_upload_done_at = Column(DateTime, nullable=True)
    # Contract findings from this call's transcript (0098, DECISIONS #64):
    # none | pending | done | failed. Run for the whole thread at once.
    findings_status = Column(String(16), nullable=False, default="none", server_default="none")
    findings_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    findings_next_at = Column(DateTime, nullable=True)


class CallRecordingChunk(Base):
    """A piece of one person's own microphone recording (0097). Each browser
    records only its own side, so the speaker is exact. Deleted, with the
    audio, as soon as the transcript is stored."""
    __tablename__ = "call_recording_chunks"
    __table_args__ = (UniqueConstraint("call_id", "user_id", "seq", name="uq_call_chunk"),)

    chunk_id = Column(String(36), primary_key=True, default=uuid_str)
    call_id = Column(String(36), ForeignKey("calls.call_id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    seq = Column(Integer, nullable=False)
    # When this person's recorder started, epoch ms from their browser: lines
    # from the two sides are put in order by it.
    started_at_ms = Column(BigInteger, nullable=False)
    storage_path = Column(String(255), nullable=False)
    size_bytes = Column(Integer, nullable=False)
    content_type = Column(String(64), nullable=False)
    created_at = Column(DateTime, nullable=False)


class CallTranscriptSegment(Base):
    """One line of a call's transcript (0097). Never sent to either app; it
    exists to produce contract findings, and is deleted each time a contract
    version is sent in the thread (DECISIONS #63)."""
    __tablename__ = "call_transcript_segments"
    __table_args__ = (UniqueConstraint("call_id", "line", name="uq_call_segment_line"),)

    segment_id = Column(String(36), primary_key=True, default=uuid_str)
    call_id = Column(String(36), ForeignKey("calls.call_id", ondelete="CASCADE"), nullable=False, index=True)
    line = Column(Integer, nullable=False)
    speaker_user_id = Column(String(36), nullable=False)
    start_ms = Column(Integer, nullable=False)
    end_ms = Column(Integer, nullable=False)
    text = Column(Text, nullable=False)


class CallFinding(Base):
    """A contract detail found in a thread's call transcripts (0098, DECISIONS
    #64), or an open question (field "question"). Shown to the thread's vendor
    in the contract editor as a suggestion; never applied without their tap.
    Replaced whole each time the thread's findings are run, and deleted with
    the transcripts when a contract version is sent."""
    __tablename__ = "call_findings"

    finding_id = Column(String(36), primary_key=True, default=uuid_str)
    conversation_id = Column(String(36), ForeignKey("conversations.conversation_id"), nullable=False, index=True)
    field = Column(String(32), nullable=False)
    value = Column(Text, nullable=False)
    ref_id = Column(String(36), nullable=True)
    status = Column(String(24), nullable=False)
    said_by = Column(String(8), nullable=False)
    # [{"call_id", "line"}] — the transcript lines it rests on.
    cites = Column(JSON, nullable=False)
    model = Column(String(120), nullable=False)
    prompt_version = Column(String(32), nullable=False)
    created_at = Column(DateTime, nullable=False)


class CallConsent(Base):
    """One person's answer to "this call will be recorded" (0096): what they
    chose, when, and which wording they were shown."""
    __tablename__ = "call_consents"
    __table_args__ = (UniqueConstraint("call_id", "user_id", name="uq_call_consent"),)

    consent_id = Column(String(36), primary_key=True, default=uuid_str)
    call_id = Column(String(36), ForeignKey("calls.call_id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False)
    agreed = Column(Boolean, nullable=False)
    consent_version = Column(String(32), nullable=False)
    created_at = Column(DateTime, nullable=False)


class ConversationMember(Base):
    __tablename__ = "conversation_members"
    __table_args__ = (UniqueConstraint("conversation_id", "user_id", name="uq_conv_member"),)

    member_id = Column(String(36), primary_key=True, default=uuid_str)
    conversation_id = Column(String(36), ForeignKey("conversations.conversation_id"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    joined_at = Column(DateTime, nullable=False)
    # "Mark as unread" (0066): the thread counts as unread for this member
    # until they next open it, whatever their read receipts say.
    marked_unread_at = Column(DateTime, nullable=True)


class GroupMessage(Base):
    __tablename__ = "group_messages"

    message_id = Column(String(36), primary_key=True, default=uuid_str)
    conversation_id = Column(String(36), ForeignKey("conversations.conversation_id"), nullable=False, index=True)
    # Null for a message from the client on the contract link who has no
    # account (0083, DECISIONS #41): there's no user to point at; the
    # booking names them (guest_message_service.client_label).
    sender_id = Column(String(36), ForeignKey("users.user_id"), nullable=True, index=True)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False)
    # text | offer | system. `content` is always a human sentence, so a client
    # that doesn't know a kind still renders something true — the kind only
    # decides whether there is a card around it.
    kind = Column(String(16), nullable=False, default="text")
    # Whatever that card needs: an offer_id and an amount, a service_id for a
    # reference card, nothing at all for text. Never queried into.
    meta = Column(JSON, nullable=True)


class GroupMessageRead(Base):
    __tablename__ = "group_message_reads"
    __table_args__ = (UniqueConstraint("message_id", "user_id", name="uq_msg_read"),)

    read_id = Column(String(36), primary_key=True, default=uuid_str)
    message_id = Column(String(36), ForeignKey("group_messages.message_id"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    read_at = Column(DateTime, nullable=False)


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (UniqueConstraint("booking_id", name="uq_review_booking"),)

    review_id = Column(String(36), primary_key=True, default=uuid_str)
    booking_id = Column(String(36), ForeignKey("bookings.booking_id"), nullable=False, index=True)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id"), nullable=False, index=True)
    # Which listing was reviewed. Copied from the booking at write time rather
    # than read through it, because a review is displayed on the service page
    # and joining two tables to find out which page it belongs on is a join too
    # many. Nullable: it is set for every review written since 0040, and the
    # backfill filled every row that existed, but a review outliving its service
    # should lose its page rather than disappear from the vendor's record.
    service_id = Column(String(36), ForeignKey("services.service_id"), nullable=True, index=True)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    rating = Column(Float, nullable=False)
    comment = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False)


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    token_id = Column(String(36), primary_key=True, default=uuid_str)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    # SHA-256 hex digest of the raw token — never store the raw value
    token_hash = Column(String(64), unique=True, nullable=False)
    # Rotation family UUID — all tokens in a chain share the same family.
    # Used to detect replay attacks: if a family exists but the hash is wrong,
    # someone is replaying a rotated token → wipe all tokens for the user.
    family = Column(String(36), nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, nullable=False)


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"

    token_id = Column(String(36), primary_key=True, default=uuid_str)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    # SHA-256 hex digest of the raw token — never store the raw value
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, nullable=False)


class ContentReport(Base):
    """A user-filed report against content or another user (App Store guideline
    1.2 requires a reporting mechanism for user-generated content)."""

    __tablename__ = "content_reports"

    report_id = Column(String(36), primary_key=True, default=uuid_str)
    reporter_user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    # user | vendor | review | message | conversation
    target_type = Column(String(20), nullable=False)
    target_id = Column(String(36), nullable=False, index=True)
    reason = Column(String(50), nullable=False)   # spam | inappropriate | harassment | scam | other
    details = Column(Text, nullable=True)
    # open | reviewed | dismissed
    status = Column(String(20), nullable=False, default="open")
    created_at = Column(DateTime, nullable=False)


class UserBlock(Base):
    """blocker no longer wants to see blocked's content (messages, reviews,
    listings). Messaging in two-person threads is refused server-side
    (conversation_service._assert_not_blocked); the rest is filtered
    client-side from GET /blocks."""

    __tablename__ = "user_blocks"
    __table_args__ = (UniqueConstraint("blocker_user_id", "blocked_user_id", name="uq_user_block"),)

    block_id = Column(String(36), primary_key=True, default=uuid_str)
    blocker_user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    blocked_user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False)


class Event(Base):
    __tablename__ = "events"

    event_id = Column(String(36), primary_key=True, default=uuid_str)
    user_id = Column(String(36), ForeignKey("users.user_id"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    date_iso = Column(String(50), nullable=False)
    # The last day, for a celebration that runs across several (0087); null
    # for a one-day event. Never before date_iso (event_service).
    date_end = Column(String(50), nullable=True)
    location = Column(String(255), nullable=False)
    event_type = Column(String(100), nullable=True)
    description = Column(Text, nullable=True)
    guest_count = Column(Integer, nullable=True)
    budget = Column(Float, nullable=True)
    services_needed = Column(JSON, nullable=True)
    # The traditions the celebration follows (0101, app/taxonomy/data.py).
    traditions = Column(JSON, nullable=True)
    # The vibe board photos the client hearted, up to 3 (0102). [] means they
    # skipped it; null, not asked yet. Asked once per event.
    vibe_picks = Column(JSON, nullable=True)
    # The event's venue anchor — source of truth for GPS check-in. Synced from the
    # live venue-category booking (sync_event_venue); cleared when no venue is
    # booked, so removing/refunding the venue can't leave dependents checking in
    # against a venue the client no longer has.
    venue_latitude = Column(Float, nullable=True)
    venue_longitude = Column(Float, nullable=True)
    # Where the client says it is: their own address, geocoded. Kept apart from
    # the pair above because that pair is derived and is cleared along with the
    # booking it came from — this one is the client's, and outlives any venue.
    # Used for check-in only when no venue is booked (see check_in).
    address_latitude = Column(Float, nullable=True)
    address_longitude = Column(Float, nullable=True)
    # The open invite link — one a host can drop in a family group chat, where
    # whoever opens it adds themselves. Minted on first use, so an event that
    # never has a guest list never has one.
    invite_token = Column(String(64), nullable=True, unique=True, index=True)


class EventFunction(Base):
    """One gathering within a celebration — a mehndi, a sangeet, a reception.

    A wedding here is rarely a single event, and the guest lists differ between
    its parts, as do the per-person totals: a caterer bills against the headcount
    for the function they're working, not for the week.

    An event with no functions behaves exactly as it always did. One is created
    when a host starts a guest list, so the simple case is a celebration with a
    single function whose name is the event's.
    """
    __tablename__ = "event_functions"

    function_id = Column(String(36), primary_key=True, default=uuid_str)
    event_id = Column(String(36), ForeignKey("events.event_id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    # Its own day and hours — the reason functions exist at all. Null falls back
    # to the event's.
    date_iso = Column(String(50), nullable=True)
    time_start = Column(String(50), nullable=True)
    time_end = Column(String(50), nullable=True)
    location = Column(String(255), nullable=True)
    sort_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    # Suggest vendors plan, PR 2 (0100). How many are coming to this one
    # function — a per-person price is priced against it — and where it is,
    # as four fields (app/utils/address.py), with its pin. Null address: the
    # event's stands in.
    guest_count = Column(Integer, nullable=True)
    address_line1 = Column(String(200), nullable=True)
    address_city = Column(String(100), nullable=True)
    address_state = Column(String(2), nullable=True)
    address_zip = Column(String(10), nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)


class Guest(Base):
    """Somebody invited to a celebration — a person or a household.

    One row per invitation rather than per body. "The Kapoor family, 4" is how a
    guest list is actually kept, and counting invitations rather than names is
    what makes the headcount add up.
    """
    __tablename__ = "guests"

    guest_id = Column(String(36), primary_key=True, default=uuid_str)
    event_id = Column(String(36), ForeignKey("events.event_id"), nullable=False, index=True)
    # The only required field. A list you can't start until you have everybody's
    # email is a list nobody starts.
    name = Column(String(200), nullable=False)
    email = Column(String(255), nullable=True)
    phone = Column(String(50), nullable=True)
    # How many the host expects under this name; the guest corrects it when they
    # reply.
    party_size = Column(Integer, nullable=False, default=1)
    # The credential on a page with no login, so it's random rather than derived
    # from the id.
    token = Column(String(64), nullable=False, unique=True, index=True)
    note = Column(Text, nullable=True)
    # Arrived through the open link rather than being added by the host. Worth
    # being able to tell apart when a headcount grows on its own.
    self_added = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class GuestInvite(Base):
    """Which functions a guest is asked to, and what they said about each.

    Being in this table is the invitation. The status is the answer, and
    attending_count is what they actually committed to — which is not always
    what the host put down for them.
    """
    __tablename__ = "guest_invites"
    __table_args__ = (UniqueConstraint("guest_id", "function_id", name="uq_guest_function"),)

    invite_id = Column(String(36), primary_key=True, default=uuid_str)
    guest_id = Column(String(36), ForeignKey("guests.guest_id"), nullable=False, index=True)
    function_id = Column(String(36), ForeignKey("event_functions.function_id"), nullable=False, index=True)
    # no_reply | attending | declined
    status = Column(String(20), nullable=False, default="no_reply")
    attending_count = Column(Integer, nullable=True)
    responded_at = Column(DateTime, nullable=True)


class UsageEvent(Base):
    """One counted action (0093, DECISIONS #57): which feature, by whom, when,
    and a few short fields. Never message text — this measures use, not
    content."""

    __tablename__ = "usage_events"

    id = Column(String(36), primary_key=True, default=uuid_str)
    name = Column(String(40), nullable=False)
    user_id = Column(String(36), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False)
    props = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        Index("ix_usage_events_name_created", "name", "created_at"),
        Index("ix_usage_events_user_created", "user_id", "created_at"),
    )



class VibeBoardImage(Base):
    """One photo on the vibe board (0102, Suggest vendors plan PR 3). A client
    hearts up to three; the vibe words on them are what suggestions match
    against vendors' and packages' words. Loaded by scripts/seed_vibe_board.py.

    A photo taken off the board is made inactive, not deleted, so an event
    that hearted it keeps its words."""

    __tablename__ = "vibe_board_images"

    image_id = Column(String(36), primary_key=True, default=uuid_str)
    image_url = Column(String(1000), nullable=False, unique=True)
    # 1–3 vibe words (app/taxonomy/data.py VIBE_WORDS).
    words = Column(JSON, nullable=False)
    # Who took it, shown under the photo.
    credit = Column(String(200), nullable=True)
    sort_order = Column(Integer, nullable=False, default=0)
    active = Column(Boolean, nullable=False, default=True)


class SuggestionRun(Base):
    """One Suggest vendors run (0103, DECISIONS #73): what was asked, what
    was shown in what order, and what the client added or took off — to tune
    the weights from real choices."""

    __tablename__ = "suggestion_runs"

    run_id = Column(String(36), primary_key=True, default=uuid_str)
    user_id = Column(String(36), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    event_id = Column(String(36), nullable=False, index=True)
    function_id = Column(String(36), nullable=False)
    inputs = Column(JSON, nullable=False)
    # {slot: [service_id, …]}: the pick first, then the alternatives.
    shown = Column(JSON, nullable=False)
    # [{at, added: [service_id], removed: [booking_id]}]
    actions = Column(JSON, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class TypicalPrice(Base):
    """The typical price of one service in one metro (0107, DECISIONS #77),
    set by an admin. Directory packages with no published price show this
    range and store its middle."""

    __tablename__ = "typical_prices"
    __table_args__ = (UniqueConstraint("metro", "service_key", name="uq_typical_prices_metro_service"),)

    typical_price_id = Column(String(36), primary_key=True, default=uuid_str)
    metro = Column(String(40), nullable=False)
    service_key = Column(String(50), nullable=False)
    price_unit = Column(String(20), nullable=False, default="event")
    low = Column(Float, nullable=False)
    high = Column(Float, nullable=False)
    note = Column(Text, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class ListingContact(Base):
    """One view, contact reveal or tap on a vendor (0108, DECISIONS #77).

    What Jorna shows a vendor before asking them to join: how many clients
    looked them up and reached out. Views are kept for member vendors too.
    Admins see totals only, never which client did what."""

    __tablename__ = "listing_contacts"
    __table_args__ = (
        Index("ix_listing_contacts_vendor_kind_created", "vendor_id", "kind", "created_at"),
        CheckConstraint("kind IN ('view', 'reveal', 'tap')", name="ck_listing_contacts_kind"),
    )

    contact_id = Column(String(36), primary_key=True, default=uuid_str)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id", ondelete="CASCADE"), nullable=False)
    service_id = Column(String(36), nullable=True)
    # Null when signed out; cleared when the account is deleted.
    user_id = Column(String(36), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True, index=True)
    event_id = Column(String(36), nullable=True)
    # A random id the browser keeps, to count a signed-out visitor's views once.
    visitor_id = Column(String(64), nullable=True)
    kind = Column(String(10), nullable=False)
    # Taps: call, text, email, website or instagram.
    method = Column(String(20), nullable=True)
    # vendor_page, package_page, card, suggestions or event_board.
    surface = Column(String(20), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ListingOwnerRequest(Base):
    """"Is this your business?" (0108, DECISIONS #77): an owner asks to claim
    or remove a directory listing. Claiming itself is stage 2."""

    __tablename__ = "listing_owner_requests"
    __table_args__ = (
        CheckConstraint("action IN ('claim', 'remove')", name="ck_listing_owner_requests_action"),
    )

    request_id = Column(String(36), primary_key=True, default=uuid_str)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    email = Column(String(255), nullable=False)
    phone = Column(String(50), nullable=True)
    action = Column(String(10), nullable=False)
    message = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    handled_at = Column(DateTime, nullable=True)


class ListingClaim(Base):
    """A claim link for a directory listing (0110, DECISIONS #78). An admin
    makes one after checking the owner is real; whoever opens it signed in
    takes the listing over. Single use, expires; only the token's hash is kept."""

    __tablename__ = "listing_claims"

    claim_id = Column(String(36), primary_key=True, default=uuid_str)
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash = Column(String(64), nullable=False, unique=True)
    # Who it was sent to, if it was emailed; and the request it answers.
    email = Column(String(255), nullable=True)
    request_id = Column(String(36), ForeignKey("listing_owner_requests.request_id", ondelete="SET NULL"), nullable=True)
    created_by = Column(String(36), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime, nullable=True)
    claimed_at = Column(DateTime, nullable=True)
    claimed_by = Column(String(36), ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True)


class OutsideBooking(Base):
    """A vendor the client booked outside Jorna (0109, DECISIONS #77): a
    directory listing, or a vendor not on Jorna at all, typed in by name.
    It fills its service slot on the event board and adds to the total."""

    __tablename__ = "outside_bookings"

    outside_booking_id = Column(String(36), primary_key=True, default=uuid_str)
    event_id = Column(String(36), ForeignKey("events.event_id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True)
    # A directory listing, or null for a vendor named in vendor_name.
    vendor_id = Column(String(36), ForeignKey("vendors.vendor_id", ondelete="SET NULL"), nullable=True)
    vendor_name = Column(String(120), nullable=True)
    # The service slot it fills (a taxonomy service key).
    service_key = Column(String(50), nullable=False)
    price_cents = Column(Integer, nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
