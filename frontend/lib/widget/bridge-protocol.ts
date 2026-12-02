/**
 * Typed Versioned postMessage Protocol & Validation Helpers
 * for Parent-Loader <-> AgentDesk-Hosted Iframe Communication (Phase 7B.3.1).
 *
 * Security invariants:
 * - Browser-safe pure TypeScript (zero Node secrets, zero `node:crypto`).
 * - Strict discriminated envelope: `{ source: "agentdesk-widget", version: 1, type, payload }`.
 * - Rejects arrays, non-plain objects, extra keys, oversized frames (>16 KB),
 *   invalid UUIDs/timestamps, and any secret/auth/transport property names.
 * - Provides deterministic single-use handshake challenge schema & verification.
 */

export const WIDGET_BRIDGE_SOURCE = "agentdesk-widget" as const;
export const WIDGET_BRIDGE_VERSION = 1 as const;
export const WIDGET_BRIDGE_MAX_BYTES = 16 * 1024; // 16 KB UTF-8 limit
export const WIDGET_BRIDGE_MAX_MESSAGE_LENGTH = 2000;
export const WIDGET_BRIDGE_MAX_ERROR_LENGTH = 500;
export const WIDGET_BRIDGE_MAX_REPLY_LENGTH = 12000;
export const WIDGET_BRIDGE_CHALLENGE_TTL_MS = 10_000;

export const WIDGET_BRIDGE_ERROR_CODES = [
  "UNAUTHORIZED",
  "FORBIDDEN",
  "UNAVAILABLE",
  "RATE_LIMITED",
  "INVALID_INPUT",
  "NETWORK_ERROR",
  "TIMEOUT",
  "INTERNAL_ERROR",
] as const;

export type WidgetBridgeErrorCode = (typeof WIDGET_BRIDGE_ERROR_CODES)[number];

const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const CHALLENGE_RE = /^[A-Za-z0-9_-]{24,128}$/;
const ISO_TIMESTAMP_RE =
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$/;

const FORBIDDEN_KEYS_LOWER = new Set<string>([
  "token",
  "jwt",
  "secret",
  "authorization",
  "headers",
  "apiurl",
  "api_url",
  "backendurl",
  "backend_url",
  "businessid",
  "business_id",
  "widgettoken",
  "widget_token",
  "cookie",
  "cookies",
  "allowedorigins",
  "allowed_origins",
  "tokenversion",
  "token_version",
  "widgettokenversion",
  "widget_token_version",
]);

const ERROR_CODE_SET = new Set<string>(WIDGET_BRIDGE_ERROR_CODES);
const TEXT_ENCODER = new TextEncoder();

// =====================================================================
// Protocol Union Types
// =====================================================================

export interface IframeReadyPayload {
  widgetId: string;
  instanceId: string;
  challenge: string;
}

export interface IframeSendMessagePayload {
  clientMessageId: string;
  message: string;
}

export interface IframeRetryRequestPayload {
  clientMessageId: string;
}

export type EmptyBridgePayload = Record<string, never>;

export interface ParentChallengePayload {
  widgetId: string;
  instanceId: string;
  challenge: string;
}

export interface ParentInitPayload {
  widgetId: string;
  instanceId: string;
  isOpen: boolean;
}

export interface ParentOpenPayload {
  isOpen: true;
}

export interface ParentClosePayload {
  isOpen: false;
}

export interface ParentChatReplyMessage {
  id: string;
  role: "assistant";
  content: string;
  createdAt: string;
}

export interface ParentChatReplyPayload {
  clientMessageId: string;
  conversationId: string;
  message: ParentChatReplyMessage;
}

export interface ParentChatErrorPayload {
  clientMessageId: string | null;
  code: WidgetBridgeErrorCode;
  message: string;
  retryable: boolean;
}

