/**
 * Self-contained Vanilla JavaScript Embed Loader Generator (Phase 7B.2 + 7B.3.2 + 7B.3.3).
 *
 * Security & Architecture invariants:
 * - Pure vanilla JS IIFE with zero React, external runtime libraries, or secrets.
 * - Captures `document.currentScript`, script URL origin, and `data-widget-id`
 *   synchronously before asynchronous DOM readiness callbacks.
 * - Derives AgentDesk iframe origin strictly from the executing script URL and uses
 *   only server-injected `apiBaseUrl` (never HTML attributes or client overrides).
 * - Never trusts HTML data attributes to override iframe origin or backend URL.
 * - Isolates all UI, SVG icons, and CSS inside a Shadow DOM root with zero
 *   unsafe dynamic `innerHTML`.
 * - Persists one iframe per valid widget instance across open/close toggles.
 * - Enforces versioned `postMessage` bridge (`agentdesk-widget`, v1) with exact
 *   origin/source validation, monotonic iframe document generation tracking, and
 *   single-use 10s challenge handshakes (`AGENTDESK_CHALLENGE` -> `AGENTDESK_READY` -> `AGENTDESK_INIT`).
 * - Owns public widget session JWT lifecycle (`POST /api/v1/chat/widget/session`,
 *   `credentials: "omit"`, `cache: "no-store"`) and chat transport (`POST /api/v1/chat/messages`,
 *   `X-Widget-Token`, `request_id` idempotency) strictly in per-instance closure memory.
 * - Never exposes JWTs, secrets, cookies, or raw backend error payloads to the iframe.
 */

export const WIDGET_LOADER_CACHE_CONTROL = "public, max-age=300";

export interface WidgetLoaderScriptOptions {
  apiBaseUrl?: string | null;
}

