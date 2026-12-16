/**
 * Server-Only HMAC-SHA256 Signing Helpers for Next.js Proxy -> FastAPI
 * Internal Embed-Config Requests (Phase 7B.1.4).
 *
 * Security invariants:
 * - Imports `node:crypto` and reads `INTERNAL_WIDGET_CONFIG_SECRET` strictly server-side.
 * - Must NEVER be imported into browser/client components.
 * - Produces the exact canonical signing string shared with Python backend verification.
 */

import crypto from "node:crypto";
import { isValidWidgetUuid, validatePublicOriginPolicy } from "@/lib/widget/csp";

export const INTERNAL_AUTH_PROTOCOL_VERSION = "v1";
export const INTERNAL_WIDGET_EMBED_CONFIG_PATH = "/api/v1/internal/widget/embed-config";
export const INTERNAL_WIDGET_HOSTED_SESSION_PATH = "/api/v1/internal/widget/hosted-session";
export const INTERNAL_TIMESTAMP_HEADER = "X-AgentDesk-Internal-Timestamp";
export const INTERNAL_NONCE_HEADER = "X-AgentDesk-Internal-Nonce";
export const INTERNAL_SIGNATURE_HEADER = "X-AgentDesk-Internal-Signature";
export const MIN_INTERNAL_WIDGET_SECRET_LENGTH = 32;

export const VERIFIED_WIDGET_CONTEXT_HEADER = "x-agentdesk-verified-widget-context";
export const WIDGET_PAGE_CONTEXT_PURPOSE = "widget-page-context";
export const WIDGET_PAGE_CONTEXT_TTL_SECONDS = 30;
export const WIDGET_PAGE_CONTEXT_MAX_TTL_SECONDS = 60;
export const WIDGET_PAGE_CONTEXT_MAX_BYTES = 8192;

const BASE64URL_RE = /^[A-Za-z0-9_-]+$/;
const HEX_SIG_RE = /^[0-9a-f]{64}$/;
const NONCE_RE = /^[A-Za-z0-9_-]{24,128}$/;

export interface InternalCanonicalMessageParams {
  method?: string;
  path?: string;
  publicWidgetId: string;
  timestamp: number | string;
  nonce: string;
}

export interface SignedInternalHeadersOptions {
  method?: string;
  path?: string;
  timestampSeconds?: number;
  nonce?: string;
  secretOverride?: string;
}

/**
 * Resolves and validates the server-only INTERNAL_WIDGET_CONFIG_SECRET.
 * Never inspects NEXT_PUBLIC_* variables. Returns null if missing or weak.
 */
export function resolveServerInternalWidgetSecret(secretOverride?: string): string | null {
  const raw = secretOverride ?? process.env.INTERNAL_WIDGET_CONFIG_SECRET;
  if (typeof raw !== "string") {
    return null;
  }
  const trimmed = raw.trim();
  if (trimmed.length < MIN_INTERNAL_WIDGET_SECRET_LENGTH) {
    return null;
  }
  return trimmed;
}

/**
 * Generates a cryptographically random URL-safe nonce (>= 32 chars, [A-Za-z0-9_-]).
 */
export function generateInternalRequestNonce(): string {
  return crypto.randomBytes(24).toString("base64url");
}

/**
 * Builds the exact canonical message verified by FastAPI:
 * `v1\nGET\n/api/v1/internal/widget/embed-config\n<canonical-public-widget-uuid>\n<unix-timestamp>\n<nonce>`
 */
export function buildInternalEmbedConfigCanonicalMessage(
  params: InternalCanonicalMessageParams
): string {
  const method = (params.method ?? "GET").trim().toUpperCase();
  const path = (params.path ?? INTERNAL_WIDGET_EMBED_CONFIG_PATH).trim();
  const widgetId = params.publicWidgetId.trim().toLowerCase();
  const timestamp = String(params.timestamp).trim();
  const nonce = params.nonce.trim();

  return (
    `${INTERNAL_AUTH_PROTOCOL_VERSION}\n` +
    `${method}\n` +
    `${path}\n` +
    `${widgetId}\n` +
    `${timestamp}\n` +
    `${nonce}`
  );
}

/**
 * Signs an internal embed-config request using HMAC-SHA256 lowercase hex digest.
 */
export function signInternalEmbedConfigRequest(
  params: InternalCanonicalMessageParams & { secret: string }
): string {
  const canonicalMessage = buildInternalEmbedConfigCanonicalMessage(params);
  return crypto
    .createHmac("sha256", params.secret)
    .update(canonicalMessage, "utf8")
    .digest("hex");
}

/**
 * Generates fresh signed authentication headers for a single internal proxy fetch.
 * Returns null if INTERNAL_WIDGET_CONFIG_SECRET is missing or shorter than 32 characters.
 */
