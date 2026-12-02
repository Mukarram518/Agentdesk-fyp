import React, { Suspense } from "react";
import { headers } from "next/headers";
import { connection } from "next/server";
import { PublicWidgetEmbedShell } from "@/components/widget/PublicWidgetEmbedShell";
import {
  VERIFIED_WIDGET_CONTEXT_HEADER,
  verifySignedWidgetPageContextHeader,
} from "@/lib/widget/internal-auth";

type WidgetEmbedSearchParams = Promise<{
  [key: string]: string | string[] | undefined;
}>;

function extractFirstParam(
  value: string | string[] | undefined
): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

async function WidgetEmbedContent({
  searchParams,
}: {
  searchParams: WidgetEmbedSearchParams;
}) {
  await connection();
  const [resolvedParams, requestHeaders] = await Promise.all([
    searchParams,
    headers(),
  ]);

  const rawWidgetId = extractFirstParam(resolvedParams.widgetId);
  const rawParentOrigin = extractFirstParam(resolvedParams.parentOrigin);
  const rawContextHeader = requestHeaders.get(VERIFIED_WIDGET_CONTEXT_HEADER);

  const verifiedContext = verifySignedWidgetPageContextHeader(rawContextHeader, {
    expectedWidgetId: rawWidgetId,
    expectedParentOrigin: rawParentOrigin,
  });

  if (!verifiedContext || !verifiedContext.chatEnabled) {
    return (
      <PublicWidgetEmbedShell
        widgetId={null}
        verifiedParentOrigin={null}
        businessName={null}
        greeting={null}
        languagePriority={[]}
        chatEnabled={false}
      />
    );
  }

  return (
    <PublicWidgetEmbedShell
      widgetId={verifiedContext.widgetId}
      verifiedParentOrigin={verifiedContext.verifiedParentOrigin}
      businessName={verifiedContext.businessName}
      greeting={verifiedContext.greeting}
      languagePriority={verifiedContext.languagePriority}
      chatEnabled={verifiedContext.chatEnabled}
    />
  );
}

/**
 * Public hosted iframe route (/widget/embed).
 * Wraps runtime searchParams and verified header inspection in Suspense to satisfy
 * Next.js 16 Cache Components while never trusting raw URL parentOrigin query hints.
 */
export default function WidgetEmbedPage({
  searchParams,
}: {
  searchParams: WidgetEmbedSearchParams;
}) {
  return (
    <Suspense
      fallback={
        <div
          data-testid="widget-embed-loading"
          className="flex-1 w-full min-h-screen flex items-center justify-center p-4 bg-transparent text-xs text-secondary-text"
        >
          Initializing widget...
        </div>
      }
    >
      <WidgetEmbedContent searchParams={searchParams} />
    </Suspense>
  );
}
