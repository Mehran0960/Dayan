# Dayan — Rubino publishing

## Status

Rubino is a profile-based publishing destination, separate from a Rubika Bot API channel. The available upload flow is described by community-maintained Rubino clients and libraries; it is not a documented public Rubika bot endpoint and is not covered by the normal Rubika channel bot token. The integration is therefore opt-in and disabled by default.

The adapter uses the profile session stored as `RUBINO_AUTH`. The destination can be selected with `RUBINO_USERNAME` (defaulted to `OfferChin` in the workflows); Dayan resolves that exact username against the authenticated account's own `getProfileList` response and then uses the returned internal profile ID. An explicit `RUBINO_PROFILE_ID` secret remains supported as an override. The adapter requests an upload slot, uploads the MP4 in bounded binary chunks, then publishes a Video post on the selected profile. It does not use `RUBIKA_BOT_TOKEN` as a Rubino session.

## Where the two values come from

These are not values shown together in the normal Rubino profile settings:

- `RUBINO_AUTH` is the current authenticated session value used in the top-level `auth` field of Rubino mobile-API requests. It is not your phone number, password, SMS code, Rubika bot token, or public username.
- `RUBINO_PROFILE_ID` is the internal ID of the exact profile/page that should publish. It is the `profile_id` associated with that profile in an authenticated profile-list/profile-info API response. A public `@username` or profile URL is not a safe substitute unless the API itself explicitly returns it as the `profile_id`.

There is no verified official in-app export or public developer-console workflow for obtaining `RUBINO_AUTH`. The current integration relies on a private mobile-app API described by community-maintained clients, so we cannot guarantee a stable self-service extraction method. Do not enter your Rubika phone number, password, SMS code, or session data into third-party “token extractor” sites or unknown apps.

A local HTTPS debugging proxy may also fail: an independent security assessment of Rubika Android v3.7.5 (October 2024) reported SSL certificate pinning that initially blocked interception by an ordinary proxy. This finding may not describe every current app version, but it means generic proxy instructions are not reliable. Do not install modified Rubika APKs, disable app protections, root the phone, or use unknown Frida scripts just to obtain this value. If you do not already have a trusted way to inspect your own session, leave Rubino disabled and ask Rubika support whether they provide a supported publishing/API credential.

## Required configuration

Add these only to the Dayan repository `Mehran0960/Dayan`:

- GitHub Secret `RUBINO_AUTH`: a current session/auth value for the Rubino account. Never place it in source control or chat.
- Repository variable `RUBINO_USERNAME`: set to `OfferChin`. The workflow defaults to this value if the variable is absent.
- Optional GitHub Secret `RUBINO_PROFILE_ID`: an explicit internal profile ID override. Normally it is not needed; the workflow resolves the ID from the authenticated account's own profile list.
- Repository variable `RUBINO_ENABLE_PUBLISHING`: keep it `false` until the read-only check succeeds and the owner approves a controlled test; change it to `true` only when ready.
- Optional repository variable `RUBINO_API_BASE`: defaults to `https://rubino1.iranlms.ir/`; only HTTPS Rubino API hosts under `rubino1..20.iranlms.ir` are accepted.

## Safe activation sequence

1. Obtain the Rubino session and exact profile ID through a trusted method for your own signed-in account. Do not send either value in this conversation.
2. Save them as GitHub Secrets in `Mehran0960/Dayan`.
3. Run **Dayan Rubino Read-only Profile Verification** from GitHub Actions. It calls only the profile-information endpoint and does not publish.
4. Confirm from the workflow result and your Rubino account that the intended profile was verified.
5. Keep publishing disabled until a separate one-off test has been approved. The regular publisher will not call Rubino while the repository variable is false or either credential is missing.

## Reliability and limitations

- The session API is private/mobile-app infrastructure and may change without notice. It can expire or be invalidated by account security checks.
- CAPTCHA, verification challenges, rate limits, and account restrictions are not bypassed. Refresh the session through the official app when needed.
- The upload request may leave an orphaned unpublished file. A network failure after `addPost` starts is recorded as `upload_result_unknown` and is not automatically resent, to prevent duplicate public posts.
- A successful GitHub Actions run is not proof of public visibility. The ledger requires a provider receipt; a manual profile check remains necessary after the first controlled test.
- This is not an official Rubika-supported API contract. Do not rely on it as a critical channel until it has been tested against the actual account and current Rubino app version.

## Credential acquisition warning

A normal browser cookie export is not known to be equivalent to the API's `auth` value. The private API clients examined send an `auth` value as an API field/header; do not paste an arbitrary exported cookie into `RUBINO_AUTH`. Kiwi Browser is unmaintained, and installing an unknown cookie-export extension creates a direct risk of session theft. A community library (MAXRubika) documents a local phone/SMS login flow, but it is unofficial and has no warranty; its session storage code uses a hard-coded derived encryption key when no user password is supplied. We do not recommend entering account credentials or one-time codes into that library until it has been independently audited. No account login, code request, or publishing attempt is performed by Dayan's read-only workflow.
