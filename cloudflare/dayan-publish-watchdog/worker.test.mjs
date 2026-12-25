import test from "node:test";
import assert from "node:assert/strict";
import worker, { runWatchdog } from "./worker.mjs";

const FIXED_NOW = Date.parse("2026-12-20T16:00:00.000Z");
const STATE_URL = "https://raw.githubusercontent.com/Mehran0960/Dayan/main/scripts/dayan_test_publisher/state.json";
const RUNS_URL = "https://api.github.com/repos/Mehran0960/Dayan/actions/workflows/dayan-auto-publish.yml/runs?per_page=20&branch=main";
const DISPATCH_URL = "https://api.github.com/repos/Mehran0960/Dayan/actions/workflows/dayan-auto-publish.yml/dispatches";
const CANCEL_URL = "https://api.github.com/repos/Mehran0960/Dayan/actions/runs/12345/cancel";
const LEGACY_CANCEL_URL = "https://api.github.com/repos/Mehran0960/Dayan/actions/runs/51731191587/cancel";

function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "content-type": "application/json" }
  });
}

function stateResponse(lastPublishedAt, interval = 40, durationSeconds = 0) {
  return jsonResponse({
    last_published_at: lastPublishedAt,
    next_publish_interval_minutes: interval,
    last_publish_duration_seconds: durationSeconds
  });
}

async function invokeScheduled(env) {
  let pending;
  await worker.scheduled(
    { cron: "* * * * *", scheduledTime: FIXED_NOW },
    env,
    { waitUntil(promise) { pending = promise; } }
  );
  assert.ok(pending, "scheduled handler must register its async work with waitUntil");
  await pending;
}

test("health endpoint exposes only non-secret readiness information", async () => {
  const response = await worker.fetch(new Request("https://worker.example/"));
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), {
    ok: true,
    worker: "dayan-publish-watchdog",
    schedule: "* * * * *"
  });
});

test("scheduled handler makes no network call without the GitHub secret", async () => {
  const oldFetch = globalThis.fetch;
  globalThis.fetch = async () => { throw new Error("unexpected network call"); };
  try {
    await invokeScheduled({});
  } finally {
    globalThis.fetch = oldFetch;
  }
});

test("does not dispatch before the fixed 40-minute interval is due", async () => {
  const oldFetch = globalThis.fetch;
  const oldNow = Date.now;
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (String(url).startsWith(STATE_URL)) {
      // A legacy 27-minute value must be clamped to 40 minutes.
      return stateResponse(new Date(FIXED_NOW - 39 * 60_000).toISOString(), 27);
    }
    if (String(url) === RUNS_URL) return jsonResponse({workflow_runs:[]});
    throw new Error("unexpected URL");
  };
  Date.now = () => FIXED_NOW;
  try {
    await invokeScheduled({ DAYAN_GITHUB_TOKEN: "test-token" });
  } finally {
    globalThis.fetch = oldFetch;
    Date.now = oldNow;
  }
  assert.equal(calls.length, 2);
  assert.equal(calls[0].url.startsWith(STATE_URL), true);
  assert.equal(calls[1].url, RUNS_URL);
  assert.equal(calls.some(call => call.url === DISPATCH_URL), false);
});

test("dispatches early by the previous successful cycle duration", async () => {
  const oldFetch = globalThis.fetch;
  const oldNow = Date.now;
  const old = new Date(FIXED_NOW - 32 * 60_000).toISOString();
  const recent = new Date(FIXED_NOW - 8 * 60_000).toISOString();
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({url:String(url),init});
    if (String(url).startsWith(STATE_URL)) return stateResponse(old,40,900);
    if (String(url) === RUNS_URL) return jsonResponse({
      workflow_runs:[{status:"completed",created_at:recent}]
    });
    if (String(url) === DISPATCH_URL) return new Response(null,{status:204});
    throw new Error("unexpected URL");
  };
  Date.now=()=>FIXED_NOW;
  try { await invokeScheduled({DAYAN_GITHUB_TOKEN:"test-token"}); }
  finally { globalThis.fetch=oldFetch; Date.now=oldNow; }
  assert.deepEqual(calls.map(x=>x.url),[STATE_URL+"?_="+FIXED_NOW,RUNS_URL,DISPATCH_URL]);
});