export type IframeToParentMessage =
  | {
      source: typeof WIDGET_BRIDGE_SOURCE;
      version: typeof WIDGET_BRIDGE_VERSION;
      type: "AGENTDESK_READY";
      payload: IframeReadyPayload;
    }
  | {
      source: typeof WIDGET_BRIDGE_SOURCE;
      version: typeof WIDGET_BRIDGE_VERSION;
      type: "AGENTDESK_SEND_MESSAGE";
      payload: IframeSendMessagePayload;
    }
  | {
      source: typeof WIDGET_BRIDGE_SOURCE;
      version: typeof WIDGET_BRIDGE_VERSION;
      type: "AGENTDESK_RETRY_REQUEST";
      payload: IframeRetryRequestPayload;
    }
  | {
      source: typeof WIDGET_BRIDGE_SOURCE;
      version: typeof WIDGET_BRIDGE_VERSION;
      type: "AGENTDESK_CLEAR_CONVERSATION";
      payload: EmptyBridgePayload;
    }
  | {
      source: typeof WIDGET_BRIDGE_SOURCE;
      version: typeof WIDGET_BRIDGE_VERSION;
      type: "AGENTDESK_CLOSE_REQUEST";
      payload: EmptyBridgePayload;
    };

export type ParentToIframeMessage =
  | {
      source: typeof WIDGET_BRIDGE_SOURCE;
      version: typeof WIDGET_BRIDGE_VERSION;
      type: "AGENTDESK_CHALLENGE";
      payload: ParentChallengePayload;
    }
  | {
      source: typeof WIDGET_BRIDGE_SOURCE;
      version: typeof WIDGET_BRIDGE_VERSION;
      type: "AGENTDESK_INIT";
      payload: ParentInitPayload;
    }
  | {
      source: typeof WIDGET_BRIDGE_SOURCE;
      version: typeof WIDGET_BRIDGE_VERSION;
      type: "AGENTDESK_OPEN";
      payload: ParentOpenPayload;
    }
  | {
      source: typeof WIDGET_BRIDGE_SOURCE;
      version: typeof WIDGET_BRIDGE_VERSION;
      type: "AGENTDESK_CLOSE";
      payload: ParentClosePayload;
    }
  | {
      source: typeof WIDGET_BRIDGE_SOURCE;
      version: typeof WIDGET_BRIDGE_VERSION;
      type: "AGENTDESK_CHAT_REPLY";
      payload: ParentChatReplyPayload;
    }
  | {
      source: typeof WIDGET_BRIDGE_SOURCE;
      version: typeof WIDGET_BRIDGE_VERSION;
      type: "AGENTDESK_CHAT_ERROR";
      payload: ParentChatErrorPayload;
    };

export type WidgetBridgeEnvelope = IframeToParentMessage | ParentToIframeMessage;
export type WidgetBridgeEventType = WidgetBridgeEnvelope["type"];
export type WidgetBridgePayloadByType<T extends WidgetBridgeEventType> = Extract<
  WidgetBridgeEnvelope,
  { type: T }
>["payload"];

export type BridgeParseResult<T> =
  | { ok: true; value: T }
  | { ok: false; error: string };

export interface MessageValidationResult {
  isValid: boolean;
  cleanedMessage?: string;
  error?: string;
}

export interface HandshakeChallengeState {
  widgetId: string;
  instanceId: string;
  challenge: string;
  issuedAtMs: number;
  expiresAtMs: number;
  used: boolean;
}

export type HandshakeVerifyResult =
  | { ok: true; nextState: HandshakeChallengeState }
  | { ok: false; error: string };

// =====================================================================
// Pure Validation Primitives
// =====================================================================

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return false;
  }
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function hasExactKeys(
  record: Record<string, unknown>,
  expectedKeys: readonly string[]
): boolean {
  const keys = Object.keys(record);
  if (keys.length !== expectedKeys.length) {
    return false;
  }
  for (const key of expectedKeys) {
    if (!Object.prototype.hasOwnProperty.call(record, key)) {
      return false;
    }
  }
  return true;
}

