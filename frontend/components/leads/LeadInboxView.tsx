"use client";

import React, { useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  AlertCircleIcon,
  CheckCircleIcon,
  CloseIcon,
  DownloadIcon,
  LeadsIcon,
  RefreshIcon,
} from "@/components/ui/icons";
import { DEFAULT_LEAD_FILTERS, type LeadStore } from "@/lib/leads/lead-store";
import {
  useExportLeads,
  useLeads,
  useUpdateLeadStatus,
} from "@/lib/leads/use-leads";
import type { LeadFilters, LeadStatus } from "@/types/leads";
import { LeadFiltersBar } from "./LeadFiltersBar";
import { LeadPagination } from "./LeadPagination";
import { LeadSummaryCards } from "./LeadSummaryCards";
import { LeadTable } from "./LeadTable";
import {
  formatLeadExportError,
  hasActiveLeadFilters,
  LEAD_STATUS_META,
  triggerCsvBlobDownload,
} from "./lead-formatters";

export interface LeadInboxViewProps {
  businessId?: string | null;
  businessName?: string | null;
  store?: LeadStore;
  autoFetch?: boolean;
  onDownloadBlob?: (blob: Blob, filename: string) => void;
}

/**
 * Interactive Lead Inbox view coordinating filters, pagination, status transitions, and CSV export.
 */
