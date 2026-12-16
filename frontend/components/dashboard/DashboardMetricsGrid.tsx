"use client";

import React from "react";
import Link from "next/link";
import {
  AgentsIcon,
  AppointmentsIcon,
  ConversationsIcon,
  LeadsIcon,
} from "@/components/ui/icons";
import type { DashboardOverviewCounts } from "@/types/dashboard";

export type DashboardOverviewTab =
  | "all"
  | "conversations"
  | "leads"
  | "appointments";

export interface DashboardMetricsGridProps {
  overview: DashboardOverviewCounts | null | undefined;
  activeTab: DashboardOverviewTab;
  isLoading: boolean;
  onSelectTab: (tab: DashboardOverviewTab) => void;
}

export function DashboardMetricsGrid({
  overview,
  activeTab,
  isLoading,
  onSelectTab,
}: DashboardMetricsGridProps) {
  const totalConversations = overview?.total_conversations ?? 0;
  const activeConversations = overview?.active_conversations ?? 0;
  const totalLeads = overview?.total_leads ?? 0;
  const newLeads = overview?.new_leads ?? 0;
  const hotLeads = overview?.hot_leads ?? 0;
  const upcomingAppointments = overview?.upcoming_appointments ?? 0;
  const activeAgents = overview?.active_agents ?? 0;

  const placeholder = isLoading && !overview ? "…" : null;

  return (
    <section
      aria-label="Workspace overview metrics"
      className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4"
    >
      {/* Card 1: Conversations */}
      <button
        type="button"
        onClick={() =>
          onSelectTab(activeTab === "conversations" ? "all" : "conversations")
        }
        aria-pressed={activeTab === "conversations"}
        className={`p-5 rounded-xl border transition cursor-pointer text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40 ${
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
          <span
            className="text-2xl font-bold text-main-text tracking-tight"
            data-testid="metric-total-conversations"
          >
            {placeholder ?? totalConversations}
          </span>
          <span className="text-xs text-secondary-text">total threads</span>
        </div>
        <div className="mt-3 flex items-center gap-1.5 text-[11px] text-muted-text">
          <span
            className={`w-1.5 h-1.5 rounded-full ${
              activeConversations > 0 ? "bg-status-success" : "bg-border-main"
            }`}
          />
          <span>
            {activeConversations > 0
              ? `${activeConversations} active right now`
              : "No active sessions right now"}
          </span>
        </div>
      </button>

      {/* Card 2: Leads */}
      <button
        type="button"
        onClick={() => onSelectTab(activeTab === "leads" ? "all" : "leads")}
        aria-pressed={activeTab === "leads"}
        className={`p-5 rounded-xl border transition cursor-pointer text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40 ${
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
          <span
            className="text-2xl font-bold text-main-text tracking-tight"
            data-testid="metric-total-leads"
          >
            {placeholder ?? totalLeads}
          </span>
          <span className="text-xs text-secondary-text">captured leads</span>
        </div>
        <div className="mt-3 flex items-center gap-1.5 text-[11px] text-muted-text">
          <span
            className={`w-1.5 h-1.5 rounded-full ${
              newLeads > 0 || hotLeads > 0 ? "bg-cherry" : "bg-border-main"
            }`}
          />
          <span>
            {newLeads > 0 || hotLeads > 0
              ? `${newLeads} new · ${hotLeads} hot`
              : "Pipeline ready for capture"}
          </span>
        </div>
      </button>

      {/* Card 3: Upcoming Appointments */}
      <button
        type="button"
        onClick={() =>
          onSelectTab(activeTab === "appointments" ? "all" : "appointments")
        }
        aria-pressed={activeTab === "appointments"}
        className={`p-5 rounded-xl border transition cursor-pointer text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40 ${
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
          <span
            className="text-2xl font-bold text-main-text tracking-tight"
            data-testid="metric-upcoming-appointments"
          >
            {placeholder ?? upcomingAppointments}
          </span>
          <span className="text-xs text-secondary-text">upcoming</span>
        </div>
        <div className="mt-3 flex items-center gap-1.5 text-[11px] text-muted-text">
          <span
            className={`w-1.5 h-1.5 rounded-full ${
              upcomingAppointments > 0 ? "bg-cherry/70" : "bg-border-main"
            }`}
          />
          <span>Active scheduled bookings</span>
        </div>
      </button>

      {/* Card 4: Active Agents */}
      <Link
        href="/agents"
        className="p-5 rounded-xl border bg-white border-border-main hover:border-cherry/40 hover:shadow-xs transition text-left flex flex-col justify-between focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40"
      >
        <div>
          <div className="flex items-center justify-between mb-3">
            <span className="text-xs font-semibold uppercase tracking-wider text-secondary-text">
              Active Agents
            </span>
            <div className="w-7 h-7 rounded-lg bg-cherry-soft text-cherry flex items-center justify-center border border-border-soft">
              <AgentsIcon className="w-4 h-4" />
            </div>
          </div>
          <div className="flex items-baseline gap-2">
            <span
              className="text-2xl font-bold text-main-text tracking-tight"
              data-testid="metric-active-agents"
            >
              {placeholder ?? activeAgents}
            </span>
            <span className="text-xs text-secondary-text">of 3 assistants on</span>
          </div>
        </div>
        <div className="mt-3 flex items-center justify-between text-[11px] text-muted-text">
          <span>Chat · Leads · Voice</span>
          <span className="text-cherry font-medium">Configure →</span>
        </div>
      </Link>
    </section>
  );
}