test("does not dispatch while a non-stale publisher workflow is running", async () => {
  const oldFetch = globalThis.fetch;
  const oldNow = Date.now;
  const old = new Date(FIXED_NOW - 60 * 60_000).toISOString();
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (String(url).startsWith(STATE_URL)) return stateResponse(old, 25);
    return jsonResponse({
      workflow_runs: [{
        id: 12345,
        status: "in_progress",
        created_at: old,
        run_started_at: new Date(FIXED_NOW - 20 * 60_000).toISOString()
      }]
    });
  };
  Date.now = () => FIXED_NOW;
  try {
    await invokeScheduled({ DAYAN_GITHUB_TOKEN: "test-token" });
  } finally {
    globalThis.fetch = oldFetch;
    Date.now = oldNow;
  }
  assert.equal(calls.length, 2);
  assert.equal(calls.some(call => call.url === DISPATCH_URL), false);
});

test("does not dispatch immediately after a recent publisher run", async () => {
  const oldFetch = globalThis.fetch;
  const oldNow = Date.now;
  const old = new Date(FIXED_NOW - 60 * 60_000).toISOString();
  const recentRun = new Date(FIXED_NOW - 3 * 60_000).toISOString();
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (String(url).startsWith(STATE_URL)) return stateResponse(old, 25);
    return jsonResponse({
      workflow_runs: [{ status: "completed", created_at: recentRun }]
    });
  };
  Date.now = () => FIXED_NOW;
  try {
    await invokeScheduled({ DAYAN_GITHUB_TOKEN: "test-token" });
  } finally {
    globalThis.fetch = oldFetch;
    Date.now = oldNow;
  }
  assert.equal(calls.length, 2);
  assert.equal(calls.some(call => call.url === DISPATCH_URL), false);
});

test("dispatches a due publisher cycle when no recent run exists", async () => {
  const oldFetch = globalThis.fetch;
  const oldNow = Date.now;
  const old = new Date(FIXED_NOW - 60 * 60_000).toISOString();
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (String(url).startsWith(STATE_URL)) return stateResponse(old, 25);
    if (String(url) === RUNS_URL) {
      return jsonResponse({
        workflow_runs: [{ status: "completed", created_at: old }]
      });
    }
    if (String(url) === DISPATCH_URL) {
      assert.equal(init.method, "POST");
      assert.equal(init.headers.Authorization, "Bearer test-token");
      assert.deepEqual(JSON.parse(init.body), {
        ref: "main",
        inputs: { watchdog_dispatch: "true" }
      });
      return new Response(null, { status: 204 });
    }
    throw new Error("unexpected URL");
  };
  Date.now = () => FIXED_NOW;
  try {
    await invokeScheduled({ DAYAN_GITHUB_TOKEN: "test-token" });
  } finally {
    globalThis.fetch = oldFetch;
    Date.now = oldNow;
  }
  assert.deepEqual(calls.map(call => call.url), [
    STATE_URL + "?_=" + FIXED_NOW,
    RUNS_URL,
    DISPATCH_URL
  ]);
});

test("fails closed when the publication timestamp is invalid", async () => {
  const oldFetch = globalThis.fetch;
  const oldNow = Date.now;
  let calls = 0;
  globalThis.fetch = async () => {
    calls += 1;
    return stateResponse("not-a-date", 25);
  };
  Date.now = () => FIXED_NOW;
  try {
    await invokeScheduled({ DAYAN_GITHUB_TOKEN: "test-token" });
  } finally {
    globalThis.fetch = oldFetch;
    Date.now = oldNow;
  }
  assert.equal(calls, 1);
});


test("does not cancel the legacy publisher before its 35-minute grace period", async () => {
  const started = new Date(FIXED_NOW - 34 * 60_000).toISOString();
  const calls = [];
  const fetchImpl = async (url, init = {}) => {
    calls.push({url:String(url),init});
    if (String(url).startsWith(STATE_URL)) return stateResponse(new Date(FIXED_NOW - 60 * 60_000).toISOString(),40);
    if (String(url) === RUNS_URL) return jsonResponse({workflow_runs:[{
      id:51731191587,status:"in_progress",created_at:started,run_started_at:started
    }]});
    if (String(url) === LEGACY_CANCEL_URL) return new Response(null,{status:202});
    throw new Error("unexpected URL");
  };
  await runWatchdog({DAYAN_GITHUB_TOKEN:"test-token"},FIXED_NOW,fetchImpl);
  assert.equal(calls.length,2);
  assert.equal(calls.some(x=>x.url===LEGACY_CANCEL_URL),false);
  assert.equal(calls.some(x=>x.url===DISPATCH_URL),false);
});

