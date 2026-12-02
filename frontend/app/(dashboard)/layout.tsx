import React from "react";
import { AuthProvider } from "@/lib/auth/AuthContext";
import { BusinessProvider } from "@/lib/business/BusinessContext";

/**
 * Authenticated dashboard route-group layout.
 * Preserves AuthProvider -> BusinessProvider ordering and dashboard background.
 */
export default function DashboardLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <AuthProvider>
      <BusinessProvider>
        <div
          data-testid="dashboard-layout"
          className="min-h-screen flex-1 flex flex-col bg-warm-ivory text-main-text"
        >
          {children}
        </div>
      </BusinessProvider>
    </AuthProvider>
  );
}
