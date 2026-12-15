/**
 * Defensive Origin Validation & Dynamic Content-Security-Policy Helpers
 * for the Public Hosted Chat Widget (/widget/embed).
 *
 * Security guarantees:
 * - Strict RFC 6454 origin normalization rejecting wildcards, 'null', paths,
 *   queries, fragments, credentials, whitespace, control characters, and
 *   CSP delimiter characters (';', ',', quotes).
 * - Enforces HTTPS for customer origins in production while permitting only
 *   explicit local development hosts (localhost, 127.0.0.1, [::1]) in
 *   non-production environments.
 * - Fails closed to "frame-ancestors 'none'" on empty, disabled, invalid,
 *   or unexpected backend configuration payloads.
 */

export const DEFAULT_BACKEND_API_URL = "http://localhost:8000";
export const FRAME_ANCESTORS_NONE = "frame-ancestors 'none'";
export const WIDGET_EMBED_SANDBOX_CSP_DIRECTIVES =
  "object-src 'none'; base-uri 'none'; form-action 'none'; connect-src 'none'";
export const DEFAULT_EMBED_CONFIG_TIMEOUT_MS = 3000;
export const MAX_ALLOWED_WIDGET_ORIGINS = 50;

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const DEVELOPMENT_LOCAL_HOSTS = new Set([
  "localhost",
  "127.0.0.1",
  "[::1]",
]);

export interface ValidatedPublicEmbedConfig {
  businessName: string;
  chatEnabled: boolean;
  greeting: string | null;
  languagePriority: string[];
  allowedOrigins: string[];
}

export interface OriginPolicyOptions {
  environment?: string;
}

export interface FrameAncestorsOptions extends OriginPolicyOptions {
  chatEnabled?: boolean;
}

function normalizeEnvironmentValue(value?: string | null): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const normalized = value.trim().toLowerCase();
  return normalized.length > 0 ? normalized : null;
}

/**
 * Resolves the effective runtime environment name.
 * Defaults to "development" when neither ENVIRONMENT nor NODE_ENV is set,
 * treats empty or whitespace-only values as unset so fallback precedence
 * still applies, while strictly treating Next.js production builds
 * (NODE_ENV=production) as "production" unless explicitly overridden by ENVIRONMENT.
 */
export function resolveWidgetEnvironment(explicitEnv?: string): string {
  return (
    normalizeEnvironmentValue(explicitEnv) ??
    normalizeEnvironmentValue(process.env.ENVIRONMENT) ??
    normalizeEnvironmentValue(process.env.NODE_ENV) ??
    "development"
  );
}

/**
 * Validates that a candidate value is a canonical UUID string.
 */
export function isValidWidgetUuid(value: unknown): value is string {
  return typeof value === "string" && UUID_REGEX.test(value.trim());
}

/**
 * Normalizes an HTTP/HTTPS origin to RFC 6454 format (`scheme://host[:port]`).
 *
 * Returns null if the input contains wildcards, 'null', whitespace, control
 * characters, CSP delimiters, paths, query strings, fragments, userinfo,
 * backslashes, or non-HTTP(S) schemes.
 */