test("cancels the legacy publisher even before the next publication cadence is due", async () => {
  const started = new Date(FIXED_NOW - 36 * 60_000).toISOString();
  const calls = [];
  const fetchImpl = async (url, init = {}) => {
    calls.push({url:String(url),init});
    if (String(url).startsWith(STATE_URL)) return stateResponse(new Date(FIXED_NOW - 10 * 60_000).toISOString(),40);
    if (String(url) === RUNS_URL) return jsonResponse({workflow_runs:[{
      id:51731191587,status:"in_progress",created_at:started,run_started_at:started
    }]});
    if (String(url) === LEGACY_CANCEL_URL) return new Response(null,{status:202});
    throw new Error("unexpected URL");
  };
  await runWatchdog({DAYAN_GITHUB_TOKEN:"test-token"},FIXED_NOW,fetchImpl);
  assert.deepEqual(calls.map(x=>x.url),[STATE_URL+"?_="+FIXED_NOW,RUNS_URL,LEGACY_CANCEL_URL]);
});

test("cancels the legacy publisher after its 35-minute grace period", async () => {
  const started = new Date(FIXED_NOW - 36 * 60_000).toISOString();
  const calls = [];
  const fetchImpl = async (url, init = {}) => {
    calls.push({url:String(url),init});
    if (String(url).startsWith(STATE_URL)) return stateResponse(new Date(FIXED_NOW - 60 * 60_000).toISOString(),40);
    if (String(url) === RUNS_URL) return jsonResponse({workflow_runs:[{
      id:51731191587,status:"in_progress",created_at:started,run_started_at:started
    }]});
    if (String(url) === LEGACY_CANCEL_URL) {
      assert.equal(init.method,"POST");
      assert.equal(init.headers.Authorization,"Bearer test-token");
      return new Response(null,{status:202});
    }
    throw new Error("unexpected URL");
  };
  await runWatchdog({DAYAN_GITHUB_TOKEN:"test-token"},FIXED_NOW,fetchImpl);
  assert.deepEqual(calls.map(x=>x.url),[STATE_URL+"?_="+FIXED_NOW,RUNS_URL,LEGACY_CANCEL_URL]);
});

test("does not cancel a publisher before the 70-minute stale-run threshold", async () => {
  const oldFetch = globalThis.fetch;
  const oldNow = Date.now;
  const old = new Date(FIXED_NOW - 65 * 60_000).toISOString();
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({url:String(url),init});
    if (String(url).startsWith(STATE_URL)) return stateResponse(old,40);
    return jsonResponse({workflow_runs:[{
      id:12345,status:"in_progress",created_at:old,run_started_at:old
    }]});
  };
  Date.now=()=>FIXED_NOW;
  try { await invokeScheduled({DAYAN_GITHUB_TOKEN:"test-token"}); }
  finally { globalThis.fetch=oldFetch; Date.now=oldNow; }
  assert.equal(calls.length,2);
  assert.equal(calls.some(x=>x.url.includes("/cancel")),false);
  assert.equal(calls.some(x=>x.url===DISPATCH_URL),false);
});

test("requests cancellation for an in-progress publisher stuck beyond 70 minutes", async () => {
  const oldFetch = globalThis.fetch;
  const oldNow = Date.now;
  const old = new Date(FIXED_NOW - 75 * 60_000).toISOString();
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({url:String(url),init});
    if (String(url).startsWith(STATE_URL)) return stateResponse(old,40);
    if (String(url) === RUNS_URL) return jsonResponse({workflow_runs:[{
      id:12345,status:"in_progress",created_at:old,run_started_at:old
    }]});
    if (String(url) === CANCEL_URL) {
      assert.equal(init.method,"POST");
      assert.equal(init.headers.Authorization,"Bearer test-token");
      return new Response(null,{status:202});
    }
    throw new Error("unexpected URL");
  };
  Date.now=()=>FIXED_NOW;
  try { await invokeScheduled({DAYAN_GITHUB_TOKEN:"test-token"}); }
  finally { globalThis.fetch=oldFetch; Date.now=oldNow; }
  assert.deepEqual(calls.map(x=>x.url),[STATE_URL+"?_="+FIXED_NOW,RUNS_URL,CANCEL_URL]);
});

test("does not cancel a queued publisher even when queue wait is old", async () => {
  const oldFetch=globalThis.fetch;
  const oldNow=Date.now;
  const old=new Date(FIXED_NOW-60*60_000).toISOString();
  const calls=[];
  globalThis.fetch=async (url,init={}) => {
    calls.push({url:String(url),init});
    if(String(url).startsWith(STATE_URL)) return stateResponse(old,40);
    return jsonResponse({workflow_runs:[{id:12345,status:"queued",created_at:old}]});
  };
  Date.now=()=>FIXED_NOW;
  try { await invokeScheduled({DAYAN_GITHUB_TOKEN:"test-token"}); }
  finally { globalThis.fetch=oldFetch; Date.now=oldNow; }
  assert.equal(calls.length,2);
  assert.equal(calls.some(x=>x.url.includes("/cancel")),false);
});
