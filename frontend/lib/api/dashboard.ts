/**
 * AgentDesk Owner Dashboard API Helpers (Phase 14).
 * Typed wrapper around `GET /api/v1/dashboard/summary`.
 */

import { apiClient, type ApiClient } from "./client";
import type { DashboardSummaryResponse } from "@/types/dashboard";

export async function getDashboardSummary(
  options: { client?: ApiClient } = {}
): Promise<DashboardSummaryResponse> {
  const client = options.client || apiClient;
  return client.getDashboardSummary();
}
