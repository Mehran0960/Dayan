# Dayan Cloudflare Publisher Watchdog

A small Cloudflare Worker provides a second, independent scheduler for the Dayan
publisher. It polls the persisted publication clock every minute and uses
GitHub Actions only when the cadence is due and no recent publisher run exists.
The current publisher target is a fixed 47-minute interval between successful public posts. The Worker polls every minute to minimize dispatch delay.

## Why this exists

GitHub scheduled events can be delayed or dropped during periods of high load.
The existing GitHub watchdog remains enabled; this Worker is an additional
scheduler, not a replacement for the publisher or its existing concurrency lock.

## Schedule and behavior

- Cron: `* * * * *` (Cloudflare evaluates Cron Triggers in UTC).
- Reads the public Dayan `state.json` publication clock.
- Honors the 47-minute success-to-success target and subtracts the previous successful cycle's measured processing time before dispatch.
- Checks the publisher workflow's recent runs before dispatching.
- Requests cancellation of a genuinely stuck `in_progress` publisher after 45 minutes (the publisher job timeout is 40 minutes); queued and younger active jobs are left untouched.
- Dispatches `dayan-auto-publish.yml` with `watchdog_dispatch=true` only when due.
- Never uploads media itself and never bypasses destination credential or approval checks.
- If the GitHub token is missing or GitHub is unavailable, it logs a sanitized reason and exits.

## Required secret

Bind a Cloudflare Worker secret named `DAYAN_GITHUB_TOKEN`.

Use a GitHub fine-grained personal access token restricted to repository
`Mehran0960/Dayan` with **Actions: Read and write** permission. The token is used
only to list workflow runs and call `workflow_dispatch`; the publication clock
is read from the public repository. Do not put this token in the Git repository
or send it in chat.

In Cloudflare Dashboard: **Workers & Pages → dayan-publish-watchdog → Settings →
Variables and Secrets → Add → Secret**. Set the name to `DAYAN_GITHUB_TOKEN`,
paste the token there, and save.

Until the secret is added, the scheduled Worker deliberately does not dispatch.

## Deployment

Worker name: `dayan-publish-watchdog`

Cron Trigger: `* * * * *`

The Worker is deployed separately from the OfferChin Workers. It does not alter
`affilio-minute-dispatcher` or any other OfferChin resource.

## Validation

Run:

```bash
node --test cloudflare/dayan-publish-watchdog/worker.test.mjs
```
