# Dayan — Rubino publishing

## Status

Rubino is a profile-based publishing destination, separate from a Rubika Bot API channel. The available upload flow is described by community-maintained Rubino clients and libraries; it is not a documented public Rubika bot endpoint and is not covered by the normal Rubika channel bot token. The integration is therefore opt-in and disabled by default.

The adapter uses the profile session stored as `RUBINO_AUTH`. The destination can be selected with `RUBINO_USERNAME` (defaulted to `OfferChin` in the workflows); Dayan resolves that exact username against the authenticated account's own `getProfileList` response and then uses the returned internal profile ID. An explicit `RUBINO_PROFILE_ID` secret remains supported as an override. The adapter requests an upload slot, uploads the MP4 in bounded binary chunks, then publishes a Video post on the selected profile. It does not use `RUBIKA_BOT_TOKEN` as a Rubino session.

## Where the required value comes from

- `RUBINO_AUTH` is the `auth` credential from an authenticated **Rubika user/Messenger session**. It is not a separate Rubino web cookie and is not your phone number, password, SMS code, Rubika bot token, or public username. MAXRubika documents `Rubino(client=messenger)`; its Rubino client's `auth` property reads the `auth` value from the supplied Messenger client.
- You do not need to obtain `RUBINO_PROFILE_ID` manually. By default, Dayan requests the authenticated account's own profile list and resolves the exact `RUBINO_USERNAME=OfferChin` entry. If the owner explicitly sets `RUBINO_PROFILE_ID`, it overrides username resolution.

There is no verified official in-app export or public developer-console workflow for obtaining `RUBINO_AUTH`. If you already have a local authenticated Rubika user-session file made by a compatible Messenger client, that client's `auth` property can expose the credential locally; copy only that value into the GitHub Secret. Never print the full `get_me()` result because it includes sensitive account data. The current integration relies on private/mobile-app APIs described by community-maintained clients, so compatibility is not guaranteed. Do not enter your Rubika phone number, password, SMS code, or session data into third-party “token extractor” sites or unknown apps.

A local HTTPS debugging proxy may also fail: an independent security assessment of Rubika Android v3.7.5 (October 2024) reported SSL certificate pinning that initially blocked interception by an ordinary proxy. This finding may not describe every current app version, but it means generic proxy instructions are not reliable. Do not install modified Rubika APKs, disable app protections, root the phone, or use unknown Frida scripts just to obtain this value. If you do not already have a trusted way to inspect your own session, leave Rubino disabled and ask Rubika support whether they provide a supported publishing/API credential.

## Required configuration

Add these only to the Dayan repository `Mehran0960/Dayan`:

- GitHub Secret `RUBINO_AUTH`: a current session/auth value for the Rubino account. Never place it in source control or chat.
- Repository variable `RUBINO_USERNAME`: set to `OfferChin`. The workflow defaults to this value if the variable is absent.
- Optional GitHub Secret `RUBINO_PROFILE_ID`: an explicit internal profile ID override. Normally it is not needed; the workflow resolves the ID from the authenticated account's own profile list.
- Repository variable `RUBINO_ENABLE_PUBLISHING`: keep it `false` until the read-only check succeeds and the owner approves a controlled test; change it to `true` only when ready.
- Optional repository variable `RUBINO_API_BASE`: defaults to `https://rubino1.iranlms.ir/`; only HTTPS Rubino API hosts under `rubino1..20.iranlms.ir` are accepted.

## Safe activation sequence

1. Obtain only the Rubino auth value through a trusted method for your own signed-in account. Do not send it in this conversation.
2. Save it as GitHub Secret `RUBINO_AUTH` in `Mehran0960/Dayan`. The workflow already defaults to `RUBINO_USERNAME=OfferChin`.
3. Run **Dayan Rubino Read-only Profile Verification** from GitHub Actions. It calls the profile-list endpoint, resolves OfferChin, then calls the read-only profile-information endpoint. It does not publish.
4. Confirm the result corresponds to the intended OfferChin profile.
5. Keep publishing disabled until a separate one-off test has been approved.

## Reliability and limitations

- The session API is private/mobile-app infrastructure and may change without notice. It can expire or be invalidated by account security checks.
- CAPTCHA, verification challenges, rate limits, and account restrictions are not bypassed. Refresh the session through the official app when needed.
- The upload request may leave an orphaned unpublished file. A network failure after `addPost` starts is recorded as `upload_result_unknown` and is not automatically resent, to prevent duplicate public posts.
- A successful GitHub Actions run is not proof of public visibility. The ledger requires a provider receipt; a manual profile check remains necessary after the first controlled test.

- **API-version compatibility is not yet verified:** the current adapter sends `api_version: "0"` using an older community-described flow. Newer MAXRubika Rubino documentation states that its current client rejects API version 0 and uses version 1. That is not definitive proof of what the Rubino server accepts, but it is a concrete compatibility warning. Do not enable this destination until a read-only request against the actual account is verified and the adapter is updated to a current supported flow if necessary.

- This is not an official Rubika-supported API contract. Do not rely on it as a critical channel until it has been tested against the actual account and current Rubino app version.

## Credential acquisition warning

A normal browser cookie export is not known to be equivalent to the API's `auth` value. The private API clients examined send an `auth` value as an API field/header; do not paste an arbitrary exported cookie into `RUBINO_AUTH`. Kiwi Browser is unmaintained, and installing an unknown cookie-export extension creates a direct risk of session theft. MAXRubika documents that a Rubino client can reuse a logged-in Messenger client and obtain `auth` from it, but MAXRubika is an unofficial third-party library. Its session storage code includes a hard-coded database encryption key when no user password is supplied; we do not recommend entering account credentials or one-time codes into it without an independent security audit. No account login, code request, or publishing attempt is performed by Dayan's read-only workflow.
