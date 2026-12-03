/**
 * AgentDesk Lead Inbox & Export Types.
 * Strictly mirrors backend FastAPI schemas in `backend/app/schemas/lead.py`
 * and endpoints in `backend/app/api/v1/leads.py`.
 *
 * All lead scoring is computed authoritatively on the backend.
 */

export const LEAD_STATUSES = [
  "new",
  "contacted",
  "qualified",
  "converted",
  "lost",
] as const;

export type LeadStatus = (typeof LEAD_STATUSES)[number];

export const LEAD_SCORES = ["hot", "warm", "cold"] as const;

export type LeadScore = (typeof LEAD_SCORES)[number];

export const LEAD_SORT_FIELDS = [
  "created_at",
  "updated_at",
  "score",
  "status",
] as const;

export type LeadSortField = (typeof LEAD_SORT_FIELDS)[number];

export const SORT_ORDERS = ["asc", "desc"] as const;

export type SortOrder = (typeof SORT_ORDERS)[number];

/**
 * Type guard verifying one of the five approved lowercase LeadStatus values.
 */
export function isLeadStatus(value: unknown): value is LeadStatus {
  return (
    typeof value === "string" &&
    (LEAD_STATUSES as readonly string[]).includes(value)
  );
}

/**
 * Type guard verifying one of the three backend-assigned LeadScore values.
 */
export function isLeadScore(value: unknown): value is LeadScore {
  return (
    typeof value === "string" &&
    (LEAD_SCORES as readonly string[]).includes(value)
  );
}

/**
 * Type guard verifying an allowlisted LeadSortField.
 */
export function isLeadSortField(value: unknown): value is LeadSortField {
  return (
    typeof value === "string" &&
    (LEAD_SORT_FIELDS as readonly string[]).includes(value)
  );
}

/**
 * Type guard verifying an allowlisted SortOrder.
 */
export function isSortOrder(value: unknown): value is SortOrder {
  return (
    typeof value === "string" &&
    (SORT_ORDERS as readonly string[]).includes(value)
  );
}

/**
 * Lead representation returned by `GET /api/v1/leads`,
 * `GET /api/v1/leads/{lead_id}`, and `PATCH /api/v1/leads/{lead_id}`.
 * Matches backend `LeadResponse`.
 */
export interface Lead {
  id: string;
  business_id: string;
  conversation_id: string | null;
  name: string | null;
  contact: string | null;
  need: string | null;
  score: LeadScore;
  status: LeadStatus;
  buying_signals: string[];
  source_channel: string;
  notified_at: string | null;
  created_at: string;
  updated_at: string;
}

/**
 * Validated filter, allowlisted sorting, and pagination parameters for `GET /api/v1/leads`.
 * Matches backend `LeadFilterParams`.
 */
export interface LeadFilters {
  status?: LeadStatus | null;
  score?: LeadScore | null;
  date_from?: string | null;
  date_to?: string | null;
  sort?: LeadSortField;
  order?: SortOrder;
  limit?: number;
  offset?: number;
}

/**
 * Paginated response returned by `GET /api/v1/leads`.
 * Matches backend `LeadListResponse`.
 */
export interface LeadListResponse {
  items: Lead[];
  total: number;
  limit: number;
  offset: number;
}

/**
 * Status transition payload accepted by `PATCH /api/v1/leads/{lead_id}`.
 * Matches backend `LeadStatusUpdate` (extra/protected fields rejected by backend).
 */
export interface LeadStatusUpdate {
  status: LeadStatus;
}

/**
 * Filter and sorting parameters for `GET /api/v1/leads/export`.
 * Explicitly excludes dashboard pagination (`limit`, `offset`).
 */
export interface LeadExportParameters {
  status?: LeadStatus | null;
  score?: LeadScore | null;
  date_from?: string | null;
  date_to?: string | null;
  sort?: LeadSortField;
  order?: SortOrder;
}

/**
 * Result returned by `exportLeads` containing streamed CSV Blob and resolved filename.
 */
export interface LeadExportResult {
  blob: Blob;
  filename: string;
  contentType: string;
}
