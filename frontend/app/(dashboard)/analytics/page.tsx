"use client";

import React, { useEffect } from "react";
import { useRouter } from "next/navigation";
import { AppShell } from "@/components/layout/AppShell";
import { EmptyState } from "@/components/ui/EmptyState";
import { AlertCircleIcon } from "@/components/ui/icons";
import { AnalyticsView } from "@/components/analytics";
import { useAuth } from "@/lib/auth/AuthContext";
import { useBusiness } from "@/lib/business/BusinessContext";

export default function AnalyticsPage() {
  const router = useRouter();
  const { isAuthenticated, isLoading: isAuthLoading } = useAuth();
  const { currentBusiness, isLoadingBusiness, businessError } = useBusiness();

  useEffect(() => {
    if (!isAuthLoading && !isAuthenticated) {
      router.replace("/login");
    }
  }, [isAuthLoading, isAuthenticated, router]);

  if (isAuthLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-warm-ivory">
        <div className="flex flex-col items-center gap-3">
          <div className="w-8 h-8 rounded-full border-2 border-cherry border-t-transparent animate-spin" />
          <p className="text-xs text-secondary-text font-medium">
            Verifying session...
          </p>
        </div>
      </div>
    );
  }

  if (!isAuthenticated) {
    return null;
  }

  return (
    <AppShell activeItem="analytics">
      <div className="space-y-6">
        {businessError && (
          <div
            role="alert"
            className="flex items-center gap-2.5 p-3.5 rounded-xl bg-status-error/10 border border-status-error/20 text-status-error text-xs sm:text-sm shadow-xs"
          >
            <AlertCircleIcon className="w-4 h-4 shrink-0" />
            <span className="font-medium">{businessError}</span>
          </div>
        )}

        {!isLoadingBusiness && !currentBusiness && (
          <EmptyState
            title="No Active Workspace Selected"
            description="Please select or set up a business workspace to view analytics."
            actionText="Go to Dashboard"
            onAction={() => router.push("/")}
          />
        )}

        {isLoadingBusiness && !currentBusiness && (
          <div className="space-y-4 animate-pulse" aria-busy="true">
            <div className="h-20 rounded-xl bg-white border border-border-main" />
            <div className="h-28 rounded-xl bg-white border border-border-main" />
            <div className="h-64 rounded-xl bg-white border border-border-main" />
          </div>
        )}

        {currentBusiness && (
          <AnalyticsView
            businessId={currentBusiness.id}
            businessName={currentBusiness.name}
            businessRole={currentBusiness.role ?? null}
          />
        )}
      </div>
    </AppShell>
  );
}
