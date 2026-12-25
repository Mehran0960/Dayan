const REPOSITORY = "Mehran0960/Dayan";
const WORKFLOW_FILE = "dayan-auto-publish.yml";
const STATE_URL =
  "https://raw.githubusercontent.com/Mehran0960/Dayan/main/scripts/dayan_test_publisher/state.json";
const GITHUB_API = "https://api.github.com/repos/" + REPOSITORY;
const MIN_INTERVAL_MINUTES = 40;
const MAX_INTERVAL_MINUTES = 40;
const RECENT_RUN_GRACE_MINUTES = 6;
const STALE_RUN_TIMEOUT_MINUTES = 70;
// One legacy run began under the old 40-minute job timeout. Give it a
// 35-minute grace period, while keeping the 70-minute threshold for new runs.
const LEGACY_RUN_STALE_TIMEOUTS = Object.freeze({
  "51731191587": 35
});

function safeLog(message) {
  // Never log tokens, response bodies, or request headers.
  console.log("DAYAN_CLOUDFLARE_WATCHDOG " + message);
}

function parseTimestamp(value) {
  const parsed = Date.parse(String(value || ""));
  return Number.isFinite(parsed) ? parsed : null;
}

function clampInterval(value) {
  const parsed = Number.parseInt(value, 10);
  if (!Number.isFinite(parsed)) return 40;
  return Math.max(MIN_INTERVAL_MINUTES, Math.min(MAX_INTERVAL_MINUTES, parsed));
}

