# Aparat Shorts: private API discovery and publication verification

Status: experimental branch only. No recurring schedule is enabled and no Shorts upload or post creation has been performed.

## Confirmed public read endpoints

- Public Shorts feed:
  \`GET https://shorts.aparat.com/api/v1/feed?from=1&count=12&bypass_cache=true\`
- Public channel Shorts list:
  \`GET https://shorts.aparat.com/api/v1/profile/{numeric_channel_id}/posts?from=1&count=20\`
- Public channel identity:
  \`GET https://www.aparat.com/api/fa/v1/user/user/information/username/{username}\`

The read-only implementation is \`src/dayan_engine/destinations/aparat_shorts.py\`. It validates the returned channel username, uses normal TLS verification and bounded timeouts, sends no account cookies, and compares public post IDs between snapshots. A newly observed post is not automatically considered the exact uploaded asset.

## Official Android APK reverse-engineering findings

Static inspection of the official Aparat Android APK identified the Shorts app's private service interface. These are undocumented, app-internal endpoints, not a supported public developer API. Paths may change with app updates.

| Method | Path | Purpose inferred from APK |
|---|---|---|
| GET | \`/api/v1/upload/criteria-and-permission\` | Read upload eligibility, permissions and general conversion configuration |
| POST | \`/api/v1/upload/convert-command\` | Request server-generated FFmpeg parameters from an ffprobe result |
| POST | \`/api/v1/upload/cover\` | Upload a Shorts cover image |
| POST | \`/api/v1/posts\` | Create the Shorts post |

The \`POST /api/v1/posts\` Retrofit model serializes these fields:
- \`comment_policy\`
- \`is_product\`
- \`description\`
- \`media_ids\`
- \`cover_id\`

The app's upload state stores a server file ID, converted media URI, cover ID and post details. The create-post request uses the server file ID as a string in \`media_ids\`, and the separately uploaded cover ID as \`cover_id\`.

The inspected upload pipeline also has a TUS-based chunk uploader, followed by a finish/finalization worker. The server file ID is created/obtained during that pipeline. Do not assume that the current Dayan regular-video uploader's final video hash is interchangeable with this Shorts \`media_ids\` identifier.

## Test account baseline

Live public lookup on 2026-12-25:
- Channel: \`OfferChin\`
- Numeric channel ID: \`15171115\`
- Shorts profile endpoint response: \`status=ok\`, \`posts=[]\`, \`count=0\`.

## Safety and verification boundary

The current branch only reads public profile data. The next private probe is restricted to the authenticated \`GET /upload/criteria-and-permission\` request, with no token or cookie printed and no POST requests. It must report only safe eligibility/configuration fields.

No upload, cover creation or \`POST /api/v1/posts\` call is allowed until:
1. the permission response confirms the account can upload;
2. the exact media conversion and TUS upload/finalization contract is understood;
3. the target account is checked against the explicitly configured destination identity;
4. a one-time sample is selected and its expected caption, cover and source asset are fixed.

A successful ordinary Aparat video upload is not evidence of Shorts publication. Success requires a new entry in the target channel's public Shorts profile, plus a match to the intended Dayan sample. No schedule or automatic retries until that is proven.

## Current implementation and tests

\`\`\`bash
PYTHONPATH=src pytest -q tests/test_aparat_shorts.py
PYTHONPATH=src python scripts/inspect_aparat_shorts.py --username OfferChin
\`\`\`
