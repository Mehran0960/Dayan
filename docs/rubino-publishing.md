# Dayan — Rubino publishing

## Status

Rubino is a profile-based publishing destination, separate from a Rubika Bot API channel. The available upload flow is described by community-maintained Rubino clients and libraries; it is not a documented public Rubika bot endpoint and is not covered by the normal Rubika channel bot token. The integration is therefore opt-in and disabled by default.

The destination is selected with `RUBINO_USERNAME` (defaulted to `OfferChin` in the workflows). The read-only verifier uses MAXRubika's encrypted Rubino API v1, resolves that username using the authenticated account, and checks that the returned internal profile ID belongs to the account's own profile list. It retries only transient failures across at most eight spread-out hosts from MAXRubika's `rubinog2c*.iranlms.ir` host pool. It does not send the retired API-v0 request format. An explicit `RUBINO_PROFILE_ID` secret remains supported as an override. The publishing adapter still uses the older v0 upload path and is not approved for activation yet. Neither path uses `RUBIKA_BOT_TOKEN` as a Rubino session.

## Where the required value comes from

- `RUBINO_AUTH` is the authenticated user-session `auth` credential returned by Rubika's `signIn` flow. It is not a Rubino browser cookie, phone number, password, SMS code, bot token, or username.
- The one-time local helper uses the sign-in flow without saving a persistent session file and checks the Rubino API v1 before displaying the credential. The SMS code is entered locally on the owner's device and must never be sent in chat.
- You do not need to obtain `RUBINO_PROFILE_ID` manually. Dayan resolves the exact `RUBINO_USERNAME=OfferChin` profile and checks that it is owned by the authenticated account. An explicit `RUBINO_PROFILE_ID` remains an override, but is cross-checked against the username.

There is no verified official in-app export or public developer-console workflow for obtaining `RUBINO_AUTH`. The prepared local helper obtains it from the `signIn` response and does not call the library helper that writes a persistent session database or registers a device. The protocol is still undocumented/private and the helper uses a community-maintained library; this is a convenience path, not an official Rubika credential export.

A local HTTPS debugging proxy may also fail: an independent security assessment of Rubika Android v3.7.5 (October 2024) reported SSL certificate pinning that initially blocked interception by an ordinary proxy. This finding may not describe every current app version, but it means generic proxy instructions are not reliable. Do not install modified Rubika APKs, disable app protections, root the phone, or use unknown Frida scripts just to obtain this value. If you do not already have a trusted way to inspect your own session, leave Rubino disabled and ask Rubika support whether they provide a supported publishing/API credential.

## Required configuration

Add these only to the Dayan repository `Mehran0960/Dayan`:

- GitHub Secret `RUBINO_AUTH`: a current session/auth value for the Rubino account. Never place it in source control or chat.
- Repository variable `RUBINO_USERNAME`: set to `OfferChin`. The workflow defaults to this value if the variable is absent.
- Optional GitHub Secret `RUBINO_PROFILE_ID`: an explicit internal profile ID override. Normally it is not needed; the workflow resolves the ID from the authenticated account's own profile list.
- Repository variable `RUBINO_ENABLE_PUBLISHING`: keep it `false` until the read-only check succeeds and the owner approves a controlled test; change it to `true` only when ready.
- `RUBINO_API_BASE` is not needed by the read-only verifier. It remains an internal setting for the disabled legacy v0 uploader only; do not use `rubino1..20.iranlms.ir` or API v0 for profile verification.

## Safe activation sequence

1. Obtain only the Rubino auth value through a trusted method for your own signed-in account. Do not send it in this conversation.
2. Save it as GitHub Secret `RUBINO_AUTH` in `Mehran0960/Dayan`. The workflow already defaults to `RUBINO_USERNAME=OfferChin`.
3. Run **Dayan Rubino Read-only Profile Verification** from GitHub Actions. It uses encrypted API v1, checks a bounded set of the hostnames supplied by the pinned MAXRubika version, resolves OfferChin, and confirms that the profile belongs to the signed-in account. It does not publish.
4. Confirm the result corresponds to the intended OfferChin profile.
5. Keep publishing disabled until a separate one-off test has been approved.

## Reliability and limitations

- The session API is private/mobile-app infrastructure and may change without notice. It can expire or be invalidated by account security checks.
- MAXRubika's current Rubino client documents API v1 as the usable version; the verifier therefore does not fall back to API v0 after a server error. `RUBINO_API_BASE` is not used by the verifier.
- CAPTCHA, verification challenges, rate limits, and account restrictions are not bypassed. Refresh the session through the official app when needed.
- The upload request may leave an orphaned unpublished file. A network failure after `addPost` starts is recorded as `upload_result_unknown` and is not automatically resent, to prevent duplicate public posts.
- A successful GitHub Actions run is not proof of public visibility. The ledger requires a provider receipt; a manual profile check remains necessary after the first controlled test.

- **Publishing is still blocked:** the read-only verifier has been migrated to API v1, but the video-upload adapter still uses the older `api_version: "0"` flow. Do not set `RUBINO_ENABLE_PUBLISHING=true` until the uploader itself is migrated to v1, CI passes, and one controlled test is approved.

- This is not an official Rubika-supported API contract. Do not rely on it as a critical channel until it has been tested against the actual account and current Rubino app version.

## Credential acquisition warning

A normal browser cookie export is not known to be equivalent to the API's `auth` value. The private API clients examined send an `auth` value as an API field/header; do not paste an arbitrary exported cookie into `RUBINO_AUTH`. Kiwi Browser is unmaintained, and installing an unknown cookie-export extension creates a direct risk of session theft. The local helper is pinned to a reviewed MAXRubika source commit. It uses TLS verification and does not save a session file, but the library remains an unofficial third-party client; no independent security audit or official Rubika support is implied. No account login or code request is performed by the Dayan GitHub Actions read-only workflow.