const LOADER_IIFE_SOURCE = String.raw`(function () {
  "use strict";
  /*__AGENTDESK_LOADER_CONFIG__*/

  var UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  var CHALLENGE_RE = /^[A-Za-z0-9_-]{24,128}$/;
  var ISO_TIMESTAMP_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$/;
  var SVG_NS = "http://www.w3.org/2000/svg";
  var IFRAME_LOAD_TIMEOUT_MS = 15000;
  var SESSION_TIMEOUT_MS = 10000;
  var CHAT_TIMEOUT_MS = 20000;
  var MAX_STORED_REQUESTS = 50;
  var BRIDGE_SOURCE = "agentdesk-widget";
  var BRIDGE_VERSION = 1;
  var BRIDGE_MAX_BYTES = 16384;
  var BRIDGE_MAX_MESSAGE_LENGTH = 2000;
  var BRIDGE_MAX_REPLY_LENGTH = 12000;
  var BRIDGE_MAX_ERROR_LENGTH = 500;
  var CHALLENGE_TTL_MS = 10000;
  var CHALLENGE_RETRY_INTERVAL_MS = 150;
  var CHALLENGE_MAX_RETRIES = 12;
  var INVALID_CONFIG_KEY = "__agentdesk_invalid_widget_config__";
  var REGISTRY_PROP =
    typeof Symbol === "function" && typeof Symbol.for === "function"
      ? Symbol.for("agentdesk.widget.registry.v1")
      : "__agentdeskWidgetRegistryV1";

  var FORBIDDEN_KEYS = {
    token: true,
    jwt: true,
    secret: true,
    authorization: true,
    headers: true,
    apiurl: true,
    api_url: true,
    backendurl: true,
    backend_url: true,
    businessid: true,
    business_id: true,
    widgettoken: true,
    widget_token: true,
    cookie: true,
    cookies: true,
    allowedorigins: true,
    allowed_origins: true,
    tokenversion: true,
    token_version: true,
    widgettokenversion: true,
    widget_token_version: true,
  };

  var currentScript =
    typeof document !== "undefined" ? document.currentScript || null : null;

  var rawScriptSrc = "";
  var rawWidgetId = null;

  if (currentScript) {
    if (typeof currentScript.src === "string" && currentScript.src) {
      rawScriptSrc = currentScript.src;
    } else if (typeof currentScript.getAttribute === "function") {
      rawScriptSrc = currentScript.getAttribute("src") || "";
    }

    if (typeof currentScript.getAttribute === "function") {
      rawWidgetId = currentScript.getAttribute("data-widget-id");
    }
  }

  var rawParentOrigin = "";
  var baseHref = undefined;
  if (typeof window !== "undefined" && window.location) {
    rawParentOrigin =
      typeof window.location.origin === "string" ? window.location.origin : "";
    if (typeof window.location.href === "string" && window.location.href) {
      baseHref = window.location.href;
    }
  }

  function normalizeOrigin(candidate) {
    if (typeof candidate !== "string") {
      return null;
    }
    var trimmed = candidate.trim();
    if (!trimmed || trimmed.toLowerCase() === "null") {
      return null;
    }
    try {
      var parsed = new URL(trimmed);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
        return null;
      }
      if (!parsed.origin || parsed.origin === "null") {
        return null;
      }
      return parsed.origin;
    } catch (_err) {
      return null;
    }
  }

  function normalizeApiBaseUrl(candidate) {
    if (typeof candidate !== "string") {
      return null;
    }
    var trimmed = candidate.trim();
    if (!trimmed || trimmed.toLowerCase() === "null") {
      return null;
    }
    try {
      var parsed = new URL(trimmed);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
        return null;
      }
      if (
        !parsed.hostname ||
        !parsed.origin ||
        parsed.origin === "null" ||
        parsed.username !== "" ||
        parsed.password !== "" ||
        parsed.search !== "" ||
        parsed.hash !== ""
      ) {
        return null;
      }
      return parsed.toString().replace(/\/+$/, "");
    } catch (_err) {
      return null;
    }
  }

  function normalizeUuid(value) {
    if (typeof value !== "string") {
      return null;
    }
    var trimmed = value.trim().toLowerCase();
    return UUID_RE.test(trimmed) ? trimmed : null;
  }

  function parseValidConfig() {
    if (!currentScript || !rawScriptSrc) {
      return {
        ok: false,
        state: "config-error",
        widgetId: null,
        iframeOrigin: null,
        parentOrigin: null,
        apiBaseUrl: null,
      };
    }

    var trimmedWidgetId = normalizeUuid(rawWidgetId);
    if (!trimmedWidgetId) {
      return {
        ok: false,
        state: "config-error",
        widgetId: null,
        iframeOrigin: null,
        parentOrigin: null,
        apiBaseUrl: null,
      };
    }

    var derivedOrigin = null;
    try {
      var scriptUrl = baseHref
        ? new URL(rawScriptSrc, baseHref)
        : new URL(rawScriptSrc);
      if (
        (scriptUrl.protocol === "http:" || scriptUrl.protocol === "https:") &&
        scriptUrl.origin &&
        scriptUrl.origin !== "null"
      ) {
        derivedOrigin = scriptUrl.origin;
      }
    } catch (_err) {
      derivedOrigin = null;
    }

    var normalizedParent = normalizeOrigin(rawParentOrigin);
    if (!derivedOrigin || !normalizedParent) {
      return {
        ok: false,
        state: "config-error",
        widgetId: trimmedWidgetId,
        iframeOrigin: null,
        parentOrigin: null,
        apiBaseUrl: null,
      };
    }

    var resolvedApiBaseUrl = SERVER_API_BASE_URL_EXPLICIT
      ? normalizeApiBaseUrl(SERVER_API_BASE_URL)
      : normalizeApiBaseUrl(derivedOrigin);

    return {
      ok: true,
      state: "initializing",
      widgetId: trimmedWidgetId,
      iframeOrigin: derivedOrigin,
      parentOrigin: normalizedParent,
      apiBaseUrl: resolvedApiBaseUrl,
    };
  }

  function getRegistry() {
    if (typeof window === "undefined") {
      return null;
    }
    var existing = window[REGISTRY_PROP];
    if (existing && typeof existing.has === "function" && typeof existing.set === "function") {
      return existing;
    }
    var map = new Map();
    try {
      Object.defineProperty(window, REGISTRY_PROP, {
        value: map,
        configurable: false,
        enumerable: false,
        writable: false,
      });
    } catch (_err) {
      window[REGISTRY_PROP] = map;
    }
    return map;
  }

  function isPlainObject(value) {
    if (typeof value !== "object" || value === null || Array.isArray(value)) {
      return false;
    }
    var proto = Object.getPrototypeOf(value);
    return proto === Object.prototype || proto === null;
  }

  function hasExactKeys(obj, expectedKeys) {
    var keys = Object.keys(obj);
    if (keys.length !== expectedKeys.length) {
      return false;
    }
    for (var i = 0; i < expectedKeys.length; i++) {
      if (!Object.prototype.hasOwnProperty.call(obj, expectedKeys[i])) {
        return false;
      }
    }
    return true;
  }

  function containsForbiddenOrUnsafeValue(value, seen) {
    if (value === null || typeof value === "string" || typeof value === "boolean") {
      return false;
    }
    if (typeof value === "number") {
      return !isFinite(value);
    }
    if (typeof value !== "object") {
      return true;
    }
    for (var i = 0; i < seen.length; i++) {
      if (seen[i] === value) {
        return true;
      }
    }
    seen.push(value);

    if (Array.isArray(value)) {
      for (var j = 0; j < value.length; j++) {
        if (containsForbiddenOrUnsafeValue(value[j], seen)) {
          return true;
        }
      }
      return false;
    }

    if (!isPlainObject(value)) {
      return true;
    }

    var keys = Object.keys(value);
    for (var k = 0; k < keys.length; k++) {
      var key = keys[k];
      if (FORBIDDEN_KEYS[key.trim().toLowerCase()]) {
        return true;
      }
      if (containsForbiddenOrUnsafeValue(value[key], seen)) {
        return true;
      }
    }
    return false;
  }

  function utf8ByteLength(str) {
    if (typeof TextEncoder === "function") {
      return new TextEncoder().encode(str).length;
    }
    var bytes = 0;
    for (var i = 0; i < str.length; i++) {
      var code = str.charCodeAt(i);
      if (code < 0x80) bytes += 1;
      else if (code < 0x800) bytes += 2;
      else if (code >= 0xd800 && code <= 0xdbff) {
        bytes += 4;
        i++;
      } else bytes += 3;
    }
    return bytes;
  }

  function isValidIsoTimestamp(value) {
    if (typeof value !== "string") {
      return false;
    }
    var trimmed = value.trim();
    if (!ISO_TIMESTAMP_RE.test(trimmed)) {
      return false;
    }
    var parsed = Date.parse(trimmed);
    return typeof parsed === "number" && isFinite(parsed);
  }

  function parseRetryAfterSeconds(headers) {
    if (!headers || typeof headers.get !== "function") {
      return null;
    }
    var raw = headers.get("Retry-After");
    if (typeof raw !== "string") {
      return null;
    }
    var trimmed = raw.trim();
    if (!/^\d{1,5}$/.test(trimmed)) {
      return null;
    }
    var num = parseInt(trimmed, 10);
    return isFinite(num) && num > 0 ? num : null;
  }

  function createSafeErrorPayload(clientMessageId, code, message, retryable) {
    var safeId = clientMessageId === null ? null : normalizeUuid(clientMessageId);
    var cleaned =
      typeof message === "string"
        ? message.replace(/[\u0000-\u001f\u007f]/g, " ").trim()
        : "";
    if (!cleaned) {
      cleaned = "We could not complete your request right now. Please try again.";
    }
    if (cleaned.length > BRIDGE_MAX_ERROR_LENGTH) {
      cleaned = cleaned.slice(0, BRIDGE_MAX_ERROR_LENGTH).trim();
    }
    return {
      clientMessageId: safeId,
      code: code,
      message: cleaned,
      retryable: Boolean(retryable),
    };
  }

  function mapHttpStatusToError(clientMessageId, statusCode, headers) {
    var retryAfter = parseRetryAfterSeconds(headers);
    if (statusCode === 401) {
      return createSafeErrorPayload(
        clientMessageId,
        "UNAUTHORIZED",
        "Your chat session expired. Please try sending your message again.",
        true
      );
    }
    if (statusCode === 403) {
      return createSafeErrorPayload(
        clientMessageId,
        "FORBIDDEN",
        "Chat is not available for this website right now.",
        false
      );
    }
    if (statusCode === 404) {
      return createSafeErrorPayload(
        clientMessageId,
        "UNAVAILABLE",
        "This chat service is currently unavailable. Try clearing the chat or check back shortly.",
        false
      );
    }
    if (statusCode === 400 || statusCode === 413 || statusCode === 422) {
      return createSafeErrorPayload(
        clientMessageId,
        "INVALID_INPUT",
        "Your message could not be sent. Please check it and try again.",
        false
      );
    }
    if (statusCode === 429) {
      var waitMsg = retryAfter
        ? "You are sending messages too quickly. Please wait " + retryAfter + " seconds and try again."
        : "You are sending messages too quickly. Please wait a moment and try again.";
      return createSafeErrorPayload(clientMessageId, "RATE_LIMITED", waitMsg, true);
    }
    if (statusCode === 502 || statusCode === 503) {
      var busyMsg = retryAfter
        ? "The chat service is temporarily unavailable. Please try again in " + retryAfter + " seconds."
        : "The chat service is temporarily unavailable. Please try again shortly.";
      return createSafeErrorPayload(clientMessageId, "UNAVAILABLE", busyMsg, true);
    }
    if (statusCode === 504) {
      return createSafeErrorPayload(
        clientMessageId,
        "TIMEOUT",
        "The chat request timed out. Please try again.",
        true
      );
    }
    return createSafeErrorPayload(
      clientMessageId,
      "INTERNAL_ERROR",
      "Something went wrong while processing your message. Please try again.",
      statusCode >= 500
    );
  }

  function parseSessionResponse(raw) {
    if (!isPlainObject(raw)) {
      return null;
    }
    if (!hasExactKeys(raw, ["token", "expires_at"])) {
      return null;
    }
    if (typeof raw.token !== "string") {
      return null;
    }
    var token = raw.token.trim();
    if (!token || token.length > 4096 || !isValidIsoTimestamp(raw.expires_at)) {
      return null;
    }
    var expiresAtMs = Date.parse(raw.expires_at.trim());
    var nowMs = Date.now();
    if (!isFinite(expiresAtMs) || expiresAtMs <= nowMs) {
      return null;
    }
    var lifetimeMs = Math.max(0, expiresAtMs - nowMs);
    var refreshBufferMs = Math.min(30000, Math.floor(lifetimeMs * 0.2));
    return {
      token: token,
      expiresAtMs: expiresAtMs,
      refreshBufferMs: refreshBufferMs,
    };
  }

  function parseChatResponse(raw, clientMessageId) {
    if (!isPlainObject(raw) || containsForbiddenOrUnsafeValue(raw, [])) {
      return null;
    }
    if (!hasExactKeys(raw, ["conversation_id", "message"])) {
      return null;
    }
    var conversationId = normalizeUuid(raw.conversation_id);
    if (!conversationId || !isPlainObject(raw.message)) {
      return null;
    }
    var msg = raw.message;
    if (!hasExactKeys(msg, ["id", "role", "content", "created_at"])) {
      return null;
    }
    var msgId = normalizeUuid(msg.id);
    if (
      !msgId ||
      msg.role !== "assistant" ||
      typeof msg.content !== "string" ||
      !msg.content.trim() ||
      msg.content.length > BRIDGE_MAX_REPLY_LENGTH ||
      !isValidIsoTimestamp(msg.created_at)
    ) {
      return null;
    }
    var payload = {
      clientMessageId: clientMessageId,
      conversationId: conversationId,
      message: {
        id: msgId,
        role: "assistant",
        content: msg.content,
        createdAt: msg.created_at.trim(),
      },
    };
    try {
      var serialized = JSON.stringify(createOutboundEnvelope("AGENTDESK_CHAT_REPLY", payload));
      if (typeof serialized !== "string" || utf8ByteLength(serialized) > BRIDGE_MAX_BYTES) {
        return null;
      }
    } catch (_err) {
      return null;
    }
    return payload;
  }

  function resolveFetchFn() {
    if (typeof window !== "undefined" && typeof window.fetch === "function") {
      return function (url, init) {
        return window.fetch(url, init);
      };
    }
    if (typeof fetch === "function") {
      return fetch;
    }
    return null;
  }

  function postJsonWithTimeout(url, bodyObj, extraHeaders, timeoutMs, activeAbortSet) {
    var fetchFn = resolveFetchFn();
    if (!fetchFn) {
      return Promise.reject({ kind: "network" });
    }

    var controller =
      typeof AbortController === "function" ? new AbortController() : null;
    var headers = {
      "Content-Type": "application/json",
      Accept: "application/json",
    };
    if (extraHeaders) {
      var headerKeys = Object.keys(extraHeaders);
      for (var i = 0; i < headerKeys.length; i++) {
        headers[headerKeys[i]] = extraHeaders[headerKeys[i]];
      }
    }

    var init = {
      method: "POST",
      credentials: "omit",
      cache: "no-store",
      headers: headers,
      body: JSON.stringify(bodyObj),
    };
    if (controller) {
      init.signal = controller.signal;
    }

    return new Promise(function (resolve, reject) {
      var settled = false;
      var timerId = null;
      var tracked = {
        abort: function () {
          if (settled) {
            return;
          }
          settled = true;
          if (timerId !== null && typeof clearTimeout === "function") {
            clearTimeout(timerId);
            timerId = null;
          }
          if (activeAbortSet) {
            activeAbortSet.delete(tracked);
          }
          if (controller) {
            try {
              controller.abort();
            } catch (_err) {
              // Ignore abort errors
            }
          }
          reject({ kind: "aborted" });
        },
      };

      if (activeAbortSet) {
        activeAbortSet.add(tracked);
      }

      if (timeoutMs > 0 && typeof setTimeout === "function") {
        timerId = setTimeout(function () {
          if (settled) {
            return;
          }
          settled = true;
          if (activeAbortSet) {
            activeAbortSet.delete(tracked);
          }
          if (controller) {
            try {
              controller.abort();
            } catch (_err) {
              // Ignore abort errors
            }
          }
          reject({ kind: "timeout" });
        }, timeoutMs);
      }

      function cleanup() {
        if (timerId !== null && typeof clearTimeout === "function") {
          clearTimeout(timerId);
          timerId = null;
        }
        if (activeAbortSet) {
          activeAbortSet.delete(tracked);
        }
      }

      var fetchPromise;
      try {
        fetchPromise = Promise.resolve(fetchFn(url, init));
      } catch (syncErr) {
        settled = true;
        cleanup();
        if (syncErr && syncErr.name === "TimeoutError") {
          reject({ kind: "timeout" });
        } else {
          reject({ kind: "network" });
        }
        return;
      }

      fetchPromise.then(
        function (response) {
          if (settled) {
            return;
          }
          if (!response || typeof response.json !== "function") {
            settled = true;
            cleanup();
            reject({ kind: "malformed" });
            return;
          }
          if (!response.ok) {
            settled = true;
            cleanup();
            resolve({
              ok: false,
              status: Number(response.status) || 500,
              headers: response.headers || null,
              data: null,
            });
            return;
          }
          Promise.resolve(response.json()).then(
            function (jsonData) {
              if (settled) {
                return;
              }
              settled = true;
              cleanup();
              resolve({
                ok: true,
                status: Number(response.status) || 200,
                headers: response.headers || null,
                data: jsonData,
              });
            },
            function () {
              if (settled) {
                return;
              }
              settled = true;
              cleanup();
              reject({ kind: "malformed" });
            }
          );
        },
        function (err) {
          if (settled) {
            return;
          }
          settled = true;
          cleanup();
          if (err && err.name === "TimeoutError") {
            reject({ kind: "timeout" });
          } else {
            reject({ kind: "network" });
          }
        }
      );
    });
  }

  function parseInboundIframeMessage(raw) {
    if (!isPlainObject(raw)) {
      return null;
    }
    if (containsForbiddenOrUnsafeValue(raw, [])) {
      return null;
    }
    try {
      var serialized = JSON.stringify(raw);
      if (typeof serialized !== "string" || utf8ByteLength(serialized) > BRIDGE_MAX_BYTES) {
        return null;
      }
    } catch (_err) {
      return null;
    }

    if (!hasExactKeys(raw, ["source", "version", "type", "payload"])) {
      return null;
    }
    if (raw.source !== BRIDGE_SOURCE || raw.version !== BRIDGE_VERSION) {
      return null;
    }
    if (typeof raw.type !== "string" || !isPlainObject(raw.payload)) {
      return null;
    }

    var type = raw.type;
    var payload = raw.payload;

    if (type === "AGENTDESK_READY") {
      if (!hasExactKeys(payload, ["widgetId", "instanceId", "challenge"])) {
        return null;
      }
      var wid = normalizeUuid(payload.widgetId);
      var iid = normalizeUuid(payload.instanceId);
      if (!wid || !iid || typeof payload.challenge !== "string" || !CHALLENGE_RE.test(payload.challenge)) {
        return null;
      }
      return { type: type, payload: { widgetId: wid, instanceId: iid, challenge: payload.challenge } };
    }

    if (type === "AGENTDESK_SEND_MESSAGE") {
      if (!hasExactKeys(payload, ["clientMessageId", "message"])) {
        return null;
      }
      var cmid = normalizeUuid(payload.clientMessageId);
      if (!cmid || typeof payload.message !== "string") {
        return null;
      }
      var cleaned = payload.message.trim();
      if (!cleaned || cleaned.length > BRIDGE_MAX_MESSAGE_LENGTH) {
        return null;
      }
      return { type: type, payload: { clientMessageId: cmid, message: cleaned } };
    }

    if (type === "AGENTDESK_RETRY_REQUEST") {
      if (!hasExactKeys(payload, ["clientMessageId"])) {
        return null;
      }
      var retryCmid = normalizeUuid(payload.clientMessageId);
      if (!retryCmid) {
        return null;
      }
      return { type: type, payload: { clientMessageId: retryCmid } };
    }

    if (type === "AGENTDESK_CLEAR_CONVERSATION" || type === "AGENTDESK_CLOSE_REQUEST") {
      if (!hasExactKeys(payload, [])) {
        return null;
      }
      return { type: type, payload: {} };
    }

    return null;
  }

  function createOutboundEnvelope(type, payload) {
    return {
      source: BRIDGE_SOURCE,
      version: BRIDGE_VERSION,
      type: type,
      payload: payload,
    };
  }

  function generateCryptoRandomUuid() {
    var cryptoObj = typeof crypto !== "undefined" ? crypto : (typeof window !== "undefined" ? window.crypto : null);
    if (!cryptoObj || typeof cryptoObj.getRandomValues !== "function") {
      return null;
    }
    var bytes = new Uint8Array(16);
    cryptoObj.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    var hex = "";
    for (var i = 0; i < 16; i++) {
      var h = bytes[i].toString(16);
      hex += h.length === 1 ? "0" + h : h;
    }
    return (
      hex.slice(0, 8) + "-" +
      hex.slice(8, 12) + "-" +
      hex.slice(12, 16) + "-" +
      hex.slice(16, 20) + "-" +
      hex.slice(20)
    );
  }

  function generateSecureChallenge() {
    var cryptoObj = typeof crypto !== "undefined" ? crypto : (typeof window !== "undefined" ? window.crypto : null);
    if (!cryptoObj || typeof cryptoObj.getRandomValues !== "function") {
      return null;
    }
    var bytes = new Uint8Array(24);
    cryptoObj.getRandomValues(bytes);
    var alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    var out = "";
    for (var i = 0; i < bytes.length; i++) {
      out += alphabet.charAt(bytes[i] % alphabet.length);
    }
    return out;
  }

  function constantTimeEquals(a, b) {
    if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) {
      return false;
    }
    var diff = 0;
    for (var i = 0; i < a.length; i++) {
      diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
    }
    return diff === 0;
  }

  var config = parseValidConfig();
  var registryKey =
    config.widgetId && UUID_RE.test(config.widgetId)
      ? config.widgetId
      : INVALID_CONFIG_KEY;

  var registry = getRegistry();
  if (!registry || registry.has(registryKey)) {
    return;
  }

  var instance = {
    widgetId: config.widgetId,
    state: config.state,
    isOpen: false,
    mounted: false,
    disposed: false,
    generation: 0,
    bridgeInitialized: false,
    activeInstanceId: null,
    lastBridgeAction: null,
    host: null,
    shadow: null,
    panel: null,
    launcher: null,
    iframe: null,
    loadTimer: null,
    challengeRetryTimer: null,
    challengeExpireTimer: null,
    dispose: null,
  };
  var activeChallenge = null;
  registry.set(registryKey, instance);

  function createSvgIcon(kind) {
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "24");
    svg.setAttribute("height", "24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");

    if (kind === "chat") {
      var bubble = document.createElementNS(SVG_NS, "path");
      bubble.setAttribute(
        "d",
        "M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"
      );
      svg.appendChild(bubble);
    } else {
      var line1 = document.createElementNS(SVG_NS, "line");
      line1.setAttribute("x1", "18");
      line1.setAttribute("y1", "6");
      line1.setAttribute("x2", "6");
      line1.setAttribute("y2", "18");
      var line2 = document.createElementNS(SVG_NS, "line");
      line2.setAttribute("x1", "6");
      line2.setAttribute("y1", "6");
      line2.setAttribute("x2", "18");
      line2.setAttribute("y2", "18");
      svg.appendChild(line1);
      svg.appendChild(line2);
    }
    return svg;
  }

  function buildStylesText() {
    return (
      ":host{all:initial;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#302426;}" +
      ".adw-shell{position:fixed;inset:0;pointer-events:none;z-index:2147483000;box-sizing:border-box;}" +
      ".adw-launcher{position:fixed;right:calc(20px + env(safe-area-inset-right,0px));bottom:calc(20px + env(safe-area-inset-bottom,0px));width:56px;height:56px;border-radius:9999px;border:1px solid rgba(255,255,255,0.22);background:#B83A4B;color:#FFFFFF;box-shadow:0 10px 28px rgba(48,36,38,0.22),0 2px 6px rgba(184,58,75,0.3);display:flex;align-items:center;justify-content:center;cursor:pointer;pointer-events:auto;padding:0;margin:0;transition:transform 180ms ease,background-color 180ms ease,box-shadow 180ms ease;}" +
      ".adw-launcher:hover{background:#9F3040;transform:translateY(-1px);box-shadow:0 14px 32px rgba(48,36,38,0.28);}" +
      ".adw-launcher:focus-visible{outline:3px solid #302426;outline-offset:3px;}" +
      ".adw-launcher .adw-icon-close{display:none;}" +
      ".adw-launcher[aria-expanded='true'] .adw-icon-chat{display:none;}" +
      ".adw-launcher[aria-expanded='true'] .adw-icon-close{display:block;}" +
      ".adw-panel{position:fixed;right:calc(20px + env(safe-area-inset-right,0px));bottom:calc(88px + env(safe-area-inset-bottom,0px));width:380px;max-width:calc(100vw - 32px);height:600px;max-height:calc(100vh - 108px);max-height:calc(100dvh - 108px);background:#FFF9F7;border:1px solid #EEDFE1;border-radius:16px;box-shadow:0 20px 50px rgba(48,36,38,0.2);display:flex;flex-direction:column;overflow:hidden;box-sizing:border-box;visibility:hidden;opacity:0;transform:translateY(12px) scale(0.98);pointer-events:none;transition:opacity 180ms ease,transform 180ms ease,visibility 0s linear 180ms;}" +
      ".adw-panel[data-open='true']{visibility:visible;opacity:1;transform:translateY(0) scale(1);pointer-events:auto;transition:opacity 180ms ease,transform 180ms ease,visibility 0s linear 0s;}" +
      ".adw-panel-bar{display:flex;align-items:center;justify-content:space-between;padding:10px 14px;background:#FFF3F1;border-bottom:1px solid #EEDFE1;flex-shrink:0;}" +
      ".adw-panel-title{font-size:13px;font-weight:600;color:#302426;margin:0;}" +
      ".adw-close-btn{width:32px;height:32px;border-radius:8px;border:1px solid transparent;background:transparent;color:#75666A;display:inline-flex;align-items:center;justify-content:center;cursor:pointer;padding:0;}" +
      ".adw-close-btn:hover{background:#FDF1F2;color:#302426;}" +
      ".adw-close-btn:focus-visible{outline:2px solid #B83A4B;outline-offset:2px;}" +
      ".adw-body{position:relative;flex:1 1 auto;width:100%;height:100%;overflow:hidden;background:transparent;display:flex;flex-direction:column;}" +
      ".adw-iframe{width:100%;height:100%;border:0;display:block;background:transparent;flex:1 1 auto;}" +
      ".adw-status{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:24px;box-sizing:border-box;background:#FFF9F7;color:#302426;}" +
      ".adw-iframe[hidden],.adw-spinner[hidden],.adw-fallback-btn[hidden],.adw-status[hidden]{display:none !important;}" +
      ".adw-status-title{font-size:14px;font-weight:600;margin:0 0 8px 0;color:#302426;}" +
      ".adw-status-text{font-size:12px;line-height:1.5;margin:0 0 16px 0;color:#75666A;max-width:260px;}" +
      ".adw-fallback-btn{padding:8px 14px;border-radius:8px;border:1px solid #EEDFE1;background:#FFFFFF;color:#302426;font-size:12px;font-weight:600;cursor:pointer;}" +
      ".adw-fallback-btn:hover{background:#FDF1F2;}" +
      ".adw-fallback-btn:focus-visible{outline:2px solid #B83A4B;outline-offset:2px;}" +
      ".adw-spinner{width:26px;height:26px;border:2px solid #F7DDE0;border-top-color:#B83A4B;border-radius:9999px;margin-bottom:12px;animation:adwSpin 0.8s linear infinite;}" +
      "@keyframes adwSpin{to{transform:rotate(360deg);}}" +
      "@media (max-width:639px){" +
      ".adw-panel{top:0;right:0;bottom:0;left:0;width:100vw;max-width:100vw;height:100vh;height:100dvh;max-height:100vh;max-height:100dvh;border-radius:0;border:0;padding-top:env(safe-area-inset-top,0px);padding-right:env(safe-area-inset-right,0px);padding-bottom:env(safe-area-inset-bottom,0px);padding-left:env(safe-area-inset-left,0px);}" +
      "}" +
      "@media (prefers-reduced-motion:reduce){" +
      ".adw-launcher,.adw-panel,.adw-spinner{transition:none !important;animation:none !important;transform:none !important;}" +
      "}"
    );
  }

  function mountWidget() {
    if (instance.mounted || instance.disposed || typeof document === "undefined") {
      return;
    }
    var mountParent = document.body || document.documentElement;
    if (!mountParent) {
      return;
    }

    var host = document.createElement("div");
    host.className = "agentdesk-widget-root";
    host.setAttribute("data-agentdesk-widget-id", config.widgetId || "invalid");
    host.setAttribute(
      "style",
      "position:fixed;bottom:0;right:0;width:0;height:0;overflow:visible;pointer-events:none;z-index:2147483000;margin:0;padding:0;border:0;"
    );

    var shadow = host.attachShadow({ mode: "open" });

    var styleEl = document.createElement("style");
    styleEl.textContent = buildStylesText();
    shadow.appendChild(styleEl);

    var shell = document.createElement("div");
    shell.className = "adw-shell";
    shell.setAttribute("data-state", instance.state);
    shell.setAttribute("data-bridge-initialized", "false");

    var panelId = "agentdesk-panel-" + (config.widgetId || "unavailable");

    var panel = document.createElement("section");
    panel.id = panelId;
    panel.className = "adw-panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "false");
    panel.setAttribute("aria-label", "Chat assistant");
    panel.setAttribute("aria-hidden", "true");
    panel.setAttribute("data-open", "false");

    var panelBar = document.createElement("div");
    panelBar.className = "adw-panel-bar";

    var panelTitle = document.createElement("p");
    panelTitle.className = "adw-panel-title";
    panelTitle.textContent = "Chat Assistant";

    var panelCloseBtn = document.createElement("button");
    panelCloseBtn.type = "button";
    panelCloseBtn.className = "adw-close-btn";
    panelCloseBtn.setAttribute("aria-label", "Close chat window");
    panelCloseBtn.appendChild(createSvgIcon("close"));

    panelBar.appendChild(panelTitle);
    panelBar.appendChild(panelCloseBtn);
    panel.appendChild(panelBar);

    var bodyEl = document.createElement("div");
    bodyEl.className = "adw-body";

    var statusOverlay = document.createElement("div");
    statusOverlay.className = "adw-status";

    var spinnerEl = document.createElement("div");
    spinnerEl.className = "adw-spinner";
    spinnerEl.setAttribute("aria-hidden", "true");

    var statusTitle = document.createElement("p");
    statusTitle.className = "adw-status-title";

    var statusText = document.createElement("p");
    statusText.className = "adw-status-text";

    var fallbackCloseBtn = document.createElement("button");
    fallbackCloseBtn.type = "button";
    fallbackCloseBtn.className = "adw-fallback-btn";
    fallbackCloseBtn.textContent = "Close";

    statusOverlay.appendChild(spinnerEl);
    statusOverlay.appendChild(statusTitle);
    statusOverlay.appendChild(statusText);
    statusOverlay.appendChild(fallbackCloseBtn);

    var launcher = document.createElement("button");
    launcher.type = "button";
    launcher.className = "adw-launcher";
    launcher.setAttribute("aria-label", "Open chat assistant");
    launcher.setAttribute("aria-expanded", "false");
    launcher.setAttribute("aria-controls", panelId);

    var chatIconWrap = document.createElement("span");
    chatIconWrap.className = "adw-icon-chat";
    chatIconWrap.appendChild(createSvgIcon("chat"));

    var closeIconWrap = document.createElement("span");
    closeIconWrap.className = "adw-icon-close";
    closeIconWrap.appendChild(createSvgIcon("close"));

    launcher.appendChild(chatIconWrap);
    launcher.appendChild(closeIconWrap);

    function setVisualState(nextState) {
      instance.state = nextState;
      shell.setAttribute("data-state", nextState);

      if (nextState === "initializing" || nextState === "loading") {
        spinnerEl.hidden = false;
        statusTitle.textContent = "Loading Chat Assistant";
        statusText.textContent = "Preparing your conversation window...";
        fallbackCloseBtn.hidden = true;
        statusOverlay.hidden = false;
        if (instance.iframe) {
          instance.iframe.hidden = false;
        }
      } else if (nextState === "loaded") {
        statusOverlay.hidden = true;
        if (instance.iframe) {
          instance.iframe.hidden = false;
        }
      } else if (nextState === "error") {
        spinnerEl.hidden = true;
        statusTitle.textContent = "Chat Assistant Unavailable";
        statusText.textContent =
          "We could not load the chat window right now. Please try again shortly.";
        fallbackCloseBtn.hidden = false;
        statusOverlay.hidden = false;
        if (instance.iframe) {
          instance.iframe.hidden = true;
        }
      } else {
        spinnerEl.hidden = true;
        statusTitle.textContent = "Chat Widget Unavailable";
        statusText.textContent =
          "This chat widget is not configured properly for this site.";
        fallbackCloseBtn.hidden = false;
        statusOverlay.hidden = false;
      }
    }

    function clearLoadTimer() {
      if (instance.loadTimer !== null) {
        clearTimeout(instance.loadTimer);
        instance.loadTimer = null;
      }
    }

    function clearHandshakeTimers() {
      if (instance.challengeRetryTimer !== null) {
        clearTimeout(instance.challengeRetryTimer);
        instance.challengeRetryTimer = null;
      }
      if (instance.challengeExpireTimer !== null) {
        clearTimeout(instance.challengeExpireTimer);
        instance.challengeExpireTimer = null;
      }
    }

    // Strictly closure-private transport state: NEVER expose JWTs, expiries,
    // or pending request maps on instance, window, DOM, storage, or postMessage.
    var sessionState = null;
    var lastSessionToken = null;
    var sessionInFlightPromise = null;
    var activeConversationId = null;
    var conversationEpoch = 0;
    var inFlightClientMessageId = null;
    var requestsById = new Map();
    var pendingAborts = new Set();

    function abortAllPendingFetches() {
      if (pendingAborts.size === 0) {
        return;
      }
      var list = [];
      pendingAborts.forEach(function (entry) {
        list.push(entry);
      });
      for (var i = 0; i < list.length; i++) {
        list[i].abort();
      }
      pendingAborts.clear();
    }

    function sendToIframe(type, payload) {
      if (
        instance.disposed ||
        !config.ok ||
        !instance.iframe ||
        !instance.iframe.contentWindow
      ) {
        return false;
      }
      if (typeof instance.iframe.contentWindow.postMessage !== "function") {
        return false;
      }
      var envelope = createOutboundEnvelope(type, payload);
      instance.iframe.contentWindow.postMessage(envelope, config.iframeOrigin);
      return true;
    }

    function storeRequestEntry(entry) {
      requestsById.set(entry.clientMessageId, entry);
      if (requestsById.size > MAX_STORED_REQUESTS) {
        var keys = [];
        requestsById.forEach(function (_v, key) {
          keys.push(key);
        });
        for (var i = 0; i < keys.length && requestsById.size > MAX_STORED_REQUESTS; i++) {
          var item = requestsById.get(keys[i]);
          if (item && item.status !== "in_flight" && keys[i] !== entry.clientMessageId) {
            requestsById.delete(keys[i]);
          }
        }
      }
    }

    function hasUsableSession() {
      if (!sessionState || typeof sessionState.token !== "string" || !sessionState.token) {
        return false;
      }
      return Date.now() < sessionState.expiresAtMs - sessionState.refreshBufferMs;
    }

    function acquireSession(forceRefresh, clientMessageId) {
      if (instance.disposed || !config.ok) {
        return Promise.resolve({ ok: false, aborted: true, errorPayload: null });
      }
      if (!config.apiBaseUrl) {
        return Promise.resolve({
          ok: false,
          aborted: false,
          errorPayload: createSafeErrorPayload(
            clientMessageId,
            "UNAVAILABLE",
            "Chat service is not configured for this environment.",
            false
          ),
        });
      }
      if (!forceRefresh && hasUsableSession()) {
        return Promise.resolve({ ok: true, token: sessionState.token });
      }

      var previousToken =
        (sessionState && typeof sessionState.token === "string" && sessionState.token) ||
        (typeof lastSessionToken === "string" && lastSessionToken ? lastSessionToken : null);
      if (forceRefresh) {
        sessionState = null;
      }

      if (sessionInFlightPromise) {
        return sessionInFlightPromise.then(function (result) {
          if (result.ok) {
            return { ok: true, token: result.token };
          }
          return {
            ok: false,
            aborted: Boolean(result.aborted),
            errorPayload: result.errorPayload
              ? createSafeErrorPayload(
                  clientMessageId,
                  result.errorPayload.code,
                  result.errorPayload.message,
                  result.errorPayload.retryable
                )
              : null,
          };
        });
      }

      var sessionUrl = config.apiBaseUrl + "/api/v1/chat/widget/session";
      var reqPromise = postJsonWithTimeout(
        sessionUrl,
        { public_widget_id: config.widgetId },
        previousToken ? { "X-Widget-Token": previousToken } : null,
        SESSION_TIMEOUT_MS,
        pendingAborts
      ).then(
        function (res) {
          if (instance.disposed) {
            return { ok: false, aborted: true, errorPayload: null };
          }
          if (!res.ok) {
            return {
              ok: false,
              aborted: false,
              errorPayload: mapHttpStatusToError(clientMessageId, res.status, res.headers),
            };
          }
          var parsedSession = parseSessionResponse(res.data);
          if (!parsedSession) {
            return {
              ok: false,
              aborted: false,
              errorPayload: createSafeErrorPayload(
                clientMessageId,
                "INTERNAL_ERROR",
                "We received an unexpected session response from the chat service. Please try again.",
                true
              ),
            };
          }
          sessionState = parsedSession;
          lastSessionToken = parsedSession.token;
          return { ok: true, token: parsedSession.token };
        },
        function (err) {
          if (instance.disposed || (err && err.kind === "aborted")) {
            return { ok: false, aborted: true, errorPayload: null };
          }
          if (err && err.kind === "timeout") {
            return {
              ok: false,
              aborted: false,
              errorPayload: createSafeErrorPayload(
                clientMessageId,
                "TIMEOUT",
                "The chat session request timed out. Please try again.",
                true
              ),
            };
          }
          if (err && err.kind === "malformed") {
            return {
              ok: false,
              aborted: false,
              errorPayload: createSafeErrorPayload(
                clientMessageId,
                "INTERNAL_ERROR",
                "We received an unexpected session response from the chat service. Please try again.",
                true
              ),
            };
          }
          return {
            ok: false,
            aborted: false,
            errorPayload: createSafeErrorPayload(
              clientMessageId,
              "NETWORK_ERROR",
              "Unable to connect to the chat service. Check your connection and try again.",
              true
            ),
          };
        }
      );

      sessionInFlightPromise = reqPromise;
      reqPromise.then(
        function () {
          if (sessionInFlightPromise === reqPromise) {
            sessionInFlightPromise = null;
          }
        },
        function () {
          if (sessionInFlightPromise === reqPromise) {
            sessionInFlightPromise = null;
          }
        }
      );

      return reqPromise;
    }

    function sendChatTurnRequest(entry, epochSnapshot, genSnapshot, didRefreshToken) {
      if (
        instance.disposed ||
        epochSnapshot !== conversationEpoch ||
        genSnapshot !== instance.generation
      ) {
        return Promise.resolve();
      }
      if (!config.apiBaseUrl) {
        entry.status = "failed";
        entry.lastError = createSafeErrorPayload(
          entry.clientMessageId,
          "UNAVAILABLE",
          "Chat service is not configured for this environment.",
          false
        );
        if (inFlightClientMessageId === entry.clientMessageId) {
          inFlightClientMessageId = null;
        }
        sendToIframe("AGENTDESK_CHAT_ERROR", entry.lastError);
        return Promise.resolve();
      }

      return acquireSession(didRefreshToken, entry.clientMessageId).then(function (sessionRes) {
        if (
          instance.disposed ||
          epochSnapshot !== conversationEpoch ||
          genSnapshot !== instance.generation ||
          sessionRes.aborted
        ) {
          if (inFlightClientMessageId === entry.clientMessageId) {
            inFlightClientMessageId = null;
          }
          return;
        }

        if (!sessionRes.ok) {
          entry.status = "failed";
          entry.lastError = sessionRes.errorPayload;
          if (inFlightClientMessageId === entry.clientMessageId) {
            inFlightClientMessageId = null;
          }
          if (sessionRes.errorPayload) {
            sendToIframe("AGENTDESK_CHAT_ERROR", sessionRes.errorPayload);
          }
          return;
        }

        var messagesUrl = config.apiBaseUrl + "/api/v1/chat/messages";
        entry.dispatchedToMessages = true;
        var requestBody = {
          conversation_id: entry.conversationId,
          message: entry.message,
          request_id: entry.clientMessageId,
        };

        return postJsonWithTimeout(
          messagesUrl,
          requestBody,
          { "X-Widget-Token": sessionRes.token },
          CHAT_TIMEOUT_MS,
          pendingAborts
        ).then(
          function (res) {
            if (
              instance.disposed ||
              epochSnapshot !== conversationEpoch ||
              genSnapshot !== instance.generation
            ) {
              if (inFlightClientMessageId === entry.clientMessageId) {
                inFlightClientMessageId = null;
              }
              return;
            }

            if (!res.ok) {
              if (res.status === 401) {
                sessionState = null;
                if (!didRefreshToken) {
                  return sendChatTurnRequest(entry, epochSnapshot, genSnapshot, true);
                }
                lastSessionToken = null;
              }
              var mappedErr = mapHttpStatusToError(
                entry.clientMessageId,
                res.status,
                res.headers
              );
              entry.status = "failed";
              entry.lastError = mappedErr;
              if (inFlightClientMessageId === entry.clientMessageId) {
                inFlightClientMessageId = null;
              }
              sendToIframe("AGENTDESK_CHAT_ERROR", mappedErr);
              return;
            }

            var replyPayload = parseChatResponse(res.data, entry.clientMessageId);
            if (!replyPayload) {
              var malformedErr = createSafeErrorPayload(
                entry.clientMessageId,
                "INTERNAL_ERROR",
                "We received an unexpected response from the chat service. Please try again.",
                true
              );
              entry.status = "failed";
              entry.lastError = malformedErr;
              if (inFlightClientMessageId === entry.clientMessageId) {
                inFlightClientMessageId = null;
              }
              sendToIframe("AGENTDESK_CHAT_ERROR", malformedErr);
              return;
            }

            activeConversationId = replyPayload.conversationId;
            entry.conversationId = replyPayload.conversationId;
            entry.status = "completed";
            entry.lastError = null;
            entry.replyPayload = replyPayload;
            if (inFlightClientMessageId === entry.clientMessageId) {
              inFlightClientMessageId = null;
            }
            sendToIframe("AGENTDESK_CHAT_REPLY", replyPayload);
          },
          function (err) {
            if (
              instance.disposed ||
              epochSnapshot !== conversationEpoch ||
              genSnapshot !== instance.generation ||
              (err && err.kind === "aborted")
            ) {
              if (inFlightClientMessageId === entry.clientMessageId) {
                inFlightClientMessageId = null;
              }
              return;
            }

            var transportErr;
            if (err && err.kind === "timeout") {
              transportErr = createSafeErrorPayload(
                entry.clientMessageId,
                "TIMEOUT",
                "The chat request timed out. Please try again.",
                true
              );
            } else if (err && err.kind === "malformed") {
              transportErr = createSafeErrorPayload(
                entry.clientMessageId,
                "INTERNAL_ERROR",
                "We received an unexpected response from the chat service. Please try again.",
                true
              );
            } else {
              transportErr = createSafeErrorPayload(
                entry.clientMessageId,
                "NETWORK_ERROR",
                "Unable to reach the chat service. Check your connection and try again.",
                true
              );
            }
            entry.status = "failed";
            entry.lastError = transportErr;
            if (inFlightClientMessageId === entry.clientMessageId) {
              inFlightClientMessageId = null;
            }
            sendToIframe("AGENTDESK_CHAT_ERROR", transportErr);
          }
        );
      });
    }

    function handleSendMessage(payload) {
      var existing = requestsById.get(payload.clientMessageId);
      if (existing) {
        if (existing.status === "in_flight") {
          return;
        }
        if (existing.status === "completed" && existing.replyPayload) {
          sendToIframe("AGENTDESK_CHAT_REPLY", existing.replyPayload);
          return;
        }
        if (existing.status === "failed") {
          handleRetryRequest({ clientMessageId: payload.clientMessageId });
          return;
        }
      }

      if (inFlightClientMessageId !== null) {
        var busyErr = createSafeErrorPayload(
          payload.clientMessageId,
          "RATE_LIMITED",
          "Please wait for the current message to finish before sending another.",
          true
        );
        storeRequestEntry({
          clientMessageId: payload.clientMessageId,
          message: payload.message,
          conversationId: activeConversationId,
          dispatchedToMessages: false,
          status: "failed",
          lastError: busyErr,
          replyPayload: null,
        });
        sendToIframe("AGENTDESK_CHAT_ERROR", busyErr);
        return;
      }

      var entry = {
        clientMessageId: payload.clientMessageId,
        message: payload.message,
        conversationId: activeConversationId,
        dispatchedToMessages: false,
        status: "in_flight",
        lastError: null,
        replyPayload: null,
      };
      storeRequestEntry(entry);
      inFlightClientMessageId = entry.clientMessageId;
      sendChatTurnRequest(entry, conversationEpoch, instance.generation, false);
    }

    function handleRetryRequest(payload) {
      var entry = requestsById.get(payload.clientMessageId);
      if (!entry) {
        sendToIframe(
          "AGENTDESK_CHAT_ERROR",
          createSafeErrorPayload(
            payload.clientMessageId,
            "INVALID_INPUT",
            "No pending message was found to retry.",
            false
          )
        );
        return;
      }

      if (entry.status === "in_flight") {
        return;
      }

      if (entry.status === "completed" && entry.replyPayload) {
        sendToIframe("AGENTDESK_CHAT_REPLY", entry.replyPayload);
        return;
      }

      if (entry.lastError && entry.lastError.retryable === false) {
        sendToIframe("AGENTDESK_CHAT_ERROR", entry.lastError);
        return;
      }

      if (inFlightClientMessageId !== null) {
        sendToIframe(
          "AGENTDESK_CHAT_ERROR",
          createSafeErrorPayload(
            entry.clientMessageId,
            "RATE_LIMITED",
            "Please wait for the current message to finish before retrying.",
            true
          )
        );
        return;
      }

      if (
        !entry.dispatchedToMessages &&
        entry.conversationId === null &&
        activeConversationId !== null
      ) {
        entry.conversationId = activeConversationId;
      }
      entry.status = "in_flight";
      entry.lastError = null;
      inFlightClientMessageId = entry.clientMessageId;
      sendChatTurnRequest(entry, conversationEpoch, instance.generation, false);
    }

    function resetConversationState() {
      conversationEpoch += 1;
      activeConversationId = null;
      inFlightClientMessageId = null;
      requestsById.clear();
      sessionInFlightPromise = null;
      abortAllPendingFetches();
    }

    function handleClearConversation() {
      resetConversationState();
    }

    function setOpen(nextOpen, shouldRestoreFocus) {
      var prevOpen = instance.isOpen;
      instance.isOpen = Boolean(nextOpen);
      panel.setAttribute("data-open", instance.isOpen ? "true" : "false");
      panel.setAttribute("aria-hidden", instance.isOpen ? "false" : "true");
      launcher.setAttribute("aria-expanded", instance.isOpen ? "true" : "false");
      launcher.setAttribute(
        "aria-label",
        instance.isOpen ? "Close chat assistant" : "Open chat assistant"
      );

      if (!instance.isOpen && shouldRestoreFocus && typeof launcher.focus === "function") {
        launcher.focus();
      }

      if (instance.bridgeInitialized && instance.isOpen !== prevOpen) {
        sendToIframe(
          instance.isOpen ? "AGENTDESK_OPEN" : "AGENTDESK_CLOSE",
          { isOpen: instance.isOpen }
        );
      } else if (
        instance.isOpen &&
        !prevOpen &&
        !instance.bridgeInitialized &&
        instance.state === "loaded" &&
        (!instance.challengeRetryTimer ||
          !activeChallenge ||
          Date.now() - activeChallenge.issuedAtMs >= 500)
      ) {
        startChallengeHandshake();
      }
    }

    function startChallengeHandshake() {
      if (!config.ok || instance.disposed) {
        return;
      }

      instance.generation += 1;
      var currentGeneration = instance.generation;
      instance.bridgeInitialized = false;
      instance.activeInstanceId = null;
      activeChallenge = null;
      resetConversationState();
      shell.setAttribute("data-bridge-initialized", "false");
      clearHandshakeTimers();

      var instanceId = generateCryptoRandomUuid();
      var challenge = generateSecureChallenge();
      if (!instanceId || !challenge) {
        return;
      }

      var issuedAtMs = Date.now();
      var challengeRecord = {
        generation: currentGeneration,
        widgetId: config.widgetId,
        instanceId: instanceId,
        challenge: challenge,
        issuedAtMs: issuedAtMs,
        expiresAtMs: issuedAtMs + CHALLENGE_TTL_MS,
        used: false,
      };
      activeChallenge = challengeRecord;

      function transmitChallenge() {
        if (
          instance.disposed ||
          instance.generation !== currentGeneration ||
          !activeChallenge ||
          activeChallenge.used ||
          Date.now() > activeChallenge.expiresAtMs
        ) {
          return false;
        }
        return sendToIframe("AGENTDESK_CHALLENGE", {
          widgetId: challengeRecord.widgetId,
          instanceId: challengeRecord.instanceId,
          challenge: challengeRecord.challenge,
        });
      }

      transmitChallenge();

      var retryCount = 0;
      function scheduleRetry() {
        if (
          instance.disposed ||
          retryCount >= CHALLENGE_MAX_RETRIES ||
          instance.generation !== currentGeneration ||
          !activeChallenge ||
          activeChallenge.used ||
          Date.now() > activeChallenge.expiresAtMs
        ) {
          return;
        }
        instance.challengeRetryTimer = setTimeout(function () {
          retryCount += 1;
          if (transmitChallenge()) {
            scheduleRetry();
          }
        }, CHALLENGE_RETRY_INTERVAL_MS);
      }
      scheduleRetry();

      instance.challengeExpireTimer = setTimeout(function () {
        if (
          instance.generation === currentGeneration &&
          activeChallenge &&
          !activeChallenge.used
        ) {
          activeChallenge = null;
          clearHandshakeTimers();
        }
      }, CHALLENGE_TTL_MS + 50);
    }

    var messageListenerAttached = false;
    function onWindowMessage(event) {
      if (
        instance.disposed ||
        !config.ok ||
        !instance.iframe ||
        !instance.iframe.contentWindow
      ) {
        return;
      }

      if (
        !event ||
        event.origin !== config.iframeOrigin ||
        event.source !== instance.iframe.contentWindow
      ) {
        return;
      }

      var parsed = parseInboundIframeMessage(event.data);
      if (!parsed) {
        return;
      }

      if (parsed.type === "AGENTDESK_READY") {
        var ch = activeChallenge;
        var now = Date.now();
        if (
          !ch ||
          ch.used ||
          ch.generation !== instance.generation ||
          now < ch.issuedAtMs ||
          now > ch.expiresAtMs
        ) {
          return;
        }
        if (
          parsed.payload.widgetId !== ch.widgetId ||
          parsed.payload.instanceId !== ch.instanceId ||
          !constantTimeEquals(parsed.payload.challenge, ch.challenge)
        ) {
          return;
        }

        ch.used = true;
        clearHandshakeTimers();
        instance.bridgeInitialized = true;
        instance.activeInstanceId = ch.instanceId;
        shell.setAttribute("data-bridge-initialized", "true");

        sendToIframe("AGENTDESK_INIT", {
          widgetId: config.widgetId,
          instanceId: ch.instanceId,
          isOpen: instance.isOpen,
        });
        return;
      }

      // Reject normal chat/panel events prior to successful handshake initialization
      if (
        !instance.bridgeInitialized ||
        !activeChallenge ||
        activeChallenge.generation !== instance.generation
      ) {
        return;
      }

      if (parsed.type === "AGENTDESK_CLOSE_REQUEST") {
        setOpen(false, true);
        return;
      }

      instance.lastBridgeAction = {
        type: parsed.type,
        payload: parsed.payload,
        instanceId: instance.activeInstanceId,
        generation: instance.generation,
      };

      if (parsed.type === "AGENTDESK_SEND_MESSAGE") {
        handleSendMessage(parsed.payload);
        return;
      }

      if (parsed.type === "AGENTDESK_RETRY_REQUEST") {
        handleRetryRequest(parsed.payload);
        return;
      }

      if (parsed.type === "AGENTDESK_CLEAR_CONVERSATION") {
        handleClearConversation();
      }
    }

    if (config.ok) {
      if (
        typeof window !== "undefined" &&
        typeof window.addEventListener === "function" &&
        !messageListenerAttached
      ) {
        window.addEventListener("message", onWindowMessage);
        messageListenerAttached = true;
      }

      var embedUrl = new URL("/widget/embed", config.iframeOrigin);
      embedUrl.searchParams.set("widgetId", config.widgetId);
      embedUrl.searchParams.set("parentOrigin", config.parentOrigin);

      var iframe = document.createElement("iframe");
      iframe.className = "adw-iframe";
      iframe.title = "AgentDesk Chat Assistant";
      iframe.src = embedUrl.toString();
      iframe.referrerPolicy = "no-referrer";
      iframe.setAttribute("referrerpolicy", "no-referrer");
      iframe.setAttribute("sandbox", "allow-scripts allow-same-origin");
      iframe.setAttribute("loading", "eager");

      setVisualState("loading");

      iframe.addEventListener("load", function () {
        clearLoadTimer();
        if (instance.state === "loading" || instance.state === "initializing") {
          setVisualState("loaded");
        }
        startChallengeHandshake();
      });

      iframe.addEventListener("error", function () {
        clearLoadTimer();
        clearHandshakeTimers();
        abortAllPendingFetches();
        inFlightClientMessageId = null;
        instance.bridgeInitialized = false;
        activeChallenge = null;
        setVisualState("error");
      });

      instance.loadTimer = setTimeout(function () {
        if (instance.state === "loading" || instance.state === "initializing") {
          setVisualState("error");
        }
      }, IFRAME_LOAD_TIMEOUT_MS);

      instance.iframe = iframe;
      bodyEl.appendChild(iframe);
    } else {
      setVisualState("config-error");
    }

    bodyEl.appendChild(statusOverlay);
    panel.appendChild(bodyEl);
    shell.appendChild(panel);
    shell.appendChild(launcher);
    shadow.appendChild(shell);

    launcher.addEventListener("click", function () {
      setOpen(!instance.isOpen, instance.isOpen);
    });

    panelCloseBtn.addEventListener("click", function () {
      setOpen(false, true);
    });

    fallbackCloseBtn.addEventListener("click", function () {
      setOpen(false, true);
    });

    function onKeyDown(event) {
      if (event && event.key === "Escape" && instance.isOpen) {
        setOpen(false, true);
      }
    }

    shadow.addEventListener("keydown", onKeyDown);
    if (typeof document.addEventListener === "function") {
      document.addEventListener("keydown", onKeyDown);
    }

    instance.dispose = function () {
      instance.disposed = true;
      conversationEpoch += 1;
      inFlightClientMessageId = null;
      activeChallenge = null;
      requestsById.clear();
      sessionState = null;
      lastSessionToken = null;
      sessionInFlightPromise = null;
      activeConversationId = null;
      abortAllPendingFetches();
      clearLoadTimer();
      clearHandshakeTimers();
      if (
        messageListenerAttached &&
        typeof window !== "undefined" &&
        typeof window.removeEventListener === "function"
      ) {
        window.removeEventListener("message", onWindowMessage);
        messageListenerAttached = false;
      }
      if (typeof document !== "undefined" && typeof document.removeEventListener === "function") {
        document.removeEventListener("keydown", onKeyDown);
      }
      if (registry && typeof registry.delete === "function") {
        registry.delete(registryKey);
      }
      if (host.parentNode && typeof host.parentNode.removeChild === "function") {
        host.parentNode.removeChild(host);
      }
    };

    mountParent.appendChild(host);
    instance.host = host;
    instance.shadow = shadow;
    instance.panel = panel;
    instance.launcher = launcher;
    instance.mounted = true;
  }

  if (
    typeof document !== "undefined" &&
    document.readyState === "loading" &&
    typeof document.addEventListener === "function"
  ) {
    document.addEventListener("DOMContentLoaded", mountWidget, { once: true });
  } else {
    mountWidget();
  }
})();
`;

