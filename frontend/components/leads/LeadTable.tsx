"use client";

import React from "react";
import { Card } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { AlertCircleIcon, LeadsIcon } from "@/components/ui/icons";
import {
  LEAD_STATUSES,
  type Lead,
  type LeadStatus,
} from "@/types/leads";
import {
  formatLeadDate,
  formatNullableLeadText,
  getLeadScoreMeta,
  getLeadStatusMeta,
  LEAD_STATUS_META,
} from "./lead-formatters";

export interface LeadTableProps {
  leads: Lead[];
  isLoading: boolean;
  error: string | null;
  hasActiveFilters: boolean;
  mutatingLeadId: string | null;
  onRetry: () => void;
  onResetFilters: () => void;
  onStatusChange: (leadId: string, nextStatus: LeadStatus) => void;
}

function LeadLoadingSkeleton() {
  return (
    <div aria-busy="true" aria-label="Loading leads" className="space-y-3 animate-pulse">
      <div className="hidden md:block rounded-xl border border-border-main bg-white overflow-hidden">
        <div className="h-10 bg-warm-ivory border-b border-border-main" />
        {[1, 2, 3, 4].map((row) => (
          <div
            key={row}
            className="flex items-center justify-between gap-4 px-5 py-4 border-b border-border-soft last:border-b-0"
          >
            <div className="h-4 w-32 rounded bg-warm-ivory border border-border-soft" />
            <div className="h-4 w-28 rounded bg-warm-ivory border border-border-soft" />
            <div className="h-4 w-48 rounded bg-warm-ivory border border-border-soft" />
            <div className="h-5 w-16 rounded-full bg-warm-ivory border border-border-soft" />
            <div className="h-5 w-20 rounded-full bg-warm-ivory border border-border-soft" />
            <div className="h-8 w-28 rounded-lg bg-warm-ivory border border-border-soft" />
          </div>
        ))}
      </div>

      <div className="md:hidden space-y-3">
        {[1, 2, 3].map((card) => (
          <div
            key={card}
            className="rounded-xl border border-border-main bg-white p-4 space-y-3"
          >
            <div className="flex justify-between gap-2">
              <div className="h-4 w-32 rounded bg-warm-ivory" />
              <div className="h-5 w-16 rounded-full bg-warm-ivory" />
            </div>
            <div className="h-3.5 w-full rounded bg-warm-ivory" />
            <div className="h-8 w-full rounded-lg bg-warm-ivory" />
          </div>
        ))}
      </div>
    </div>
  );
}

/**
 * Responsive Lead Inbox presentation (accessible desktop table + stacked mobile cards).
 */
