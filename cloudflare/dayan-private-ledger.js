const EXPECTED = {
  issuer: "https://token.actions.githubusercontent.com",
  audience: "dayan-private-ledger",
  repository: "Mehran0960/Dayan",
  ref: "refs/heads/main",
  actor: "Mehran0960",
  workflowRefs: [
    "Mehran0960/Dayan/.github/workflows/dayan-read-only-check.yml@refs/heads/main",
    "Mehran0960/Dayan/.github/workflows/dayan-private-revenue-sync.yml@refs/heads/main",
    "Mehran0960/Dayan/.github/workflows/dayan-product-catalog-scan.yml@refs/heads/main",
    "Mehran0960/Dayan/.github/workflows/dayan-content-asset-index.yml@refs/heads/main",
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

function cleanText(value, maxLength) {
  if (typeof value !== "string") return null;
  const text = value.trim();
  return text ? text.slice(0, maxLength) : null;
}

function safeNullableInteger(value) {
  if (value === null || value === undefined || value === "") return null;
  const number = Number(value);
  if (!Number.isFinite(number) || number < 0 || number > Number.MAX_SAFE_INTEGER) return null;
  return Math.trunc(number);
}

function cleanCatalogProduct(item) {
  if (!item || typeof item !== "object" || Array.isArray(item)) return null;
  const productId = cleanText(String(item.product_id || ""), 80);
  const shopDomain = cleanText(String(item.shop_domain || ""), 253)?.toLowerCase() || null;
  if (!productId || !shopDomain ||
      !/^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$/.test(shopDomain) ||
      shopDomain.includes("..")) return null;

  const discountPercent = safeNullableInteger(item.discount_percent);
  const categories = Array.isArray(item.search_categories)
    ? [...new Set(item.search_categories.map((value) => cleanText(value, 40)).filter(Boolean))].slice(0, 12)
    : [];

  let affiliateShortUrl = null;
  const rawAffiliateUrl = cleanText(item.affiliate_short_url, 1024);
  if (rawAffiliateUrl) {
    try {
      const parsed = new URL(rawAffiliateUrl);
      if (parsed.protocol === "https:" && parsed.hostname &&
          !parsed.username && !parsed.password &&
          parsed.hostname.toLowerCase() !== "localhost") {
        affiliateShortUrl = parsed.toString();
      }
    } catch {
      affiliateShortUrl = null;
    }
  }

  let affiliateProductUrl = null;
  const rawProductUrl = cleanText(item.affiliate_product_url, 1024);
  if (rawProductUrl) {
    try {
      const parsed = new URL(rawProductUrl);
      if (parsed.protocol === "https:" &&
          parsed.hostname.toLowerCase() === shopDomain &&
          parsed.pathname === `/fastcart/${productId}` &&
          !parsed.username && !parsed.password &&
          !parsed.search && !parsed.hash) {
        affiliateProductUrl = parsed.toString();
      }
    } catch {
      affiliateProductUrl = null;
    }
  }

  return {
    product_id: productId,
    shop_domain: shopDomain,
    title: cleanText(item.title, 220),
    brand: cleanText(item.brand, 100),
    category: cleanText(item.category, 100),
    price_toman: safeNullableInteger(item.price_toman),
    discount_price_toman: safeNullableInteger(item.discount_price_toman),
    discount_percent: discountPercent !== null && discountPercent <= 100 ? discountPercent : null,
    discount_expiration: cleanText(item.discount_expiration, 80),
    min_count: safeNullableInteger(item.min_count),
    max_count: safeNullableInteger(item.max_count),
    search_categories: categories,
    campaign_code_match: item.campaign_code_match === true,
    affiliate_short_url: affiliateShortUrl,
    affiliate_product_url: affiliateProductUrl,
    affiliate_link_status: affiliateProductUrl
      ? "generated_direct_fastcart"
      : affiliateShortUrl
        ? "generated_by_dayan_banner_endpoint"
        : "not_generated",
    commission_toman: null,
    commission_status: "unknown",
    sales_attribution_status: "not_available",
  };
}

async function handleCatalogIngest(request, env) {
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
  if (!body || typeof body !== "object" || Array.isArray(body) || !body.scan) {
    return json({ ok: false, error: "invalid_payload" }, 400);
  }

  const scan = body.scan;
  const scanId = String(scan.scan_id || "");
  if (!/^catalog:[0-9TZ:-]{8,40}$/.test(scanId)) {
    return json({ ok: false, error: "invalid_scan_id" }, 400);
  }
  const capturedAt = cleanText(scan.captured_at, 40);
  if (!capturedAt || !Number.isFinite(Date.parse(capturedAt))) {
    return json({ ok: false, error: "invalid_captured_at" }, 400);
  }
  const totalShops = safeInteger(scan.total_shop_count, 0);
  const scannedShops = safeInteger(scan.scanned_shop_count, 0);
  const productsInput = Array.isArray(scan.products) ? scan.products : null;
  if (totalShops < 1 || scannedShops < 1 || scannedShops > totalShops ||
      !productsInput || productsInput.length > 500) {
    return json({ ok: false, error: "invalid_scan_counts" }, 400);
  }

  const products = productsInput.map(cleanCatalogProduct).filter(Boolean);
  const selectedShops = Array.isArray(scan.selected_shops)
    ? [...new Set(scan.selected_shops.map((value) => cleanText(value, 253)).filter(Boolean))].slice(0, 10)
    : [];
  const qualityInput = safeJsonObject(scan.quality);
  const affiliateLinkInput = safeJsonObject(qualityInput.personal_affiliate_links);
  const shortUrlStatesInput = safeJsonObject(affiliateLinkInput.short_url_field_states);
  const safeErrorLabels = Array.isArray(affiliateLinkInput.safe_error_labels)
    ? [...new Set(affiliateLinkInput.safe_error_labels
      .map((value) => cleanText(value, 180))
      .filter(Boolean))].slice(0, 8)
    : [];
  const shopDomains = Array.isArray(qualityInput.shop_domains)
    ? [...new Set(qualityInput.shop_domains
      .map((value) => cleanText(value, 253)?.toLowerCase())
      .filter((value) => value &&
        /^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$/.test(value) &&
        !value.includes("..")))].slice(0, 40)
    : [];
  const quality = {
    stop_reason: cleanText(qualityInput.stop_reason, 40),
    products_truncated: qualityInput.products_truncated === true,
    legacy_sales_used: false,
    commission_status: "unknown_until_panel_field_mapping",
    sales_attribution_status: "not_available_from_product_search",
    campaign_code_matches: safeInteger(qualityInput.campaign_code_matches, 0),
    shop_domains: shopDomains,
    targeted_codes_considered: safeInteger(qualityInput.targeted_codes_considered, 0),
    targeted_code_searches: safeInteger(qualityInput.targeted_code_searches, 0),
    shop_coverage_percent: Math.max(0, Math.min(100, Number(qualityInput.shop_coverage_percent) || 0)),
    full_shop_cycle_slots: safeInteger(qualityInput.full_shop_cycle_slots, 0),
    full_shop_cycle_estimated_hours: safeInteger(qualityInput.full_shop_cycle_estimated_hours, 0),
    personal_affiliate_links: {
      status: cleanText(affiliateLinkInput.status, 60),
      method: cleanText(affiliateLinkInput.method, 120),
      direct_links_generated: safeInteger(affiliateLinkInput.direct_links_generated, 0),
      banner_filters_available: safeInteger(affiliateLinkInput.banner_filters_available, 0),
      banner_requests: safeInteger(affiliateLinkInput.banner_requests, 0),
      banner_requests_failed: safeInteger(affiliateLinkInput.banner_requests_failed, 0),
      banner_rows: safeInteger(affiliateLinkInput.banner_rows, 0),
      rows_with_product_id: safeInteger(affiliateLinkInput.rows_with_product_id, 0),
      rows_with_short_url: safeInteger(affiliateLinkInput.rows_with_short_url, 0),
      rows_with_errors: safeInteger(affiliateLinkInput.rows_with_errors, 0),
      short_url_field_states: {
        missing: safeInteger(shortUrlStatesInput.missing, 0),
        null: safeInteger(shortUrlStatesInput.null, 0),
        empty: safeInteger(shortUrlStatesInput.empty, 0),
        invalid: safeInteger(shortUrlStatesInput.invalid, 0),
        valid: safeInteger(shortUrlStatesInput.valid, 0),
      },
      safe_error_labels: safeErrorLabels,
      links_generated: safeInteger(affiliateLinkInput.links_generated, 0),
    },
  };

  const windowId = cleanText(scan.window_id, 40) || scanId.slice("catalog:".length);
  const queryCount = safeInteger(scan.query_count, 0);
  const queriesCompleted = safeInteger(scan.queries_completed, 0);
  const queriesFailed = safeInteger(scan.queries_failed, 0);
  const resultRows = safeInteger(scan.result_rows_count, 0);
  const uniqueProducts = safeInteger(scan.unique_products_count, products.length);

  try {
    const replay = await env.DB.prepare(
      "INSERT OR IGNORE INTO dayan_oidc_replays (jti, expires_at) VALUES (?, ?)"
    ).bind(claims.jti, safeInteger(claims.exp)).run();

    if (!replay.success || Number(replay.meta?.changes || 0) !== 1) {
      return json({ ok: false, error: "replayed_token" }, 401);
    }

    await env.DB.prepare(`
      INSERT INTO dayan_product_catalog_scans (
        scan_id, captured_at, window_id, total_shop_count, scanned_shop_count,
        query_count, queries_completed, queries_failed, result_rows_count,
        unique_products_count, selected_shops_json, products_json, quality_json
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(scan_id) DO UPDATE SET
        captured_at=excluded.captured_at,
        window_id=excluded.window_id,
        total_shop_count=excluded.total_shop_count,
        scanned_shop_count=excluded.scanned_shop_count,
        query_count=excluded.query_count,
        queries_completed=excluded.queries_completed,
        queries_failed=excluded.queries_failed,
        result_rows_count=excluded.result_rows_count,
        unique_products_count=excluded.unique_products_count,
        selected_shops_json=excluded.selected_shops_json,
        products_json=excluded.products_json,
        quality_json=excluded.quality_json
    `).bind(
      scanId,
      capturedAt,
      windowId,
      totalShops,
      scannedShops,
      queryCount,
      queriesCompleted,
      queriesFailed,
      resultRows,
      uniqueProducts,
      JSON.stringify(selectedShops),
      JSON.stringify(products),
      JSON.stringify(quality),
    ).run();

    const retentionCutoff = new Date(Date.now() - 90 * 24 * 60 * 60 * 1000).toISOString();
    await env.DB.prepare("DELETE FROM dayan_product_catalog_scans WHERE captured_at < ?")
      .bind(retentionCutoff).run();
    await env.DB.prepare("DELETE FROM dayan_oidc_replays WHERE expires_at < ?")
      .bind(Math.floor(Date.now() / 1000)).run();

    return json({
      ok: true,
      stored: true,
      scan_id: scanId,
      products_stored: products.length,
    });
  } catch {
    return json({ ok: false, error: "storage_failed" }, 503);
  }
}



function cleanStringList(value, pattern, limit = 20) {
  if (!Array.isArray(value)) return [];
  const output = [];
  for (const item of value) {
    if (typeof item !== "string") continue;
    const candidate = item.trim();
    if (candidate.length > 100 || !pattern.test(candidate) || output.includes(candidate)) continue;
    output.push(candidate);
    if (output.length >= limit) break;
  }
  return output;
}

function cleanMentionList(value) {
  if (!Array.isArray(value)) return [];
  return value.slice(0, 20).map((item) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) return null;
    const amount = safeNullableInteger(item.amount);
    const currency = item.currency === "IRR" ? "IRR" : (item.currency === "TOMAN" ? "TOMAN" : null);
    if (amount === null || amount < 1 || !currency) return null;
    return { amount, currency };
  }).filter(Boolean);
}

