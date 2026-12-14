"use client";

import React from "react";
import { Card, CardHeader, CardTitle } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import type { AnalyticsChannelBreakdownItem } from "@/types/analytics";

export interface ChannelDistributionCardProps {
  items: AnalyticsChannelBreakdownItem[];
  isLoading: boolean;
}

const CHANNEL_BAR_COLOR: Record<string, string> = {
  web: "bg-cherry",
  whatsapp: "bg-status-success",
  voice: "bg-status-warning",
};

export function ChannelDistributionCard({
  items,
  isLoading,
}: ChannelDistributionCardProps) {
  const total = items.reduce((sum, item) => sum + item.count, 0);

  return (
    <Card className="p-5 sm:p-6 space-y-4" data-testid="channel-distribution-card">
      <CardHeader className="pb-2">
        <div>
          <CardTitle>Channel Distribution</CardTitle>
          <p className="text-xs text-secondary-text mt-0.5">
            Share of conversations across Web Chat, WhatsApp, and Voice
          </p>
        </div>
        <Badge variant="outline">{total} total</Badge>
      </CardHeader>

      {isLoading && items.length === 0 ? (
        <div className="space-y-3 animate-pulse">
          <div className="h-10 rounded-lg bg-warm-ivory" />
          <div className="h-10 rounded-lg bg-warm-ivory" />
          <div className="h-10 rounded-lg bg-warm-ivory" />
        </div>
      ) : total === 0 ? (
        <div className="py-8 text-center text-xs text-muted-text">
          No customer conversations recorded in this range.
        </div>
      ) : (
        <div className="space-y-3.5">
          {items.map((item) => (
            <div key={item.channel} className="space-y-1.5">
              <div className="flex items-center justify-between text-xs">
                <span className="font-medium text-main-text">{item.label}</span>
                <span className="text-secondary-text">
                  {item.count} ({item.percentage.toFixed(1)}%)
                </span>
              </div>
              <div
                className="w-full h-2.5 rounded-full bg-warm-ivory border border-border-soft overflow-hidden"
                role="progressbar"
                aria-label={`${item.label} share`}
                aria-valuenow={Math.round(item.percentage)}
                aria-valuemin={0}
                aria-valuemax={100}
              >
                <div
                  className={`h-full rounded-full transition-all ${
                    CHANNEL_BAR_COLOR[item.channel] || "bg-cherry"
                  }`}
                  style={{ width: `${Math.min(Math.max(item.percentage, 0), 100)}%` }}
                />
              </div>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