function containsForbiddenOrUnsupportedValue(
  value: unknown,
  seen: Set<object> = new Set()
): string | null {
  if (
    value === null ||
    typeof value === "string" ||
    typeof value === "boolean"
  ) {
    return null;
  }

  if (typeof value === "number") {
    return Number.isFinite(value) ? null : "Non-finite numbers are not allowed.";
  }

  if (typeof value !== "object") {
    return `Unsupported value type '${typeof value}'.`;
  }

  if (seen.has(value)) {
    return "Circular references are not allowed.";
  }
  seen.add(value);

  if (Array.isArray(value)) {
    for (const item of value) {
      const err = containsForbiddenOrUnsupportedValue(item, seen);
      if (err) {
        return err;
      }
    }
    return null;
  }

  if (!isPlainObject(value)) {
    return "Non-plain objects are not allowed.";
  }

  for (const [key, entryVal] of Object.entries(value)) {
    const normalizedKey = key.trim().toLowerCase();
    if (FORBIDDEN_KEYS_LOWER.has(normalizedKey)) {
      return `Forbidden secret or transport property '${key}'.`;
    }
    const err = containsForbiddenOrUnsupportedValue(entryVal, seen);
    if (err) {
      return err;
    }
  }

  return null;
}

function checkSerializedByteLimit(envelope: unknown): string | null {
  try {
    const serialized = JSON.stringify(envelope);
    if (typeof serialized !== "string") {
      return "Message cannot be serialized cleanly.";
    }
    const byteLength = TEXT_ENCODER.encode(serialized).length;
    if (byteLength > WIDGET_BRIDGE_MAX_BYTES) {
      return `Serialized message exceeds ${WIDGET_BRIDGE_MAX_BYTES} byte limit.`;
    }
    return null;
  } catch {
    return "Message failed serialization validation.";
  }
}

function normalizeUuid(value: unknown): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const trimmed = value.trim().toLowerCase();
  return UUID_RE.test(trimmed) ? trimmed : null;
}

function isValidChallengeToken(value: unknown): value is string {
  return typeof value === "string" && CHALLENGE_RE.test(value);
}

function isValidIsoTimestamp(value: unknown): value is string {
  if (typeof value !== "string" || !ISO_TIMESTAMP_RE.test(value.trim())) {
    return false;
  }
  return !Number.isNaN(Date.parse(value.trim()));
}

/**
 * Validates customer chat message content (1..2000 trimmed non-empty characters).
 */
export function validateWidgetMessage(raw: unknown): MessageValidationResult {
  if (typeof raw !== "string") {
    return {
      isValid: false,
      error: "Message content must be a string.",
    };
  }
  const cleaned = raw.trim();
  if (!cleaned) {
    return {
      isValid: false,
      error: "Message content cannot be empty or whitespace-only.",
    };
  }
  if (cleaned.length > WIDGET_BRIDGE_MAX_MESSAGE_LENGTH) {
    return {
      isValid: false,
      error: `Message content cannot exceed ${WIDGET_BRIDGE_MAX_MESSAGE_LENGTH} characters.`,
    };
  }
  return {
    isValid: true,
    cleanedMessage: cleaned,
  };
}

/**
 * Produces a strictly bounded, sanitized error payload safe for iframe rendering.
 */
export function sanitizePublicErrorPayload(input: {
  clientMessageId?: string | null;
  code?: unknown;
  message?: unknown;
  retryable?: unknown;
}): ParentChatErrorPayload {
  const clientMessageId =
    input.clientMessageId === undefined || input.clientMessageId === null
      ? null
      : normalizeUuid(input.clientMessageId);

  const code: WidgetBridgeErrorCode =
    typeof input.code === "string" && ERROR_CODE_SET.has(input.code)
      ? (input.code as WidgetBridgeErrorCode)
      : "INTERNAL_ERROR";

  let cleanedMessage =
    typeof input.message === "string"
      ? input.message.replace(/[\u0000-\u001f\u007f]/g, " ").trim()
      : "";
  if (!cleanedMessage) {
    cleanedMessage = "We could not complete your request right now. Please try again.";
  }
  if (cleanedMessage.length > WIDGET_BRIDGE_MAX_ERROR_LENGTH) {
    cleanedMessage = cleanedMessage.slice(0, WIDGET_BRIDGE_MAX_ERROR_LENGTH).trim();
  }

  return {
    clientMessageId,
    code,
    message: cleanedMessage,
    retryable: Boolean(input.retryable),
  };
}