function cleanAssetCaption(value) {
  const caption = cleanText(value, 5000) || "";
  return caption
    .replace(/https?:\/\/\S+/gi, "[link removed; create your own referral link]")
    .replace(/www\.\S+/gi, "[link removed; create your own referral link]")
    .replace(/\b(?:[a-z0-9-]+\.)+(?:ir|com|net|org|shop|co)(?:\/\S*)?/gi,
      "[link removed; create your own referral link]")
    .replace(/\s+/g, " ")
    .trim();
}

function cleanContentAsset(item, capturedAt) {
  if (!item || typeof item !== "object" || Array.isArray(item)) return null;
  const channel = cleanText(item.channel, 32);
  const postId = cleanText(String(item.post_id || ""), 20);
  if (channel !== "Dayan_video" || !postId || !/^\d{1,20}$/.test(postId)) return null;

  const permalink = cleanText(item.permalink, 200);
  if (permalink !== "https://t.me/Dayan_video/" + postId) return null;

  const mediaTypes = new Set(["video", "image", "document", "audio", "mixed", "unknown"]);
  const mediaType = mediaTypes.has(item.media_type) ? item.media_type : "unknown";
  const postedAt = cleanText(item.posted_at, 50);
  const postedAtSafe = postedAt && Number.isFinite(Date.parse(postedAt)) ? postedAt : null;
  const flagsInput = safeJsonObject(item.campaign_flags);
  const discounts = Array.isArray(item.discount_percentages)
    ? [...new Set(item.discount_percentages.map((value) => safeInteger(value, -1))
      .filter((value) => value >= 1 && value <= 100))].slice(0, 20)
    : [];

  const campaignFlags = {
    has_purchase_call_to_action: flagsInput.has_purchase_call_to_action === true,
    has_urgency_language: flagsInput.has_urgency_language === true,
    time_sensitive_or_old: flagsInput.time_sensitive_or_old === true,
    product_code_or_campaign_found: flagsInput.product_code_or_campaign_found === true,
    product_match_status: "unverified",
    commission_status: "unverified",
    price_and_stock_check_required: true,
    personal_referral_link_required: true,
    sales_attribution_status: "not_available",
    reuse_status: "review_required",
    media_file_downloaded: false,
    media_access_method: "open_original_telegram_post",
  };

  return {
    channel,
    post_id: postId,
    first_seen_at: capturedAt,
    last_seen_at: capturedAt,
    posted_at: postedAtSafe,
    permalink,
    media_type: mediaType,
    views: safeNullableInteger(item.views),
    caption_template: cleanAssetCaption(item.caption_template),
    product_codes_json: JSON.stringify(cleanStringList(item.product_codes, /^\d{4,8}$/)),
    campaign_slugs_json: JSON.stringify(cleanStringList(item.campaign_slugs, /^[A-Za-z0-9_-]{3,100}$/)),
    category: cleanText(item.category, 100),
    price_mentions_json: JSON.stringify(cleanMentionList(item.price_mentions)),
    commission_mentions_json: JSON.stringify(cleanMentionList(item.commission_mentions)),
    discount_percentages_json: JSON.stringify(discounts),
    campaign_flags_json: JSON.stringify(campaignFlags),
  };
}

