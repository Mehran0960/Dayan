#!/usr/bin/env node
// Cross-runner D1 smoke workflow restores by its exact snapshot_id, never global latest.
import { createCipheriv, createDecipheriv, createHash } from "node:crypto";
import { createReadStream, createWriteStream } from "node:fs";
import { mkdir, readFile, stat, writeFile } from "node:fs/promises";
import { dirname } from "node:path";
import { pipeline } from "node:stream/promises";

async function sha256File(path) {
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest("hex");
}

function requiredEnv(name) {
  const value = process.env[name];
  if (typeof value !== "string" || value.length === 0) throw new Error("Missing required environment variable: " + name);
  return value;
}

function decodeB64(name, expectedBytes) {
  const value = requiredEnv(name);
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(value) || value.length % 4 !== 0) {
    throw new Error(name + " is not valid base64.");
  }
  const bytes = Buffer.from(value, "base64");
  if (bytes.length !== expectedBytes) throw new Error(name + " has an invalid decoded length.");
  return bytes;
}

async function encrypt(inputPath, outputPath, metadataPath) {
  const inputStat = await stat(inputPath);
  if (!inputStat.isFile() || inputStat.size < 1) throw new Error("Input archive is empty or not a file.");
  const dataKey = decodeB64("APARAT_AES_KEY_B64", 32);
  const wrappedKey = decodeB64("APARAT_WRAPPED_KEY_B64", 48);
  const wrapNonce = decodeB64("APARAT_WRAP_NONCE_B64", 12);
  const iv = (await import("node:crypto")).randomBytes(12);
  await mkdir(dirname(outputPath), { recursive: true, mode: 0o700 });
  await mkdir(dirname(metadataPath), { recursive: true, mode: 0o700 });
  const cipher = createCipheriv("aes-256-gcm", dataKey, iv);
  try {
    await pipeline(createReadStream(inputPath), cipher, createWriteStream(outputPath, { mode: 0o600 }));
    const metadata = {
      version: 1,
      algorithm: "AES-256-GCM",
      key_wrap: "Cloudflare-Worker-Secret-AES-GCM",
      created_at: new Date().toISOString(),
      plaintext_bytes: inputStat.size,
      plaintext_sha256: await sha256File(inputPath),
      ciphertext_sha256: await sha256File(outputPath),
      iv_b64: iv.toString("base64"),
      auth_tag_b64: cipher.getAuthTag().toString("base64"),
      wrapped_key_b64: wrappedKey.toString("base64"),
      wrap_nonce_b64: wrapNonce.toString("base64")
    };
    await writeFile(metadataPath, JSON.stringify(metadata, null, 2) + "\n", { mode: 0o600 });
  } finally {
    dataKey.fill(0);
  }
  process.stdout.write("Encrypted archive with AES-256-GCM; only ciphertext and wrapped-key metadata were written.\n");
}

async function decrypt(inputPath, outputPath, metadataPath) {
  const metadata = JSON.parse(await readFile(metadataPath, "utf8"));
  if (metadata.version !== 1 || metadata.algorithm !== "AES-256-GCM" ||
      metadata.key_wrap !== "Cloudflare-Worker-Secret-AES-GCM") {
    throw new Error("Unsupported or invalid encrypted snapshot metadata.");
  }
  const dataKey = decodeB64("APARAT_AES_KEY_B64", 32);
  try {
    const actualCipherHash = await sha256File(inputPath);
    if (actualCipherHash !== metadata.ciphertext_sha256) throw new Error("Encrypted snapshot checksum mismatch.");
    await mkdir(dirname(outputPath), { recursive: true, mode: 0o700 });
    const decipher = createDecipheriv("aes-256-gcm", dataKey, Buffer.from(metadata.iv_b64, "base64"));
    decipher.setAuthTag(Buffer.from(metadata.auth_tag_b64, "base64"));
    await pipeline(createReadStream(inputPath), decipher, createWriteStream(outputPath, { mode: 0o600 }));
    const plainStat = await stat(outputPath);
    const plainHash = await sha256File(outputPath);
    if (plainHash !== metadata.plaintext_sha256 || plainStat.size !== metadata.plaintext_bytes) {
      throw new Error("Decrypted snapshot checksum or size mismatch.");
    }
  } finally {
    dataKey.fill(0);
  }
  process.stdout.write("Decrypted archive; checksum and size verified.\n");
}

async function main() {
  const [mode, input, output, metadata] = process.argv.slice(2);
  if (mode === "encrypt") {
    if (!input || !output || !metadata) throw new Error("Usage: encrypt <archive> <ciphertext> <metadata>");
    await encrypt(input, output, metadata);
    return;
  }
  if (mode === "decrypt") {
    if (!input || !output || !metadata) throw new Error("Usage: decrypt <ciphertext> <archive> <metadata>");
    await decrypt(input, output, metadata);
    return;
  }
  throw new Error("Mode must be 'encrypt' or 'decrypt'.");
}
main().catch((error) => {
  process.stderr.write("Session crypto error: " + error.message + "\n");
  process.exitCode = 1;
});
