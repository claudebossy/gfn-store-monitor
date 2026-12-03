# GeForce NOW Store Monitor

Monitors selected games on GeForce NOW and sends an email when a
new supported game store becomes available.

The repository also includes an Instant Gaming price tracker that
stores periodic price snapshots and publishes a static page with a
multi-product price history chart.

For example:

Before:

    Cyberpunk 2077
    STEAM

After:

    Cyberpunk 2077
    STEAM
    EPIC

The monitor sends an email containing:

    Cyberpunk 2077
    New store(s): EPIC

## How it works

The script queries NVIDIA's GeForce NOW game-list API:

    https://api-prod.nvidia.com/services/gfngames/v1/gameList

The catalog is fetched page-by-page using the API's cursor-based
pagination.

The country is configured as:

    CH

The language defaults to:

    en_US

The games to monitor are listed in:

    games.txt

The previous catalog state is stored in:

    catalog_state.json

GitHub Actions commits catalog_state.json after each successful run.

## First run

The first run establishes a baseline.

It does NOT send notifications for stores that already exist.

For example, if the first run sees:

    Cyberpunk 2077
    STEAM
    EPIC

then no email is sent.

If a later run sees:

    Cyberpunk 2077
    STEAM
    EPIC
    GOG

an email is sent because GOG is new.

## GitHub Secrets

Add these repository secrets under:

    Settings
    -> Secrets and variables
    -> Actions

Required:

    SMTP_HOST
    SMTP_PORT
    SMTP_USERNAME
    SMTP_PASSWORD
    EMAIL_FROM
    EMAIL_TO

For Gmail, for example:

    SMTP_HOST=smtp.gmail.com
    SMTP_PORT=587

Use a Gmail App Password rather than your normal Gmail password.

## Manual test

The workflow can be started manually from:

    Actions
    -> Monitor GeForce NOW Store Availability
    -> Run workflow

The separate HBO Max check can be run manually with:

    python is_on_hbo.py

It uses the same SMTP_* and EMAIL_* environment variables and sends an
email only when Hacks is present in the HBO Max Switzerland show
sitemap.

Each HBO run also appends its result to:

    site/data/hbo-max-history.json

There is also a dedicated GitHub Actions workflow for it:

    Actions
    -> Monitor HBO Max Availability
    -> Run workflow

## Schedule

The HBO Max, GeForce NOW, and GitHub Pages data workflows all run every
six hours on staggered minutes so their history commits do not collide.

GitHub Actions scheduled workflows are not guaranteed to start at
the exact minute specified, so the cron expression should be viewed
as a target schedule rather than an exact polling time.

## Changing the country

The repository is configured for Switzerland:

    GFN_COUNTRY: CH

This can be changed in the workflow if needed.

## Changing the language

The default is:

    GFN_LANGUAGE: en_US

This is independent of the country.

## Important behavior

A game that temporarily disappears from the API is NOT treated as
having lost all of its stores.

Likewise, a game for which NVIDIA temporarily returns an empty
variants list is not used to overwrite the previous state.

This prevents a temporary/incomplete API response from generating
false notifications.

Only newly observed stores generate emails.

Each GeForce NOW run also appends a compact change log for GitHub Pages
to:

    site/data/gfn-catalog-history.json

## Instant Gaming price tracker

The Instant Gaming automation fetches the current price of each
configured product, appends a new snapshot to the history file, and
publishes a static page from:

    site/index.html

The tracked products are configured in:

    instant_gaming_products.json

Each entry needs:

    id
    label
    url

The URL should be the full Instant Gaming product page URL. The
tracker adds the configured currency automatically before fetching
the page.

### Adding more products

Edit `instant_gaming_products.json` directly on GitHub using the pencil
button and append an entry to the `products` array, for example:

```json
{
  "id": "007-first-light-pc-steam",
  "label": "007 First Light - PC (Steam)",
  "url": "https://www.instant-gaming.com/fr/22735-acheter-007-first-light-pc-steam/"
}
```

Use a unique, stable `id` for each product or edition: it links future
snapshots to the existing price history. The `label` is the name shown
on the chart. Separate entries with commas, but do not add a trailing
comma after the last entry.

Commit the change to `main`, then either wait for the next scheduled
run (every six hours) or start **Actions -> Update GitHub Pages Data ->
Run workflow**. New products appear on the page after the data update
and subsequent GitHub Pages deployment; no Python or HTML changes are
needed.

The generated history file is stored in:

    site/data/instant-gaming-price-history.json

### Exploring prices

Use the product search to match game names, editions, or stores. Search
ignores case, accents, and punctuation, and matches all entered words in
any order. Filter to in-stock products, recorded lows, or recent price
drops, and sort products and price cards by name, price, discount, or
price change.

Filters only change the product list, not the games already compared.
Use **Select matches** or **Clear matches** to change the comparison for
the current results, **Clear all** to start fresh, or **Show only** to
focus on one game. **Compared products only** helps manage a large
selection. Colors stay consistent when changing the comparison.

The chart offers 7-, 30-, and 90-day views ending at the latest selected
sample. Drag over a time interval to zoom, Ctrl + scroll or pinch to
zoom, and Shift + drag to pan. Zoom and Earlier/Later buttons also work
with keyboard or touch. **Reset zoom** restores all history for the
compared products. For large comparisons, the chart legend is hidden;
use the product checkboxes to manage the lines.