function normalizeServerApiBaseUrl(raw: unknown): string | null {
  if (typeof raw !== "string") {
    return null;
  }
  const trimmed = raw.trim();
  if (!trimmed || /[\s\u0000-\u001f\u007f]/.test(trimmed)) {
    return null;
  }
  try {
    const parsed = new URL(trimmed);
    const scheme = parsed.protocol.toLowerCase();
    if (scheme !== "http:" && scheme !== "https:") {
      return null;
    }
    if (!parsed.hostname || !parsed.origin || parsed.origin === "null") {
      return null;
    }
    if (
      parsed.username !== "" ||
      parsed.password !== "" ||
      parsed.search !== "" ||
      parsed.hash !== ""
    ) {
      return null;
    }
    return parsed.toString().replace(/\/+$/, "");
  } catch {
    return null;
  }
}

export function buildWidgetLoaderScript(
  options?: WidgetLoaderScriptOptions
): string {
  const hasExplicitApiBaseUrl =
    Boolean(options) &&
    Object.prototype.hasOwnProperty.call(options, "apiBaseUrl");
  const normalizedApiBaseUrl = hasExplicitApiBaseUrl
    ? normalizeServerApiBaseUrl(options?.apiBaseUrl)
    : null;

  const injectedConfig =
    "var SERVER_API_BASE_URL_EXPLICIT = " +
    (hasExplicitApiBaseUrl ? "true" : "false") +
    ";\n" +
    "  var SERVER_API_BASE_URL = " +
    JSON.stringify(normalizedApiBaseUrl || "") +
    ";";

  return LOADER_IIFE_SOURCE.replace(
    "/*__AGENTDESK_LOADER_CONFIG__*/",
    injectedConfig
  );
}
