"use client";

import React from "react";
import {
  AppointmentsIcon,
  ConversationsIcon,
  LeadsIcon,
  MicIcon,
} from "@/components/ui/icons";
import type { AnalyticsTotals } from "@/types/analytics";

export interface AnalyticsSummaryCardsProps {
  totals: AnalyticsTotals | null | undefined;
  isLoading: boolean;
}

export function AnalyticsSummaryCards({
  totals,
  isLoading,
}: AnalyticsSummaryCardsProps) {
  const placeholder = isLoading && !totals ? "…" : null;
  const calls = totals?.calls ?? 0;
  const chats = totals?.chats ?? 0;
  const leads = totals?.leads ?? 0;
  const bookings = totals?.bookings ?? 0;

  const cards = [
    {
      key: "calls",
      label: "Voice Calls",
      value: placeholder ?? calls,
      subtitle: "Browser voice simulator sessions",
      icon: MicIcon,
      testId: "analytics-metric-calls",
    },
    {
      key: "chats",
      label: "Chats",
      value: placeholder ?? chats,
      subtitle: "Web Chat & WhatsApp threads",
      icon: ConversationsIcon,
      testId: "analytics-metric-chats",
    },
    {
      key: "leads",
      label: "Leads",
      value: placeholder ?? leads,
      subtitle: "Captured in selected range",
      icon: LeadsIcon,
      testId: "analytics-metric-leads",
    },
    {
      key: "bookings",
      label: "Bookings",
      value: placeholder ?? bookings,
      subtitle: "Appointments created in range",
      icon: AppointmentsIcon,
      testId: "analytics-metric-bookings",
    },
  ];

  return (
    <section
      aria-label="Analytics summary metrics"
      className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4"
    >
      {cards.map((card) => {
        const Icon = card.icon;
        return (
          <div
            key={card.key}
            className="p-5 rounded-xl border border-border-main bg-white shadow-2xs"
          >
            <div className="flex items-center justify-between mb-3">
              <span className="text-xs font-semibold uppercase tracking-wider text-secondary-text">
                {card.label}
              </span>
              <div className="w-7 h-7 rounded-lg bg-cherry-soft text-cherry flex items-center justify-center border border-border-soft">
                <Icon className="w-4 h-4" />
              </div>
            </div>
            <div className="flex items-baseline gap-2">
              <span
                className="text-2xl font-bold text-main-text tracking-tight"
                data-testid={card.testId}
              >
                {card.value}
              </span>
            </div>
            <p className="mt-2 text-[11px] text-muted-text">{card.subtitle}</p>
          </div>
        );
      })}
    </section>
  );
}
