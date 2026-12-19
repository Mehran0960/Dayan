#!/usr/bin/env node
import {
  createCipheriv,
  createDecipheriv,
  createHash,
  createPublicKey,
  publicEncrypt,
  randomBytes,
  constants
} from "node:crypto";
import { createReadStream, createWriteStream } from "node:fs";
import { mkdir, readFile, stat, writeFile } from "node:fs/promises";
import { dirname } from "node:path";
import { pipeline } from "node:stream/promises";

async function sha256File(path) {
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest("hex");
}

function requireString(value, label) {
  if (typeof value !== "string" || value.length === 0) {
    throw new Error(`Missing or invalid ${label}.`);
  }
  return value;
}

async function encrypt(inputPath, outputPath, metadataPath, publicKeyPath) {
  const inputStat = await stat(inputPath);
  if (!inputStat.isFile() || inputStat.size < 1) throw new Error("Input archive is empty or not a file.");

  const publicInfo = JSON.parse(await readFile(publicKeyPath, "utf8"));
  if (publicInfo.ok !== true || publicInfo.algorithm !== "RSA-OAEP-256") {
    throw new Error("Cloudflare public-key response is invalid.");
  }

  const publicDer = Buffer.from(requireString(publicInfo.public_key_spki_b64, "public key"), "base64");
  const publicKey = createPublicKey({ key: publicDer, format: "der", type: "spki" });

  const aesKey = randomBytes(32);
  const iv = randomBytes(12);
  const wrappedKey = publicEncrypt({
    key: publicKey,
    padding: constants.RSA_PKCS1_OAEP_PADDING,
    oaepHash: "sha256"
  }, aesKey);

  await mkdir(dirname(outputPath), { recursive: true, mode: 0o700 });
  await mkdir(dirname(metadataPath), { recursive: true, mode: 0o700 });

  const cipher = createCipheriv("aes-256-gcm", aesKey, iv);
  try {
    await pipeline(
      createReadStream(inputPath),
      cipher,
      createWriteStream(outputPath, { mode: 0o600 })
    );
    const metadata = {
      version: 1,
      algorithm: "AES-256-GCM",
      key_wrap: "RSA-OAEP-256",
      created_at: new Date().toISOString(),
      plaintext_bytes: inputStat.size,
      plaintext_sha256: await sha256File(inputPath),
      ciphertext_sha256: await sha256File(outputPath),
      iv_b64: iv.toString("base64"),
      auth_tag_b64: cipher.getAuthTag().toString("base64"),
      wrapped_key_b64: wrappedKey.toString("base64")
    };
    await writeFile(metadataPath, JSON.stringify(metadata, null, 2) + "\n", { mode: 0o600 });
  } finally {
    aesKey.fill(0);
  }
  process.stdout.write("Encrypted AVD archive; only ciphertext and non-secret metadata were written.\n");
}

async function decrypt(inputPath, outputPath, metadataPath) {
  const metadata = JSON.parse(await readFile(metadataPath, "utf8"));
  if (metadata.version !== 1 || metadata.algorithm !== "AES-256-GCM" ||
      metadata.key_wrap !== "RSA-OAEP-256") {
    throw new Error("Unsupported or invalid encrypted snapshot metadata.");
  }
  const suppliedKey = requireString(process.env.APARAT_AES_KEY_B64, "APARAT_AES_KEY_B64");
  const aesKey = Buffer.from(suppliedKey, "base64");
  if (aesKey.length !== 32) throw new Error("Unwrapped AES key has an invalid length.");

  const actualCipherHash = await sha256File(inputPath);
  if (actualCipherHash !== metadata.ciphertext_sha256) {
    aesKey.fill(0);
    throw new Error("Encrypted snapshot checksum mismatch.");
  }

  await mkdir(dirname(outputPath), { recursive: true, mode: 0o700 });
  const decipher = createDecipheriv(
    "aes-256-gcm",
    aesKey,
    Buffer.from(metadata.iv_b64, "base64")
  );
  decipher.setAuthTag(Buffer.from(metadata.auth_tag_b64, "base64"));

  try {
    await pipeline(
      createReadStream(inputPath),
      decipher,
      createWriteStream(outputPath, { mode: 0o600 })
    );
    const plainStat = await stat(outputPath);
    const plainHash = await sha256File(outputPath);
    if (plainHash !== metadata.plaintext_sha256 || plainStat.size !== metadata.plaintext_bytes) {
      throw new Error("Decrypted snapshot checksum or size mismatch.");
    }
  } catch (error) {
    aesKey.fill(0);
    throw error;
  }
  aesKey.fill(0);
  process.stdout.write("Decrypted AVD archive; checksum and size verified.\n");
}

async function main() {
  const [mode, input, output, metadata, extra] = process.argv.slice(2);
  if (mode === "encrypt") {
    if (!input || !output || !metadata || !extra) {
      throw new Error("Usage: encrypt <archive> <ciphertext> <metadata> <public-key-json>");
    }
    await encrypt(input, output, metadata, extra);
    return;
  }
  if (mode === "decrypt") {
    if (!input || !output || !metadata) {
      throw new Error("Usage: decrypt <ciphertext> <archive> <metadata>");
    }
    await decrypt(input, output, metadata);
    return;
  }
  throw new Error("Mode must be 'encrypt' or 'decrypt'.");
}

main().catch((error) => {
  process.stderr.write(`Session crypto error: ${error.message}\n`);
  process.exitCode = 1;
});
