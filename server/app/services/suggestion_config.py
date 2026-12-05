"""Every number Suggest vendors scores and plans with, in one place
(DECISIONS #73). Starting values from the plan and its Dec 3 review, to be
tuned from what clients actually add."""

# How much each signal counts. Vibe's weight depends on the slot (below);
# whatever weight a package's slot doesn't give vibe is shared out across
# these three in proportion, so a score is always 0–1.
BUDGET_WEIGHT = 0.38
ACCESS_WEIGHT = 0.30
REVIEWS_WEIGHT = 0.15

# Vibe counts where the look is what the client is choosing.
VIBE_WEIGHT_VISUAL = 0.17  # taxonomy VIBE_GROUPS: venues, photo & video, decor, beauty, attire
VIBE_WEIGHT_CATERING = 0.05  # food_drink
# Anything else (DJ, dhol, planners, …): 0.

# Budget: at or under the slot's share scores 1, falling to 0 at this much over.
OVER_SHARE_ZERO = 0.30
# A package priced on request (negotiable, or its quantity unknown).
UNPRICED_BUDGET_SCORE = 0.35

# A plan may run this far over the client's budget before picks are traded
# down for cheaper ones; the results say by how much.
ALLOWED_OVER = 0.10
# Leftover budget buys a better package only when it's clearly better.
UPGRADE_MIN_GAIN = 0.05

# A package (and its vendor) with no vibe words.
NO_VIBE_SCORE = 0.5

# Reviews: the package's average, pulled toward a typical rating until it has
# a few, so one 5★ reads as 4.4. No reviews at all scores the middle.
TYPICAL_RATING = 4.0
RATING_PULL = 1.5
NO_REVIEWS_SCORE = 0.5

# The vendor knows every tradition the client picked, or some of them.
TRADITION_BONUS_ALL = 0.08
TRADITION_BONUS_SOME = 0.04

# A slot with nobody in range is searched again this much wider, and the
# pick says how far past the vendor's usual radius it is.
STRETCH = 1.5

# Next-best packages shown per slot.
ALTERNATIVES = 3

# Each slot's typical share of the budget, before the client edits it. Only
# the open slots count: their shares are scaled to add up to the budget.
BUDGET_SHARES = {
    "venue": 0.28,
    "catering": 0.28,
    "photography": 0.10,
    "videography": 0.07,
    "floral_decor": 0.09,
    "bar_beverage": 0.04,
    "dj": 0.04,
    "cultural_services": 0.03,
    "makeup": 0.03,
    "dhol": 0.02,
    "mehndi": 0.02,
}
OTHER_SLOT_SHARE = 0.03

# One vendor per event in these slots, however many functions it has: a
# photographer already added to the event is the only one offered again.
ONE_PER_EVENT = {"photography", "videography", "dj", "floral_decor"}
