"use client";

import React, { useState } from "react";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { AlertCircleIcon } from "@/components/ui/icons";
import {
  APPOINTMENT_SORT_FIELDS,
  APPOINTMENT_STATUSES,
  type AppointmentFilters,
  type AppointmentSortField,
  type AppointmentStatus,
} from "@/types/appointments";
import { SORT_ORDERS, type SortOrder } from "@/types/leads";
import {
  APPOINTMENT_ORDER_LABELS,
  APPOINTMENT_SORT_LABELS,
  APPOINTMENT_STATUS_META,
  fromIsoToDateInput,
  toDateRangeIsoInTimezone,
} from "./appointment-formatters";

export interface AppointmentFiltersBarProps {
  filters: AppointmentFilters;
  businessTimezone: string;
  isLoading: boolean;
  onApply: (nextFilters: AppointmentFilters) => void;
  onReset: () => void;
}

interface DraftFilterState {
  status: string;
  dateFrom: string;
  dateTo: string;
  sort: AppointmentSortField;
  order: SortOrder;
  limit: number;
}

function toDraft(
  filters: AppointmentFilters,
  businessTimezone: string
): DraftFilterState {
  return {
    status: filters.status ?? "",
    dateFrom: fromIsoToDateInput(filters.date_from, businessTimezone),
    dateTo: fromIsoToDateInput(filters.date_to, businessTimezone),
    sort: filters.sort ?? "scheduled_at",
    order: filters.order ?? "asc",
    limit: filters.limit ?? 50,
  };
}

/**
 * Accessible filter and sorting bar for owner Appointments.
 */
export function AppointmentFiltersBar({
  filters,
  businessTimezone,
  isLoading,
  onApply,
  onReset,
}: AppointmentFiltersBarProps) {
  const [draft, setDraft] = useState<DraftFilterState>(() =>
    toDraft(filters, businessTimezone)
  );
  const [dateError, setDateError] = useState<string | null>(null);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (draft.dateFrom && draft.dateTo && draft.dateFrom > draft.dateTo) {
      setDateError("Start date cannot be later than end date.");
      return;
    }
    setDateError(null);
    onApply({
      status: draft.status ? (draft.status as AppointmentStatus) : null,
      date_from: toDateRangeIsoInTimezone(
        draft.dateFrom,
        "start",
        businessTimezone
      ),
      date_to: toDateRangeIsoInTimezone(
        draft.dateTo,
        "end",
        businessTimezone
      ),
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

  return (
    <Card className="p-4">
      <form onSubmit={handleSubmit} className="space-y-3" aria-label="Filter appointments">
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3">
          <div>
            <label
              htmlFor="appt-filter-status"
              className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
            >
              Status
            </label>
            <select
              id="appt-filter-status"
              value={draft.status}
              onChange={(e) =>
                setDraft((prev) => ({ ...prev, status: e.target.value }))
              }
              className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
            >
              <option value="">All statuses</option>
              {APPOINTMENT_STATUSES.map((statusVal) => (
                <option key={statusVal} value={statusVal}>
                  {APPOINTMENT_STATUS_META[statusVal].label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="appt-filter-date-from"
              className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
            >
              From Date
            </label>
            <input
              id="appt-filter-date-from"
              type="date"
              value={draft.dateFrom}
              onChange={(e) =>
                setDraft((prev) => ({ ...prev, dateFrom: e.target.value }))
              }
              className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
            />
          </div>

          <div>
            <label
              htmlFor="appt-filter-date-to"
              className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
            >
              To Date
            </label>
            <input
              id="appt-filter-date-to"
              type="date"
              value={draft.dateTo}
              onChange={(e) =>
                setDraft((prev) => ({ ...prev, dateTo: e.target.value }))
              }
              className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
            />
          </div>

          <div>
            <label
              htmlFor="appt-filter-sort"
              className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
            >
              Sort By
            </label>
            <select
              id="appt-filter-sort"
              value={draft.sort}
              onChange={(e) =>
                setDraft((prev) => ({
                  ...prev,
                  sort: e.target.value as AppointmentSortField,
                }))
              }
              className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
            >
              {APPOINTMENT_SORT_FIELDS.map((field) => (
                <option key={field} value={field}>
                  {APPOINTMENT_SORT_LABELS[field]}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="appt-filter-order"
              className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
            >
              Order
            </label>
            <select
              id="appt-filter-order"
              value={draft.order}
              onChange={(e) =>
                setDraft((prev) => ({
                  ...prev,
                  order: e.target.value as SortOrder,
                }))
              }
              className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
            >
              {SORT_ORDERS.map((ord) => (
                <option key={ord} value={ord}>
                  {APPOINTMENT_ORDER_LABELS[ord]}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="appt-filter-limit"
              className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
            >
              Per Page
            </label>
            <select
              id="appt-filter-limit"
              value={draft.limit}
              onChange={(e) =>
                setDraft((prev) => ({
                  ...prev,
                  limit: Number(e.target.value) || 50,
                }))
              }
              className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
            >
              {[10, 25, 50, 100].map((size) => (
                <option key={size} value={size}>
                  {size} items
                </option>
              ))}
            </select>
          </div>
        </div>

        {dateError && (
          <div
            role="alert"
            className="flex items-center gap-2 text-xs text-status-error font-medium"
          >
            <AlertCircleIcon className="w-3.5 h-3.5 shrink-0" />
            <span>{dateError}</span>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={isLoading}
            onClick={handleReset}
          >
            Reset Filters
          </Button>
          <Button type="submit" variant="primary" size="sm" disabled={isLoading}>
            Apply Filters
          </Button>
        </div>
      </form>
    </Card>
  );
}