export function createSignedInternalEmbedConfigHeaders(
  publicWidgetId: string,
  options: SignedInternalHeadersOptions = {}
): Record<string, string> | null {
  const secret = resolveServerInternalWidgetSecret(options.secretOverride);
  if (!secret) {
    return null;
  }

  const timestamp =
    options.timestampSeconds !== undefined
      ? Math.trunc(options.timestampSeconds)
      : Math.floor(Date.now() / 1000);
  const nonce = options.nonce ?? generateInternalRequestNonce();
  const signature = signInternalEmbedConfigRequest({
    secret,
    method: options.method,
    path: options.path,
    publicWidgetId,
    timestamp,
    nonce,
  });

  return {
    [INTERNAL_TIMESTAMP_HEADER]: String(timestamp),
    [INTERNAL_NONCE_HEADER]: nonce,
    [INTERNAL_SIGNATURE_HEADER]: signature,
  };
}

// =====================================================================
// Verified Widget Page Context Handoff (Proxy -> /widget/embed RSC)
// =====================================================================

export interface VerifiedWidgetPageContext {
  widgetId: string;
  verifiedParentOrigin: string;
  businessName: string;
  greeting: string | null;
  languagePriority: string[];
  chatEnabled: boolean;
  issuedAt: number;
  expiresAt: number;
  nonce: string;
}

export interface CreateWidgetPageContextOptions {
  widgetId: string;
  verifiedParentOrigin: string;
  businessName: string;
  greeting: string | null;
  languagePriority: string[];
  chatEnabled: boolean;
  issuedAtSeconds?: number;
  ttlSeconds?: number;
  nonce?: string;
  environment?: string;
  secretOverride?: string;
}

export interface VerifyWidgetPageContextOptions {
  expectedWidgetId: string | null | undefined;
  expectedParentOrigin: string | null | undefined;
  nowSeconds?: number;
  environment?: string;
  secretOverride?: string;
}

function buildWidgetPageContextSigningInput(encodedPayload: string): string {
  return `${INTERNAL_AUTH_PROTOCOL_VERSION}\n${WIDGET_PAGE_CONTEXT_PURPOSE}\n${encodedPayload}`;
}

/**
 * Serializes and HMAC-signs sanitized verified widget context for internal forwarding
 * from `proxy.ts` to `app/(widget)/widget/embed/page.tsx`.
 * Uses purpose-separated canonical format: `v1\nwidget-page-context\n<base64url-payload>`.
 */
export function createSignedWidgetPageContextHeader(
  options: CreateWidgetPageContextOptions
): string | null {
  const secret = resolveServerInternalWidgetSecret(options.secretOverride);
  if (!secret || !isValidWidgetUuid(options.widgetId)) {
    return null;
  }

  const verifiedOrigin = validatePublicOriginPolicy(
    options.verifiedParentOrigin,
    options.environment
  );
  if (!verifiedOrigin) {
    return null;
  }

  const businessName =
    typeof options.businessName === "string" ? options.businessName.trim() : "";
  if (!businessName || businessName.length > 255) {
    return null;
  }

  const greeting = options.greeting;
  if (greeting !== null && (typeof greeting !== "string" || greeting.length > 2000)) {
    return null;
  }

  if (
    !Array.isArray(options.languagePriority) ||
    options.languagePriority.length > 10 ||
    !options.languagePriority.every(
      (item) => typeof item === "string" && item.trim().length > 0 && item.trim().length <= 32
    )
  ) {
    return null;
  }

  const issuedAt =
    options.issuedAtSeconds !== undefined
      ? Math.trunc(options.issuedAtSeconds)
      : Math.floor(Date.now() / 1000);
  const ttl = options.ttlSeconds ?? WIDGET_PAGE_CONTEXT_TTL_SECONDS;
  if (!Number.isInteger(ttl) || ttl <= 0 || ttl > WIDGET_PAGE_CONTEXT_MAX_TTL_SECONDS) {
    return null;
  }
  const expiresAt = issuedAt + ttl;

  const nonce = options.nonce ?? generateInternalRequestNonce();
  if (!NONCE_RE.test(nonce)) {
    return null;
  }

  const payload: VerifiedWidgetPageContext = {
    widgetId: options.widgetId.trim().toLowerCase(),
    verifiedParentOrigin: verifiedOrigin,
    businessName,
    greeting,
    languagePriority: options.languagePriority.map((item) => item.trim().toLowerCase()),
    chatEnabled: Boolean(options.chatEnabled),
    issuedAt,
    expiresAt,
    nonce,
  };

  const jsonPayload = JSON.stringify(payload);
  if (Buffer.byteLength(jsonPayload, "utf8") > WIDGET_PAGE_CONTEXT_MAX_BYTES) {
    return null;
  }

  const encodedPayload = Buffer.from(jsonPayload, "utf8").toString("base64url");
  const signingInput = buildWidgetPageContextSigningInput(encodedPayload);
  const signature = crypto
    .createHmac("sha256", secret)
    .update(signingInput, "utf8")
    .digest("hex");

  const token = `${encodedPayload}.${signature}`;
  if (token.length > WIDGET_PAGE_CONTEXT_MAX_BYTES) {
    return null;
  }
  return token;
}

/**
 * Verifies the internal signed context header inside `/widget/embed` Server Component.
 * Fails closed (returns null) on missing/weak secret, tampered HMAC, expired/future
 * timestamps, malformed JSON/base64url, oversized payload, or query mismatch.
 */
