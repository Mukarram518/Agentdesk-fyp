"use client";

import React, { useEffect } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AppShell } from "@/components/layout/AppShell";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { AlertCircleIcon, MicIcon } from "@/components/ui/icons";
import { VoiceSimulatorView } from "@/components/voice";
import { useAuth } from "@/lib/auth/AuthContext";
import { useBusiness } from "@/lib/business/BusinessContext";

export default function VoiceSimulatorPage() {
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

  const isNonOwner =
    Boolean(currentBusiness?.role) && currentBusiness?.role !== "owner";

  return (
    <AppShell activeItem="voice">
      <div className="space-y-6">
        <header className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div className="space-y-1">
            <h1 className="text-lg sm:text-xl font-semibold text-main-text flex items-center gap-2">
              <MicIcon className="w-5 h-5 text-cherry" />
              <span>Voice Agent Simulator</span>
            </h1>
            <p className="text-xs text-secondary-text">
              Browser-based voice simulator powered by your business brain for{" "}
              <strong className="text-main-text">
                {currentBusiness?.name || "your workspace"}
              </strong>
              .
            </p>
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            <Link href="/agents">
              <Button type="button" variant="outline" size="sm">
                Voice &amp; Agent Config
              </Button>
            </Link>
          </div>
        </header>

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
            description="Select or create a business workspace before running the voice agent simulator."
            actionText="Go to Dashboard"
            onAction={() => router.push("/")}
          />
        )}

        {isLoadingBusiness && !currentBusiness && (
          <div className="space-y-4 animate-pulse" aria-busy="true">
            <div className="h-28 rounded-xl bg-white border border-border-main" />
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
              Only business owners can launch authenticated voice simulator
              sessions for <strong>{currentBusiness.name}</strong>.
            </p>
          </div>
        )}

        {currentBusiness && !isNonOwner && (
          <VoiceSimulatorView
            key={currentBusiness.id}
            businessId={currentBusiness.id}
          />
        )}
      </div>
    </AppShell>
  );
}
