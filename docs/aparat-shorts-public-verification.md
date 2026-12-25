# Aparat Shorts: read-only discovery and publication verification

Status: experimental branch only. No recurring schedule is enabled and no upload is performed by this module.

## What has been confirmed

- The public Shorts feed is served from \`https://shorts.aparat.com/api/v1/feed\`.
- A public channel's Shorts can be enumerated using:
  \`https://shorts.aparat.com/api/v1/profile/{numeric_channel_id}/posts?from=1&count=20\`.
- The numeric channel ID can be resolved from:
  \`https://www.aparat.com/api/fa/v1/user/user/information/username/{username}\`.
- The public web Shorts app identifies its PWA as “only for watching”; the visible upload control points to the general web route \`/reactupload\`.
- The existing Dayan \`aparat.py\` adapter uses Aparat's undocumented *regular video* web-upload flow. It does not contain a demonstrated Shorts-specific creation call.

## Read-only baseline for the temporary test account

Live public lookup on 2026-12-25:
- Channel: \`OfferChin\`
- Numeric channel ID: \`15171115\`
- Shorts profile endpoint response: \`status=ok\`, \`posts=[]\`, \`count=0\`.

This is only a Shorts-feed baseline. It does not tell us whether the channel has ordinary uploaded videos; its ordinary video library is separate.

## Safety and verification boundary

\`src/dayan_engine/destinations/aparat_shorts.py\` is read-only. It:
- resolves a public channel identity and checks the returned username matches the requested username;
- reads only the public Shorts listing;
- uses normal TLS verification and bounded timeouts;
- does not send login cookies, passwords, tokens or other credentials;
- provides a before/after post-ID diff.

A newly observed Shorts post is not automatically considered the exact uploaded asset. A later one-time publication test must also match the new post to the intended Dayan sample using a strong content fingerprint (at minimum duration plus matching caption or a visual/content check). The diff deliberately returns \`exact_upload_verified=false\`.

## What remains unproven

No community code or public client bundle inspected so far exposes a Shorts-specific *creation/upload* endpoint. The discovered Grayjay integration reads Shorts feeds, profiles, media and comments; it does not publish. The separate web Shorts PWA is explicitly read-only.

Therefore, do not treat a successful ordinary Aparat video upload as a successful Shorts publication. Before any one-time public test, identify a safe creation mechanism or prove that the regular web uploader creates a Shorts entry. Any test must be manually triggered, target-identity gated to the explicitly selected account, and limited to one sample. No schedule or automatic retries are permitted until a Shorts entry is independently verified.

## Test commands

\`\`\`bash
PYTHONPATH=src pytest -q tests/test_aparat_shorts.py
PYTHONPATH=src python scripts/inspect_aparat_shorts.py --username OfferChin
\`\`\`