async function readJson(response) {
  const text = await response.text();
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

async function runWatchdog(env, nowMs = Date.now(), fetchImpl = fetch) {
  const token = String(env.DAYAN_GITHUB_TOKEN || "").trim();
  if (!token) {
    safeLog("not_configured reason=missing_DAYAN_GITHUB_TOKEN");
    return;
  }

  let stateResponse;
  try {
    stateResponse = await fetchImpl(STATE_URL + "?_=" + nowMs, {
      method: "GET",
      headers: {
        "Accept": "application/json",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "User-Agent": "DayanCloudflarePublisherWatchdog/1.0"
      }
    });
  } catch (error) {
    safeLog("state_read_failed error_type=" + (error?.name || "Error"));
    return;
  }

  if (!stateResponse.ok) {
    safeLog("state_read_failed http_status=" + stateResponse.status);
    return;
  }

  const state = await readJson(stateResponse);
  if (!state || typeof state !== "object") {
    safeLog("state_read_failed reason=invalid_json");
    return;
  }

  const lastPublishedAt = parseTimestamp(state.last_published_at);
  if (lastPublishedAt === null) {
    safeLog("state_read_failed reason=invalid_last_published_at");
    return;
  }

  const intervalMinutes = clampInterval(state.next_publish_interval_minutes);
  const parsedDuration = Number.parseInt(state.last_publish_duration_seconds, 10);
  const previousDurationSeconds = Number.isFinite(parsedDuration)
    ? Math.max(0, parsedDuration)
    : 0;
  const dispatchLeadSeconds = Math.min(intervalMinutes * 60, previousDurationSeconds);
  const dueAt = lastPublishedAt + intervalMinutes * 60_000 - dispatchLeadSeconds * 1000;

  const headers = {
    "Accept": "application/vnd.github+json",
    "Authorization": "Bearer " + token,
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "DayanCloudflarePublisherWatchdog/1.0"
  };

  let runsResponse;
  try {
    runsResponse = await fetchImpl(
      GITHUB_API + "/actions/workflows/" + WORKFLOW_FILE + "/runs?per_page=20&branch=main",
      { method: "GET", headers }
    );
  } catch (error) {
    safeLog("workflow_check_failed error_type=" + (error?.name || "Error"));
    return;
  }

  if (!runsResponse.ok) {
    safeLog("workflow_check_failed http_status=" + runsResponse.status);
    return;
  }

  const runsPayload = await readJson(runsResponse);
  const runs = Array.isArray(runsPayload?.workflow_runs)
    ? runsPayload.workflow_runs
    : null;
  if (!runs) {
    safeLog("workflow_check_failed reason=invalid_runs_payload");
    return;
  }

  const activeRuns = runs.filter(run =>
    run && (run.status === "queued" || run.status === "in_progress")
  );
  const staleRun = activeRuns
    .filter(run => run.status === "in_progress")
    .map(run => ({
      run,
      startedAt: parseTimestamp(run.run_started_at) ?? parseTimestamp(run.created_at),
      timeoutMinutes: LEGACY_RUN_STALE_TIMEOUTS[String(run.id)] ?? STALE_RUN_TIMEOUT_MINUTES
    }))
    .filter(item => item.startedAt !== null &&
      nowMs - item.startedAt >= item.timeoutMinutes * 60_000)
    .sort((a, b) => a.startedAt - b.startedAt)[0];

  if (staleRun) {
    try {
      const cancelResponse = await fetchImpl(
        GITHUB_API + "/actions/runs/" + encodeURIComponent(String(staleRun.run.id)) + "/cancel",
        { method: "POST", headers }
      );
      if (cancelResponse.status === 202 || cancelResponse.status === 200) {
        safeLog(
          "stale_publisher_cancel_requested age_minutes=" +
          Math.floor((nowMs - staleRun.startedAt) / 60_000) +
          " threshold_minutes=" + staleRun.timeoutMinutes
        );
      } else {
        safeLog("stale_publisher_cancel_failed http_status=" + cancelResponse.status);
      }
    } catch (error) {
      safeLog("stale_publisher_cancel_failed error_type=" + (error?.name || "Error"));
    }
    return;
  }

  if (activeRuns.length > 0) {
    safeLog("publisher_active; no_duplicate_dispatch");
    return;
  }

  if (nowMs < dueAt) {
    safeLog(
      "not_due remaining_seconds=" +
      Math.max(1, Math.ceil((dueAt - nowMs) / 1000)) +
      " interval_minutes=" + intervalMinutes +
      " dispatch_lead_seconds=" + dispatchLeadSeconds
    );
    return;
  }

  const latestRunAt = runs.reduce((latest, run) => {
    const created = parseTimestamp(run?.created_at);
    return created !== null && (latest === null || created > latest)
      ? created
      : latest;
  }, null);

  if (
    latestRunAt !== null &&
    nowMs - latestRunAt < RECENT_RUN_GRACE_MINUTES * 60_000
  ) {
    safeLog("recent_publisher_run; wait_for_next_poll");
    return;
  }

  let dispatchResponse;
  try {
    dispatchResponse = await fetchImpl(
      GITHUB_API + "/actions/workflows/" + WORKFLOW_FILE + "/dispatches",
      {
        method: "POST",
        headers: {
          ...headers,
          "Content-Type": "application/json"
        },
        body: JSON.stringify({
          ref: "main",
          inputs: { watchdog_dispatch: "true" }
        })
      }
    );
  } catch (error) {
    safeLog("dispatch_failed error_type=" + (error?.name || "Error"));
    return;
  }

  if (dispatchResponse.status === 204) {
    safeLog(
      "dispatch_accepted interval_minutes=" + intervalMinutes +
      " dispatch_lead_seconds=" + dispatchLeadSeconds +
      " success_to_success_target_minutes=40 missed_schedule_recovery=true"
    );
  } else {
    safeLog("dispatch_failed http_status=" + dispatchResponse.status);
  }
}

export default {
  async fetch(request) {
    if (request.method !== "GET") {
      return new Response("Method Not Allowed", { status: 405 });
    }
    return Response.json({
      ok: true,
      worker: "dayan-publish-watchdog",
      schedule: "* * * * *"
    });
  },

  async scheduled(controller, env, ctx) {
    ctx.waitUntil(
      runWatchdog(env).catch(error => {
        safeLog("unexpected_failure error_type=" + (error?.name || "Error"));
      })
    );
  }
};

export { runWatchdog };
