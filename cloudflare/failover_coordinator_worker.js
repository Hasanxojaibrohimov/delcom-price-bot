/**
 * AIDelcom V7 — External Failover Lease Coordinator & State Sync Hub
 * Cloudflare Workers + D1 (Free Tier — $0/month)
 *
 * Implements single-owner lease fencing, fail-closed checks, primary failback
 * handover signaling, Telethon duplicate-session prevention, message/order
 * deduplication, and compressed state synchronization between Railway (primary)
 * and Northflank (standby).
 */

const DEFAULT_TTL = 45;
const MIN_TTL = 15;
const MAX_TTL = 120;
const PRIMARY_READY_WINDOW_S = 60;
const MAX_STATE_PAYLOAD_BYTES = 900_000;
const NAMESPACE_RE = /^[a-z0-9_:-]{1,64}$/;
const ALLOWED_SLOTS = new Set(["prod", "staging"]);

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

function nowSeconds() {
  return Date.now() / 1000;
}

function generateToken() {
  const bytes = new Uint8Array(32);
  crypto.getRandomValues(bytes);
  let binary = "";
  for (let i = 0; i < bytes.length; i++) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function sha256Bytes(text) {
  const data = new TextEncoder().encode(text);
  const digest = await crypto.subtle.digest("SHA-256", data);
  return new Uint8Array(digest);
}

async function sha256Hex(text) {
  const bytes = await sha256Bytes(text);
  return Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

async function timingSafeAuth(authHeader, secret) {
  if (!secret || secret.length < 32 || !authHeader) {
    return false;
  }
  const expected = `Bearer ${secret}`;
  const [a, b] = await Promise.all([sha256Bytes(authHeader), sha256Bytes(expected)]);
  return crypto.subtle.timingSafeEqual(a, b);
}

function resolveSlot(url, body) {
  const raw = (body && typeof body.slot === "string" && body.slot) || url.searchParams.get("slot") || "prod";
  return ALLOWED_SLOTS.has(raw) ? raw : null;
}

function clampTtl(raw, fallback = DEFAULT_TTL, min = MIN_TTL, max = MAX_TTL) {
  const n = Number(raw);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, Math.round(n)));
}

async function readJsonBody(request, maxBytes = 16_384) {
  const cl = Number(request.headers.get("Content-Length") || "0");
  if (cl > maxBytes) {
    throw new Error("payload_too_large");
  }
  const text = await request.text();
  if (text.length > maxBytes) {
    throw new Error("payload_too_large");
  }
  if (!text) return {};
  const parsed = JSON.parse(text);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("invalid_json");
  }
  return parsed;
}

async function handleStatus(env, slot) {
  const now = nowSeconds();
  const row = await env.FAILOVER_DB.prepare(
    "SELECT slot, owner, instance_id, role, lease_epoch, expires_at, updated_at, primary_ready, primary_ready_at, primary_session_fp, quarantine_until FROM failover_lease WHERE slot = ?1"
  )
    .bind(slot)
    .first();

  const stateRows = await env.FAILOVER_DB.prepare(
    "SELECT namespace, version, sha256, encoding, updated_by, lease_epoch, updated_at, length(payload) AS payload_bytes FROM synced_state WHERE slot = ?1 ORDER BY namespace ASC"
  )
    .bind(slot)
    .all();

  const active = Boolean(row && row.owner && Number(row.expires_at) > now);
  const ttlRemaining = active ? Math.max(0, Math.round((Number(row.expires_at) - now) * 10) / 10) : 0;
  const quarantineRemaining =
    row && Number(row.quarantine_until) > now
      ? Math.max(0, Math.round((Number(row.quarantine_until) - now) * 10) / 10)
      : 0;
  const primaryReadyFresh = Boolean(
    row && Number(row.primary_ready) === 1 && now - Number(row.primary_ready_at) <= PRIMARY_READY_WINDOW_S
  );

  const stateVersions = {};
  for (const sr of stateRows.results || []) {
    stateVersions[sr.namespace] = {
      version: sr.version,
      sha256: sr.sha256,
      encoding: sr.encoding,
      updated_by: sr.updated_by,
      lease_epoch: sr.lease_epoch,
      updated_at: sr.updated_at,
      payload_bytes: sr.payload_bytes,
    };
  }

  return jsonResponse({
    ok: true,
    slot,
    active,
    owner: active ? row.owner : null,
    instance_id: active ? row.instance_id : null,
    role: active ? row.role : null,
    lease_epoch: row ? Number(row.lease_epoch) : 0,
    ttl_remaining_s: ttlRemaining,
    quarantine_remaining_s: quarantineRemaining,
    primary_ready: primaryReadyFresh,
    handover_requested: Boolean(active && row.role !== "primary" && primaryReadyFresh),
    primary_session_fp_set: Boolean(row && row.primary_session_fp),
    state_versions: stateVersions,
    now,
  });
}

