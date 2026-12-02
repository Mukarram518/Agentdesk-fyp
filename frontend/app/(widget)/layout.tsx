import React from "react";

/**
 * Isolated public widget route-group layout.
 *
 * Security invariants:
 * - Zero dashboard authentication or business context providers.
 * - Never triggers /api/v1/auth/me or depends on agentdesk_session cookies.
 * - Renders a transparent, responsive container suitable for hosted iframe embedding.
 */
export default function WidgetLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <div
      data-testid="widget-layout"
      className="min-h-screen flex-1 flex flex-col bg-transparent text-main-text"
    >
      {children}
    </div>
  );
}
