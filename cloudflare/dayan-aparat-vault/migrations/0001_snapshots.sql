-- Dedicated Dayan Aparat snapshot metadata and encrypted chunk storage.
-- Applied to Cloudflare D1 database: dayan-aparat-vault.
-- Never store Aparat credentials, OTPs, plaintext app data, or encryption keys here.

CREATE TABLE IF NOT EXISTS dayan_aparat_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    run_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('uploading', 'ready')),
    chunk_count INTEGER NOT NULL CHECK (chunk_count BETWEEN 1 AND 240),
    ciphertext_bytes INTEGER NOT NULL CHECK (ciphertext_bytes BETWEEN 1 AND 188743680),
    plaintext_bytes INTEGER NOT NULL CHECK (plaintext_bytes BETWEEN 1 AND 188743680),
    chunk_bytes INTEGER NOT NULL CHECK (chunk_bytes = 786432),
    iv_b64 TEXT NOT NULL,
    auth_tag_b64 TEXT NOT NULL,
    ciphertext_sha256 TEXT NOT NULL,
    plaintext_sha256 TEXT NOT NULL,
    app_version_code TEXT NOT NULL DEFAULT '',
    schema_version INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS dayan_aparat_snapshot_chunks (
    snapshot_id TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    byte_length INTEGER NOT NULL,
    data_b64 TEXT NOT NULL,
    PRIMARY KEY (snapshot_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_dayan_aparat_snapshots_ready
    ON dayan_aparat_snapshots(status, created_at);
