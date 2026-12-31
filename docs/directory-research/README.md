# Directory research batches

Import files for `POST /admin/listings/import` (admin → Listings → Import).
Each file makes hidden drafts. Review the flags, then approve each draft.

| File | Metro | Vendors | Checked |
| --- | --- | --- | --- |
| `2026-12-31-bay_area.json` | bay_area | 39 | 2026-12-31 |
| `2026-12-31-nj.json` | nj | 24 | 2026-12-31 |
| `2026-12-31-bay_area-2.json` | bay_area | 5 | 2026-12-31 |
| `2026-12-31-nj-2.json` | nj | 4 | 2026-12-31 |

## Imported 2026-12-31

Both files were imported into production as hidden drafts (56 created).
Skipped as already listed, because older hidden drafts exist: Casa Real,
Kosta Curries, Dazzling Streaks, M4U Events, Tradition & Trends. Drafts
deleted after import as duplicates of older drafts: Amiya (see "Amiya
Restaurant"), PartyAM (see "DecorByPartyAM"). Removed as not local: Desi
Decibel (Orlando), Erum Rizvi (Washington DC).

The `-2` files (a second pass on thin services) were imported the same day: 9 drafts.

## How these were researched

- Directories (Knot, WeddingWire, Yelp, …) and list posts were used only to
  find names. Each fact comes from the vendor's own website, and every
  field has a `sources` entry with that URL.
- A vendor is included only if its own site shows a phone or an email.
- Prices are included only where the vendor's own site publishes them, and
  are dated. Other packages take the metro's typical range, or are "price
  on request".
- Out-of-area phones and home-looking addresses are left off and flagged.
  Stale sites (footer more than 2 years old) are flagged.
- Listings already live on 2026-12-31, and the earlier pilot drafts, are
  left out.

## Coverage after import (live + these drafts)

| Service | NJ live + new drafts | Bay Area live + new drafts |
| --- | --- | --- |
| venue | 11 + 4 = 15 | 2 + 10 = 12 |
| catering | 6 + 5 = 11 | 2 + 9 = 11 |
| photography | 4 + 4 = 8 | 3 + 8 = 11 |
| decor | 2 + 6 = 8 | 0 + 4 = 4 |
| dj | 3 + 3 = 6 | 2 + 6 = 8 |
| mehndi_artist | 3 + 3 = 6 | 0 + 5 = 5 |

The pilot drafts (Royal Palace, Shubham Halls, Saba Decor Rentals, Joseph
Pascua, W Square, Golden Coast Henna Collective) would add to the Bay Area
counts once approved, as would the 5 older drafts the import skipped (Casa
Real, Kosta Curries, Dazzling Streaks, M4U Events, Tradition & Trends).

Bay Area decor and mehndi, and DJs in both metros, stay thin. Most
candidates there had no website of their own, or only an Instagram page.
