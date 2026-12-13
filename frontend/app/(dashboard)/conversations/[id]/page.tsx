"use client";

import React, { Suspense, useEffect } from "react";
import { useParams, useRouter } from "next/navigation";
import { AppShell } from "@/components/layout/AppShell";
import { EmptyState } from "@/components/ui/EmptyState";
import { AlertCircleIcon } from "@/components/ui/icons";
import { ConversationDetailView } from "@/components/conversations";
import { useAuth } from "@/lib/auth/AuthContext";
import { useBusiness } from "@/lib/business/BusinessContext";

function PageLoadingFallback({ label = "Loading conversation..." }: { label?: string }) {
  return (
    <div className="min-h-screen flex items-center justify-center bg-warm-ivory">
      <div className="flex flex-col items-center gap-3">
        <div className="w-8 h-8 rounded-full border-2 border-cherry border-t-transparent animate-spin" />
        <p className="text-xs text-secondary-text font-medium">{label}</p>
      </div>
    </div>
  );
}

function ConversationDetailContent() {
  const router = useRouter();
  const params = useParams<{ id: string }>();
  const rawId = params?.id;
  const conversationId = Array.isArray(rawId) ? rawId[0] : (rawId ?? "");

  const { isAuthenticated, isLoading: isAuthLoading } = useAuth();
  const { currentBusiness, isLoadingBusiness, businessError } = useBusiness();

  useEffect(() => {
    if (!isAuthLoading && !isAuthenticated) {
      router.replace("/login");
    }
  }, [isAuthLoading, isAuthenticated, router]);

  if (isAuthLoading) {
    return <PageLoadingFallback label="Verifying session..." />;
  }

  if (!isAuthenticated) {
    return null;
  }

  const isNonOwner =
    Boolean(currentBusiness?.role) && currentBusiness?.role !== "owner";

  return (
    <AppShell activeItem="conversations">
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
            description="Please select or set up a business workspace to view this conversation."
            actionText="Go to Dashboard"
            onAction={() => router.push("/")}
          />
        )}

        {isLoadingBusiness && !currentBusiness && (
          <div className="space-y-4 animate-pulse" aria-busy="true">
            <div className="h-8 w-44 rounded-lg bg-white border border-border-main" />
            <div className="h-36 rounded-xl bg-white border border-border-main" />
            <div className="h-64 rounded-xl bg-white border border-border-main" />
          </div>
        )}

        {currentBusiness && isNonOwner && (
          <div
            role="alert"
            className="p-6 rounded-xl bg-white border border-border-main space-y-3"
          >
            <div className="flex items-center gap-2 text-status-error text-sm font-semibold">
              <AlertCircleIcon className="w-4 h-4 shrink-0" />
              <span>Owner Authorization Required</span>
            </div>
            <p className="text-xs text-secondary-text">
              Only business owners can view conversation details for{" "}
              <strong>{currentBusiness.name}</strong>.
            </p>
          </div>
        )}

        {currentBusiness && !isNonOwner && (
          <ConversationDetailView
            businessId={currentBusiness.id}
            conversationId={conversationId}
          />
        )}
      </div>
    </AppShell>
  );
}

export default function ConversationDetailPage() {
  return (
    <Suspense fallback={<PageLoadingFallback />}>
      <ConversationDetailContent />
    </Suspense>
  );
}
