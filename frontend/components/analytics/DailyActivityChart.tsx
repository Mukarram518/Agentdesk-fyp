"use client";

import React from "react";
import { Card, CardHeader, CardTitle } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import type { AnalyticsTimeseriesPoint } from "@/types/analytics";

export interface DailyActivityChartProps {
  points: AnalyticsTimeseriesPoint[];
  timezone?: string | null;
  isLoading: boolean;
}

function formatShortDate(isoDate: string): string {
  const parts = isoDate.split("-");
  if (parts.length !== 3) return isoDate;
  return `${parts[1]}/${parts[2]}`;
}

export function DailyActivityChart({
  points,
  timezone,
  isLoading,
}: DailyActivityChartProps) {
  const maxDayTotal = points.reduce((acc, pt) => {
    const sum = pt.calls + pt.chats + pt.leads + pt.bookings;
    return sum > acc ? sum : acc;
  }, 0);

  const hasAnyActivity = maxDayTotal > 0;
  const chartWidth = Math.max(points.length * 24, 520);
  const chartHeight = 200;
  const plotHeight = 152;
  const plotTop = 16;
  const plotBottom = plotTop + plotHeight;
  const leftPad = 28;
  const usableWidth = chartWidth - leftPad - 12;
  const slotWidth = points.length > 0 ? usableWidth / points.length : usableWidth;
  const barWidth = Math.max(Math.min(slotWidth * 0.62, 22), 4);
  const labelStride = points.length > 31 ? 7 : points.length > 14 ? 3 : 1;

  return (
    <Card className="p-5 sm:p-6 space-y-4" data-testid="daily-activity-chart">
      <CardHeader className="pb-2">
        <div>
          <CardTitle>Daily Activity</CardTitle>
          <p className="text-xs text-secondary-text mt-0.5">
            Daily calls, chats, leads, and bookings{" "}
            {timezone ? `(${timezone})` : ""}
          </p>
        </div>
        <div className="flex items-center gap-3 flex-wrap text-[11px] text-secondary-text">
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-xs bg-cherry" />
            Chats
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-xs bg-cherry/60" />
            Calls
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-xs bg-status-warning" />
            Leads
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="w-2.5 h-2.5 rounded-xs bg-status-success" />
            Bookings
          </span>
          <Badge variant="outline">{points.length} days</Badge>
        </div>
      </CardHeader>

      {isLoading && points.length === 0 ? (
        <div className="h-52 rounded-xl bg-warm-ivory animate-pulse border border-border-soft" />
      ) : points.length === 0 ? (
        <div className="py-12 text-center text-xs text-muted-text">
          No daily timeseries buckets available for this selection.
        </div>
      ) : !hasAnyActivity ? (
        <div className="py-10 text-center space-y-1 rounded-xl bg-warm-ivory/60 border border-border-soft">
          <p className="text-xs font-medium text-main-text">
            No activity recorded in this date range
          </p>
          <p className="text-[11px] text-secondary-text">
            Customer conversations, captured leads, and new bookings will plot
            daily across all {points.length} zero-filled days.
          </p>
        </div>
      ) : (
        <div className="w-full overflow-x-auto">
          <svg
            role="img"
            aria-label="Daily activity stacked bar chart showing chats, calls, leads, and bookings"
            viewBox={`0 0 ${chartWidth} ${chartHeight}`}
            className="w-full min-w-[460px] h-52 select-none"
          >
            {/* Horizontal grid lines */}
            {[0, 0.5, 1].map((ratio) => {
              const y = plotBottom - plotHeight * ratio;
              const tickVal = Math.round(maxDayTotal * ratio);
              return (
                <g key={ratio}>
                  <line
                    x1={leftPad}
                    y1={y}
                    x2={chartWidth - 8}
                    y2={y}
                    stroke="#EEDFE1"
                    strokeDasharray={ratio === 0 ? undefined : "3 3"}
                    strokeWidth="1"
                  />
                  <text
                    x={leftPad - 6}
                    y={y + 3}
                    textAnchor="end"
                    fontSize="9"
                    fill="#9A898D"
                  >
                    {tickVal}
                  </text>
                </g>
              );
            })}

            {points.map((pt, idx) => {
              const xCenter = leftPad + slotWidth * (idx + 0.5);
              const x = xCenter - barWidth / 2;
              const scale = plotHeight / maxDayTotal;
              const segments = [
                { key: "chats", val: pt.chats, fill: "#B83A4B" },
                { key: "calls", val: pt.calls, fill: "#D97B88" },
                { key: "leads", val: pt.leads, fill: "#B9823B" },
                { key: "bookings", val: pt.bookings, fill: "#4F8A68" },
              ];
              let cursorY = plotBottom;

              return (
                <g key={pt.date}>
                  <title>
                    {`${pt.date}: ${pt.chats} chats, ${pt.calls} calls, ${pt.leads} leads, ${pt.bookings} bookings`}
                  </title>
                  {segments.map((seg) => {
                    if (seg.val <= 0) return null;
                    const h = Math.max(seg.val * scale, 2);
                    cursorY -= h;
                    return (
                      <rect
                        key={seg.key}
                        x={x}
                        y={cursorY}
                        width={barWidth}
                        height={h}
                        rx="2"
                        fill={seg.fill}
                      />
                    );
                  })}
                  {idx % labelStride === 0 && (
                    <text
                      x={xCenter}
                      y={plotBottom + 14}
                      textAnchor="middle"
                      fontSize="9"
                      fill="#75666A"
                    >
                      {formatShortDate(pt.date)}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>
        </div>
      )}
    </Card>
  );
}
