"use client";

import React, { useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { AlertCircleIcon } from "@/components/ui/icons";
import {
  AnalyticsStore,
  buildPresetDateRange,
  useAnalytics,
} from "@/lib/analytics";
import type { AnalyticsDatePreset } from "@/types/analytics";
import { AnalyticsDateRangeBar } from "./AnalyticsDateRangeBar";
import { AnalyticsSummaryCards } from "./AnalyticsSummaryCards";
import { DailyActivityChart } from "./DailyActivityChart";
import { ChannelDistributionCard } from "./ChannelDistributionCard";
import { TopIntentsCard } from "./TopIntentsCard";

export interface AnalyticsViewProps {
  businessId: string | null;
  businessName: string;
  businessTimezone?: string | null;
  businessRole?: string | null;
  store?: AnalyticsStore;
  autoFetch?: boolean;
}

export function AnalyticsView({
  businessId,
  businessName,
  businessTimezone = null,
  businessRole = null,
  store,
  autoFetch = true,
}: AnalyticsViewProps) {
  const [preset, setPreset] = useState<AnalyticsDatePreset>("30d");
  const [range, setRange] = useState<{ date_from: string; date_to: string }>(() =>
    buildPresetDateRange("30d", new Date(), businessTimezone)
  );

  const isNonOwner =
    Boolean(businessRole) && businessRole !== "owner";

  const { data, isLoading, error, isForbidden, refetch } = useAnalytics(range, {
    businessId,
    store,
    enabled: autoFetch && Boolean(businessId) && !isNonOwner,
  });

  if (isNonOwner || isForbidden) {
    return (
      <div
        role="alert"
        className="p-6 rounded-xl bg-white border border-border-main space-y-2"
        data-testid="analytics-owner-only"
      >
        <div className="flex items-center gap-2 text-status-error text-sm font-semibold">
          <AlertCircleIcon className="w-4 h-4 shrink-0" />
          <span>Owner Authorization Required</span>
        </div>
        <p className="text-xs text-secondary-text">
          Only business owners can view analytics for{" "}
          <strong>{businessName}</strong>.
        </p>
      </div>
    );
  }

  const effectiveTimezone = data?.summary.business_timezone ?? businessTimezone;
  const effectiveFrom = data?.summary.date_from ?? range.date_from;
  const effectiveTo = data?.summary.date_to ?? range.date_to;
  const coverage = data?.summary.snapshot_coverage;

  return (
    <div className="space-y-6" data-testid="analytics-view">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 flex-wrap">
            <h1 className="text-xl sm:text-2xl font-bold text-main-text">
              Analytics
            </h1>
            {effectiveTimezone && (
              <Badge variant="outline">{effectiveTimezone}</Badge>
            )}
            {coverage && (
              <Badge variant="indigo">
                Updated through {effectiveTo || "today"}
              </Badge>
            )}
          </div>
          <p className="text-xs sm:text-sm text-secondary-text mt-1">
            Performance across calls, chats, qualified leads, bookings, and top
            customer intents for <strong>{businessName}</strong>.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={isLoading}
            onClick={() => void refetch()}
          >
            {isLoading ? "Refreshing..." : "Refresh Analytics"}
          </Button>
        </div>
      </div>

      {/* Date Range Controls */}
      <AnalyticsDateRangeBar
        preset={preset}
        dateFrom={effectiveFrom}
        dateTo={effectiveTo}
        timezone={effectiveTimezone}
        isLoading={isLoading}
        onSelectPreset={(nextPreset, nextRange) => {
          setPreset(nextPreset);
          setRange(nextRange);
        }}
        onApplyCustom={(nextRange) => {
          setPreset("custom");
          setRange(nextRange);
        }}
      />

      {/* Safe Error Alert */}
      {error && (
        <div
          role="alert"
          className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 p-4 rounded-xl bg-status-error/10 border border-status-error/20 text-status-error text-xs sm:text-sm"
        >
          <div className="flex items-center gap-2.5">
            <AlertCircleIcon className="w-4 h-4 shrink-0" />
            <span className="font-medium">{error}</span>
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => void refetch()}
          >
            Try Again
          </Button>
        </div>
      )}

      {/* Summary & Charts (omitted when initial fetch fails with no data) */}
      {(!error || data) && (
        <>
          <AnalyticsSummaryCards
            totals={data?.summary.totals}
            isLoading={isLoading}
          />

          <DailyActivityChart
            points={data?.timeseries.points ?? []}
            timezone={effectiveTimezone}
            isLoading={isLoading}
          />

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <ChannelDistributionCard
              items={data?.summary.channel_distribution ?? []}
              isLoading={isLoading}
            />
            <TopIntentsCard
              items={data?.intents.items ?? []}
              totalClassifiedTurns={data?.intents.total_classified_turns ?? 0}
              isLoading={isLoading}
            />
          </div>
        </>
      )}
    </div>
  );
}
