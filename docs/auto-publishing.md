# Dayan automatic publishing

## Production flow and test-only flow

- The regular publisher prepares one short, sends an internal QA copy to `@testeentesharedayan`, and then attempts each configured public destination independently.
- The QA channel is not a production destination. A successful QA post does not mean Telegram OfferChin, Bale, Rubika, Aparat, Filo, YouTube, Eitaa, or Rubino received the post.
- The independent `Dayan One-time Test Video Publish` workflow is explicitly test-only. It publishes only to `@testeentesharedayan` and writes to `test_sent_source_ids`, `test_sent_product_codes`, and `test_publications`. It must not consume the production source/product history.
- Public destination results are saved separately in `external_delivery_ledger`. `uploaded`, `submitted_pending_approval`, `retry`, `pending_credentials`, and `upload_result_unknown` are distinct states and must not be collapsed into a single "published" status.

## Cadence and content deduplication

- The regular publisher targets approximately 47 minutes between successful publications. The next cycle is awakened early by the measured duration of the previous successful cycle, so rendering and upload time are included in that 47-minute target rather than added on top.
- Each cycle may inspect up to 96 current-price candidates and 72 exact-product SMS candidates within the 40-minute job limit. A failed live-price lookup temporarily defers all source variants for that product for 90 minutes; an SMS/banner failure is recorded per product and the publisher continues to the next product. Only fresh SMS instructions verified for that exact product ID may be reused.
- Under normal conditions, the same source Telegram post is not replayed within 90 days and the same product code is suppressed for at least 7 days, even when a different source video is available.
- **Archive-exhaustion fallback protects publishing continuity:** never-published sources and product groups outside the 7-day product cooldown are preferred first. Archive recovery relaxes only the 90-day source-post replay cooldown; it does not relax the product-group cooldown while any other product group is eligible. Only when no other eligible product group remains does the emergency override select one product group—the one with the oldest last-publication time—and keep all alternate videos for that same product together. It does not release several recently published product groups at once.
- On an intentional replay, the visual-fingerprint comparison ignores only that exact source post's own prior fingerprint. A fingerprint match against a different source post remains a hard duplicate rejection.
- Product-page/title/price checks, source-to-product alignment, in-stock/usable-stock checks, and minimum media duration still gate every fallback post. Earlier price or product-alignment rejections are rechecked against current data at the start of a new archive pass, at most once per 24 hours; failures found in that pass remain suppressed while later batches are scanned. The per-run price-check limit is preserved, so the next scheduled run continues with the next unreviewed candidates rather than repeating the same failed batch. Short-video rejections and unresolved destination/SMS-order holds remain quarantined. Cross-post visual duplicates remain blocked even in archive mode.
- Production videos are fingerprinted using SHA-256 plus perceptual hashes of five normalized video frames. Up to 2,000 production fingerprints are retained in private publication state. Test-only sample posts are not added to this production fingerprint history.
- When frame fingerprint extraction is unavailable, the publisher logs the condition and falls back to source-ID and product-code controls. A decoder error must not stop all destination publishing.

## Recovery and reporting

- Each configured public destination is attempted independently. Missing credentials or a provider failure for one destination must not suppress healthy sibling destinations.
- Safe delivery recovery retries only the destination with a persisted retry claim. Ambiguous post-submit outcomes remain quarantined for verification rather than being blindly resent.
- The canonical state is `scripts/dayan_test_publisher/state.json`. Do not infer public delivery from the test-channel message alone.



## Platform-specific delivery mechanisms

The Dayan video adapters follow the proven platform-specific delivery patterns previously used in OfferChin. They run in Dayan's own publishing pipeline and use Dayan's own configured credentials; the old OfferChin publishing workflows remain disabled.

- **Filo:** authenticated browser upload with Playwright, including cover selection, publication-form checks, and post-submit status inspection.
- **Aparat:** authenticated web session using the account cookie, a provider-issued upload server and upload token, chunked media transfer, then read-only account/public-visibility verification.
- **Rubika:** Bot API v3 flow: resolve the channel, request a video upload URL, upload the media, then publish the returned file ID with `sendFile`.

Each destination has its own credential gate, error boundary, persisted delivery status and recovery logic. Network-bound uploads run concurrently; one provider's failure does not block the others. Retries are limited to failures known to have occurred before publication. When the final publish request may have succeeded but its receipt was lost, the result stays unknown pending verification rather than risking a duplicate.

These adapters connect directly using their existing provider-specific mechanisms. No proxy endpoint or proxy secret is required by this design.
