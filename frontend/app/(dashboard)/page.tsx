"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AppShell } from "@/components/layout/AppShell";
import { Badge } from "@/components/ui/Badge";
import { Button, getButtonClasses } from "@/components/ui/Button";
import { ConversationsIcon } from "@/components/ui/icons";
import { useAuth } from "@/lib/auth/AuthContext";
import { useBusiness } from "@/lib/business/BusinessContext";
import { BusinessOnboardingModal } from "@/components/business/BusinessOnboardingModal";
import { ChatPreviewDrawer } from "@/components/chat";
import { OwnerDashboardView } from "@/components/dashboard";

export default function DashboardPage() {
  const router = useRouter();
  const { user, isAuthenticated, isLoading } = useAuth();
  const {
    currentBusiness,
    isLoadingBusiness,
    businessError,
    refreshBusinesses,
  } = useBusiness();
  const [isOnboardingModalOpen, setIsOnboardingModalOpen] = useState(false);
  const [isChatDrawerOpen, setIsChatDrawerOpen] = useState(false);

  const canAccessOwnerActions =
    Boolean(currentBusiness) &&
    !isLoadingBusiness &&
    !businessError &&
    (!currentBusiness?.role || currentBusiness.role === "owner");

  useEffect(() => {
    if (!isLoading && !isAuthenticated) {
      router.replace("/login");
    }
  }, [isLoading, isAuthenticated, router]);

  if (isLoading) {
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

  const displayName =
    user?.full_name ||
    (user?.email ? user.email.split("@")[0] : "Business Owner");

  const hour = new Date().getHours();
  const timeGreeting =
    hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";

  return (
    <AppShell
      activeItem="dashboard"
      onConfigureWorkspace={() => setIsOnboardingModalOpen(true)}
    >
      <div className="space-y-8">
        {/* Top Greeting Section */}
        <section className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h2 className="text-2xl sm:text-3xl font-bold tracking-tight text-main-text">
              {timeGreeting}, {displayName}
            </h2>
            <p className="text-sm text-secondary-text mt-1">
              Here&apos;s what&apos;s happening with{" "}
              {currentBusiness ? currentBusiness.name : "your business"}.
            </p>
          </div>

          <div className="flex items-center gap-2.5 flex-wrap">
            {!currentBusiness && (
              <Badge variant="outline" className="text-xs py-1 px-3">
                Setup Needed
              </Badge>
            )}
            {canAccessOwnerActions && (
              <Button
                variant="primary"
                size="sm"
                className="text-xs"
                onClick={() => setIsChatDrawerOpen(true)}
              >
                <ConversationsIcon className="w-3.5 h-3.5 mr-1.5" />
                Preview Chat
              </Button>
            )}
            <Link
              href="/settings"
              className={getButtonClasses({
                variant: "secondary",
                size: "sm",
                className: "text-xs",
              })}
            >
              Workspace Settings
            </Link>
          </div>
        </section>

        <OwnerDashboardView
          businessId={currentBusiness?.id ?? null}
          businessName={currentBusiness?.name ?? null}
          businessRole={currentBusiness?.role ?? null}
          isLoadingBusiness={isLoadingBusiness}
          businessError={businessError}
          onRetryBusiness={() => void refreshBusinesses()}
          onOpenOnboarding={() => setIsOnboardingModalOpen(true)}
          onOpenPreviewChat={() => setIsChatDrawerOpen(true)}
        />
      </div>

      <BusinessOnboardingModal
        isOpen={isOnboardingModalOpen}
        onClose={() => setIsOnboardingModalOpen(false)}
      />

      <ChatPreviewDrawer
        isOpen={isChatDrawerOpen && canAccessOwnerActions}
        onClose={() => setIsChatDrawerOpen(false)}
        businessId={currentBusiness?.id}
        title={currentBusiness ? `${currentBusiness.name} Assistant` : undefined}
      />
    </AppShell>
  );
}
