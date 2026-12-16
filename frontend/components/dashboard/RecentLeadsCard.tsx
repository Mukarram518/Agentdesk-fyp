"use client";

import React from "react";
import Link from "next/link";
import { Card, CardHeader, CardTitle } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { getButtonClasses } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { LeadsIcon } from "@/components/ui/icons";
import {
  formatLeadDate,
  getLeadScoreMeta,
  getLeadStatusMeta,
} from "@/components/leads/lead-formatters";
import { CONVERSATION_CHANNEL_META } from "@/components/conversations/conversation-formatters";
import { detectTextDirection } from "@/lib/chat/text-direction";
import type { DashboardLeadItem } from "@/types/dashboard";

export interface RecentLeadsCardProps {
  leads: DashboardLeadItem[];
  totalCount: number;
  isLoading: boolean;
}

export function RecentLeadsCard({
  leads,
  totalCount,
  isLoading,
}: RecentLeadsCardProps) {
  return (
    <Card className="flex flex-col" data-testid="recent-leads-card">
      <CardHeader>
        <div className="flex items-center gap-2">
          <LeadsIcon className="w-4 h-4 text-cherry" />
          <CardTitle>Recent leads</CardTitle>
        </div>
        <Badge variant="outline">{totalCount} Total</Badge>
      </CardHeader>

      {isLoading && leads.length === 0 ? (
        <div className="space-y-2.5 animate-pulse flex-1" aria-busy="true">
          <div className="h-16 rounded-lg bg-warm-ivory border border-border-soft" />
          <div className="h-16 rounded-lg bg-warm-ivory border border-border-soft" />
          <div className="h-16 rounded-lg bg-warm-ivory border border-border-soft" />
        </div>
      ) : leads.length > 0 ? (
        <div className="flex-1 flex flex-col justify-between gap-3">
          <div className="space-y-2.5">
            {leads.slice(0, 4).map((lead) => {
              const scoreMeta = getLeadScoreMeta(lead.score);
              const statusMeta = getLeadStatusMeta(lead.status);
              const channelMeta =
                CONVERSATION_CHANNEL_META[lead.source_channel] ??
                CONVERSATION_CHANNEL_META.web;
              const displayTitle =
                lead.name || lead.contact || "Unnamed Prospect";
              const titleDir = detectTextDirection(displayTitle);
              const needDir = lead.need
                ? detectTextDirection(lead.need)
                : "ltr";

              return (
                <Link
                  key={lead.id}
                  href="/leads"
                  className="block p-3 rounded-lg border border-border-soft bg-warm-ivory/60 hover:border-cherry/40 hover:bg-white transition"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <p
                        dir={titleDir}
                        className="text-xs font-medium text-main-text truncate"
                      >
                        {displayTitle}
                      </p>
                      {lead.contact && lead.name && (
                        <p className="text-[11px] text-secondary-text truncate">
                          {lead.contact}
                        </p>
                      )}
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <Badge variant={scoreMeta.variant}>
                        {scoreMeta.label}
                      </Badge>
                      <Badge variant={statusMeta.variant}>
                        {statusMeta.label}
                      </Badge>
                    </div>
                  </div>
                  {lead.need && (
                    <p
                      dir={needDir}
                      className={`text-[11px] text-secondary-text mt-1 line-clamp-1 ${
                        needDir === "rtl" ? "text-right" : "text-left"
                      }`}
                    >
                      {lead.need}
                    </p>
                  )}
                  <div className="mt-1.5 flex items-center justify-between gap-2 text-[11px] text-muted-text">
                    <span>{channelMeta.label}</span>
                    <span>{formatLeadDate(lead.created_at)}</span>
                  </div>
                </Link>
              );
            })}
          </div>

          <div className="flex items-center justify-between gap-2 pt-2 border-t border-border-soft">
            <Link
              href="/agents"
              className={getButtonClasses({ variant: "outline", size: "sm" })}
            >
              Lead Agent
            </Link>
            <Link
              href="/leads"
              className={getButtonClasses({ variant: "primary", size: "sm" })}
            >
              View Leads
            </Link>
          </div>
        </div>
      ) : (
        <div className="flex-1 flex flex-col justify-center">
          <EmptyState
            icon={<LeadsIcon className="w-6 h-6" />}
            title="No leads captured yet"
            description="When AI agents qualify interested customers and capture contact details, leads will appear here automatically."
          />
          <div className="mt-3 flex justify-center">
            <Link
              href="/leads"
              className={getButtonClasses({ variant: "outline", size: "sm" })}
            >
              Open Leads Inbox →
            </Link>
          </div>
        </div>
      )}
    </Card>
  );
}
