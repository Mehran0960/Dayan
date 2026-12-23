# Dayan — Rubino publishing

## Current status

- The authenticated Rubino session is stored as the repository secret `RUBINO_AUTH`.
- The local sign-in and device-registration flow completed successfully for the owner's account.
- The read-only GitHub Actions verification succeeded on 2026-12-21: `DAYAN_RUBINO_PROFILE_VERIFIED read_only=true`, profile `OfferChin`, API v1 host `rubinog2c0.iranlms.ir`.
- The publisher has been migrated to MAXRubika's encrypted Rubino API v1. Automated Rubino publishing remains **disabled in the normal publisher** until a one-time public test is confirmed visible on the profile.
- The latest three controlled upload attempts reached the authenticated API but timed out while sending the first media chunk to the SCS upload hosts. A read-only probe from both GitHub Actions and a separate Cloudflare Worker confirmed that the currently observed media hosts were unreachable, while the API hosts answered.
- A fail-closed recovery gate checks the upload route from GitHub and an independent Cloudflare Worker every 15 minutes. If all known hosts time out, it rotates through the 85 published API endpoints, requests only a one-byte signed upload session, and sends a HEAD request to the returned media endpoint—never media bytes. It resumes only the single owner-approved test item when a signed upload route answers.

Rubino is a profile-based publishing destination, separate from a Rubika Bot API channel. This integration uses an unofficial, community-maintained client and private/mobile-app infrastructure; it is not an official public developer API.

## Required configuration

Configure these in the repository `Mehran0960/Dayan`:

- GitHub Secret `RUBINO_AUTH`: the current 32-character authenticated session value. Never put it in source control, workflow logs, or chat.
- Repository variable `RUBINO_USERNAME`: `OfferChin`. The workflow defaults to this value if the variable is absent.
- Optional GitHub Secret `RUBINO_PROFILE_ID`: internal profile ID override. Normally unnecessary; the uploader resolves `OfferChin` and verifies that it belongs to the authenticated account.
- Repository variable `RUBINO_ENABLE_PUBLISHING`: keep `false` until the one-time test workflow has published a real video and that post has been checked on the profile. Set it to `true` only after that check.

`RUBINO_API_BASE` is retired and must not be configured. API v0 and the former `rubino1..20.iranlms.ir` endpoint path are no longer used.

## Normal continuous publishing

The normal Dayan publisher polls on a five-minute GitHub Actions schedule and uses its shared publication state to target approximately 47 minutes between successful publications, compensating for the previous cycle's measured processing time. All enabled external destinations receive the same approved vertical Short concurrently; an unavailable Rubino destination does not block Aparat, Filo, YouTube, Telegram, Bale, Rubika, or Eitaa.

When `RUBINO_ENABLE_PUBLISHING=true`, Rubino participates in that normal cycle automatically. No separate Rubino timer or VPS is required. The source video and product checks, title/caption generation, SMS overlay, and shared duplicate-prevention logic remain controlled by the existing Dayan pipeline.

The independent delivery-recovery workflow also polls every 15 minutes. It checks the known media-upload hosts from both the GitHub runner and the read-only Cloudflare probe Worker. If neither path can reach them, it rotates through all 85 MAXRubika API-v1 endpoints (four API hosts per check), requests a signed one-byte upload session from each, and probes the returned `scs*.iranlms.ir` URL with HEAD. This creates no public post and sends no file content. The recovery gate is fail-closed: it will not start a Rubino upload until one media path answers. Only transient pre-submission transport errors and retryable HTTP responses can be retried; invalid/permission responses stop, and any uncertain result after `addPost` is quarantined. During the current one-time acceptance test, recovery is scoped to product key `20967:41442`; historic credential-skipped rows and superseded test attempts are not replayed.

## API v1 upload flow and safety boundaries

The Rubino adapter:

1. Verifies the configured account and confirms that the resolved `OfferChin` profile is owned by it.
2. Probes the rendered MP4 with `ffprobe` and extracts a middle-frame JPEG cover with `ffmpeg`.
3. Uses MAXRubika's API v1 `requestSendFile` / `upload_file` flow to upload the video and the two cover assets in 128 KiB parts.
4. Submits the `addPost` request as a vertical `Reels` post.
5. Returns a post receipt when the API provides a post ID. Visibility is deliberately recorded as unknown until the profile itself is checked.

MAXRubika is pinned to commit `f870519dbadbb4b521f4719f02cf3445af96c3d3` in `scripts/dayan_short_pipeline_requirements.txt`. TLS verification stays enabled. The adapter does not use Rubika bot tokens and does not send API v0 requests. For transient network, timeout, SSL, or server failures before public submission, it can restart the unpublished asset-upload sequence on another bounded, supported API host. These retries never repeat `addPost`.

**Duplicate protection:** the final `addPost` request is pinned to one supported API host with one attempt. A timeout, connection loss, or missing post receipt after the request begins is recorded as `upload_result_unknown`; Dayan will not automatically repeat that product. The product code is added to `rubino_unresolved_product_codes` in the shared publication state and excluded from future candidate selection until a human checks the profile and resolves the state. This deliberately favors avoiding duplicate public posts over blind retries.

Failures before `addPost` starts are retried across the bounded host list during the same publication attempt when the error is a transient connection/server failure. Each host attempt obtains fresh upload receipts and starts the unpublished asset transfer again. A failed attempt can leave temporary, unpublished media assets on Rubino; this does not create a public post. Invalid upload receipts or other non-transient errors are not blindly retried. After `addPost` starts, the adapter never switches hosts or resubmits that post.

## Safe activation sequence

1. Confirm the read-only profile verifier succeeds and the upload-route gate reports at least one reachable media host. The gate endpoint is [the Dayan Rubino network probe](https://dayan-rubino-network-probe.m-hoseyni-6966.workers.dev/probe).
2. Run **Dayan Rubino One-time Public Test** from GitHub Actions. It requires the explicit boolean confirmation and the exact confirmation phrase `OfferChin`; it sends one selected, product-checked Dayan Short to Rubino only. The internal Telegram QA copy may also be sent as part of the existing pipeline.
3. Open the `OfferChin` profile and confirm the test post is publicly visible, has the correct video and caption, and is not duplicated.
4. Only then change the repository variable `RUBINO_ENABLE_PUBLISHING` to `true`.
5. The normal 47-minute Dayan publication cycle will then include Rubino automatically.

Do not enable the variable after a failed or ambiguous one-time test. If the test returns `upload_result_unknown`, inspect the profile before resolving the quarantined product code; never simply rerun the same upload.

## Session refresh and troubleshooting

The local helper `scripts/dayan_rubino_reauth.py` performs the full official sign-in sequence exposed by the pinned client, including device registration, then verifies the `OfferChin` profile and saves the new session locally with restrictive file permissions. The SMS code and two-step password are entered locally on the owner's device and must never be sent in chat.

If a session expires or is invalidated, refresh it through the trusted local sign-in flow, replace the GitHub secret `RUBINO_AUTH`, and run the read-only verification workflow again. Do not copy browser cookies into `RUBINO_AUTH`, disable TLS verification, install modified APKs, or use unknown interception tools.

This is not an official Rubika-supported API contract. Provider endpoints and response formats may change without notice. A successful API receipt is not by itself proof of public visibility; the first real post must be checked on the profile before normal continuous publishing is enabled.