async function handleAcquire(env, slot, body) {
  const owner = typeof body.owner === "string" ? body.owner.trim() : "";
  if (!owner || owner.length > 64) {
    return jsonResponse({ granted: false, reason: "invalid_owner" }, 400);
  }
  const instanceId = typeof body.instance_id === "string" ? body.instance_id.trim().slice(0, 128) : owner;
  const role = body.role === "primary" || body.role === "standby" ? body.role : owner === "railway" ? "primary" : "standby";
  const ttl = clampTtl(body.ttl_seconds);
  const sessionFp = typeof body.session_fp === "string" ? body.session_fp.trim().slice(0, 32) : "";
  const prevToken = typeof body.token === "string" ? body.token.trim().slice(0, 128) : "";
  const now = nowSeconds();

  // Prevent AuthKeyDuplicatedError: block standby if it uses the exact same Telethon session fingerprint as primary.
  if (role === "standby" && sessionFp) {
    const cur = await env.FAILOVER_DB.prepare(
      "SELECT primary_session_fp FROM failover_lease WHERE slot = ?1"
    )
      .bind(slot)
      .first();
    if (cur && cur.primary_session_fp && cur.primary_session_fp === sessionFp) {
      return jsonResponse({
        granted: false,
        reason: "duplicate_telethon_session",
        slot,
        now,
      });
    }
  }

  const newToken = generateToken();
  const expiresAt = now + ttl;

  const updated = await env.FAILOVER_DB.prepare(
    `UPDATE failover_lease
     SET owner = ?1,
         instance_id = ?2,
         role = ?3,
         token = ?4,
         session_fp = ?5,
         lease_epoch = lease_epoch + 1,
         expires_at = ?6,
         updated_at = ?7,
         primary_ready = CASE WHEN ?3 = 'primary' THEN 0 ELSE primary_ready END,
         primary_session_fp = CASE WHEN ?3 = 'primary' AND ?5 != '' THEN ?5 ELSE primary_session_fp END
     WHERE slot = ?8
       AND ?7 >= quarantine_until
       AND (owner IS NULL OR expires_at <= ?7 OR (owner = ?1 AND token = ?9 AND ?9 != ''))
     RETURNING *`
  )
    .bind(owner, instanceId, role, newToken, sessionFp, expiresAt, now, slot, prevToken)
    .first();

  if (updated) {
    return jsonResponse({
      granted: true,
      slot,
      owner: updated.owner,
      instance_id: updated.instance_id,
      role: updated.role,
      token: updated.token,
      lease_epoch: Number(updated.lease_epoch),
      ttl_seconds: ttl,
      expires_at: Number(updated.expires_at),
      primary_ready: false,
      handover_requested: false,
      now,
    });
  }

  const current = await env.FAILOVER_DB.prepare(
    "SELECT owner, role, lease_epoch, expires_at, quarantine_until FROM failover_lease WHERE slot = ?1"
  )
    .bind(slot)
    .first();

  const reason = current && Number(current.quarantine_until) > now ? "startup_quarantine" : "busy_or_invalid";
  return jsonResponse({
    granted: false,
    reason,
    slot,
    current_owner: current && Number(current.expires_at) > now ? current.owner : null,
    lease_epoch: current ? Number(current.lease_epoch) : 0,
    ttl_remaining_s: current && Number(current.expires_at) > now ? Math.max(0, Math.round((Number(current.expires_at) - now) * 10) / 10) : 0,
    now,
  });
}