function validateBaseEnvelope(
  raw: unknown
): BridgeParseResult<{ type: string; payload: Record<string, unknown> }> {
  if (!isPlainObject(raw)) {
    return { ok: false, error: "Envelope must be a non-null plain object." };
  }

  const forbiddenOrUnsafe = containsForbiddenOrUnsupportedValue(raw);
  if (forbiddenOrUnsafe) {
    return { ok: false, error: forbiddenOrUnsafe };
  }

  const sizeError = checkSerializedByteLimit(raw);
  if (sizeError) {
    return { ok: false, error: sizeError };
  }

  if (!hasExactKeys(raw, ["source", "version", "type", "payload"])) {
    return { ok: false, error: "Envelope must contain exact keys source, version, type, and payload." };
  }

  if (raw.source !== WIDGET_BRIDGE_SOURCE) {
    return { ok: false, error: "Invalid bridge message source." };
  }

  if (raw.version !== WIDGET_BRIDGE_VERSION) {
    return { ok: false, error: "Unsupported bridge protocol version." };
  }

  if (typeof raw.type !== "string" || !raw.type) {
    return { ok: false, error: "Envelope type must be a non-empty string." };
  }

  if (!isPlainObject(raw.payload)) {
    return { ok: false, error: "Envelope payload must be a non-null plain object." };
  }

  return {
    ok: true,
    value: {
      type: raw.type,
      payload: raw.payload,
    },
  };
}

// =====================================================================
// Direction-Specific Parsers
// =====================================================================

/**
 * Validates and parses an incoming iframe -> parent postMessage payload.
 */
export function parseIframeToParentMessage(
  raw: unknown
): BridgeParseResult<IframeToParentMessage> {
  const base = validateBaseEnvelope(raw);
  if (!base.ok) {
    return base;
  }

  const { type, payload } = base.value;

  switch (type) {
    case "AGENTDESK_READY": {
      if (!hasExactKeys(payload, ["widgetId", "instanceId", "challenge"])) {
        return { ok: false, error: "Invalid AGENTDESK_READY payload keys." };
      }
      const widgetId = normalizeUuid(payload.widgetId);
      const instanceId = normalizeUuid(payload.instanceId);
      if (!widgetId || !instanceId || !isValidChallengeToken(payload.challenge)) {
        return { ok: false, error: "Invalid AGENTDESK_READY payload fields." };
      }
      return {
        ok: true,
        value: {
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_READY",
          payload: { widgetId, instanceId, challenge: payload.challenge },
        },
      };
    }

    case "AGENTDESK_SEND_MESSAGE": {
      if (!hasExactKeys(payload, ["clientMessageId", "message"])) {
        return { ok: false, error: "Invalid AGENTDESK_SEND_MESSAGE payload keys." };
      }
      const clientMessageId = normalizeUuid(payload.clientMessageId);
      const msgValidation = validateWidgetMessage(payload.message);
      if (!clientMessageId || !msgValidation.isValid || !msgValidation.cleanedMessage) {
        return {
          ok: false,
          error: msgValidation.error || "Invalid AGENTDESK_SEND_MESSAGE payload.",
        };
      }
      return {
        ok: true,
        value: {
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_SEND_MESSAGE",
          payload: {
            clientMessageId,
            message: msgValidation.cleanedMessage,
          },
        },
      };
    }

    case "AGENTDESK_RETRY_REQUEST": {
      if (!hasExactKeys(payload, ["clientMessageId"])) {
        return { ok: false, error: "Invalid AGENTDESK_RETRY_REQUEST payload keys." };
      }
      const clientMessageId = normalizeUuid(payload.clientMessageId);
      if (!clientMessageId) {
        return { ok: false, error: "Invalid clientMessageId in AGENTDESK_RETRY_REQUEST." };
      }
      return {
        ok: true,
        value: {
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_RETRY_REQUEST",
          payload: { clientMessageId },
        },
      };
    }

    case "AGENTDESK_CLEAR_CONVERSATION": {
      if (!hasExactKeys(payload, [])) {
        return { ok: false, error: "AGENTDESK_CLEAR_CONVERSATION requires an empty payload." };
      }
      return {
        ok: true,
        value: {
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_CLEAR_CONVERSATION",
          payload: {},
        },
      };
    }

    case "AGENTDESK_CLOSE_REQUEST": {
      if (!hasExactKeys(payload, [])) {
        return { ok: false, error: "AGENTDESK_CLOSE_REQUEST requires an empty payload." };
      }
      return {
        ok: true,
        value: {
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_CLOSE_REQUEST",
          payload: {},
        },
      };
    }

    default:
      return { ok: false, error: `Disallowed or unknown iframe-to-parent event '${type}'.` };
  }
}

