"use client";

import React, { useState } from "react";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { AlertCircleIcon } from "@/components/ui/icons";
import {
  LEAD_SCORES,
  LEAD_SORT_FIELDS,
  LEAD_STATUSES,
  SORT_ORDERS,
  type LeadFilters,
  type LeadScore,
  type LeadSortField,
  type LeadStatus,
  type SortOrder,
} from "@/types/leads";
import {
  fromIsoToDateInput,
  LEAD_ORDER_LABELS,
  LEAD_SCORE_META,
  LEAD_SORT_LABELS,
  LEAD_STATUS_META,
  toDateRangeIso,
} from "./lead-formatters";

export interface LeadFiltersBarProps {
  filters: LeadFilters;
  isLoading: boolean;
  onApply: (nextFilters: LeadFilters) => void;
  onReset: () => void;
}

interface DraftFilterState {
  status: string;
  score: string;
  dateFrom: string;
  dateTo: string;
  sort: LeadSortField;
  order: SortOrder;
  limit: number;
}

function toDraft(filters: LeadFilters): DraftFilterState {
  return {
    status: filters.status ?? "",
    score: filters.score ?? "",
    dateFrom: fromIsoToDateInput(filters.date_from),
    dateTo: fromIsoToDateInput(filters.date_to),
    sort: filters.sort ?? "created_at",
    order: filters.order ?? "desc",
    limit: filters.limit ?? 50,
  };
}

/**
 * Accessible, batched filter/sort toolbar for the Lead Inbox.
 * Applying or resetting always resets pagination offset to 0.
 */
export function LeadFiltersBar({
  filters,
  isLoading,
  onApply,
  onReset,
}: LeadFiltersBarProps) {
  const [prevFilters, setPrevFilters] = useState<LeadFilters>(filters);
  const [draft, setDraft] = useState<DraftFilterState>(() => toDraft(filters));
  const [dateError, setDateError] = useState<string | null>(null);

  if (filters !== prevFilters) {
    setPrevFilters(filters);
    setDraft(toDraft(filters));
    setDateError(null);
  }

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (draft.dateFrom && draft.dateTo && draft.dateFrom > draft.dateTo) {
      setDateError("Start date must be on or before end date.");
      return;
    }
    setDateError(null);
    onApply({
      status: draft.status ? (draft.status as LeadStatus) : null,
      score: draft.score ? (draft.score as LeadScore) : null,
      date_from: toDateRangeIso(draft.dateFrom, "start"),
      date_to: toDateRangeIso(draft.dateTo, "end"),
      sort: draft.sort,
      order: draft.order,
      limit: draft.limit,
      offset: 0,
    });
  };

  const handleReset = () => {
    setDateError(null);
    onReset();
  };

  const selectClass =
    "w-full rounded-lg border border-border-main bg-white px-3 py-2 text-xs text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry transition";
  const inputClass =
    "w-full rounded-lg border border-border-main bg-white px-3 py-1.5 text-xs text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry transition";

  return (
    <Card className="p-4 sm:p-5">
      <form onSubmit={handleSubmit} aria-label="Filter and sort leads" className="space-y-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-3">
          <div>
            <label
              htmlFor="lead-filter-status"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Status
            </label>
            <select
              id="lead-filter-status"
              value={draft.status}
              onChange={(e) => setDraft((prev) => ({ ...prev, status: e.target.value }))}
              className={selectClass}
            >
              <option value="">All statuses</option>
              {LEAD_STATUSES.map((st) => (
                <option key={st} value={st}>
                  {LEAD_STATUS_META[st].label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="lead-filter-score"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Score
            </label>
            <select
              id="lead-filter-score"
              value={draft.score}
              onChange={(e) => setDraft((prev) => ({ ...prev, score: e.target.value }))}
              className={selectClass}
            >
              <option value="">All scores</option>
              {LEAD_SCORES.map((sc) => (
                <option key={sc} value={sc}>
                  {LEAD_SCORE_META[sc].label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="lead-filter-date-from"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Date from
            </label>
            <input
              id="lead-filter-date-from"
              type="date"
              value={draft.dateFrom}
              onChange={(e) => {
                setDateError(null);
                setDraft((prev) => ({ ...prev, dateFrom: e.target.value }));
              }}
              className={inputClass}
            />
          </div>

          <div>
            <label
              htmlFor="lead-filter-date-to"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Date to
            </label>
            <input
              id="lead-filter-date-to"
              type="date"
              value={draft.dateTo}
              onChange={(e) => {
                setDateError(null);
                setDraft((prev) => ({ ...prev, dateTo: e.target.value }));
              }}
              className={inputClass}
            />
          </div>

          <div>
            <label
              htmlFor="lead-filter-sort"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Sort by
            </label>
            <select
              id="lead-filter-sort"
              value={draft.sort}
              onChange={(e) =>
                setDraft((prev) => ({ ...prev, sort: e.target.value as LeadSortField }))
              }
              className={selectClass}
            >
              {LEAD_SORT_FIELDS.map((field) => (
                <option key={field} value={field}>
                  {LEAD_SORT_LABELS[field]}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="lead-filter-order"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Order
            </label>
            <select
              id="lead-filter-order"
              value={draft.order}
              onChange={(e) =>
                setDraft((prev) => ({ ...prev, order: e.target.value as SortOrder }))
              }
              className={selectClass}
            >
              {SORT_ORDERS.map((ord) => (
                <option key={ord} value={ord}>
                  {LEAD_ORDER_LABELS[ord]}
                </option>
              ))}
            </select>
          </div>
        </div>

        {dateError && (
          <div
            role="alert"
            className="flex items-center gap-2 text-xs text-status-error bg-status-error/10 border border-status-error/20 rounded-lg px-3 py-2"
          >
            <AlertCircleIcon className="w-4 h-4 shrink-0" />
            <span>{dateError}</span>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <div className="flex items-center gap-2">
            <label
              htmlFor="lead-filter-limit"
              className="text-xs text-secondary-text whitespace-nowrap"
            >
              Rows per page
            </label>
            <select
              id="lead-filter-limit"
              value={draft.limit}
              onChange={(e) =>
                setDraft((prev) => ({ ...prev, limit: Number(e.target.value) || 50 }))
              }
              className="rounded-lg border border-border-main bg-white px-2.5 py-1.5 text-xs text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
            >
              <option value={20}>20</option>
              <option value={50}>50</option>
              <option value={100}>100</option>
            </select>
          </div>

          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={handleReset}
              disabled={isLoading}
            >
              Reset Filters
            </Button>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              disabled={isLoading}
            >
              Apply Filters
            </Button>
          </div>
        </div>
      </form>
    </Card>
  );
}