export function LeadTable({
  leads,
  isLoading,
  error,
  hasActiveFilters,
  mutatingLeadId,
  onRetry,
  onResetFilters,
  onStatusChange,
}: LeadTableProps) {
  if (isLoading && leads.length === 0) {
    return <LeadLoadingSkeleton />;
  }

  if (error && leads.length === 0) {
    return (
      <Card className="p-6">
        <div
          role="alert"
          className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 text-xs sm:text-sm text-status-error"
        >
          <div className="flex items-start gap-2.5">
            <AlertCircleIcon className="w-5 h-5 shrink-0 mt-0.5" />
            <div>
              <p className="font-semibold text-main-text">Unable to load leads</p>
              <p className="text-secondary-text mt-0.5">{error}</p>
            </div>
          </div>
          <Button variant="outline" size="sm" onClick={onRetry} className="shrink-0">
            Retry
          </Button>
        </div>
      </Card>
    );
  }

  if (!isLoading && leads.length === 0) {
    return (
      <EmptyState
        icon={<LeadsIcon className="w-6 h-6" />}
        title={hasActiveFilters ? "No matching leads found" : "No leads captured yet"}
        description={
          hasActiveFilters
            ? "No leads matched your current filters. Try clearing or adjusting your filters."
            : "Captured leads from AI chat conversations will appear here automatically."
        }
        actionText={hasActiveFilters ? "Reset Filters" : undefined}
        onAction={hasActiveFilters ? onResetFilters : undefined}
      />
    );
  }

  return (
    <div className="space-y-3" aria-busy={isLoading ? "true" : undefined}>
      {error && (
        <div
          role="alert"
          className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-3.5 rounded-xl bg-status-error/10 border border-status-error/20 text-xs text-status-error"
        >
          <div className="flex items-center gap-2">
            <AlertCircleIcon className="w-4 h-4 shrink-0" />
            <span>{error}</span>
          </div>
          <Button variant="outline" size="sm" onClick={onRetry} className="shrink-0">
            Retry
          </Button>
        </div>
      )}

      {/* Desktop / Wide Tablet Table View */}
      <Card className="hidden md:block p-0 overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-warm-ivory/80 border-b border-border-main text-[11px] font-semibold uppercase tracking-wider text-secondary-text">
                <th scope="col" className="px-4 py-3">Lead</th>
                <th scope="col" className="px-4 py-3">Contact</th>
                <th scope="col" className="px-4 py-3">Need</th>
                <th scope="col" className="px-4 py-3">Score</th>
                <th scope="col" className="px-4 py-3">Status</th>
                <th scope="col" className="px-4 py-3">Created</th>
                <th scope="col" className="px-4 py-3 text-right">Update Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft text-xs">
              {leads.map((lead) => {
                const scoreMeta = getLeadScoreMeta(lead.score);
                const statusMeta = getLeadStatusMeta(lead.status);
                const displayName = formatNullableLeadText(lead.name, "Unnamed Lead");
                const isUpdatingThisLead = mutatingLeadId === lead.id;

                return (
                  <tr
                    key={lead.id}
                    data-lead-id={lead.id}
                    className="hover:bg-warm-ivory/40 transition-colors align-top"
                  >
                    <td className="px-4 py-3.5 font-medium text-main-text whitespace-nowrap">
                      <span dir="auto">{displayName}</span>
                    </td>
                    <td className="px-4 py-3.5 text-secondary-text whitespace-nowrap">
                      {formatNullableLeadText(lead.contact)}
                    </td>
                    <td className="px-4 py-3.5 text-secondary-text max-w-xs">
                      <p dir="auto" className="line-clamp-2 break-words">
                        {formatNullableLeadText(lead.need)}
                      </p>
                    </td>
                    <td className="px-4 py-3.5 whitespace-nowrap">
                      <Badge variant={scoreMeta.variant} aria-label={scoreMeta.srHint}>
                        {scoreMeta.label}
                      </Badge>
                    </td>
                    <td className="px-4 py-3.5 whitespace-nowrap">
                      <Badge variant={statusMeta.variant} aria-label={statusMeta.srHint}>
                        {statusMeta.label}
                      </Badge>
                    </td>
                    <td className="px-4 py-3.5 text-secondary-text whitespace-nowrap">
                      {formatLeadDate(lead.created_at)}
                    </td>
                    <td className="px-4 py-3.5 text-right whitespace-nowrap">
                      <div className="inline-flex items-center gap-2">
                        <select
                          aria-label={`Status for ${displayName}`}
                          value={lead.status}
                          disabled={isUpdatingThisLead}
                          onChange={(e) =>
                            onStatusChange(lead.id, e.target.value as LeadStatus)
                          }
                          className="rounded-lg border border-border-main bg-white px-2.5 py-1.5 text-xs text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry disabled:opacity-50"
                        >
                          {LEAD_STATUSES.map((statusOpt) => (
                            <option key={statusOpt} value={statusOpt}>
                              {LEAD_STATUS_META[statusOpt].label}
                            </option>
                          ))}
                        </select>
                        {isUpdatingThisLead && (
                          <span className="text-[11px] text-secondary-text animate-pulse">
                            Saving…
                          </span>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>

      {/* Mobile Stacked Cards (No Horizontal Overflow) */}
      <div className="md:hidden space-y-3">
        {leads.map((lead) => {
          const scoreMeta = getLeadScoreMeta(lead.score);
          const statusMeta = getLeadStatusMeta(lead.status);
          const displayName = formatNullableLeadText(lead.name, "Unnamed Lead");
          const isUpdatingThisLead = mutatingLeadId === lead.id;

          return (
            <Card key={lead.id} data-lead-id={lead.id} className="p-4 space-y-3">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <h3 dir="auto" className="text-sm font-semibold text-main-text truncate">
                    {displayName}
                  </h3>
                  <p className="text-xs text-secondary-text truncate mt-0.5">
                    {formatNullableLeadText(lead.contact)}
                  </p>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <Badge variant={scoreMeta.variant} aria-label={scoreMeta.srHint}>
                    {scoreMeta.label}
                  </Badge>
                  <Badge variant={statusMeta.variant} aria-label={statusMeta.srHint}>
                    {statusMeta.label}
                  </Badge>
                </div>
              </div>

              <div className="text-xs text-secondary-text bg-warm-ivory/60 border border-border-soft rounded-lg p-2.5">
                <span className="font-medium text-main-text block mb-0.5">Need</span>
                <p dir="auto" className="break-words">
                  {formatNullableLeadText(lead.need)}
                </p>
              </div>

              <div className="flex items-center justify-between gap-3 pt-1">
                <span className="text-[11px] text-muted-text">
                  {formatLeadDate(lead.created_at)}
                </span>
                <div className="flex items-center gap-2">
                  <label htmlFor={`mobile-status-${lead.id}`} className="sr-only">
                    Status for {displayName}
                  </label>
                  <select
                    id={`mobile-status-${lead.id}`}
                    aria-label={`Status for ${displayName}`}
                    value={lead.status}
                    disabled={isUpdatingThisLead}
                    onChange={(e) =>
                      onStatusChange(lead.id, e.target.value as LeadStatus)
                    }
                    className="rounded-lg border border-border-main bg-white px-2.5 py-1.5 text-xs text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 disabled:opacity-50"
                  >
                    {LEAD_STATUSES.map((statusOpt) => (
                      <option key={statusOpt} value={statusOpt}>
                        {LEAD_STATUS_META[statusOpt].label}
                      </option>
                    ))}
                  </select>
                  {isUpdatingThisLead && (
                    <span className="text-[11px] text-secondary-text">Saving…</span>
                  )}
                </div>
              </div>
            </Card>
          );
        })}
      </div>
    </div>
  );
}