async function handleRenew(env, slot, body) {
  const owner = typeof body.owner === "string" ? body.owner.trim() : "";
  const token = typeof body.token === "string" ? body.token.trim() : "";
  if (!owner || !token || owner.length > 64 || token.length > 128) {
    return jsonResponse({ granted: false, reason: "invalid_request" }, 400);
  }
  const ttl = clampTtl(body.ttl_seconds);
  const sessionFp = typeof body.session_fp === "string" ? body.session_fp.trim().slice(0, 32) : "";
  const now = nowSeconds();
  const expiresAt = now + ttl;

  const updated = await env.FAILOVER_DB.prepare(
    `UPDATE failover_lease
     SET expires_at = ?1,
         updated_at = ?2,
         primary_session_fp = CASE WHEN role = 'primary' AND ?5 != '' THEN ?5 ELSE primary_session_fp END
     WHERE slot = ?6
       AND owner = ?3
       AND token = ?4
       AND expires_at > ?2
     RETURNING *`
  )
    .bind(expiresAt, now, owner, token, sessionFp, slot)
    .first();

  if (!updated) {
    return jsonResponse({ granted: false, reason: "busy_or_invalid", slot, now });
  }

  const primaryReadyFresh = Boolean(
    Number(updated.primary_ready) === 1 && now - Number(updated.primary_ready_at) <= PRIMARY_READY_WINDOW_S
  );
  const handoverRequested = Boolean(updated.role !== "primary" && primaryReadyFresh);

  return jsonResponse({
    granted: true,
    slot,
    owner: updated.owner,
    role: updated.role,
    token: updated.token,
    lease_epoch: Number(updated.lease_epoch),
    ttl_seconds: ttl,
    expires_at: Number(updated.expires_at),
    primary_ready: primaryReadyFresh,
    handover_requested: handoverRequested,
    now,
  });
}

async function handleRelease(env, slot, body) {
  const owner = typeof body.owner === "string" ? body.owner.trim() : "";
  const token = typeof body.token === "string" ? body.token.trim() : "";
  if (!owner || !token) {
    return jsonResponse({ released: false, reason: "invalid_request" }, 400);
  }
  const now = nowSeconds();
  const updated = await env.FAILOVER_DB.prepare(
    `UPDATE failover_lease
     SET owner = NULL,
         instance_id = NULL,
         role = NULL,
         token = NULL,
         expires_at = 0,
         updated_at = ?1
     WHERE slot = ?2
       AND owner = ?3
       AND token = ?4
     RETURNING slot, lease_epoch`
  )
    .bind(now, slot, owner, token)
    .first();

  return jsonResponse({
    released: Boolean(updated),
    slot,
    lease_epoch: updated ? Number(updated.lease_epoch) : 0,
    now,
  });
}

async function handlePrimaryReady(env, slot, body) {
  const owner = typeof body.owner === "string" ? body.owner.trim() : "railway";
  if (!owner || owner.length > 64) {
    return jsonResponse({ ok: false, reason: "invalid_owner" }, 400);
  }
  const ready = body.ready !== false;
  const sessionFp = typeof body.session_fp === "string" ? body.session_fp.trim().slice(0, 32) : "";
  const now = nowSeconds();

  const updated = await env.FAILOVER_DB.prepare(
    `UPDATE failover_lease
     SET primary_ready = ?1,
         primary_ready_at = CASE WHEN ?1 = 1 THEN ?2 ELSE 0 END,
         primary_session_fp = CASE WHEN ?3 != '' THEN ?3 ELSE primary_session_fp END
     WHERE slot = ?4
     RETURNING owner, role, lease_epoch, expires_at, primary_ready`
  )
    .bind(ready ? 1 : 0, now, sessionFp, slot)
    .first();

  const active = Boolean(updated && updated.owner && Number(updated.expires_at) > now);
  return jsonResponse({
    ok: true,
    slot,
    primary_ready: ready,
    current_owner: active ? updated.owner : null,
    current_role: active ? updated.role : null,
    lease_epoch: updated ? Number(updated.lease_epoch) : 0,
    now,
  });
}

async function handleDedupClaim(env, slot, body) {
  const key = typeof body.key === "string" ? body.key.trim() : "";
  const owner = typeof body.owner === "string" ? body.owner.trim() : "";
  const token = typeof body.token === "string" ? body.token.trim() : "";
  const leaseEpoch = Number(body.lease_epoch || 0);
  const ttl = clampTtl(body.ttl_seconds, 3600, 60, 86400);
  if (!key || key.length > 160 || !owner) {
    return jsonResponse({ claimed: false, reason: "invalid_request" }, 400);
  }
  const now = nowSeconds();

  // Fencing validation: caller must currently hold the active lease at the claimed epoch.
  const lease = await env.FAILOVER_DB.prepare(
    "SELECT owner, token, lease_epoch, expires_at FROM failover_lease WHERE slot = ?1"
  )
    .bind(slot)
    .first();

  if (
    !lease ||
    lease.owner !== owner ||
    Number(lease.expires_at) <= now ||
    (leaseEpoch > 0 && Number(lease.lease_epoch) !== leaseEpoch) ||
    (token && lease.token !== token)
  ) {
    return jsonResponse({ claimed: false, reason: "lease_not_held", slot, now });
  }

  // Expire stale claim for this key, then atomically insert.
  await env.FAILOVER_DB.prepare(
    "DELETE FROM dedup_claims WHERE slot = ?1 AND claim_key = ?2 AND expires_at <= ?3"
  )
    .bind(slot, key, now)
    .run();

  const ins = await env.FAILOVER_DB.prepare(
    `INSERT OR IGNORE INTO dedup_claims (slot, claim_key, owner, lease_epoch, created_at, expires_at)
     VALUES (?1, ?2, ?3, ?4, ?5, ?6)`
  )
    .bind(slot, key, owner, Number(lease.lease_epoch), now, now + ttl)
    .run();

  const claimed = Boolean(ins.meta && ins.meta.changes === 1);

  // Opportunistic garbage collection (~2% of claims)
  if (Math.random() < 0.02) {
    await env.FAILOVER_DB.prepare("DELETE FROM dedup_claims WHERE expires_at <= ?1").bind(now).run();
  }

  return jsonResponse({
    claimed,
    reason: claimed ? "ok" : "duplicate",
    key,
    slot,
    lease_epoch: Number(lease.lease_epoch),
    now,
  });
}

