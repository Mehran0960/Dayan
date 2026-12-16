const EXPECTED = {
  issuer: "https://token.actions.githubusercontent.com",
  audience: "dayan-private-ledger",
  repository: "Mehran0960/Dayan",
  ref: "refs/heads/main",
  actor: "Mehran0960",
  workflowRefs: [
    "Mehran0960/Dayan/.github/workflows/dayan-read-only-check.yml@refs/heads/main",
    "Mehran0960/Dayan/.github/workflows/dayan-private-revenue-sync.yml@refs/heads/main",
  ],
};

const JSON_HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "no-store, max-age=0",
  "x-content-type-options": "nosniff",
  "referrer-policy": "no-referrer",
};

function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: JSON_HEADERS });
}

function decodeBase64Url(value) {
  const padded = value.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - value.length % 4) % 4);
  const binary = atob(padded);
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}

function safeInteger(value, fallback = 0) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.max(-Number.MAX_SAFE_INTEGER, Math.min(Number.MAX_SAFE_INTEGER, Math.trunc(number)));
}

function safeJsonObject(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  return value;
}

async function verifyGitHubOidc(token) {
  const pieces = token.split(".");
  if (pieces.length !== 3) return null;

  let header;
  let claims;
  try {
    header = JSON.parse(new TextDecoder().decode(decodeBase64Url(pieces[0])));
    claims = JSON.parse(new TextDecoder().decode(decodeBase64Url(pieces[1])));
  } catch {
    return null;
  }

  if (header.alg !== "RS256" || typeof header.kid !== "string") return null;

  const now = Math.floor(Date.now() / 1000);
  if (claims.iss !== EXPECTED.issuer ||
      !(claims.aud === EXPECTED.audience ||
        (Array.isArray(claims.aud) && claims.aud.includes(EXPECTED.audience))) ||
      claims.repository !== EXPECTED.repository ||
      claims.ref !== EXPECTED.ref ||
      claims.actor !== EXPECTED.actor ||
      !EXPECTED.workflowRefs.includes(claims.workflow_ref) ||
      !["push", "schedule", "workflow_dispatch"].includes(claims.event_name) ||
      !Number.isFinite(claims.exp) || claims.exp <= now ||
      !Number.isFinite(claims.nbf) && claims.nbf !== undefined ||
      (claims.nbf !== undefined && claims.nbf > now + 30) ||
      typeof claims.jti !== "string" ||
      claims.jti.length > 200) {
    return null;
  }

  let keySet;
  try {
    const response = await fetch("https://token.actions.githubusercontent.com/.well-known/jwks", {
      headers: { "accept": "application/json" },
      cf: { cacheTtl: 300, cacheEverything: true },
    });
    if (!response.ok) return null;
    keySet = await response.json();
  } catch {
    return null;
  }

  const jwk = Array.isArray(keySet.keys) ? keySet.keys.find((key) => key.kid === header.kid) : null;
  if (!jwk) return null;

  try {
    const publicKey = await crypto.subtle.importKey(
      "jwk",
      jwk,
      { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
      false,
      ["verify"],
    );
    const verified = await crypto.subtle.verify(
      { name: "RSASSA-PKCS1-v1_5" },
      publicKey,
      decodeBase64Url(pieces[2]),
      new TextEncoder().encode(pieces[0] + "." + pieces[1]),
    );
    return verified ? claims : null;
  } catch {
    return null;
  }
}

async function handleIngest(request, env) {
  const authorization = request.headers.get("authorization") || "";
  const match = authorization.match(/^Bearer\s+(.+)$/i);
  if (!match) return json({ ok: false, error: "unauthorized" }, 401);

  const claims = await verifyGitHubOidc(match[1]);
  if (!claims) return json({ ok: false, error: "unauthorized" }, 401);

  const declaredLength = Number(request.headers.get("content-length") || "0");
  if (declaredLength > 500_000) return json({ ok: false, error: "payload_too_large" }, 413);

  let body;
  try {
    body = await request.json();
  } catch {
    return json({ ok: false, error: "invalid_json" }, 400);
  }
  if (!body || typeof body !== "object" || Array.isArray(body) || !body.snapshot) {
    return json({ ok: false, error: "invalid_payload" }, 400);
  }

  const snapshot = body.snapshot;
  const snapshotId = String(snapshot.snapshot_id || "");
  if (!/^[a-zA-Z0-9._:-]{8,120}$/.test(snapshotId)) {
    return json({ ok: false, error: "invalid_snapshot_id" }, 400);
  }

  const now = new Date().toISOString();
  const quality = JSON.stringify(safeJsonObject(snapshot.quality));
  const statuses = JSON.stringify(safeJsonObject(snapshot.status_breakdown));
  const transactions = JSON.stringify(safeJsonObject(snapshot.transaction_breakdown));
  const products = JSON.stringify(safeJsonObject(snapshot.product_breakdown));
  const analytics = JSON.stringify(safeJsonObject(snapshot.analytics));

  try {
    const replay = await env.DB.prepare(
      "INSERT OR IGNORE INTO dayan_oidc_replays (jti, expires_at) VALUES (?, ?)"
    ).bind(claims.jti, safeInteger(claims.exp)).run();

    if (!replay.success || Number(replay.meta?.changes || 0) !== 1) {
      return json({ ok: false, error: "replayed_token" }, 401);
    }

    await env.DB.prepare(`
      INSERT INTO dayan_revenue_snapshots (
        snapshot_id, captured_at, period_from, period_to,
        orders_total_count, orders_rows_count, orders_gross_toman,
        commission_confirmed_toman, commission_pending_toman,
        commission_advance_toman, refund_penalty_toman, withdrawal_toman,
        wallet_balance_toman, withdrawable_balance_toman, pending_withdraw_toman,
        wallet_rows_count, quality_json, status_breakdown_json,
        transaction_breakdown_json, product_breakdown_json, analytics_json
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(snapshot_id) DO UPDATE SET
        captured_at=excluded.captured_at,
        period_from=excluded.period_from,
        period_to=excluded.period_to,
        orders_total_count=excluded.orders_total_count,
        orders_rows_count=excluded.orders_rows_count,
        orders_gross_toman=excluded.orders_gross_toman,
        commission_confirmed_toman=excluded.commission_confirmed_toman,
        commission_pending_toman=excluded.commission_pending_toman,
        commission_advance_toman=excluded.commission_advance_toman,
        refund_penalty_toman=excluded.refund_penalty_toman,
        withdrawal_toman=excluded.withdrawal_toman,
        wallet_balance_toman=excluded.wallet_balance_toman,
        withdrawable_balance_toman=excluded.withdrawable_balance_toman,
        pending_withdraw_toman=excluded.pending_withdraw_toman,
        wallet_rows_count=excluded.wallet_rows_count,
        quality_json=excluded.quality_json,
        status_breakdown_json=excluded.status_breakdown_json,
        transaction_breakdown_json=excluded.transaction_breakdown_json,
        product_breakdown_json=excluded.product_breakdown_json,
        analytics_json=excluded.analytics_json
    `).bind(
      snapshotId,
      String(snapshot.captured_at || now).slice(0, 40),
      snapshot.period_from ? String(snapshot.period_from).slice(0, 40) : null,
      snapshot.period_to ? String(snapshot.period_to).slice(0, 40) : null,
      safeInteger(snapshot.orders_total_count),
      safeInteger(snapshot.orders_rows_count),
      safeInteger(snapshot.orders_gross_toman),
      safeInteger(snapshot.commission_confirmed_toman),
      safeInteger(snapshot.commission_pending_toman),
      safeInteger(snapshot.commission_advance_toman),
      safeInteger(snapshot.refund_penalty_toman),
      safeInteger(snapshot.withdrawal_toman),
      snapshot.wallet_balance_toman == null ? null : safeInteger(snapshot.wallet_balance_toman),
      snapshot.withdrawable_balance_toman == null ? null : safeInteger(snapshot.withdrawable_balance_toman),
      snapshot.pending_withdraw_toman == null ? null : safeInteger(snapshot.pending_withdraw_toman),
      safeInteger(snapshot.wallet_rows_count),
      quality,
      statuses,
      transactions,
      products,
      analytics,
    ).run();

    await env.DB.prepare("DELETE FROM dayan_oidc_replays WHERE expires_at < ?")
      .bind(Math.floor(Date.now() / 1000)).run();

    return json({ ok: true, stored: true, snapshot_id: snapshotId });
  } catch {
    return json({ ok: false, error: "storage_failed" }, 503);
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      return json({ ok: true, service: "dayan-private-ledger" });
    }
    if (request.method === "POST" && url.pathname === "/ingest") {
      return handleIngest(request, env);
    }
    return json({ ok: false, error: "not_found" }, 404);
  },
};
