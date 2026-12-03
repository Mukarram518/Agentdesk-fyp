/**
 * AgentDesk Lead Inbox & CSV Export API Client.
 * Typed HTTP functions mirroring backend `/api/v1/leads` routes.
 */

import {
  apiClient,
  buildLeadExportQueryParams,
  DEFAULT_CSV_EXPORT_FILENAME,
  parseContentDispositionFilename,
  type ApiClient,
} from "./client";
import type {
  Lead,
  LeadFilters,
  LeadListResponse,
  LeadStatusUpdate,
  LeadExportParameters,
  LeadExportResult,
} from "@/types/leads";

export {
  buildLeadExportQueryParams,
  DEFAULT_CSV_EXPORT_FILENAME,
  parseContentDispositionFilename,
};

/**
 * Lists captured leads for the authenticated business owner.
 * Endpoint: GET /api/v1/leads
 */
export async function getLeads(
  filters?: LeadFilters,
  options: { client?: ApiClient } = {}
): Promise<LeadListResponse> {
  const client = options.client || apiClient;
  return client.listLeads(filters);
}

/**
 * Retrieves a single tenant-scoped lead by ID.
 * Endpoint: GET /api/v1/leads/{leadId}
 */
export async function getLead(
  leadId: string,
  options: { client?: ApiClient } = {}
): Promise<Lead> {
  const client = options.client || apiClient;
  return client.getLead(leadId);
}

/**
 * Updates only the lifecycle status of a lead.
 * Endpoint: PATCH /api/v1/leads/{leadId}
 */
export async function updateLeadStatus(
  leadId: string,
  payload: LeadStatusUpdate,
  options: { client?: ApiClient } = {}
): Promise<Lead> {
  const client = options.client || apiClient;
  return client.updateLeadStatus(leadId, payload);
}

/**
 * Exports matching tenant leads as a streamed CSV Blob without dashboard pagination.
 * Endpoint: GET /api/v1/leads/export
 */
export async function exportLeads(
  filters?: LeadExportParameters | LeadFilters,
  options: { client?: ApiClient } = {}
): Promise<LeadExportResult> {
  const client = options.client || apiClient;
  return client.exportLeads(filters);
}