async function handlePutState(env, slot, namespace, body) {
  if (!NAMESPACE_RE.test(namespace)) {
    return jsonResponse({ ok: false, reason: "invalid_namespace" }, 400);
  }
  const owner = typeof body.owner === "string" ? body.owner.trim() : "";
  const token = typeof body.token === "string" ? body.token.trim() : "";
  const encoding = body.encoding === "gzip+base64" ? "gzip+base64" : "json";
  const payload = typeof body.payload === "string" ? body.payload : JSON.stringify(body.payload ?? {});
  if (!owner || payload.length > MAX_STATE_PAYLOAD_BYTES) {
    return jsonResponse({ ok: false, reason: "invalid_payload" }, 400);
  }
  const now = nowSeconds();

  const lease = await env.FAILOVER_DB.prepare(
    "SELECT owner, token, lease_epoch, expires_at FROM failover_lease WHERE slot = ?1"
  )
    .bind(slot)
    .first();

  if (!lease || lease.owner !== owner || lease.token !== token || Number(lease.expires_at) <= now) {
    return jsonResponse({ ok: false, reason: "lease_not_held", slot, now }, 409);
  }

  const sha = typeof body.sha256 === "string" && body.sha256.length >= 16 ? body.sha256.slice(0, 64) : await sha256Hex(payload);

  const row = await env.FAILOVER_DB.prepare(
    `INSERT INTO synced_state (slot, namespace, version, sha256, encoding, payload, updated_by, lease_epoch, updated_at)
     VALUES (?1, ?2, 1, ?3, ?4, ?5, ?6, ?7, ?8)
     ON CONFLICT(slot, namespace) DO UPDATE SET
       version = CASE WHEN synced_state.sha256 = excluded.sha256 THEN synced_state.version ELSE synced_state.version + 1 END,
       sha256 = excluded.sha256,
       encoding = excluded.encoding,
       payload = excluded.payload,
       updated_by = excluded.updated_by,
       lease_epoch = excluded.lease_epoch,
       updated_at = excluded.updated_at
     RETURNING version, sha256, updated_at`
  )
    .bind(slot, namespace, sha, encoding, payload, owner, Number(lease.lease_epoch), now)
    .first();

  return jsonResponse({
    ok: true,
    slot,
    namespace,
    version: row ? Number(row.version) : 1,
    sha256: row ? row.sha256 : sha,
    updated_at: row ? Number(row.updated_at) : now,
  });
}

async function handleGetState(env, slot, namespace, url) {
  if (!NAMESPACE_RE.test(namespace)) {
    return jsonResponse({ ok: false, reason: "invalid_namespace" }, 400);
  }
  const ifNoneMatch = (url.searchParams.get("if_none_match") || "").trim();
  const row = await env.FAILOVER_DB.prepare(
    "SELECT namespace, version, sha256, encoding, payload, updated_by, lease_epoch, updated_at FROM synced_state WHERE slot = ?1 AND namespace = ?2"
  )
    .bind(slot, namespace)
    .first();

  if (!row) {
    return jsonResponse({ ok: true, found: false, slot, namespace });
  }
  if (ifNoneMatch && row.sha256 === ifNoneMatch) {
    return jsonResponse({
      ok: true,
      found: true,
      unchanged: true,
      slot,
      namespace,
      version: Number(row.version),
      sha256: row.sha256,
      updated_by: row.updated_by,
      updated_at: Number(row.updated_at),
    });
  }
  return jsonResponse({
    ok: true,
    found: true,
    unchanged: false,
    slot,
    namespace: row.namespace,
    version: Number(row.version),
    sha256: row.sha256,
    encoding: row.encoding,
    payload: row.payload,
    updated_by: row.updated_by,
    lease_epoch: Number(row.lease_epoch),
    updated_at: Number(row.updated_at),
  });
}

