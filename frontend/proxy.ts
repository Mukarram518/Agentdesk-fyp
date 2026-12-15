import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import {
  DEFAULT_EMBED_CONFIG_TIMEOUT_MS,
  FRAME_ANCESTORS_NONE,
  buildFrameAncestorsCsp,
  buildWidgetEmbedCsp,
  isValidWidgetUuid,
  parsePublicEmbedConfigResponse,
  resolveServerBackendBaseUrl,
  validatePublicOriginPolicy,
} from "@/lib/widget/csp";
import {
  INTERNAL_WIDGET_EMBED_CONFIG_PATH,
  VERIFIED_WIDGET_CONTEXT_HEADER,
  createSignedInternalEmbedConfigHeaders,
  createSignedWidgetPageContextHeader,
} from "@/lib/widget/internal-auth";

const WIDGET_EMBED_PATH = "/widget/embed";

function isWidgetEmbedPath(pathname: string): boolean {
  return pathname === WIDGET_EMBED_PATH || pathname === `${WIDGET_EMBED_PATH}/`;
}

function createDeniedWidgetResponse(sanitizedRequestHeaders: Headers): NextResponse {
  const response = NextResponse.next({
    request: {
      headers: sanitizedRequestHeaders,
    },
  });
  response.headers.set(
    "Content-Security-Policy",
    buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE)
  );
  response.headers.set("X-Frame-Options", "DENY");
  response.headers.set("Cache-Control", "no-store");
  return response;
}

function createAllowedWidgetResponse(
  verifiedRequestHeaders: Headers,
  cspHeader: string
): NextResponse {
  const response = NextResponse.next({
    request: {
      headers: verifiedRequestHeaders,
    },
  });
  response.headers.set("Content-Security-Policy", buildWidgetEmbedCsp(cspHeader));
  response.headers.delete("X-Frame-Options");
  response.headers.set("Cache-Control", "no-store");
  return response;
}

/**
 * Next.js 16 Proxy enforcing dynamic HTTP `Content-Security-Policy: frame-ancestors`,
 * cache isolation, and tamper-resistant internal verified-origin context handoff on `/widget/embed`.
 *
 * Security invariants:
 * - Always strips any client-supplied `x-agentdesk-verified-widget-context` header first.
 * - Never trusts client-supplied `parentOrigin` or backend URLs without backend verification.
 * - Signs server-to-server requests to `/api/v1/internal/widget/embed-config` using
 *   server-only `INTERNAL_WIDGET_CONFIG_SECRET` HMAC-SHA256, fresh timestamp, and nonce.
 * - Forwards signed verified context strictly via Next.js internal request headers
 *   (never attached to outgoing browser response headers).
 * - Fails closed (`frame-ancestors 'none'` + `X-Frame-Options: DENY`) on any validation,
 *   origin, secret, or backend failure.
 */
export async function proxy(request: NextRequest): Promise<NextResponse> {
  if (!isWidgetEmbedPath(request.nextUrl.pathname)) {
    return NextResponse.next();
  }

  // Strip any untrusted incoming context header before validation
  const sanitizedRequestHeaders = new Headers(request.headers);
  sanitizedRequestHeaders.delete(VERIFIED_WIDGET_CONTEXT_HEADER);

  const rawWidgetId = request.nextUrl.searchParams.get("widgetId");
  if (!isValidWidgetUuid(rawWidgetId)) {
    return createDeniedWidgetResponse(sanitizedRequestHeaders);
  }
  const widgetId = rawWidgetId.trim().toLowerCase();

  const rawParentOrigin = request.nextUrl.searchParams.get("parentOrigin");
  const normalizedParentOrigin = validatePublicOriginPolicy(rawParentOrigin);
  if (!normalizedParentOrigin) {
    return createDeniedWidgetResponse(sanitizedRequestHeaders);
  }

  const backendBaseUrl = resolveServerBackendBaseUrl();
  if (!backendBaseUrl) {
    return createDeniedWidgetResponse(sanitizedRequestHeaders);
  }

  const internalAuthHeaders = createSignedInternalEmbedConfigHeaders(widgetId);
  if (!internalAuthHeaders) {
    return createDeniedWidgetResponse(sanitizedRequestHeaders);
  }

  const embedConfigUrl =
    `${backendBaseUrl}${INTERNAL_WIDGET_EMBED_CONFIG_PATH}?public_widget_id=${encodeURIComponent(widgetId)}`;

  try {
    const backendResponse = await fetch(embedConfigUrl, {
      method: "GET",
      cache: "no-store",
      credentials: "omit",
      headers: {
        Accept: "application/json",
        ...internalAuthHeaders,
      },
      signal: AbortSignal.timeout(DEFAULT_EMBED_CONFIG_TIMEOUT_MS),
    });

    if (!backendResponse.ok) {
      return createDeniedWidgetResponse(sanitizedRequestHeaders);
    }

    const rawPayload: unknown = await backendResponse.json();
    const config = parsePublicEmbedConfigResponse(rawPayload);
    if (!config || !config.chatEnabled) {
      return createDeniedWidgetResponse(sanitizedRequestHeaders);
    }

    const verifiedOrigin = config.allowedOrigins.find(
      (allowedOrigin) => allowedOrigin === normalizedParentOrigin
    );
    if (!verifiedOrigin) {
      return createDeniedWidgetResponse(sanitizedRequestHeaders);
    }

    const cspHeader = buildFrameAncestorsCsp([verifiedOrigin], {
      chatEnabled: config.chatEnabled,
    });
    if (cspHeader === FRAME_ANCESTORS_NONE) {
      return createDeniedWidgetResponse(sanitizedRequestHeaders);
    }

    const signedContextToken = createSignedWidgetPageContextHeader({
      widgetId,
      verifiedParentOrigin: verifiedOrigin,
      businessName: config.businessName,
      greeting: config.greeting,
      languagePriority: config.languagePriority,
      chatEnabled: config.chatEnabled,
    });
    if (!signedContextToken) {
      return createDeniedWidgetResponse(sanitizedRequestHeaders);
    }

    sanitizedRequestHeaders.set(VERIFIED_WIDGET_CONTEXT_HEADER, signedContextToken);
    return createAllowedWidgetResponse(sanitizedRequestHeaders, cspHeader);
  } catch {
    return createDeniedWidgetResponse(sanitizedRequestHeaders);
  }
}

export const config = {
  matcher: ["/widget/embed"],
};
