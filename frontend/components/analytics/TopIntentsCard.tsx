"use client";

import React from "react";
import { Card, CardHeader, CardTitle } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import type { AnalyticsIntentItem } from "@/types/analytics";

export interface TopIntentsCardProps {
  items: AnalyticsIntentItem[];
  totalClassifiedTurns: number;
  isLoading: boolean;
}

export function TopIntentsCard({
  items,
  totalClassifiedTurns,
  isLoading,
}: TopIntentsCardProps) {
  return (
    <Card className="p-5 sm:p-6 space-y-4" data-testid="top-intents-card">
      <CardHeader className="pb-2">
        <div>
          <CardTitle>Top Customer Intents</CardTitle>
          <p className="text-xs text-secondary-text mt-0.5">
            Deterministic classification of stored customer turns
          </p>
        </div>
        <Badge variant="outline">{totalClassifiedTurns} turns</Badge>
      </CardHeader>

      {isLoading && items.length === 0 ? (
        <div className="space-y-3 animate-pulse">
          <div className="h-10 rounded-lg bg-warm-ivory" />
          <div className="h-10 rounded-lg bg-warm-ivory" />
          <div className="h-10 rounded-lg bg-warm-ivory" />
        </div>
      ) : items.length === 0 ? (
        <div className="py-8 text-center text-xs text-muted-text">
          No customer turns classified in this range yet.
        </div>
      ) : (
        <div className="space-y-3.5">
          {items.map((item) => (
            <div key={item.intent} className="space-y-1.5">
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="font-medium text-main-text truncate">
                  {item.label}
                </span>
                <span className="text-secondary-text shrink-0">
                  {item.count} ({item.percentage.toFixed(1)}%)
                </span>
              </div>
              <div
                className="w-full h-2.5 rounded-full bg-warm-ivory border border-border-soft overflow-hidden"
                role="progressbar"
                aria-label={`${item.label} percentage`}
                aria-valuenow={Math.round(item.percentage)}
                aria-valuemin={0}
                aria-valuemax={100}
              >
                <div
                  className="h-full rounded-full bg-cherry transition-all"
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