/**
 * Validates and parses an incoming parent -> iframe postMessage payload.
 */
export function parseParentToIframeMessage(
  raw: unknown
): BridgeParseResult<ParentToIframeMessage> {
  const base = validateBaseEnvelope(raw);
  if (!base.ok) {
    return base;
  }

  const { type, payload } = base.value;

  switch (type) {
    case "AGENTDESK_CHALLENGE": {
      if (!hasExactKeys(payload, ["widgetId", "instanceId", "challenge"])) {
        return { ok: false, error: "Invalid AGENTDESK_CHALLENGE payload keys." };
      }
      const widgetId = normalizeUuid(payload.widgetId);
      const instanceId = normalizeUuid(payload.instanceId);
      if (!widgetId || !instanceId || !isValidChallengeToken(payload.challenge)) {
        return { ok: false, error: "Invalid AGENTDESK_CHALLENGE payload fields." };
      }
      return {
        ok: true,
        value: {
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_CHALLENGE",
          payload: { widgetId, instanceId, challenge: payload.challenge },
        },
      };
    }

    case "AGENTDESK_INIT": {
      if (!hasExactKeys(payload, ["widgetId", "instanceId", "isOpen"])) {
        return { ok: false, error: "Invalid AGENTDESK_INIT payload keys." };
      }
      const widgetId = normalizeUuid(payload.widgetId);
      const instanceId = normalizeUuid(payload.instanceId);
      if (!widgetId || !instanceId) {
        return { ok: false, error: "Invalid UUID fields in AGENTDESK_INIT." };
      }
      if (typeof payload.isOpen !== "boolean") {
        return { ok: false, error: "Invalid isOpen boolean flag in AGENTDESK_INIT." };
      }
      return {
        ok: true,
        value: {
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_INIT",
          payload: {
            widgetId,
            instanceId,
            isOpen: payload.isOpen,
          },
        },
      };
    }

    case "AGENTDESK_OPEN": {
      if (!hasExactKeys(payload, ["isOpen"]) || payload.isOpen !== true) {
        return { ok: false, error: "AGENTDESK_OPEN requires payload { isOpen: true }." };
      }
      return {
        ok: true,
        value: {
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_OPEN",
          payload: { isOpen: true },
        },
      };
    }

    case "AGENTDESK_CLOSE": {
      if (!hasExactKeys(payload, ["isOpen"]) || payload.isOpen !== false) {
        return { ok: false, error: "AGENTDESK_CLOSE requires payload { isOpen: false }." };
      }
      return {
        ok: true,
        value: {
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_CLOSE",
          payload: { isOpen: false },
        },
      };
    }

    case "AGENTDESK_CHAT_REPLY": {
      if (!hasExactKeys(payload, ["clientMessageId", "conversationId", "message"])) {
        return { ok: false, error: "Invalid AGENTDESK_CHAT_REPLY payload keys." };
      }
      const clientMessageId = normalizeUuid(payload.clientMessageId);
      const conversationId = normalizeUuid(payload.conversationId);
      if (!clientMessageId || !conversationId || !isPlainObject(payload.message)) {
        return { ok: false, error: "Invalid identifiers or message in AGENTDESK_CHAT_REPLY." };
      }
      const msg = payload.message;
      if (!hasExactKeys(msg, ["id", "role", "content", "createdAt"])) {
        return { ok: false, error: "Invalid reply message keys in AGENTDESK_CHAT_REPLY." };
      }
      const msgId = normalizeUuid(msg.id);
      if (
        !msgId ||
        msg.role !== "assistant" ||
        typeof msg.content !== "string" ||
        !msg.content.trim() ||
        msg.content.length > WIDGET_BRIDGE_MAX_REPLY_LENGTH ||
        !isValidIsoTimestamp(msg.createdAt)
      ) {
        return { ok: false, error: "Invalid reply message fields in AGENTDESK_CHAT_REPLY." };
      }
      return {
        ok: true,
        value: {
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_CHAT_REPLY",
          payload: {
            clientMessageId,
            conversationId,
            message: {
              id: msgId,
              role: "assistant",
              content: msg.content,
              createdAt: msg.createdAt.trim(),
            },
          },
        },
      };
    }

    case "AGENTDESK_CHAT_ERROR": {
      if (!hasExactKeys(payload, ["clientMessageId", "code", "message", "retryable"])) {
        return { ok: false, error: "Invalid AGENTDESK_CHAT_ERROR payload keys." };
      }
      const clientMessageId =
        payload.clientMessageId === null ? null : normalizeUuid(payload.clientMessageId);
      if (payload.clientMessageId !== null && !clientMessageId) {
        return { ok: false, error: "Invalid clientMessageId in AGENTDESK_CHAT_ERROR." };
      }
      if (typeof payload.code !== "string" || !ERROR_CODE_SET.has(payload.code)) {
        return { ok: false, error: "Invalid error code in AGENTDESK_CHAT_ERROR." };
      }
      if (
        typeof payload.message !== "string" ||
        !payload.message.trim() ||
        payload.message.length > WIDGET_BRIDGE_MAX_ERROR_LENGTH
      ) {
        return { ok: false, error: "Invalid error message in AGENTDESK_CHAT_ERROR." };
      }
      if (typeof payload.retryable !== "boolean") {
        return { ok: false, error: "Invalid retryable flag in AGENTDESK_CHAT_ERROR." };
      }
      return {
        ok: true,
        value: {
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_CHAT_ERROR",
          payload: {
            clientMessageId,
            code: payload.code as WidgetBridgeErrorCode,
            message: payload.message.trim(),
            retryable: payload.retryable,
          },
        },
      };
    }

    default:
      return { ok: false, error: `Disallowed or unknown parent-to-iframe event '${type}'.` };
  }
}

