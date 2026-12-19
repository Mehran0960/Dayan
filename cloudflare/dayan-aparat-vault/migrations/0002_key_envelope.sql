-- Envelope metadata for per-snapshot AES data keys.
-- The wrapping key remains only in the Cloudflare Worker Secret APARAT_VAULT_KEK_B64.
-- No plaintext app data or Aparat credentials are stored in D1.
CREATE TABLE IF NOT EXISTS dayan_aparat_snapshot_key_envelopes (
  snapshot_id TEXT PRIMARY KEY,
  wrapped_key_b64 TEXT NOT NULL,
  wrap_nonce_b64 TEXT NOT NULL,
  key_version INTEGER NOT NULL DEFAULT 1
);