Price cards show the lowest recorded in-stock price across all history
and the change from the previous sample. Recorded lows are sampled
prices, not a guarantee of the store's all-time low.

The **Price insights** section highlights in-stock products at their
recorded low and products whose latest price dropped since the previous
sample. It always includes all tracked products, independent of filters
and comparisons. Lows are ordered by current price; drops by the size
of the price decrease. **View history** focuses the chart on that game
and restores its full history.

UI regression checks use Node.js 18 or newer and its built-in test
runner: `node --test`.

## GeForce NOW daily deals

`site/daily-deals.html` lists IsThereAnyDeal deals added or updated in the
**last 24 hours**, with **at least 50% off**, ranked by **OpenCritic Top
Critic Average** (highest first). Unrated games appear last. Each offer
must activate on a storefront supported for that specific game on
GeForce NOW; a Steam key does not qualify for a game supported only on
Epic. Search, activation-storefront, and review filters are available.
The NVIDIA catalog includes both Ready-to-Play and Install-to-Play games;
some require a Premium membership and installation. Confirm cloud access
for your membership before buying.

The generator browses IsThereAnyDeal's public website with headless
Chromium, **without an API key or sign-in**. It selects Switzerland
(`CH`) and EUR display prices, uses the site's 24-hour / 50% filters,
includes mature games, and clicks **Load more Deals** until each
activation storefront's results are complete. It shows the **cheapest
qualifying offer per game and supported activation storefront** across
retailers, not every retailer's offer. Browsing activation systems
separately prevents an unsupported cheapest offer from hiding a
qualifying offer at another retailer. GOG's direct store is checked
separately because its offers may be labeled DRM-free.
Large result sets are split into non-overlapping price ranges (and,
when needed, discount or retailer ranges) to avoid overloading the
website with thousands of rendered cards in one browser page. Every
range must finish before a snapshot is published.
Offers retain ITAD prices, currencies, voucher requirements, and
original deal links.

Title matching is conservative: punctuation, case, and trademark symbols
are ignored, but editions, remasters, sequels, DLC, and bundles are not
assumed to be interchangeable. Unknown activation systems are excluded.
DRM-free offers qualify for GOG only when sold by GOG itself. OpenCritic
uses the existing shared cache, but reviews for non-exact title matches
are not used on this page.

Direct storefront offers sometimes omit a redundant DRM label; for
example, a purchase directly from Steam is a Steam license. This
inference is limited to known direct storefronts, never third-party
resellers with missing activation information.

### Setup

Run **Actions -> Update GitHub Pages Data -> Run workflow** to generate
a snapshot and deploy the page. The workflow installs the browser
automatically; no ITAD secret is required.

The existing Pages data workflow refreshes the deals every six hours.
Public-page or enrichment failures fail the update instead of publishing
an empty success-shaped result. Browser collection is slower and more
sensitive to website changes than the official API. Human-verification
challenges are not bypassed; a blocked or incomplete page fails the run
and leaves the previously published snapshot untouched. Browser
credentials and session state are never extracted or persisted.

For a local refresh, install the Python dependencies and Chromium, then run:

    python -m pip install -r requirements.txt
    python -m playwright install chromium
    python gfn_daily_deals.py

On Windows, use `py -3` instead of `python` if needed.

The generated file is `site/data/gfn-daily-deals.json`. `GFN_COUNTRY`
defaults to `CH` and controls both deal availability and GFN support;
prices use the site's EUR display prices, without local conversion.
The page shows the snapshot time and warns when updates are overdue.
It hides offers that have expired or aged out of the rolling 24-hour
window, including while a tab stays open. Always confirm current price,
key activation, and regional restrictions at the retailer before buying.

Focused generator regression checks use the standard library:

    python -m unittest discover -s tests -p "test_daily_deals.py"

The repository also builds a second static catalog page showing the
overlap between the GeForce NOW catalog and Xbox Game Pass Ultimate, along
with cached HowLongToBeat main-story durations and OpenCritic scores
when matches are available. It also derives a short-game score that
blends 70% OpenCritic score with 30% main-story length fit, giving full
credit to games at 15 hours or under and tapering longer games down
toward 40 hours. The page can switch between the overlap and the Xbox PC
Game Pass titles that are still missing from GeForce NOW. The
generated dataset is stored in:

    site/data/gfn-xbox-game-pass-ultimate-catalog.json

The generator also stores a HowLongToBeat lookup cache so scheduled
GitHub Actions runs can refresh playtime data without starting from
scratch every time:

    site/data/howlongtobeat-cache.json

and an OpenCritic lookup cache for the review metadata:

    site/data/opencritic-cache.json

and the page itself lives at:

    site/game-pass-catalog.html

The workflow that updates the Instant Gaming and catalog data is:

    .github/workflows/instant-gaming-price-monitor.yml

The repository now also includes a monitor history page at:

    site/monitor-history.html

It shows the HBO Max check history and the GeForce NOW catalog change
history.

GitHub Pages is deployed by:

    .github/workflows/deploy-github-pages.yml

That deployment runs after the data-update workflows complete
successfully. The existing Instant Gaming tracker remains at the site
root and links to both the GFN x Xbox Game Pass Ultimate catalog page and the
monitor history page.