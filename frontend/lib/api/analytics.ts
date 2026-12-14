/**
 * AgentDesk Analytics API Helpers (Phase 15).
 * Typed wrappers around `/api/v1/analytics/*`.
 */

import { apiClient, type ApiClient } from "./client";
import type {
  AnalyticsDateRangeParams,
  AnalyticsIntentsResponse,
  AnalyticsSummaryResponse,
  AnalyticsTimeseriesResponse,
} from "@/types/analytics";

export async function getAnalyticsSummary(
  params?: AnalyticsDateRangeParams,
  options: { client?: ApiClient } = {}
): Promise<AnalyticsSummaryResponse> {
  const client = options.client || apiClient;
  return client.getAnalyticsSummary(params);
}

export async function getAnalyticsTimeseries(
  params?: AnalyticsDateRangeParams,
  options: { client?: ApiClient } = {}
): Promise<AnalyticsTimeseriesResponse> {
  const client = options.client || apiClient;
  return client.getAnalyticsTimeseries(params);
}

export async function getAnalyticsIntents(
  params?: AnalyticsDateRangeParams & { limit?: number },
  options: { client?: ApiClient } = {}
): Promise<AnalyticsIntentsResponse> {
  const client = options.client || apiClient;
  return client.getAnalyticsIntents(params);
}
