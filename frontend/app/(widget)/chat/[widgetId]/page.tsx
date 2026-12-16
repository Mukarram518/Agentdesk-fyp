import React, { Suspense } from "react";
import { connection } from "next/server";
import { PublicShareableChatShell } from "@/components/widget/PublicShareableChatShell";
import {
  DEFAULT_EMBED_CONFIG_TIMEOUT_MS,
  isValidWidgetUuid,
  parsePublicEmbedConfigResponse,
  resolveServerBackendBaseUrl,
} from "@/lib/widget/csp";
import {
  createSignedInternalEmbedConfigHeaders,
  INTERNAL_WIDGET_EMBED_CONFIG_PATH,
} from "@/lib/widget/internal-auth";

type PublicChatParams = Promise<{
  widgetId?: string;
}>;

async function PublicShareableChatContent({
  params,
}: {
  params: PublicChatParams;
}) {
  await connection();
  const { widgetId: rawWidgetId } = await params;

  if (!isValidWidgetUuid(rawWidgetId)) {
    return <PublicShareableChatShell status="unavailable" />;
  }

  const widgetId = rawWidgetId.trim().toLowerCase();
  const backendBaseUrl = resolveServerBackendBaseUrl();
  const internalHeaders = createSignedInternalEmbedConfigHeaders(widgetId);

  if (!backendBaseUrl || !internalHeaders) {
    return <PublicShareableChatShell status="unavailable" />;
  }

  let config: ReturnType<typeof parsePublicEmbedConfigResponse> = null;
  try {
    const response = await fetch(
      `${backendBaseUrl}${INTERNAL_WIDGET_EMBED_CONFIG_PATH}?public_widget_id=${encodeURIComponent(widgetId)}`,
      {
        method: "GET",
        cache: "no-store",
        credentials: "omit",
        headers: {
          Accept: "application/json",
          ...internalHeaders,
        },
        signal: AbortSignal.timeout(DEFAULT_EMBED_CONFIG_TIMEOUT_MS),
      }
    );

    if (response.ok) {
      const rawPayload: unknown = await response.json();
      config = parsePublicEmbedConfigResponse(rawPayload);
    }
  } catch {
    config = null;
  }

  if (!config) {
    return <PublicShareableChatShell status="unavailable" />;
  }

  if (!config.chatEnabled) {
    return (
      <PublicShareableChatShell
        status="disabled"
        widgetId={widgetId}
        businessName={config.businessName}
        languagePriority={config.languagePriority}
      />
    );
  }

  return (
    <PublicShareableChatShell
      status="active"
      widgetId={widgetId}
      businessName={config.businessName}
      greeting={config.greeting}
      languagePriority={config.languagePriority}
      apiBaseUrl={backendBaseUrl}
    />
  );
}

/**
 * First-party public shareable chat route (`/chat/[widgetId]`).
 * Runs inside the isolated `(widget)` layout with zero owner authentication cookies.
 */
export default function PublicShareableChatPage({
  params,
}: {
  params: PublicChatParams;
}) {
  return (
    <Suspense
      fallback={
        <div className="min-h-screen w-full flex items-center justify-center p-4 bg-warm-ivory text-xs text-secondary-text">
          Loading chat assistant...
        </div>
      }
    >
      <PublicShareableChatContent params={params} />
    </Suspense>
  );
}
