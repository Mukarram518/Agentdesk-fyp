/**
 * AgentDesk Analytics Domain Types (Phase 15).
 */

import type { ConversationChannel } from "./conversations";

export type AnalyticsIntentType =
  | "faq"
  | "lead"
  | "appointment"
  | "general"
  | "unknown";

export type AnalyticsDatePreset = "7d" | "30d" | "90d" | "custom";

export interface AnalyticsDateRangeParams {
  date_from?: string | null;
  date_to?: string | null;
}

export interface AnalyticsTotals {
  calls: number;
  chats: number;
  total_conversations: number;
  leads: number;
  bookings: number;
}

export interface AnalyticsChannelBreakdownItem {
  channel: ConversationChannel;
  label: string;
  count: number;
  percentage: number;
}

export interface AnalyticsSnapshotCoverage {
  days_in_range: number;
  snapshotted_days: number;
  live_days: number;
}

export interface AnalyticsSummaryResponse {
  business_id: string;
  business_timezone: string;
  date_from: string;
  date_to: string;
  totals: AnalyticsTotals;
  channel_distribution: AnalyticsChannelBreakdownItem[];
  snapshot_coverage: AnalyticsSnapshotCoverage;
  generated_at: string;
}

export interface AnalyticsTimeseriesPoint {
  date: string;
  calls: number;
  chats: number;
  leads: number;
  bookings: number;
  is_snapshot: boolean;
}

export interface AnalyticsTimeseriesResponse {
  business_id: string;
  business_timezone: string;
  date_from: string;
  date_to: string;
  points: AnalyticsTimeseriesPoint[];
  generated_at: string;
}

export interface AnalyticsIntentItem {
  intent: AnalyticsIntentType;
  label: string;
  count: number;
  percentage: number;
}

export interface AnalyticsIntentsResponse {
  business_id: string;
  business_timezone: string;
  date_from: string;
  date_to: string;
  total_classified_turns: number;
  items: AnalyticsIntentItem[];
  generated_at: string;
}

export interface AnalyticsBundle {
  summary: AnalyticsSummaryResponse;
  timeseries: AnalyticsTimeseriesResponse;
  intents: AnalyticsIntentsResponse;
}
