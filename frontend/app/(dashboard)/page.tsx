"use client";

import React, { useState, useEffect } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AppShell } from "@/components/layout/AppShell";
import { Card, CardHeader, CardTitle } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import {
  ConversationsIcon,
  LeadsIcon,
  AppointmentsIcon,
  SparklesIcon,
  ArrowRightIcon,
  CheckCircleIcon,
} from "@/components/ui/icons";
import { useAuth } from "@/lib/auth/AuthContext";
import { useBusiness } from "@/lib/business/BusinessContext";
import { BusinessOnboardingModal } from "@/components/business/BusinessOnboardingModal";
import { ChatPreviewDrawer } from "@/components/chat";
import {
  useAppointments,
  useBookingSettings,
} from "@/lib/appointments/use-appointments";
import {
  formatAppointmentDateTime,
  getAppointmentStatusMeta,
  resolveSafeTimeZone,
} from "@/components/appointments/appointment-formatters";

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
  const [activeTab, setActiveTab] = useState<"all" | "conversations" | "leads" | "appointments">("all");

  const canAccessOwnerBooking =
    Boolean(isAuthenticated && currentBusiness) &&
    (!currentBusiness?.role || currentBusiness.role === "owner");

  const {
    appointments: dashboardAppointments,
    total: dashboardAppointmentsTotal,
    isLoading: isDashboardAppointmentsLoading,
  } = useAppointments(
    { sort: "scheduled_at", order: "asc", limit: 5, offset: 0 },
    { businessId: currentBusiness?.id ?? null, enabled: canAccessOwnerBooking }
  );

  const { settings: dashboardBookingSettings } = useBookingSettings({
    businessId: currentBusiness?.id ?? null,
    enabled: canAccessOwnerBooking,
  });

  const dashboardBookingTimezone = resolveSafeTimeZone(
    dashboardBookingSettings?.timezone
  );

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
          <p className="text-xs text-secondary-text font-medium">Verifying session...</p>
        </div>
      </div>
    );
  }

  if (!isAuthenticated) {
    return null;
  }

  const displayName = user?.full_name || (user?.email ? user.email.split("@")[0] : "Business Owner");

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
              Good morning, {displayName}
            </h2>
            <p className="text-sm text-secondary-text mt-1">
              Here&apos;s what&apos;s happening with your business.
            </p>
          </div>

          <div className="flex items-center gap-2.5">
            <Badge variant="cherry" className="text-xs py-1 px-3">
              {currentBusiness ? currentBusiness.name : "Workspace Initialized"}
            </Badge>
            {currentBusiness && !isLoadingBusiness && !businessError && (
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
            <Link href="/settings">
              <Button variant="secondary" size="sm" className="text-xs">
                Workspace Settings
              </Button>
            </Link>
          </div>
        </section>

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
              <Button
                variant="outline"
                size="sm"
                onClick={() => refreshBusinesses()}
                className="text-xs self-start sm:self-center"
              >
                Retry
              </Button>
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
          ) : currentBusiness ? (
            <div className="relative z-10 flex flex-col lg:flex-row lg:items-center lg:justify-between gap-6">
              <div className="max-w-2xl">
                <div className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-medium bg-cherry-soft text-cherry border border-border-soft mb-3">
                  <CheckCircleIcon className="w-3.5 h-3.5 text-cherry" />
                  <span>Workspace Created</span>
                </div>
                <h3 className="text-lg sm:text-xl font-semibold text-main-text">
                  Welcome to {currentBusiness.name}
                </h3>
                <p className="text-xs sm:text-sm text-secondary-text mt-1.5 leading-relaxed">
                  Your business workspace has been created successfully. Next steps include adding knowledge base documents, connecting communication channels, and configuring AI agents.
                </p>
              </div>

              <div className="flex items-center gap-3">
                <Badge variant="cherry" className="text-xs py-1.5 px-3 font-medium">
                  Workspace Active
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
                  Connect your business knowledge base and communication channels. Once configured,
                  your AI agents will automatically interact with visitors, qualify leads, and manage bookings.
                </p>
              </div>

              <div className="flex flex-col sm:flex-row gap-3">
                <Button
                  variant="primary"
                  size="sm"
                  onClick={() => setIsOnboardingModalOpen(true)}
                  className="gap-2 text-xs"
                >
                  <span>Start Configuration</span>
                  <ArrowRightIcon className="w-3.5 h-3.5" />
                </Button>
              </div>
            </div>
          )}

          {/* 3 Onboarding Steps */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mt-6 pt-6 border-t border-border-soft">
            <div className="flex items-start gap-3 p-3 rounded-lg bg-white border border-border-soft shadow-2xs">
              <div className="w-7 h-7 rounded-md bg-cherry-soft text-cherry flex items-center justify-center shrink-0 text-xs font-semibold border border-border-soft">
                1
              </div>
              <div>
                <p className="text-xs font-medium text-main-text">Knowledge Base</p>
                <p className="text-[11px] text-secondary-text mt-0.5">Add business documents and FAQs</p>
              </div>
            </div>

            <div className="flex items-start gap-3 p-3 rounded-lg bg-white border border-border-soft shadow-2xs">
              <div className="w-7 h-7 rounded-md bg-cherry-soft text-cherry flex items-center justify-center shrink-0 text-xs font-semibold border border-border-soft">
                2
              </div>
              <div>
                <p className="text-xs font-medium text-main-text">Connect Channels</p>
                <p className="text-[11px] text-secondary-text mt-0.5">Enable Web Chat &amp; WhatsApp</p>
              </div>
            </div>

            <div className="flex items-start gap-3 p-3 rounded-lg bg-white border border-border-soft shadow-2xs">
              <div className="w-7 h-7 rounded-md bg-cherry-soft text-cherry flex items-center justify-center shrink-0 text-xs font-semibold border border-border-soft">
                3
              </div>
              <div>
                <p className="text-xs font-medium text-main-text">Configure Agents</p>
                <p className="text-[11px] text-secondary-text mt-0.5">Set qualification and booking rules</p>
              </div>
            </div>
          </div>
        </section>

        {/* Metric Overview Cards: [ Conversations ] [ Leads ] [ Appointments ] */}
        <section className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          {/* Card 1: Conversations */}
          <div
            onClick={() => setActiveTab("conversations")}
            className={`p-5 rounded-xl border transition cursor-pointer text-left ${
              activeTab === "conversations"
                ? "bg-white border-cherry ring-1 ring-cherry/30 shadow-xs"
                : "bg-white border-border-main hover:border-cherry/40 hover:shadow-xs"
            }`}
          >
            <div className="flex items-center justify-between mb-3">
              <span className="text-xs font-semibold uppercase tracking-wider text-secondary-text">
                Conversations
              </span>
              <div className="w-7 h-7 rounded-lg bg-cherry-soft text-cherry flex items-center justify-center border border-border-soft">
                <ConversationsIcon className="w-4 h-4" />
              </div>
            </div>
            <div className="flex items-baseline gap-2">
              <span className="text-2xl font-bold text-main-text tracking-tight">0</span>
              <span className="text-xs text-secondary-text">active sessions</span>
            </div>
            <div className="mt-3 flex items-center gap-1.5 text-[11px] text-muted-text">
              <span className="w-1.5 h-1.5 rounded-full bg-border-main" />
              <span>Channels awaiting incoming traffic</span>
            </div>
          </div>

          {/* Card 2: Leads */}
          <div
            onClick={() => setActiveTab("leads")}
            className={`p-5 rounded-xl border transition cursor-pointer text-left ${
              activeTab === "leads"
                ? "bg-white border-cherry ring-1 ring-cherry/30 shadow-xs"
                : "bg-white border-border-main hover:border-cherry/40 hover:shadow-xs"
            }`}
          >
            <div className="flex items-center justify-between mb-3">
              <span className="text-xs font-semibold uppercase tracking-wider text-secondary-text">
                Leads
              </span>
              <div className="w-7 h-7 rounded-lg bg-cherry-soft text-cherry flex items-center justify-center border border-border-soft">
                <LeadsIcon className="w-4 h-4" />
              </div>
            </div>
            <div className="flex items-baseline gap-2">
              <span className="text-2xl font-bold text-main-text tracking-tight">0</span>
              <span className="text-xs text-secondary-text">qualified prospects</span>
            </div>
            <div className="mt-3 flex items-center gap-1.5 text-[11px] text-muted-text">
              <span className="w-1.5 h-1.5 rounded-full bg-border-main" />
              <span>Pipeline ready for capture</span>
            </div>
          </div>

          {/* Card 3: Appointments */}
          <div
            onClick={() => setActiveTab("appointments")}
            className={`p-5 rounded-xl border transition cursor-pointer text-left ${
              activeTab === "appointments"
                ? "bg-white border-cherry ring-1 ring-cherry/30 shadow-xs"
                : "bg-white border-border-main hover:border-cherry/40 hover:shadow-xs"
            }`}
          >
            <div className="flex items-center justify-between mb-3">
              <span className="text-xs font-semibold uppercase tracking-wider text-secondary-text">
                Appointments
              </span>
              <div className="w-7 h-7 rounded-lg bg-cherry-soft text-cherry flex items-center justify-center border border-border-soft">
                <AppointmentsIcon className="w-4 h-4" />
              </div>
            </div>
            <div className="flex items-baseline gap-2">
              <span className="text-2xl font-bold text-main-text tracking-tight">
                {isDashboardAppointmentsLoading && dashboardAppointmentsTotal === 0
                  ? "…"
                  : dashboardAppointmentsTotal}
              </span>
              <span className="text-xs text-secondary-text">scheduled</span>
            </div>
            <div className="mt-3 flex items-center justify-between gap-2 text-[11px] text-muted-text">
              <div className="flex items-center gap-1.5">
                <span className="w-1.5 h-1.5 rounded-full bg-cherry/60" />
                <span>Local booking active</span>
              </div>
              <Link
                href="/appointments"
                onClick={(e) => e.stopPropagation()}
                className="text-cherry font-medium hover:underline"
              >
                Open
              </Link>
            </div>
          </div>
        </section>

        {/* Tab Filter Pills */}
        <div className="flex items-center gap-2 pt-2 border-b border-border-main pb-3">
          <span className="text-xs text-secondary-text mr-2 font-medium">Filter view:</span>
          {(["all", "conversations", "leads", "appointments"] as const).map((tab) => (
            <button
              key={tab}
              onClick={() => setActiveTab(tab)}
              className={`text-xs px-3 py-1.5 rounded-md font-medium capitalize transition ${
                activeTab === tab
                  ? "bg-cherry text-white shadow-xs"
                  : "bg-white text-secondary-text border border-border-main hover:text-main-text hover:bg-cherry-soft"
              }`}
            >
              {tab === "all" ? "All Sections" : tab}
            </button>
          ))}
        </div>

        {/* Main Content Grid: Recent Conversations, Recent Leads, Upcoming Appointments */}
        <section className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          {/* Section 1: Recent conversations */}
          {(activeTab === "all" || activeTab === "conversations") && (
            <Card className="flex flex-col">
              <CardHeader>
                <div className="flex items-center gap-2">
                  <ConversationsIcon className="w-4 h-4 text-cherry" />
                  <CardTitle>Recent conversations</CardTitle>
                </div>
                <Badge variant="outline">0 Total</Badge>
              </CardHeader>
              <div className="flex-1 flex flex-col justify-center">
                <EmptyState
                  icon={<ConversationsIcon className="w-6 h-6" />}
                  title="No conversations yet"
                  description="Incoming customer messages across your Web Chat and WhatsApp channels will appear here in real time."
                  actionText={currentBusiness && !isLoadingBusiness && !businessError ? "Preview chat interface" : undefined}
                  onAction={currentBusiness && !isLoadingBusiness && !businessError ? () => setIsChatDrawerOpen(true) : undefined}
                />
              </div>
            </Card>
          )}

          {/* Section 2: Recent leads */}
          {(activeTab === "all" || activeTab === "leads") && (
            <Card className="flex flex-col">
              <CardHeader>
                <div className="flex items-center gap-2">
                  <LeadsIcon className="w-4 h-4 text-cherry" />
                  <CardTitle>Recent leads</CardTitle>
                </div>
                <Badge variant="outline">0 Total</Badge>
              </CardHeader>
              <div className="flex-1 flex flex-col justify-center">
                <EmptyState
                  icon={<LeadsIcon className="w-6 h-6" />}
                  title="No leads captured yet"
                  description="When AI agents interact with potential customers and extract contact information, verified leads will be listed here."
                  actionText="View lead settings"
                />
              </div>
            </Card>
          )}

          {/* Section 3: Upcoming appointments */}
          {(activeTab === "all" || activeTab === "appointments") && (
            <Card className="flex flex-col">
              <CardHeader>
                <div className="flex items-center gap-2">
                  <AppointmentsIcon className="w-4 h-4 text-cherry" />
                  <CardTitle>Upcoming appointments</CardTitle>
                </div>
                <Badge variant="outline">{dashboardAppointmentsTotal} Total</Badge>
              </CardHeader>
              {dashboardAppointments.length > 0 ? (
                <div className="flex-1 flex flex-col justify-between gap-3">
                  <div className="space-y-2">
                    {dashboardAppointments.slice(0, 3).map((appt) => {
                      const statusMeta = getAppointmentStatusMeta(appt.status);
                      return (
                        <div
                          key={appt.id}
                          className="p-2.5 rounded-lg border border-border-soft bg-warm-ivory/60 flex items-center justify-between gap-2 text-xs"
                        >
                          <div className="min-w-0">
                            <p dir="auto" className="font-medium text-main-text truncate">
                              {appt.customer_name}
                            </p>
                            <p className="text-[11px] text-secondary-text truncate">
                              {formatAppointmentDateTime(
                                appt.scheduled_at,
                                dashboardBookingTimezone
                              )}
                            </p>
                          </div>
                          <Badge variant={statusMeta.variant} className="shrink-0">
                            {statusMeta.label}
                          </Badge>
                        </div>
                      );
                    })}
                  </div>
                  <div className="flex items-center justify-between gap-2 pt-2 border-t border-border-soft">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => router.push("/appointments/settings")}
                    >
                      Booking Hours
                    </Button>
                    <Button
                      type="button"
                      variant="primary"
                      size="sm"
                      onClick={() => router.push("/appointments")}
                    >
                      View Appointments
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="flex-1 flex flex-col justify-center">
                  <EmptyState
                    icon={<AppointmentsIcon className="w-6 h-6" />}
                    title="No upcoming bookings"
                    description="Customer bookings and appointment slots coordinated by your AI agent will be displayed here."
                    actionText={canAccessOwnerBooking ? "Configure booking hours" : undefined}
                    onAction={
                      canAccessOwnerBooking
                        ? () => router.push("/appointments/settings")
                        : undefined
                    }
                  />
                </div>
              )}
            </Card>
          )}
        </section>

        {/* Business Channels Readiness Overview */}
        <section className="p-6 rounded-xl border border-border-main bg-white shadow-xs">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 mb-4 pb-4 border-b border-border-soft">
            <div>
              <h4 className="text-sm font-semibold text-main-text">Channel Integration Status</h4>
              <p className="text-xs text-secondary-text mt-0.5">
                Multi-channel communication endpoints ready for business configuration
              </p>
            </div>
            <Badge variant="default" className="w-fit text-[11px]">
              Multi-Agent Architecture
            </Badge>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            <div className="p-4 rounded-lg bg-warm-ivory border border-border-main flex items-center justify-between">
              <div className="flex items-center gap-3">
                <div className="w-8 h-8 rounded-lg bg-cherry-soft text-cherry border border-border-soft flex items-center justify-center text-xs font-semibold">
                  WEB
                </div>
                <div>
                  <p className="text-xs font-medium text-main-text">Web Chat Widget</p>
                  <p className="text-[11px] text-secondary-text">Ready to embed</p>
                </div>
              </div>
              <span className="w-2 h-2 rounded-full bg-border-main" title="Standby" />
            </div>

            <div className="p-4 rounded-lg bg-warm-ivory border border-border-main flex items-center justify-between">
              <div className="flex items-center gap-3">
                <div className="w-8 h-8 rounded-lg bg-status-success/10 text-status-success border border-status-success/20 flex items-center justify-center text-xs font-semibold">
                  WA
                </div>
                <div>
                  <p className="text-xs font-medium text-main-text">WhatsApp Cloud</p>
                  <p className="text-[11px] text-secondary-text">Cloud API gateway</p>
                </div>
              </div>
              <span className="w-2 h-2 rounded-full bg-border-main" title="Standby" />
            </div>

            <div className="p-4 rounded-lg bg-warm-ivory border border-border-main flex items-center justify-between">
              <div className="flex items-center gap-3">
                <div className="w-8 h-8 rounded-lg bg-cherry-soft text-cherry border border-border-soft flex items-center justify-center text-xs font-semibold">
                  VOX
                </div>
                <div>
                  <p className="text-xs font-medium text-main-text">Voice Simulator</p>
                  <p className="text-[11px] text-secondary-text">Browser audio pipeline</p>
                </div>
              </div>
              <span className="w-2 h-2 rounded-full bg-border-main" title="Standby" />
            </div>
          </div>
        </section>
      </div>

      <BusinessOnboardingModal
        isOpen={isOnboardingModalOpen}
        onClose={() => setIsOnboardingModalOpen(false)}
      />

      <ChatPreviewDrawer
        isOpen={isChatDrawerOpen && Boolean(currentBusiness)}
        onClose={() => setIsChatDrawerOpen(false)}
        businessId={currentBusiness?.id}
        title={currentBusiness ? `${currentBusiness.name} Assistant` : undefined}
      />
    </AppShell>
  );
}
