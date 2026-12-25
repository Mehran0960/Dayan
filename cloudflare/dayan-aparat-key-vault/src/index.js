const EXPECTED = {
  issuer: "https://token.actions.githubusercontent.com",
  audience: "dayan-aparat-key-vault",
  repository: "Mehran0960/Dayan",
  repositoryId: "1498120143",
  actor: "Mehran0960",
  allowed: [
    { ref: "refs/heads/feat/aparat-shorts-pipeline-foundation", workflow: "Mehran0960/Dayan/.github/workflows/dayan-aparat-session-restore.yml@refs/heads/feat/aparat-shorts-pipeline-foundation" },
    { ref: "refs/heads/main", workflow: "Mehran0960/Dayan/.github/workflows/dayan-aparat-session-restore.yml@refs/heads/main" }
  ],
  eventNames: ["push", "workflow_dispatch", "schedule"]
};
const CHUNK_BYTES = 524288;
const MAX_CIPHERTEXT_BYTES = 125829120;
const MAX_CHUNKS = 240;
const KEEP_SNAPSHOTS = 2;
const utf8 = new TextEncoder();
const HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "no-store, max-age=0",
  "pragma": "no-cache",
  "x-content-type-options": "nosniff",
  "referrer-policy": "no-referrer"
};
function reply(body, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: HEADERS });
}
function decodeBase64Url(value) {
  const padded = value.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - value.length % 4) % 4);
  const binary = atob(padded);
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}
function decodeBase64(value, maxLength = 1000000) {
  if (typeof value !== "string" || value.length > maxLength ||
      !/^[A-Za-z0-9+/]+={0,2}$/.test(value) || value.length % 4 !== 0) {
    throw new Error("invalid_base64");
  }
  const binary = atob(value);
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}
function encodeBase64(bytes) {
  let binary = "";
  for (const byte of new Uint8Array(bytes)) binary += String.fromCharCode(byte);
  return btoa(binary);
}
function validSnapshotId(value) {
  return typeof value === "string" && /^[A-Za-z0-9._:-]{8,100}$/.test(value);
}
function validSha256(value) {
  return typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
}
function safeInteger(value, minimum, maximum) {
  return Number.isSafeInteger(value) && value >= minimum && value <= maximum ? value : null;
}
async function parseJson(request, maxBytes = 800000) {
  const raw = await request.text();
  if (utf8.encode(raw).byteLength > maxBytes) return { error: "payload_too_large", status: 413 };
  try {
    const value = JSON.parse(raw);
    if (!value || typeof value !== "object" || Array.isArray(value)) return { error: "invalid_payload", status: 400 };
    return { value };
  } catch {
    return { error: "invalid_json", status: 400 };
  }
}
async function verifyGitHubOidc(token) {
  const pieces = token.split(".");
  if (pieces.length !== 3) return null;
  let header, claims;
  try {
    header = JSON.parse(new TextDecoder().decode(decodeBase64Url(pieces[0])));
    claims = JSON.parse(new TextDecoder().decode(decodeBase64Url(pieces[1])));
  } catch {
    return null;
  }
  if (header.alg !== "RS256" || typeof header.kid !== "string") return null;
  const now = Math.floor(Date.now() / 1000);
  const audiences = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  const allowed = EXPECTED.allowed.some((entry) => entry.ref === claims.ref && entry.workflow === claims.workflow_ref);
  if (claims.iss !== EXPECTED.issuer || !audiences.includes(EXPECTED.audience) ||
      claims.repository !== EXPECTED.repository ||
      String(claims.repository_id) !== EXPECTED.repositoryId ||
      claims.actor !== EXPECTED.actor || !allowed ||
      !EXPECTED.eventNames.includes(claims.event_name) ||
      !Number.isFinite(claims.exp) || claims.exp <= now ||
      (claims.nbf !== undefined && (!Number.isFinite(claims.nbf) || claims.nbf > now + 30)) ||
      typeof claims.jti !== "string" || claims.jti.length > 200) return null;
  let jwks;
  try {
    const response = await fetch("https://token.actions.githubusercontent.com/.well-known/jwks", {
      headers: { "accept": "application/json" }, cf: { cacheTtl: 300, cacheEverything: true }
    });
    if (!response.ok) return null;
    jwks = await response.json();
  } catch {
    return null;
  }
  const jwk = Array.isArray(jwks.keys) ? jwks.keys.find((item) => item.kid === header.kid) : null;
  if (!jwk) return null;
  try {
    const publicKey = await crypto.subtle.importKey("jwk", jwk, {
      name: "RSASSA-PKCS1-v1_5", hash: "SHA-256"
    }, false, ["verify"]);
    return await crypto.subtle.verify(
      { name: "RSASSA-PKCS1-v1_5" }, publicKey, decodeBase64Url(pieces[2]),
      utf8.encode(pieces[0] + "." + pieces[1])
    ) ? claims : null;
  } catch {
    return null;
  }
}
async function authorized(request) {
  const match = (request.headers.get("authorization") || "").match(/^Bearer\s+(.+)$/i);
  if (!match) return null;
  return verifyGitHubOidc(match[1]);
}
async function getWrappingKey(env) {
  const secret = env.APARAT_VAULT_KEK_B64;
  if (typeof secret !== "string" || !secret) throw new Error("vault_secret_not_configured");
  const raw = decodeBase64(secret, 256);
  if (raw.byteLength !== 32) throw new Error("vault_secret_invalid");
  return crypto.subtle.importKey("raw", raw, { name: "AES-GCM" }, false, ["encrypt", "decrypt"]);
}
async function handleMintKey(request, env) {
  if (!await authorized(request)) return reply({ ok: false, error: "unauthorized" }, 401);
  const parsed = await parseJson(request, 12000);
  if (parsed.error) return reply({ ok: false, error: parsed.error }, parsed.status);
  const snapshotId = parsed.value.snapshot_id;
  if (!validSnapshotId(snapshotId)) return reply({ ok: false, error: "invalid_snapshot_id" }, 400);
  try {
    const wrappingKey = await getWrappingKey(env);
    const dataKey = crypto.getRandomValues(new Uint8Array(32));
    const nonce = crypto.getRandomValues(new Uint8Array(12));
    const wrapped = await crypto.subtle.encrypt({
      name: "AES-GCM", iv: nonce,
      additionalData: utf8.encode("dayan-aparat-snapshot:v1:" + snapshotId), tagLength: 128
    }, wrappingKey, dataKey);
    const result = reply({
      ok: true, algorithm: "AES-256-GCM", key_wrap: "Cloudflare-Worker-Secret-AES-GCM",
      snapshot_id: snapshotId, data_key_b64: encodeBase64(dataKey),
      wrapped_key_b64: encodeBase64(wrapped), wrap_nonce_b64: encodeBase64(nonce)
    });
    dataKey.fill(0);
    return result;
  } catch {
    return reply({ ok: false, error: "vault_secret_not_ready" }, 503);
  }
}
async function handleUnwrapKey(request, env) {
  if (!await authorized(request)) return reply({ ok: false, error: "unauthorized" }, 401);
  const parsed = await parseJson(request, 12000);
  if (parsed.error) return reply({ ok: false, error: parsed.error }, parsed.status);
  const snapshotId = parsed.value.snapshot_id;
  if (!validSnapshotId(snapshotId)) return reply({ ok: false, error: "invalid_snapshot_id" }, 400);
  try {
    const record = await env.VAULT_DB.prepare(
      "SELECT e.wrapped_key_b64,e.wrap_nonce_b64 FROM dayan_aparat_snapshot_key_envelopes e JOIN dayan_aparat_snapshots s ON s.snapshot_id=e.snapshot_id WHERE e.snapshot_id=? AND s.status='ready'"
    ).bind(snapshotId).first();
    if (!record) return reply({ ok: false, error: "snapshot_not_found" }, 404);
    const key = await getWrappingKey(env);
    const dataKey = await crypto.subtle.decrypt({
      name: "AES-GCM",
      iv: decodeBase64(record.wrap_nonce_b64, 64),
      additionalData: utf8.encode("dayan-aparat-snapshot:v1:" + snapshotId),
      tagLength: 128
    }, key, decodeBase64(record.wrapped_key_b64, 256));
    if (dataKey.byteLength !== 32) return reply({ ok: false, error: "invalid_data_key" }, 400);
    const result = reply({ ok: true, algorithm: "AES-256-GCM", data_key_b64: encodeBase64(dataKey) });
    new Uint8Array(dataKey).fill(0);
    return result;
  } catch (error) {
    if (String(error).includes("vault_secret")) return reply({ ok: false, error: "vault_secret_not_ready" }, 503);
    return reply({ ok: false, error: "unwrap_failed" }, 400);
  }
}
async function handleSnapshotBegin(request, env) {
  if (!await authorized(request)) return reply({ ok: false, error: "unauthorized" }, 401);
  const parsed = await parseJson(request, 24000);
  if (parsed.error) return reply({ ok: false, error: parsed.error }, parsed.status);
  const value = parsed.value;
  const snapshotId = value.snapshot_id;
  const chunkCount = safeInteger(value.chunk_count, 1, MAX_CHUNKS);
  const ciphertextBytes = safeInteger(value.ciphertext_bytes, 1, MAX_CIPHERTEXT_BYTES);
  const plaintextBytes = safeInteger(value.plaintext_bytes, 1, MAX_CIPHERTEXT_BYTES);
  if (!validSnapshotId(snapshotId) || !chunkCount || !ciphertextBytes || !plaintextBytes ||
      chunkCount !== Math.ceil(ciphertextBytes / CHUNK_BYTES) ||
      value.chunk_bytes !== CHUNK_BYTES ||
      !validSha256(value.ciphertext_sha256) || !validSha256(value.plaintext_sha256) ||
      typeof value.run_id !== "string" || value.run_id.length > 40 ||
      typeof value.app_version_code !== "string" || value.app_version_code.length > 80) {
    return reply({ ok: false, error: "invalid_snapshot_metadata" }, 400);
  }
  try {
    const iv = decodeBase64(value.iv_b64, 64);
    const tag = decodeBase64(value.auth_tag_b64, 64);
    const wrapped = decodeBase64(value.wrapped_key_b64, 256);
    const nonce = decodeBase64(value.wrap_nonce_b64, 64);
    if (iv.byteLength !== 12 || tag.byteLength !== 16 || wrapped.byteLength !== 48 || nonce.byteLength !== 12) {
      return reply({ ok: false, error: "invalid_snapshot_crypto_metadata" }, 400);
    }
  } catch {
    return reply({ ok: false, error: "invalid_snapshot_crypto_metadata" }, 400);
  }
  const now = new Date().toISOString();
  try {
    await env.VAULT_DB.batch([
      env.VAULT_DB.prepare("DELETE FROM dayan_aparat_snapshot_chunks WHERE snapshot_id=?").bind(snapshotId),
      env.VAULT_DB.prepare("DELETE FROM dayan_aparat_snapshot_key_envelopes WHERE snapshot_id=?").bind(snapshotId),
      env.VAULT_DB.prepare(
        "INSERT OR REPLACE INTO dayan_aparat_snapshots (snapshot_id,created_at,run_id,status,chunk_count,ciphertext_bytes,plaintext_bytes,chunk_bytes,iv_b64,auth_tag_b64,ciphertext_sha256,plaintext_sha256,app_version_code,schema_version) VALUES (?,?,?,'uploading',?,?,?,?,?,?,?,?,?,1)"
      ).bind(snapshotId, now, value.run_id, chunkCount, ciphertextBytes, plaintextBytes,
        CHUNK_BYTES, value.iv_b64, value.auth_tag_b64, value.ciphertext_sha256,
        value.plaintext_sha256, value.app_version_code),
      env.VAULT_DB.prepare(
        "INSERT INTO dayan_aparat_snapshot_key_envelopes (snapshot_id,wrapped_key_b64,wrap_nonce_b64,key_version) VALUES (?,?,?,1)"
      ).bind(snapshotId, value.wrapped_key_b64, value.wrap_nonce_b64)
    ]);
    return reply({ ok: true, snapshot_id: snapshotId, chunk_count: chunkCount, max_chunk_bytes: CHUNK_BYTES });
  } catch {
    return reply({ ok: false, error: "snapshot_begin_failed" }, 503);
  }
}
async function handleSnapshotChunk(request, env) {
  if (!await authorized(request)) return reply({ ok: false, error: "unauthorized" }, 401);
  const parsed = await parseJson(request, 800000);
  if (parsed.error) return reply({ ok: false, error: parsed.error }, parsed.status);
  const value = parsed.value;
  if (!validSnapshotId(value.snapshot_id) || !Number.isInteger(value.chunk_index) ||
      value.chunk_index < 0 || typeof value.data_b64 !== "string") {
    return reply({ ok: false, error: "invalid_chunk" }, 400);
  }
  let bytes;
  try {
    bytes = decodeBase64(value.data_b64, 700000);
  } catch {
    return reply({ ok: false, error: "invalid_chunk_data" }, 400);
  }
  try {
    const snapshot = await env.VAULT_DB.prepare(
      "SELECT status,chunk_count,ciphertext_bytes FROM dayan_aparat_snapshots WHERE snapshot_id=?"
    ).bind(value.snapshot_id).first();
    if (!snapshot || snapshot.status !== "uploading") return reply({ ok: false, error: "snapshot_not_uploading" }, 409);
    if (value.chunk_index >= snapshot.chunk_count) return reply({ ok: false, error: "chunk_index_out_of_range" }, 400);
    const expected = Math.min(CHUNK_BYTES, snapshot.ciphertext_bytes - value.chunk_index * CHUNK_BYTES);
    if (bytes.byteLength !== expected) return reply({ ok: false, error: "chunk_length_mismatch" }, 400);
    const result = await env.VAULT_DB.prepare(
      "INSERT OR REPLACE INTO dayan_aparat_snapshot_chunks (snapshot_id,chunk_index,byte_length,data_b64) VALUES (?,?,?,?)"
    ).bind(value.snapshot_id, value.chunk_index, bytes.byteLength, value.data_b64).run();
    if (!result.success) return reply({ ok: false, error: "chunk_write_failed" }, 503);
    return reply({ ok: true, snapshot_id: value.snapshot_id, chunk_index: value.chunk_index });
  } catch {
    return reply({ ok: false, error: "chunk_write_failed" }, 503);
  }
}
async function handleSnapshotCommit(request, env) {
  if (!await authorized(request)) return reply({ ok: false, error: "unauthorized" }, 401);
  const parsed = await parseJson(request, 12000);
  if (parsed.error) return reply({ ok: false, error: parsed.error }, parsed.status);
  const snapshotId = parsed.value.snapshot_id;
  if (!validSnapshotId(snapshotId)) return reply({ ok: false, error: "invalid_snapshot_id" }, 400);
  try {
    const snapshot = await env.VAULT_DB.prepare(
      "SELECT chunk_count,ciphertext_bytes,status FROM dayan_aparat_snapshots WHERE snapshot_id=?"
    ).bind(snapshotId).first();
    if (!snapshot || snapshot.status !== "uploading") return reply({ ok: false, error: "snapshot_not_uploading" }, 409);
    const stats = await env.VAULT_DB.prepare(
      "SELECT COUNT(*) AS chunk_count,COALESCE(SUM(byte_length),0) AS total_bytes,MIN(chunk_index) AS min_index,MAX(chunk_index) AS max_index FROM dayan_aparat_snapshot_chunks WHERE snapshot_id=?"
    ).bind(snapshotId).first();
    if (Number(stats.chunk_count) !== Number(snapshot.chunk_count) ||
        Number(stats.total_bytes) !== Number(snapshot.ciphertext_bytes) ||
        Number(stats.min_index) !== 0 ||
        Number(stats.max_index) !== Number(snapshot.chunk_count) - 1) {
      return reply({ ok: false, error: "snapshot_chunks_incomplete" }, 409);
    }
    await env.VAULT_DB.prepare("UPDATE dayan_aparat_snapshots SET status='ready' WHERE snapshot_id=?").bind(snapshotId).run();
    const keep = await env.VAULT_DB.prepare(
      "SELECT snapshot_id FROM dayan_aparat_snapshots WHERE status='ready' ORDER BY created_at DESC LIMIT ?"
    ).bind(KEEP_SNAPSHOTS).all();
    const keepIds = new Set((keep.results || []).map((row) => row.snapshot_id));
    const old = await env.VAULT_DB.prepare("SELECT snapshot_id FROM dayan_aparat_snapshots WHERE status='ready'").all();
    for (const row of old.results || []) {
      if (!keepIds.has(row.snapshot_id)) {
        await env.VAULT_DB.batch([
          env.VAULT_DB.prepare("DELETE FROM dayan_aparat_snapshot_chunks WHERE snapshot_id=?").bind(row.snapshot_id),
          env.VAULT_DB.prepare("DELETE FROM dayan_aparat_snapshot_key_envelopes WHERE snapshot_id=?").bind(row.snapshot_id),
          env.VAULT_DB.prepare("DELETE FROM dayan_aparat_snapshots WHERE snapshot_id=?").bind(row.snapshot_id)
        ]);
      }
    }
    const cutoff = new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString();
    const incomplete = await env.VAULT_DB.prepare(
      "SELECT snapshot_id FROM dayan_aparat_snapshots WHERE status='uploading' AND created_at < ?"
    ).bind(cutoff).all();
    for (const row of incomplete.results || []) {
      await env.VAULT_DB.batch([
        env.VAULT_DB.prepare("DELETE FROM dayan_aparat_snapshot_chunks WHERE snapshot_id=?").bind(row.snapshot_id),
        env.VAULT_DB.prepare("DELETE FROM dayan_aparat_snapshot_key_envelopes WHERE snapshot_id=?").bind(row.snapshot_id),
        env.VAULT_DB.prepare("DELETE FROM dayan_aparat_snapshots WHERE snapshot_id=?").bind(row.snapshot_id)
      ]);
    }
    return reply({ ok: true, snapshot_id: snapshotId, status: "ready" });
  } catch {
    return reply({ ok: false, error: "snapshot_commit_failed" }, 503);
  }
}
async function handleSnapshotLatest(request, env) {
  if (!await authorized(request)) return reply({ ok: false, error: "unauthorized" }, 401);
  const url = new URL(request.url);
  const snapshotId = url.searchParams.get("snapshot_id");
  if (snapshotId && !validSnapshotId(snapshotId)) {
    return reply({ ok: false, error: "invalid_snapshot_id" }, 400);
  }
  try {
    const baseSelect = "SELECT snapshot_id,created_at,run_id,chunk_count,ciphertext_bytes,plaintext_bytes,chunk_bytes,iv_b64,auth_tag_b64,ciphertext_sha256,plaintext_sha256,app_version_code,schema_version FROM dayan_aparat_snapshots WHERE status='ready'";
    const snapshot = snapshotId
      ? await env.VAULT_DB.prepare(baseSelect + " AND snapshot_id=?").bind(snapshotId).first()
      : await env.VAULT_DB.prepare(baseSelect + " ORDER BY created_at DESC LIMIT 1").first();
    if (snapshotId && !snapshot) {
      return reply({ ok: false, error: "snapshot_not_found" }, 404);
    }
    return reply({ ok: true, snapshot: snapshot || null });
  } catch {
    return reply({ ok: false, error: "snapshot_read_failed" }, 503);
  }
}
async function handleSnapshotChunks(request, env) {
  if (!await authorized(request)) return reply({ ok: false, error: "unauthorized" }, 401);
  const url = new URL(request.url);
  const snapshotId = url.searchParams.get("snapshot_id");
  const start = Number(url.searchParams.get("start"));
  if (!validSnapshotId(snapshotId) || !Number.isInteger(start) || start < 0) return reply({ ok: false, error: "invalid_chunk_range" }, 400);
  try {
    const snapshot = await env.VAULT_DB.prepare(
      "SELECT chunk_count,status FROM dayan_aparat_snapshots WHERE snapshot_id=?"
    ).bind(snapshotId).first();
    if (!snapshot || snapshot.status !== "ready") return reply({ ok: false, error: "snapshot_not_found" }, 404);
    if (start >= snapshot.chunk_count) return reply({ ok: true, chunks: [] });
    const row = await env.VAULT_DB.prepare(
      "SELECT chunk_index,byte_length,data_b64 FROM dayan_aparat_snapshot_chunks WHERE snapshot_id=? AND chunk_index=?"
    ).bind(snapshotId, start).first();
    return reply({ ok: true, snapshot_id: snapshotId, chunks: row ? [row] : [] });
  } catch {
    return reply({ ok: false, error: "snapshot_chunk_read_failed" }, 503);
  }
}
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      return reply({ ok: true, service: "dayan-aparat-key-vault", version: 3, mode: "oidc-restricted-encrypted-snapshots" });
    }
    if (request.method === "POST" && url.pathname === "/key/mint") return handleMintKey(request, env);
    if (request.method === "POST" && url.pathname === "/key/unwrap") return handleUnwrapKey(request, env);
    if (request.method === "POST" && url.pathname === "/snapshot/begin") return handleSnapshotBegin(request, env);
    if (request.method === "POST" && url.pathname === "/snapshot/chunk") return handleSnapshotChunk(request, env);
    if (request.method === "POST" && url.pathname === "/snapshot/commit") return handleSnapshotCommit(request, env);
    if (request.method === "GET" && url.pathname === "/snapshot/latest") return handleSnapshotLatest(request, env);
    if (request.method === "GET" && url.pathname === "/snapshot/chunks") return handleSnapshotChunks(request, env);
    return reply({ ok: false, error: "not_found" }, 404);
  }
};
