import React from "react";
import { Card } from "@/components/ui/Card";
import { LeadsIcon, SparklesIcon } from "@/components/ui/icons";

export interface LeadSummaryCardsProps {
  total: number;
  currentPageCount: number;
  limit: number;
  offset: number;
  hasActiveFilters: boolean;
  isLoading: boolean;
}

/**
 * Displays backend-backed lead summary totals without fabricating unreturned breakdowns.
 */
export function LeadSummaryCards({
  total,
  currentPageCount,
  limit,
  offset,
  hasActiveFilters,
  isLoading,
}: LeadSummaryCardsProps) {
  const safeLimit = Math.max(1, limit);
  const currentPage = Math.floor(Math.max(0, offset) / safeLimit) + 1;
  const totalPages = Math.max(1, Math.ceil(total / safeLimit));
  const rangeStart = total === 0 || currentPageCount === 0 ? 0 : offset + 1;
  const rangeEnd = total === 0 || currentPageCount === 0 ? 0 : Math.min(total, offset + currentPageCount);

  return (
    <section
      aria-label="Lead summary"
      className="grid grid-cols-1 sm:grid-cols-2 gap-4"
    >
      <Card className="p-5 flex items-center justify-between gap-4">
        <div className="min-w-0">
          <p className="text-xs font-medium text-secondary-text">
            {hasActiveFilters ? "Matching Leads" : "Total Captured Leads"}
          </p>
          <p
            data-testid="leads-total-count"
            className="text-2xl font-bold tracking-tight text-main-text mt-1 tabular-nums"
          >
            {isLoading && total === 0 ? "…" : total}
          </p>
          <p className="text-[11px] text-muted-text mt-1">
            {hasActiveFilters
              ? "Server total across active filters"
              : "Total leads recorded for this business"}
          </p>
        </div>
        <div className="w-10 h-10 rounded-xl bg-cherry-soft text-cherry border border-border-soft flex items-center justify-center shrink-0">
          <LeadsIcon className="w-5 h-5" />
        </div>
      </Card>

      <Card className="p-5 flex items-center justify-between gap-4">
        <div className="min-w-0">
          <p className="text-xs font-medium text-secondary-text">
            Current Page Coverage
          </p>
          <p className="text-2xl font-bold tracking-tight text-main-text mt-1 tabular-nums">
            {total === 0 ? "0" : `${rangeStart}–${rangeEnd}`}
          </p>
          <p className="text-[11px] text-muted-text mt-1">
            Page {Math.min(currentPage, totalPages)} of {totalPages} ({safeLimit} per page)
          </p>
        </div>
        <div className="w-10 h-10 rounded-xl bg-warm-ivory text-cherry border border-border-main flex items-center justify-center shrink-0">
          <SparklesIcon className="w-5 h-5" />
        </div>
      </Card>
    </section>
  );
}