export function normalizeWidgetOrigin(origin: unknown): string | null {
  if (typeof origin !== "string") {
    return null;
  }

  const cleaned = origin.trim();
  if (!cleaned) {
    return null;
  }

  const lowerCleaned = cleaned.toLowerCase();
  if (lowerCleaned === "null" || cleaned === "*") {
    return null;
  }

  // Reject spaces, control characters, wildcards, query/hash/userinfo/CSP delimiters
  if (
    /[\s\u0000-\u001f\u007f*?#@\\;,'"`]/.test(cleaned)
  ) {
    return null;
  }

  try {
    const parsed = new URL(cleaned);
    const scheme = parsed.protocol.toLowerCase();
    if (scheme !== "http:" && scheme !== "https:") {
      return null;
    }

    if (!parsed.hostname || parsed.origin === "null") {
      return null;
    }

    // RFC 6454 origins must not include paths (other than default '/'), queries,
    // fragments, or embedded credentials.
    if (
      parsed.pathname !== "/" ||
      parsed.search !== "" ||
      parsed.hash !== "" ||
      parsed.username !== "" ||
      parsed.password !== ""
    ) {
      return null;
    }

    const normalized = parsed.origin.toLowerCase();
    if (
      !normalized ||
      normalized === "null" ||
      /[\s\u0000-\u001f\u007f*;,'"`\\]/.test(normalized)
    ) {
      return null;
    }

    return normalized;
  } catch {
    return null;
  }
}

/**
 * Normalizes and validates a single origin under AgentDesk's public widget origin policy.
 *
 * - HTTPS origins are permitted across all environments.
 * - HTTP origins are permitted ONLY for localhost development hosts
 *   (localhost, 127.0.0.1, [::1]) in non-production environments.
 */
export function validatePublicOriginPolicy(
  origin: unknown,
  environment?: string
): string | null {
  const normalized = normalizeWidgetOrigin(origin);
  if (!normalized) {
    return null;
  }

  const env = resolveWidgetEnvironment(environment);
  try {
    const parsed = new URL(normalized);
    if (parsed.protocol === "http:") {
      const hostname = parsed.hostname.toLowerCase();
      if (env === "production" || !DEVELOPMENT_LOCAL_HOSTS.has(hostname)) {
        return null;
      }
    }
    return normalized;
  } catch {
    return null;
  }
}

/**
 * Safely constructs an HTTP `Content-Security-Policy: frame-ancestors ...` directive.
 * Filters out invalid, wildcard, or policy-disallowed origins and fails closed
 * to `frame-ancestors 'none'` whenever no valid origins remain or chat is disabled.
 */
export function buildFrameAncestorsCsp(
  origins: readonly unknown[],
  options: FrameAncestorsOptions = {}
): string {
  if (options.chatEnabled === false || !Array.isArray(origins)) {
    return FRAME_ANCESTORS_NONE;
  }

  const env = resolveWidgetEnvironment(options.environment);
  const validated: string[] = [];
  const seen = new Set<string>();

  for (const entry of origins) {
    const normalized = validatePublicOriginPolicy(entry, env);
    if (normalized && !seen.has(normalized)) {
      seen.add(normalized);
      validated.push(normalized);
    }
  }

  if (validated.length === 0) {
    return FRAME_ANCESTORS_NONE;
  }

  return `frame-ancestors ${validated.join(" ")}`;
}

/**
 * Composes the full `/widget/embed` Content-Security-Policy header combining
 * dynamic `frame-ancestors` with strict plugin/base/form/network restrictions.
 */
export function buildWidgetEmbedCsp(frameAncestorsDirective: string): string {
  const cleanFrameAncestors = frameAncestorsDirective.trim() || FRAME_ANCESTORS_NONE;
  return `${cleanFrameAncestors}; ${WIDGET_EMBED_SANDBOX_CSP_DIRECTIVES}`;
}

/**
 * Validates the backend `/api/v1/chat/widget/embed-config` JSON payload defensively.
 * Returns null (causing the proxy to fail closed) if the response shape or any
 * origin entry is syntactically malformed or unexpected.
 */
export function parsePublicEmbedConfigResponse(
  payload: unknown,
  options: OriginPolicyOptions = {}
): ValidatedPublicEmbedConfig | null {
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    return null;
  }

  const record = payload as Record<string, unknown>;

  if (typeof record.business_name !== "string") {
    return null;
  }

  if (typeof record.chat_enabled !== "boolean") {
    return null;
  }

  if (record.greeting !== null && typeof record.greeting !== "string") {
    return null;
  }

  if (
    !Array.isArray(record.language_priority) ||
    !record.language_priority.every((item) => typeof item === "string")
  ) {
    return null;
  }

  if (
    !Array.isArray(record.allowed_origins) ||
    record.allowed_origins.length > MAX_ALLOWED_WIDGET_ORIGINS ||
    !record.allowed_origins.every((item) => typeof item === "string")
  ) {
    return null;
  }

  const env = resolveWidgetEnvironment(options.environment);
  const allowedOrigins: string[] = [];
  const seen = new Set<string>();

  for (const rawOrigin of record.allowed_origins) {
    // Reject the entire payload if any origin entry is syntactically malformed,
    // contains a wildcard, or attempts header/directive injection.
    const syntacticallyValid = normalizeWidgetOrigin(rawOrigin);
    if (!syntacticallyValid) {
      return null;
    }

    const policyValid = validatePublicOriginPolicy(syntacticallyValid, env);
    if (policyValid && !seen.has(policyValid)) {
      seen.add(policyValid);
      allowedOrigins.push(policyValid);
    }
  }

  return {
    businessName: record.business_name,
    chatEnabled: record.chat_enabled,
    greeting: record.greeting,
    languagePriority: [...record.language_priority],
    allowedOrigins,
  };
}

/**
 * Resolves the server-configured FastAPI backend base URL from NEXT_PUBLIC_API_URL,
 * never from incoming request headers or query parameters.
 *
 * Security policy:
 * - Production requires HTTPS backend URLs.
 * - Non-production allows HTTP only for local development hosts (localhost, 127.0.0.1, [::1]).
 */
export function resolveServerBackendBaseUrl(environment?: string): string | null {
  const raw = (process.env.NEXT_PUBLIC_API_URL ?? "").trim() || DEFAULT_BACKEND_API_URL;
  const env = resolveWidgetEnvironment(environment);

  try {
    const parsed = new URL(raw);
    const scheme = parsed.protocol.toLowerCase();
    if (scheme !== "http:" && scheme !== "https:") {
      return null;
    }
    if (parsed.username !== "" || parsed.password !== "" || parsed.search !== "" || parsed.hash !== "") {
      return null;
    }
    if (scheme === "http:") {
      const hostname = parsed.hostname.toLowerCase();
      if (env === "production" || !DEVELOPMENT_LOCAL_HOSTS.has(hostname)) {
        return null;
      }
    }
    return parsed.toString().replace(/\/+$/, "");
  } catch {
    return null;
  }
}