export function verifySignedWidgetPageContextHeader(
  rawHeader: string | null | undefined,
  options: VerifyWidgetPageContextOptions
): VerifiedWidgetPageContext | null {
  if (
    typeof rawHeader !== "string" ||
    !rawHeader ||
    rawHeader.length > WIDGET_PAGE_CONTEXT_MAX_BYTES ||
    /\s/.test(rawHeader)
  ) {
    return null;
  }

  const dotIdx = rawHeader.indexOf(".");
  if (dotIdx <= 0 || dotIdx !== rawHeader.lastIndexOf(".")) {
    return null;
  }

  const encodedPayload = rawHeader.slice(0, dotIdx);
  const actualHexSig = rawHeader.slice(dotIdx + 1);
  if (!BASE64URL_RE.test(encodedPayload) || !HEX_SIG_RE.test(actualHexSig)) {
    return null;
  }

  const secret = resolveServerInternalWidgetSecret(options.secretOverride);
  if (!secret) {
    return null;
  }

  const expectedHexSig = crypto
    .createHmac("sha256", secret)
    .update(buildWidgetPageContextSigningInput(encodedPayload), "utf8")
    .digest("hex");

  const actualBuf = Buffer.from(actualHexSig, "hex");
  const expectedBuf = Buffer.from(expectedHexSig, "hex");
  if (
    actualBuf.length !== expectedBuf.length ||
    !crypto.timingSafeEqual(actualBuf, expectedBuf)
  ) {
    return null;
  }

  let parsed: unknown;
  try {
    const decodedBytes = Buffer.from(encodedPayload, "base64url");
    if (decodedBytes.length === 0 || decodedBytes.length > WIDGET_PAGE_CONTEXT_MAX_BYTES) {
      return null;
    }
    parsed = JSON.parse(decodedBytes.toString("utf8"));
  } catch {
    return null;
  }

  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return null;
  }

  const record = parsed as Record<string, unknown>;
  const expectedKeys = [
    "widgetId",
    "verifiedParentOrigin",
    "businessName",
    "greeting",
    "languagePriority",
    "chatEnabled",
    "issuedAt",
    "expiresAt",
    "nonce",
  ];
  const keys = Object.keys(record);
  if (
    keys.length !== expectedKeys.length ||
    !expectedKeys.every((k) => Object.prototype.hasOwnProperty.call(record, k))
  ) {
    return null;
  }

  if (!isValidWidgetUuid(record.widgetId) || !isValidWidgetUuid(options.expectedWidgetId)) {
    return null;
  }
  const widgetId = record.widgetId.trim().toLowerCase();
  if (widgetId !== options.expectedWidgetId.trim().toLowerCase()) {
    return null;
  }

  const verifiedOrigin = validatePublicOriginPolicy(
    record.verifiedParentOrigin,
    options.environment
  );
  const expectedNormalizedOrigin = validatePublicOriginPolicy(
    options.expectedParentOrigin,
    options.environment
  );
  if (!verifiedOrigin || !expectedNormalizedOrigin || verifiedOrigin !== expectedNormalizedOrigin) {
    return null;
  }

  if (
    typeof record.businessName !== "string" ||
    !record.businessName.trim() ||
    record.businessName.trim().length > 255
  ) {
    return null;
  }
  if (
    record.greeting !== null &&
    (typeof record.greeting !== "string" || record.greeting.length > 2000)
  ) {
    return null;
  }
  if (
    !Array.isArray(record.languagePriority) ||
    record.languagePriority.length > 10 ||
    !record.languagePriority.every(
      (item) => typeof item === "string" && item.trim().length > 0 && item.trim().length <= 32
    )
  ) {
    return null;
  }
  if (typeof record.chatEnabled !== "boolean") {
    return null;
  }
  if (typeof record.nonce !== "string" || !NONCE_RE.test(record.nonce)) {
    return null;
  }

  if (
    typeof record.issuedAt !== "number" ||
    !Number.isInteger(record.issuedAt) ||
    typeof record.expiresAt !== "number" ||
    !Number.isInteger(record.expiresAt)
  ) {
    return null;
  }

  const now =
    options.nowSeconds !== undefined
      ? Math.trunc(options.nowSeconds)
      : Math.floor(Date.now() / 1000);

  if (record.issuedAt > now || record.expiresAt <= record.issuedAt) {
    return null;
  }
  if (record.expiresAt - record.issuedAt > WIDGET_PAGE_CONTEXT_MAX_TTL_SECONDS) {
    return null;
  }
  if (now > record.expiresAt) {
    return null;
  }

  return {
    widgetId,
    verifiedParentOrigin: verifiedOrigin,
    businessName: record.businessName.trim(),
    greeting: record.greeting,
    languagePriority: record.languagePriority.map((item) => item.trim().toLowerCase()),
    chatEnabled: record.chatEnabled,
    issuedAt: record.issuedAt,
    expiresAt: record.expiresAt,
    nonce: record.nonce,
  };
}
