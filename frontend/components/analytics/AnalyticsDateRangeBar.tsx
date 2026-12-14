"use client";

import React, { useState } from "react";
import { Card } from "@/components/ui/Card";
import { Button } from "@/components/ui/Button";
import { AlertCircleIcon } from "@/components/ui/icons";
import {
  buildPresetDateRange,
  validateAnalyticsDateRange,
} from "@/lib/analytics/analytics-store";
import type { AnalyticsDatePreset } from "@/types/analytics";

export interface AnalyticsDateRangeBarProps {
  preset: AnalyticsDatePreset;
  dateFrom: string;
  dateTo: string;
  timezone?: string | null;
  isLoading: boolean;
  onSelectPreset: (
    preset: Exclude<AnalyticsDatePreset, "custom">,
    range: { date_from: string; date_to: string }
  ) => void;
  onApplyCustom: (range: { date_from: string; date_to: string }) => void;
}

export function AnalyticsDateRangeBar({
  preset,
  dateFrom,
  dateTo,
  timezone,
  isLoading,
  onSelectPreset,
  onApplyCustom,
}: AnalyticsDateRangeBarProps) {
  const [prevKey, setPrevKey] = useState(`${dateFrom}:${dateTo}`);
  const [draftFrom, setDraftFrom] = useState(dateFrom);
  const [draftTo, setDraftTo] = useState(dateTo);
  const [validationError, setValidationError] = useState<string | null>(null);

  const currentKey = `${dateFrom}:${dateTo}`;
  if (currentKey !== prevKey) {
    setPrevKey(currentKey);
    setDraftFrom(dateFrom);
    setDraftTo(dateTo);
    setValidationError(null);
  }

  const handlePresetClick = (nextPreset: Exclude<AnalyticsDatePreset, "custom">) => {
    setValidationError(null);
    const range = buildPresetDateRange(nextPreset, new Date(), timezone);
    setDraftFrom(range.date_from);
    setDraftTo(range.date_to);
    onSelectPreset(nextPreset, range);
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const err = validateAnalyticsDateRange(draftFrom, draftTo);
    if (err) {
      setValidationError(err);
      return;
    }
    setValidationError(null);
    onApplyCustom({ date_from: draftFrom, date_to: draftTo });
  };

  return (
    <Card className="p-4 sm:p-5">
      <div className="flex flex-col lg:flex-row lg:items-end lg:justify-between gap-4">
        <div className="space-y-1.5">
          <span className="block text-[11px] font-medium text-secondary-text">
            Quick Date Range
          </span>
          <div className="flex items-center gap-2 flex-wrap" role="group" aria-label="Preset analytics date ranges">
            {(
              [
                { id: "7d", label: "Last 7 days" },
                { id: "30d", label: "Last 30 days" },
                { id: "90d", label: "Last 90 days" },
              ] as const
            ).map((opt) => (
              <Button
                key={opt.id}
                type="button"
                variant={preset === opt.id ? "primary" : "outline"}
                size="sm"
                disabled={isLoading}
                onClick={() => handlePresetClick(opt.id)}
              >
                {opt.label}
              </Button>
            ))}
          </div>
        </div>

        <form
          onSubmit={handleSubmit}
          aria-label="Custom analytics date range"
          className="flex flex-col sm:flex-row sm:items-end gap-3"
        >
          <div>
            <label
              htmlFor="analytics-date-from"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Date from
            </label>
            <input
              id="analytics-date-from"
              type="date"
              value={draftFrom}
              onChange={(e) => {
                setValidationError(null);
                setDraftFrom(e.target.value);
              }}
              className="rounded-lg border border-border-main bg-white px-3 py-1.5 text-xs text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry transition"
            />
          </div>
          <div>
            <label
              htmlFor="analytics-date-to"
              className="block text-[11px] font-medium text-secondary-text mb-1"
            >
              Date to
            </label>
            <input
              id="analytics-date-to"
              type="date"
              value={draftTo}
              onChange={(e) => {
                setValidationError(null);
                setDraftTo(e.target.value);
              }}
              className="rounded-lg border border-border-main bg-white px-3 py-1.5 text-xs text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry transition"
            />
          </div>
          <Button type="submit" variant="secondary" size="sm" disabled={isLoading}>
            Apply Range
          </Button>
        </form>
      </div>

      {validationError && (
        <div
          role="alert"
          className="mt-3 flex items-center gap-2 text-xs text-status-error"
        >
          <AlertCircleIcon className="w-3.5 h-3.5 shrink-0" />
          <span>{validationError}</span>
        </div>
      )}
    </Card>
  );
}
