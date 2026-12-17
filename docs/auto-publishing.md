# Dayan Telegram automatic affiliate publishing

## Destination and cadence

- Destination: `@testeentesharedayan` (confirmed by the account owner).
- GitHub Actions schedule: every three hours.
- Runtime cooldown: at least 180 minutes between successful posts, including manual workflow runs.
- The first automatic run is also triggered when the workflow is introduced; later runs follow the schedule.

## Selection

The publisher scans the latest public feed/archive window, limits candidates to posts from the previous 30 days, deduplicates by source post and product code, and ranks candidates using product demand, affordability, discount/content signals, view velocity, and recency. Videos are preferred over photos where otherwise eligible.

## Product and media checks

- Affiliate URLs are constructed from the account's `DAYAN_STORE_HOST` secret and an explicitly extracted product route/code (`fastcart` or `lead`).
- The destination bot and administrator posting permission are checked before every publishing run.
- Product pages must load and provide product-specific title and price information.
- Media prices are checked against the live product page. Unverifiable or mismatched media is rejected.
- Explicitly out-of-stock products are rejected.
- When the page does not provide an explicit stock signal, publishing is allowed only if the page loaded successfully and a product title and live price were recognized. The caption then tells viewers to confirm current price and availability at checkout; the post does not claim stock is confirmed.
- Source posts and product codes already published are recorded in `scripts/dayan_test_publisher/state.json` to prevent repeats.
- Temporary Telegram CDN media links are refreshed near publication and are not written to durable public snapshots.

## Required GitHub Actions secrets

- `TELEGRAM_BOT_TOKEN`
- `DAYAN_STORE_HOST`

Neither secret is stored in this repository. The public workflow file only references the secret names.

## Operations

Workflow file: `.github/workflows/dayan-auto-publish.yml`

The workflow can also be started manually from the GitHub Actions interface. The publisher safely skips a run when the three-hour cooldown has not elapsed or no candidate passes the product and media checks.
