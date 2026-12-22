# Dayan automatic publishing

## Production flow and test-only flow

- The regular publisher prepares one short, sends an internal QA copy to `@testeentesharedayan`, and then attempts each configured public destination independently.
- The QA channel is not a production destination. A successful QA post does not mean Telegram OfferChin, Bale, Rubika, Aparat, Filo, YouTube, Eitaa, or Rubino received the post.
- The independent `Dayan One-time Test Video Publish` workflow is explicitly test-only. It publishes only to `@testeentesharedayan` and writes to `test_sent_source_ids`, `test_sent_product_codes`, and `test_publications`. It must not consume the production source/product history.
- Public destination results are saved separately in `external_delivery_ledger`. `uploaded`, `submitted_pending_approval`, `retry`, `pending_credentials`, and `upload_result_unknown` are distinct states and must not be collapsed into a single "published" status.

## Cadence and content deduplication

- The regular publisher targets one publication cycle every 27 minutes, with a shared persisted cadence lock.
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


## Filtered-platform egress

Filo and Aparat use the same independent destination fan-out as the other providers.
A network route can be selected per destination without changing the route used by
the rest of the publisher:

- `DAYAN_FILO_PROXY_URL`: optional HTTP(S), SOCKS4, or SOCKS5 proxy URL for Filo.
- `DAYAN_APARAT_PROXY_URL`: optional HTTP(S) proxy URL for Aparat's authenticated
  site requests and its separate media-upload connection.
- `DAYAN_FILTERED_EGRESS_PROXY_URL`: optional shared fallback used when a
  destination-specific secret is absent. A destination-specific value wins.
  Because Aparat accepts HTTP(S) proxies only, this shared fallback must be HTTP(S)
  when used by both providers; use separate destination-specific secrets when Filo
  needs SOCKS4/SOCKS5.

These values must be stored as encrypted GitHub Actions repository Secrets; never
commit proxy URLs or credentials to source code. With no proxy secret configured,
both adapters retain their current direct-network behavior. A proxy setting does
not prove account authentication or successful publication: Filo must still accept
the login and submit request, and Aparat must still pass account/public-visibility
verification. Ambiguous submissions are not uploaded again automatically.