const IFRAME_TO_PARENT_TYPES = new Set<string>([
  "AGENTDESK_READY",
  "AGENTDESK_SEND_MESSAGE",
  "AGENTDESK_RETRY_REQUEST",
  "AGENTDESK_CLEAR_CONVERSATION",
  "AGENTDESK_CLOSE_REQUEST",
]);

/**
 * Safely constructs and validates an outbound versioned bridge envelope.
 * Throws a validation error if any schema invariant or 16 KB byte limit fails.
 */
export function createBridgeEnvelope<T extends WidgetBridgeEventType>(
  type: T,
  payload: WidgetBridgePayloadByType<T>
): Extract<WidgetBridgeEnvelope, { type: T }> {
  const candidate = {
    source: WIDGET_BRIDGE_SOURCE,
    version: WIDGET_BRIDGE_VERSION,
    type,
    payload,
  };

  const parsed = IFRAME_TO_PARENT_TYPES.has(type)
    ? parseIframeToParentMessage(candidate)
    : parseParentToIframeMessage(candidate);

  if (parsed.ok) {
    return JSON.parse(JSON.stringify(parsed.value)) as Extract<
      WidgetBridgeEnvelope,
      { type: T }
    >;
  }

  throw new Error(`Invalid widget bridge envelope '${type}': ${parsed.error}`);
}