async function handleStagingReset(env, slot, body) {
  if (slot !== "staging") {
    return jsonResponse({ ok: false, reason: "staging_slot_only" }, 403);
  }
  const quarantineS = Math.max(0, Math.min(60, Number(body.quarantine_seconds || 0)));
  const now = nowSeconds();
  await env.FAILOVER_DB.batch([
    env.FAILOVER_DB.prepare(
      `UPDATE failover_lease
       SET owner = NULL, instance_id = NULL, role = NULL, token = NULL,
           session_fp = '', expires_at = 0, updated_at = ?1,
           primary_ready = 0, primary_ready_at = 0, primary_session_fp = '',
           quarantine_until = ?2
       WHERE slot = 'staging'`
    ).bind(now, quarantineS > 0 ? now + quarantineS : 0),
    env.FAILOVER_DB.prepare("DELETE FROM dedup_claims WHERE slot = 'staging'"),
    env.FAILOVER_DB.prepare("DELETE FROM synced_state WHERE slot = 'staging'"),
  ]);
  return jsonResponse({ ok: true, slot: "staging", quarantine_seconds: quarantineS, now });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";

    if ((request.method === "GET" || request.method === "HEAD") && (path === "/" || path === "/health")) {
      if (request.method === "HEAD") {
        return new Response(null, { status: 200, headers: { "Cache-Control": "no-store" } });
      }
      return jsonResponse({
        ok: true,
        service: "aidelcom-failover-coordinator",
        version: "2.0.0",
      });
    }

    if (!env.FAILOVER_SHARED_SECRET || env.FAILOVER_SHARED_SECRET.length < 32) {
      return jsonResponse({ ok: false, reason: "coordinator_unconfigured" }, 503);
    }

    const authorized = await timingSafeAuth(request.headers.get("Authorization") || "", env.FAILOVER_SHARED_SECRET);
    if (!authorized) {
      return jsonResponse({ ok: false, reason: "unauthorized" }, 401);
    }

    try {
      if (request.method === "GET" && path === "/status") {
        const slot = resolveSlot(url, null);
        if (!slot) return jsonResponse({ ok: false, reason: "invalid_slot" }, 400);
        return await handleStatus(env, slot);
      }

      if (request.method === "GET" && path.startsWith("/state/")) {
        const slot = resolveSlot(url, null);
        if (!slot) return jsonResponse({ ok: false, reason: "invalid_slot" }, 400);
        const namespace = decodeURIComponent(path.slice("/state/".length));
        return await handleGetState(env, slot, namespace, url);
      }

      if (request.method === "PUT" && path.startsWith("/state/")) {
        const body = await readJsonBody(request, MAX_STATE_PAYLOAD_BYTES + 8192);
        const slot = resolveSlot(url, body);
        if (!slot) return jsonResponse({ ok: false, reason: "invalid_slot" }, 400);
        const namespace = decodeURIComponent(path.slice("/state/".length));
        return await handlePutState(env, slot, namespace, body);
      }

      if (request.method === "POST") {
        const body = await readJsonBody(request, 16_384);
        const slot = resolveSlot(url, body);
        if (!slot) return jsonResponse({ ok: false, reason: "invalid_slot" }, 400);
        if (path === "/acquire") return await handleAcquire(env, slot, body);
        if (path === "/renew") return await handleRenew(env, slot, body);
        if (path === "/release") return await handleRelease(env, slot, body);
        if (path === "/primary-ready") return await handlePrimaryReady(env, slot, body);
        if (path === "/dedup/claim") return await handleDedupClaim(env, slot, body);
        if (path === "/staging/reset") return await handleStagingReset(env, slot, body);
      }

      return jsonResponse({ ok: false, reason: "not_found" }, 404);
    } catch (err) {
      const msg = err && err.message ? String(err.message) : "internal_error";
      const status = msg === "payload_too_large" ? 413 : msg === "invalid_json" ? 400 : 500;
      console.error(JSON.stringify({ event: "coordinator_error", path, error: msg }));
      return jsonResponse({ ok: false, reason: status === 500 ? "internal_error" : msg }, status);
    }
  },
};