export function LeadInboxView({
  businessId,
  businessName,
  store,
  autoFetch = true,
  onDownloadBlob = triggerCsvBlobDownload,
}: LeadInboxViewProps) {
  const [activeFilters, setActiveFilters] = useState<LeadFilters>(() => ({
    ...DEFAULT_LEAD_FILTERS,
  }));
  const [statusFeedback, setStatusFeedback] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const {
    leads,
    total,
    limit,
    offset,
    isLoading,
    error: listError,
    refetch,
  } = useLeads(activeFilters, {
    businessId,
    store,
    enabled: autoFetch,
  });

  const {
    updateLeadStatus,
    mutatingLeadId,
    error: mutationError,
    clearError: clearMutationError,
  } = useUpdateLeadStatus({ businessId, store });

  const {
    exportLeads,
    isExporting,
    error: exportStoreError,
    clearError: clearExportError,
  } = useExportLeads({ businessId, store });

  const filtersAreActive = hasActiveLeadFilters(activeFilters);

  const handleApplyFilters = (nextFilters: LeadFilters) => {
    setActionError(null);
    setStatusFeedback(null);
    setActiveFilters({
      ...nextFilters,
      offset: 0,
    });
  };

  const handleResetFilters = () => {
    setActionError(null);
    setStatusFeedback(null);
    setActiveFilters({ ...DEFAULT_LEAD_FILTERS });
  };

  const handlePageChange = (nextOffset: number) => {
    setActionError(null);
    setActiveFilters((prev) => ({
      ...prev,
      offset: Math.max(0, nextOffset),
    }));
  };

  const handleStatusChange = async (leadId: string, nextStatus: LeadStatus) => {
    setActionError(null);
    setStatusFeedback(null);
    clearMutationError();

    try {
      await updateLeadStatus(leadId, { status: nextStatus });
      const label = LEAD_STATUS_META[nextStatus]?.label || nextStatus;
      setStatusFeedback(`Lead status updated to ${label}.`);
    } catch {
      // Mutation error surfaced via store state (`mutationError`)
    }
  };

  const handleExportCsv = async () => {
    setActionError(null);
    setStatusFeedback(null);
    clearExportError();

    try {
      const result = await exportLeads({
        status: activeFilters.status ?? undefined,
        score: activeFilters.score ?? undefined,
        date_from: activeFilters.date_from ?? undefined,
        date_to: activeFilters.date_to ?? undefined,
        sort: activeFilters.sort ?? undefined,
        order: activeFilters.order ?? undefined,
      });
      onDownloadBlob(result.blob, result.filename);
      setStatusFeedback(`Exported CSV (${result.filename}).`);
    } catch (err: unknown) {
      setActionError(formatLeadExportError(err));
    }
  };

  const combinedBannerError = actionError || mutationError || exportStoreError;

  const dismissBannerError = () => {
    setActionError(null);
    clearMutationError();
    clearExportError();
  };

  return (
    <div className="space-y-6">
      {/* Page Header */}
      <section className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 pb-2 border-b border-border-main">
        <div className="flex items-center gap-3">
          <div className="w-9 h-9 rounded-lg bg-cherry text-white flex items-center justify-center shadow-xs shrink-0">
            <LeadsIcon className="w-5 h-5" />
          </div>
          <div>
            <h2 className="text-xl sm:text-2xl font-bold tracking-tight text-main-text">
              Leads
            </h2>
            <p className="text-xs sm:text-sm text-secondary-text mt-0.5">
              Review captured business leads, update follow-up status, and export filtered CSV reports.
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 self-start sm:self-auto">
          {businessName && (
            <Badge variant="cherry" className="text-xs py-1 px-3">
              {businessName}
            </Badge>
          )}
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void refetch()}
            disabled={isLoading}
            aria-label="Refresh leads"
          >
            <RefreshIcon className={`w-3.5 h-3.5 mr-1.5 ${isLoading ? "animate-spin" : ""}`} />
            Refresh
          </Button>
          <Button
            type="button"
            variant="primary"
            size="sm"
            onClick={() => void handleExportCsv()}
            disabled={isExporting}
            aria-label="Export leads CSV"
          >
            <DownloadIcon className="w-3.5 h-3.5 mr-1.5" />
            {isExporting ? "Exporting…" : "Export CSV"}
          </Button>
        </div>
      </section>

      {/* Success / Status Toast Banner */}
      {statusFeedback && (
        <div
          role="status"
          className="p-3.5 rounded-xl bg-status-success/10 border border-status-success/20 flex items-center justify-between gap-3 text-xs text-status-success"
        >
          <div className="flex items-center gap-2">
            <CheckCircleIcon className="w-4 h-4 shrink-0" />
            <span>{statusFeedback}</span>
          </div>
          <button
            type="button"
            onClick={() => setStatusFeedback(null)}
            className="p-1 rounded hover:bg-status-success/10 transition focus:outline-none focus:ring-2 focus:ring-status-success/30"
            aria-label="Dismiss status message"
          >
            <CloseIcon className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Mutation / Export Error Banner */}
      {combinedBannerError && (
        <div
          role="alert"
          className="p-3.5 rounded-xl bg-status-error/10 border border-status-error/20 flex items-center justify-between gap-3 text-xs text-status-error"
        >
          <div className="flex items-center gap-2">
            <AlertCircleIcon className="w-4 h-4 shrink-0" />
            <span>{combinedBannerError}</span>
          </div>
          <button
            type="button"
            onClick={dismissBannerError}
            className="p-1 rounded hover:bg-status-error/10 transition focus:outline-none focus:ring-2 focus:ring-status-error/30"
            aria-label="Dismiss error message"
          >
            <CloseIcon className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Honest Backend-Backed Summary */}
      <LeadSummaryCards
        total={total}
        currentPageCount={leads.length}
        limit={limit}
        offset={offset}
        hasActiveFilters={filtersAreActive}
        isLoading={isLoading}
      />

      {/* Filter & Sort Controls */}
      <LeadFiltersBar
        filters={activeFilters}
        isLoading={isLoading}
        onApply={handleApplyFilters}
        onReset={handleResetFilters}
      />

      {/* Lead Table / Responsive Cards */}
      <LeadTable
        leads={leads}
        isLoading={isLoading}
        error={listError}
        hasActiveFilters={filtersAreActive}
        mutatingLeadId={mutatingLeadId}
        onRetry={() => void refetch()}
        onResetFilters={handleResetFilters}
        onStatusChange={(leadId, nextStatus) => void handleStatusChange(leadId, nextStatus)}
      />

      {/* Pagination Controls */}
      <LeadPagination
        total={total}
        limit={limit}
        offset={offset}
        currentCount={leads.length}
        isLoading={isLoading}
        onPageChange={handlePageChange}
      />
    </div>
  );
}