async function handleContentIndexState(request, env) {
  const authorization = request.headers.get("authorization") || "";
  const match = authorization.match(/^Bearer\s+(.+)$/i);
  if (!match) return json({ ok: false, error: "unauthorized" }, 401);
  const claims = await verifyGitHubOidc(match[1]);
  if (!claims) return json({ ok: false, error: "unauthorized" }, 401);

  try {
    const state = await env.DB.prepare(
      "SELECT channel, next_before, backfill_complete, pages_scanned, last_batch_at FROM dayan_content_index_state WHERE channel=?"
    ).bind("Dayan_video").first();
    return json({
      ok: true,
      state: state ? {
        channel: state.channel,
        next_before: state.next_before,
        backfill_complete: Number(state.backfill_complete) === 1,
        pages_scanned: safeInteger(state.pages_scanned, 0),
        last_batch_at: state.last_batch_at,
      } : null,
    });
  } catch {
    return json({ ok: false, error: "state_read_failed" }, 503);
  }
}

async function handleContentAssetIngest(request, env) {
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
  if (!body || typeof body !== "object" || Array.isArray(body) ||
      !Array.isArray(body.assets) || body.assets.length < 1 || body.assets.length > 50) {
    return json({ ok: false, error: "invalid_payload" }, 400);
  }

  const capturedAtInput = cleanText(body.captured_at, 50);
  const capturedAt = capturedAtInput && Number.isFinite(Date.parse(capturedAtInput))
    ? capturedAtInput
    : new Date().toISOString();
  const assets = body.assets.map((item) => cleanContentAsset(item, capturedAt)).filter(Boolean);
  if (assets.length !== body.assets.length) {
    return json({ ok: false, error: "invalid_asset_record" }, 400);
  }

  const statements = [
    env.DB.prepare(
      "INSERT OR IGNORE INTO dayan_oidc_replays (jti, expires_at) VALUES (?, ?)"
    ).bind(claims.jti, safeInteger(claims.exp)),
  ];

  const upsertSql = [
    "INSERT INTO dayan_content_assets (channel, post_id, first_seen_at, last_seen_at, posted_at, permalink, media_type, views, caption_template, product_codes_json, campaign_slugs_json, category, price_mentions_json, commission_mentions_json, discount_percentages_json, campaign_flags_json)",
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    "ON CONFLICT(channel, post_id) DO UPDATE SET",
    "last_seen_at=excluded.last_seen_at,",
    "posted_at=COALESCE(excluded.posted_at, dayan_content_assets.posted_at),",
    "permalink=excluded.permalink,",
    "media_type=CASE WHEN excluded.media_type='unknown' THEN dayan_content_assets.media_type ELSE excluded.media_type END,",
    "views=COALESCE(excluded.views, dayan_content_assets.views),",
    "caption_template=CASE WHEN excluded.caption_template='' THEN dayan_content_assets.caption_template ELSE excluded.caption_template END,",
    "product_codes_json=CASE WHEN excluded.product_codes_json='[]' THEN dayan_content_assets.product_codes_json ELSE excluded.product_codes_json END,",
    "campaign_slugs_json=CASE WHEN excluded.campaign_slugs_json='[]' THEN dayan_content_assets.campaign_slugs_json ELSE excluded.campaign_slugs_json END,",
    "category=COALESCE(excluded.category, dayan_content_assets.category),",
    "price_mentions_json=CASE WHEN excluded.price_mentions_json='[]' THEN dayan_content_assets.price_mentions_json ELSE excluded.price_mentions_json END,",
    "commission_mentions_json=CASE WHEN excluded.commission_mentions_json='[]' THEN dayan_content_assets.commission_mentions_json ELSE excluded.commission_mentions_json END,",
    "discount_percentages_json=CASE WHEN excluded.discount_percentages_json='[]' THEN dayan_content_assets.discount_percentages_json ELSE excluded.discount_percentages_json END,",
    "campaign_flags_json=excluded.campaign_flags_json"
  ].join(" ");

  for (const asset of assets) {
    statements.push(env.DB.prepare(upsertSql).bind(
      asset.channel,
      asset.post_id,
      asset.first_seen_at,
      asset.last_seen_at,
      asset.posted_at,
      asset.permalink,
      asset.media_type,
      asset.views,
      asset.caption_template,
      asset.product_codes_json,
      asset.campaign_slugs_json,
      asset.category,
      asset.price_mentions_json,
      asset.commission_mentions_json,
      asset.discount_percentages_json,
      asset.campaign_flags_json,
    ));
  }

  const batchIndex = safeInteger(body.batch_index, 1);
  const batchCount = safeInteger(body.batch_count, 1);
  const stateInput = safeJsonObject(body.index_state);
  if (batchIndex < 1 || batchCount < 1 || batchIndex > batchCount) {
    return json({ ok: false, error: "invalid_batch_index" }, 400);
  }
  if (batchIndex === batchCount && Object.keys(stateInput).length > 0) {
    const cursorValue = stateInput.next_before;
    const nextBefore = cursorValue === null || cursorValue === undefined || cursorValue === ""
      ? null
      : (typeof cursorValue === "string" && /^\d{1,20}$/.test(cursorValue) ? cursorValue : "__invalid__");
    if (nextBefore === "__invalid__") {
      return json({ ok: false, error: "invalid_next_cursor" }, 400);
    }
    const backfillComplete = stateInput.backfill_complete === true || nextBefore === null;
    const pagesScanned = safeInteger(stateInput.pages_scanned, 0);
    statements.push(env.DB.prepare(
      "INSERT INTO dayan_content_index_state (channel, next_before, backfill_complete, pages_scanned, last_batch_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(channel) DO UPDATE SET next_before=excluded.next_before, backfill_complete=excluded.backfill_complete, pages_scanned=excluded.pages_scanned, last_batch_at=excluded.last_batch_at"
    ).bind(
      "Dayan_video",
      nextBefore,
      backfillComplete ? 1 : 0,
      pagesScanned,
      capturedAt,
    ));
  }

  try {
    const results = await env.DB.batch(statements);
    const replay = results[0];
    if (!replay?.success || Number(replay.meta?.changes || 0) !== 1) {
      return json({ ok: false, error: "replayed_token" }, 401);
    }
    if (results.some((result) => !result?.success)) {
      return json({ ok: false, error: "storage_failed" }, 503);
    }

    const retentionCutoff = new Date(Date.now() - 3 * 365 * 24 * 60 * 60 * 1000).toISOString();
    await env.DB.prepare("DELETE FROM dayan_content_assets WHERE last_seen_at < ?")
      .bind(retentionCutoff).run();
    await env.DB.prepare("DELETE FROM dayan_oidc_replays WHERE expires_at < ?")
      .bind(Math.floor(Date.now() / 1000)).run();

    return json({
      ok: true,
      stored: true,
      assets_stored: assets.length,
      batch_count: safeInteger(body.batch_count, 1),
    });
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
    if (request.method === "POST" && url.pathname === "/catalog/ingest") {
      return handleCatalogIngest(request, env);
    }
    if (request.method === "GET" && url.pathname === "/content/state") {
      return handleContentIndexState(request, env);
    }
    if (request.method === "POST" && url.pathname === "/content/ingest") {
      return handleContentAssetIngest(request, env);
    }
    return json({ ok: false, error: "not_found" }, 404);
  },
};
