import { NextRequest, NextResponse } from "next/server";
import {
  isValidWidgetUuid,
  normalizeWidgetOrigin,
  resolveServerBackendBaseUrl,
  validatePublicOriginPolicy,
} from "@/lib/widget/csp";
import {
  createSignedInternalEmbedConfigHeaders,
  INTERNAL_WIDGET_HOSTED_SESSION_PATH,
} from "@/lib/widget/internal-auth";

const SESSION_REQUEST_TIMEOUT_MS = 5000;
const MAX_REQUEST_BYTES = 8192;

function resolveAllowedFirstPartyOrigin(request: NextRequest): string | null {
  const rawOrigin = request.headers.get("origin");
  const normalizedOrigin = normalizeWidgetOrigin(rawOrigin);
  if (!normalizedOrigin) {
    return null;
  }

  const fetchSite = (request.headers.get("sec-fetch-site") || "").trim().toLowerCase();
  if (fetchSite === "cross-site") {
    return null;
  }

  const serverOrigin = normalizeWidgetOrigin(request.nextUrl.origin);
  const configuredFrontendOrigin = normalizeWidgetOrigin(
    process.env.FRONTEND_URL ?? process.env.NEXT_PUBLIC_APP_URL ?? ""
  );

  if (
    normalizedOrigin !== serverOrigin &&
    (!configuredFrontendOrigin || normalizedOrigin !== configuredFrontendOrigin)
  ) {
    return null;
  }

  return validatePublicOriginPolicy(normalizedOrigin);
}

/**
 * Same-origin Next.js route handler that exchanges a valid public_widget_id
 * for a short-lived public chat token for AgentDesk's hosted `/chat/[widgetId]` page.
 *
 * Security invariants:
 * - Rejects cross-site / untrusted Origins (HTTP 403).
 * - Authenticates to FastAPI via HMAC-SHA256 + timestamp + nonce using server-only secret.
 * - Preserves business.allowed_origins isolation for third-party embeds.
 */
export async function POST(request: NextRequest) {
  const allowedOrigin = resolveAllowedFirstPartyOrigin(request);
  if (!allowedOrigin) {
    return NextResponse.json(
      { detail: "Origin is not authorized for hosted public chat." },
      { status: 403 }
    );
  }

  let rawBody: string;
  try {
    rawBody = await request.text();
  } catch {
    return NextResponse.json(
      { detail: "Invalid request payload." },
      { status: 400 }
    );
  }

  if (!rawBody || rawBody.length > MAX_REQUEST_BYTES) {
    return NextResponse.json(
      { detail: "Invalid or oversized request payload." },
      { status: rawBody.length > MAX_REQUEST_BYTES ? 413 : 400 }
    );
  }

  let parsedBody: unknown;
  try {
    parsedBody = JSON.parse(rawBody);
  } catch {
    return NextResponse.json(
      { detail: "Malformed JSON request payload." },
      { status: 400 }
    );
  }

  if (typeof parsedBody !== "object" || parsedBody === null || Array.isArray(parsedBody)) {
    return NextResponse.json(
      { detail: "Invalid request body format." },
      { status: 422 }
    );
  }

  const record = parsedBody as Record<string, unknown>;
  const rawWidgetId = record.public_widget_id;
  if (!isValidWidgetUuid(rawWidgetId)) {
    return NextResponse.json(
      { detail: "Invalid public chat link identifier." },
      { status: 422 }
    );
  }
  const widgetId = rawWidgetId.trim().toLowerCase();

  let previousToken: string | null = null;
  if (record.previous_token !== undefined && record.previous_token !== null) {
    if (
      typeof record.previous_token !== "string" ||
      record.previous_token.trim().length > 4096
    ) {
      return NextResponse.json(
        { detail: "Invalid previous session token." },
        { status: 422 }
      );
    }
    previousToken = record.previous_token.trim() || null;
  }

  const backendBaseUrl = resolveServerBackendBaseUrl();
  if (!backendBaseUrl) {
    return NextResponse.json(
      { detail: "Public chat service is temporarily unavailable." },
      { status: 503 }
    );
  }

  const internalHeaders = createSignedInternalEmbedConfigHeaders(widgetId, {
    method: "POST",
    path: INTERNAL_WIDGET_HOSTED_SESSION_PATH,
  });
  if (!internalHeaders) {
    return NextResponse.json(
      { detail: "Public chat authentication is not configured." },
      { status: 503 }
    );
  }

  try {
    const backendRes = await fetch(
      `${backendBaseUrl}${INTERNAL_WIDGET_HOSTED_SESSION_PATH}`,
      {
        method: "POST",
        cache: "no-store",
        credentials: "omit",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          ...internalHeaders,
        },
        body: JSON.stringify({
          public_widget_id: widgetId,
          origin: allowedOrigin,
          previous_token: previousToken,
        }),
        signal: AbortSignal.timeout(SESSION_REQUEST_TIMEOUT_MS),
      }
    );

    let data: unknown = null;
    try {
      data = await backendRes.json();
    } catch {
      data = null;
    }

    if (!backendRes.ok) {
      const safeDetail =
        data &&
        typeof data === "object" &&
        typeof (data as Record<string, unknown>).detail === "string"
          ? ((data as Record<string, unknown>).detail as string)
          : "Unable to start public chat session.";

      const headers: Record<string, string> = {};
      const retryAfter = backendRes.headers.get("retry-after");
      if (retryAfter) {
        headers["Retry-After"] = retryAfter;
      }

      return NextResponse.json(
        { detail: safeDetail },
        { status: backendRes.status, headers }
      );
    }

    return NextResponse.json(data, {
      status: 200,
      headers: { "Cache-Control": "no-store" },
    });
  } catch {
    return NextResponse.json(
      { detail: "Public chat service is temporarily unavailable. Please try again." },
      { status: 503 }
    );
  }
}
