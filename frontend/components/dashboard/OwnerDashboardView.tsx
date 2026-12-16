"use client";

import React, { useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  AlertCircleIcon,
  ArrowRightIcon,
  CheckCircleIcon,
  RefreshIcon,
  SparklesIcon,
} from "@/components/ui/icons";
import {
  useDashboard,
  type DashboardStore,
} from "@/lib/dashboard";
import { ChannelStatusSection } from "./ChannelStatusSection";
import {
  DashboardMetricsGrid,
  type DashboardOverviewTab,
} from "./DashboardMetricsGrid";
import { RecentConversationsCard } from "./RecentConversationsCard";
import { RecentLeadsCard } from "./RecentLeadsCard";
import { SetupReadinessSection } from "./SetupReadinessSection";
import { UpcomingAppointmentsCard } from "./UpcomingAppointmentsCard";

export interface OwnerDashboardViewProps {
  businessId?: string | null;
  businessName?: string | null;
  businessRole?: string | null;
  isLoadingBusiness: boolean;
  businessError: string | null;
  onRetryBusiness?: () => void;
  onOpenOnboarding?: () => void;
  onOpenPreviewChat?: () => void;
  store?: DashboardStore;
  autoFetch?: boolean;
}

export function OwnerDashboardView({
  businessId = null,
  businessName = null,
  businessRole = null,
  isLoadingBusiness,
  businessError,
  onRetryBusiness,
  onOpenOnboarding,
  onOpenPreviewChat,
  store,
  autoFetch = true,
}: OwnerDashboardViewProps) {
  const [activeTab, setActiveTab] = useState<DashboardOverviewTab>("all");

  const hasBusiness = Boolean(businessId);
  const isOwner = !businessRole || businessRole === "owner";
  const canLoadSummary = Boolean(
    hasBusiness && !isLoadingBusiness && !businessError && isOwner
  );

  const { summary, isLoading, error, isForbidden, refetch } = useDashboard({
    businessId,
    store,
    enabled: autoFetch && canLoadSummary,
  });

  const showOwnerRestriction = hasBusiness && (!isOwner || isForbidden);

  return (
    <div className="space-y-8">
      {/* Workspace Readiness / Setup Guidance Banner */}
      <section className="p-6 rounded-2xl border border-border-main bg-gradient-to-r from-sidebar-bg via-warm-ivory to-white shadow-xs relative overflow-hidden">
        <div className="absolute right-0 top-0 translate-x-12 -translate-y-12 w-64 h-64 bg-cherry-light/30 rounded-full blur-3xl pointer-events-none" />

        {businessError ? (
          <div className="relative z-10 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
            <div className="max-w-2xl">
              <div className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium bg-status-error/10 text-status-error border border-status-error/20 mb-3">
                <span>Workspace Error</span>
              </div>
              <h3 className="text-lg sm:text-xl font-semibold text-main-text">
                Unable to load workspace details
              </h3>
              <p className="text-xs sm:text-sm text-secondary-text mt-1.5 leading-relaxed">
                {businessError}
              </p>
            </div>
            {onRetryBusiness && (
              <Button
                variant="outline"
                size="sm"
                onClick={onRetryBusiness}
                className="text-xs self-start sm:self-center"
              >
                Retry
              </Button>
            )}
          </div>
        ) : isLoadingBusiness ? (
          <div className="relative z-10 animate-pulse space-y-4">
            <div className="w-36 h-5 bg-cherry-light/40 rounded-full" />
            <div className="w-2/3 h-7 bg-warm-ivory border border-border-soft rounded-lg" />
            <div className="w-full max-w-xl h-4 bg-warm-ivory border border-border-soft rounded-md" />
            <div className="pt-2 flex items-center gap-2 text-xs text-secondary-text font-medium">
              <div className="w-3.5 h-3.5 rounded-full border-2 border-cherry border-t-transparent animate-spin" />
              <span>Loading workspace state...</span>
            </div>
          </div>
        ) : hasBusiness ? (
          <div className="relative z-10 flex flex-col lg:flex-row lg:items-center lg:justify-between gap-6">
            <div className="max-w-2xl">
              <div className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium bg-cherry-soft text-cherry border border-border-soft mb-3">
                <CheckCircleIcon className="w-3.5 h-3.5 text-cherry" />
                <span>Workspace Active</span>
              </div>
              <h3 className="text-lg sm:text-xl font-semibold text-main-text">
                Welcome to {businessName || "your workspace"}
              </h3>
              <p className="text-xs sm:text-sm text-secondary-text mt-1.5 leading-relaxed">
                Monitor customer conversations, captured leads, upcoming bookings,
                and channel readiness across your business workspace.
              </p>
            </div>

            <div className="flex items-center gap-2.5">
              {canLoadSummary && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={isLoading}
                  onClick={() => void refetch()}
                >
                  <RefreshIcon
                    className={`w-3.5 h-3.5 mr-1.5 ${
                      isLoading ? "animate-spin" : ""
                    }`}
                  />
                  <span>Refresh</span>
                </Button>
              )}
              <Badge variant="cherry" className="text-xs py-1.5 px-3 font-medium">
                {summary?.knowledge.is_ready ? "AI Ready" : "Setup In Progress"}
              </Badge>
            </div>
          </div>
        ) : (
          <div className="relative z-10 flex flex-col lg:flex-row lg:items-center lg:justify-between gap-6">
            <div className="max-w-2xl">
              <div className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium bg-cherry-soft text-cherry border border-border-soft mb-3">
                <SparklesIcon className="w-3.5 h-3.5 text-cherry" />
                <span>Workspace Ready for Setup</span>
              </div>
              <h3 className="text-lg sm:text-xl font-semibold text-main-text">
                Complete your business setup to activate AI agents
              </h3>
              <p className="text-xs sm:text-sm text-secondary-text mt-1.5 leading-relaxed">
                Connect your business knowledge base and communication channels.
                Once configured, your AI agents will automatically interact with
                visitors, qualify leads, and manage bookings.
              </p>
            </div>

            {onOpenOnboarding && (
              <div className="flex flex-col sm:flex-row gap-3">
                <Button
                  variant="primary"
                  size="sm"
                  onClick={onOpenOnboarding}
                  className="gap-2 text-xs"
                >
                  <span>Start Configuration</span>
                  <ArrowRightIcon className="w-3.5 h-3.5" />
                </Button>
              </div>
            )}
          </div>
        )}

        <SetupReadinessSection
          knowledge={summary?.knowledge}
          agents={summary?.agents}
          setup={summary?.setup}
        />
      </section>

      {/* Owner Authorization Guard for Non-Owner Members */}
      {showOwnerRestriction ? (
        <div
          role="alert"
          data-testid="dashboard-owner-only-notice"
          className="p-6 rounded-xl bg-white border border-border-main space-y-2 shadow-xs"
        >
          <div className="flex items-center gap-2 text-status-error text-sm font-semibold">
            <AlertCircleIcon className="w-4 h-4 shrink-0" />
            <span>Owner Authorization Required</span>
          </div>
          <p className="text-xs text-secondary-text">
            Only business owners can view overview metrics, customer conversations,
            captured leads, and channel integration details for{" "}
            <strong className="text-main-text">
              {businessName || "this workspace"}
            </strong>
            .
          </p>
        </div>
      ) : (
        <>
          {error && (
            <div
              role="alert"
              data-testid="dashboard-error-banner"
              className="flex items-center justify-between gap-3 p-3.5 rounded-xl bg-status-error/10 border border-status-error/20 text-status-error text-xs"
            >
              <div className="flex items-center gap-2">
                <AlertCircleIcon className="w-4 h-4 shrink-0" />
                <span>{error}</span>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void refetch()}
              >
                Retry
              </Button>
            </div>
          )}

          {/* Metric Overview Cards & Recent Activity (hidden when initial fetch fails with no data) */}
          {(!error || summary) && (
            <>
              <DashboardMetricsGrid
                overview={summary?.overview}
                activeTab={activeTab}
                isLoading={isLoading}
                onSelectTab={setActiveTab}
              />

              {/* Tab Filter Pills */}
              <div className="flex items-center gap-2 pt-2 border-b border-border-main pb-3 flex-wrap">
                <span className="text-xs text-secondary-text mr-2 font-medium">
                  Filter view:
                </span>
                {(["all", "conversations", "leads", "appointments"] as const).map(
                  (tab) => (
                    <button
                      key={tab}
                      type="button"
                      aria-pressed={activeTab === tab}
                      onClick={() => setActiveTab(tab)}
                      className={`text-xs px-3 py-1.5 rounded-md font-medium capitalize transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40 ${
                        activeTab === tab
                          ? "bg-cherry text-white shadow-xs"
                          : "bg-white text-secondary-text border border-border-main hover:text-main-text hover:bg-cherry-soft"
                      }`}
                    >
                      {tab === "all" ? "All Sections" : tab}
                    </button>
                  )
                )}
              </div>

              {/* Main Content Grid: Recent Conversations, Recent Leads, Upcoming Appointments */}
              <section className="grid grid-cols-1 lg:grid-cols-3 gap-6">
                {(activeTab === "all" || activeTab === "conversations") && (
                  <RecentConversationsCard
                    conversations={summary?.recent_conversations ?? []}
                    totalCount={summary?.overview.total_conversations ?? 0}
                    isLoading={isLoading}
                    canPreviewChat={canLoadSummary}
                    onPreviewChat={onOpenPreviewChat}
                  />
                )}

                {(activeTab === "all" || activeTab === "leads") && (
                  <RecentLeadsCard
                    leads={summary?.recent_leads ?? []}
                    totalCount={summary?.overview.total_leads ?? 0}
                    isLoading={isLoading}
                  />
                )}

                {(activeTab === "all" || activeTab === "appointments") && (
                  <UpcomingAppointmentsCard
                    appointments={summary?.upcoming_appointments ?? []}
                    upcomingCount={summary?.overview.upcoming_appointments ?? 0}
                    timezone={summary?.business_timezone}
                    isLoading={isLoading}
                  />
                )}
              </section>

              {/* Business Channels Readiness Overview */}
              <ChannelStatusSection
                channels={summary?.channels}
                isLoading={isLoading}
              />
            </>
          )}
        </>
      )}
    </div>
  );
}