// =====================================================================
// One-Time Handshake Challenge Protocol Helpers
// =====================================================================

function constantTimeStringEquals(a: string, b: string): boolean {
  if (a.length !== b.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < a.length; i++) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

/**
 * Generates an unpredictable URL-safe handshake challenge using Web Crypto `getRandomValues`.
 */
export function generateHandshakeChallenge(): string {
  const cryptoObj = globalThis.crypto;
  if (!cryptoObj || typeof cryptoObj.getRandomValues !== "function") {
    throw new Error("Web Crypto getRandomValues() is required for challenge generation.");
  }
  const bytes = new Uint8Array(24);
  cryptoObj.getRandomValues(bytes);
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
  let result = "";
  for (const b of bytes) {
    result += alphabet[b % alphabet.length];
  }
  return result;
}

/**
 * Creates a single-use short-lived challenge record bound to the current iframe instanceId.
 */
export function createHandshakeChallengeState(params: {
  widgetId: string;
  instanceId: string;
  challenge?: string;
  nowMs?: number;
  ttlMs?: number;
}): HandshakeChallengeState {
  const widgetId = normalizeUuid(params.widgetId);
  const instanceId = normalizeUuid(params.instanceId);
  if (!widgetId || !instanceId) {
    throw new Error("Valid widgetId and instanceId UUIDs are required for handshake challenge.");
  }
  const challenge = params.challenge ?? generateHandshakeChallenge();
  if (!isValidChallengeToken(challenge)) {
    throw new Error("Handshake challenge must be a valid URL-safe token.");
  }
  const issuedAtMs = params.nowMs ?? Date.now();
  const ttlMs = params.ttlMs ?? WIDGET_BRIDGE_CHALLENGE_TTL_MS;
  if (!Number.isFinite(ttlMs) || ttlMs <= 0) {
    throw new Error("Handshake challenge TTL must be positive.");
  }
  return {
    widgetId,
    instanceId,
    challenge,
    issuedAtMs,
    expiresAtMs: issuedAtMs + ttlMs,
    used: false,
  };
}

/**
 * Verifies an incoming `AGENTDESK_READY` message against the active challenge record
 * and consumes it atomically (single-use). Rejects stale instances, replays, mismatches,
 * and expired challenges.
 */
export function verifyAndConsumeHandshakeChallenge(
  state: HandshakeChallengeState,
  readyMessage: unknown,
  nowMs: number = Date.now()
): HandshakeVerifyResult {
  if (state.used) {
    return { ok: false, error: "Handshake challenge has already been consumed." };
  }

  if (nowMs < state.issuedAtMs || nowMs > state.expiresAtMs) {
    return { ok: false, error: "Handshake challenge has expired." };
  }

  const parsed = parseIframeToParentMessage(readyMessage);
  if (!parsed.ok || parsed.value.type !== "AGENTDESK_READY") {
    return {
      ok: false,
      error: parsed.ok ? "Expected AGENTDESK_READY handshake event." : parsed.error,
    };
  }

  const { widgetId, instanceId, challenge } = parsed.value.payload;
  if (widgetId !== state.widgetId) {
    return { ok: false, error: "Handshake widgetId mismatch." };
  }
  if (instanceId !== state.instanceId) {
    return { ok: false, error: "Handshake instanceId does not match current iframe document." };
  }
  if (!constantTimeStringEquals(challenge, state.challenge)) {
    return { ok: false, error: "Handshake challenge mismatch." };
  }

  return {
    ok: true,
    nextState: {
      ...state,
      used: true,
    },
  };
}
