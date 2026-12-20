# Dayan — Rubino publishing

## Status

Rubino is a profile-based publishing destination, separate from a Rubika Bot API channel. The available upload flow is described by community-maintained Rubino clients and libraries; it is not a documented public Rubika bot endpoint and is not covered by the normal Rubika channel bot token. The integration is therefore opt-in and disabled by default.

The adapter uses the profile session stored as `RUBINO_AUTH` and the target profile identifier stored as `RUBINO_PROFILE_ID`. It requests an upload slot, uploads the MP4 in bounded binary chunks, then publishes a Video post on the selected profile. It does not use `RUBIKA_BOT_TOKEN` as a Rubino session.

## Required configuration

Add these only to the Dayan repository `Mehran0960/Dayan`:

- GitHub Secret `RUBINO_AUTH`: a current session/auth value for the Rubino account. Never place it in source control or chat.
- GitHub Secret `RUBINO_PROFILE_ID`: the exact profile identifier that should publish the videos.
- Repository variable `RUBINO_ENABLE_PUBLISHING`: keep it `false` until the read-only check succeeds and the owner approves a controlled test; change it to `true` only when ready.
- Optional repository variable `RUBINO_API_BASE`: defaults to `https://rubino1.iranlms.ir/`; only HTTPS Rubino API hosts under `rubino1..20.iranlms.ir` are accepted.

## Safe activation sequence

1. Obtain the Rubino session and profile ID from the account’s own signed-in session. Do not send either value in this conversation.
2. Save them as GitHub Secrets in `Mehran0960/Dayan`.
3. Run **Dayan Rubino Read-only Profile Verification** from GitHub Actions. It calls only the profile-information endpoint and does not publish.
4. Review the workflow result and confirm that the verified profile is the intended Dayan profile.
5. Keep publishing disabled until a separate one-off test has been approved. The regular publisher will not call Rubino while the repository variable is false or either credential is missing.

## Reliability and limitations

- The session API is private/mobile-app infrastructure and may change without notice. It can expire or be invalidated by account security checks.
- CAPTCHA, verification challenges, rate limits, and account restrictions are not bypassed. Refresh the session through the official app when needed.
- The upload request may leave an orphaned unpublished file. A network failure after `addPost` starts is recorded as `upload_result_unknown` and is not automatically resent, to prevent duplicate public posts.
- A successful GitHub Actions run is not proof of public visibility. The ledger requires a provider receipt; a manual profile check remains necessary after the first controlled test.
- This is not an official Rubika-supported API contract. Do not rely on it as a critical channel until it has been tested against the actual account and current Rubino app version.
