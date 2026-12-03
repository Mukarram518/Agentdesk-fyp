/**
 * Pure formatting and utility helpers for the Lead Inbox UI.
 * Never computes or mutates authoritative backend lead scores.
 */

import type { BadgeProps } from "@/components/ui/Badge";
import { ApiHttpError } from "@/lib/api/client";
import { extractLeadApiErrorMessage } from "@/lib/leads/lead-store";
import type {
  LeadFilters,
  LeadScore,
  LeadSortField,
  LeadStatus,
  SortOrder,
} from "@/types/leads";

export interface LeadBadgeMeta {
  label: string;
  variant: BadgeProps["variant"];
  srHint: string;
}

export const LEAD_SCORE_META: Record<LeadScore, LeadBadgeMeta> = {
  hot: { label: "Hot", variant: "cherry", srHint: "Priority: Hot" },
  warm: { label: "Warm", variant: "warning", srHint: "Priority: Warm" },
  cold: { label: "Cold", variant: "default", srHint: "Priority: Cold" },
};

export const LEAD_STATUS_META: Record<LeadStatus, LeadBadgeMeta> = {
  new: { label: "New", variant: "cherry", srHint: "Status: New" },
  contacted: { label: "Contacted", variant: "warning", srHint: "Status: Contacted" },
  qualified: { label: "Qualified", variant: "indigo", srHint: "Status: Qualified" },
  converted: { label: "Converted", variant: "success", srHint: "Status: Converted" },
  lost: { label: "Lost", variant: "outline", srHint: "Status: Lost" },
};

export const LEAD_SORT_LABELS: Record<LeadSortField, string> = {
  created_at: "Created date",
  updated_at: "Updated date",
  score: "Lead score",
  status: "Lead status",
};

export const LEAD_ORDER_LABELS: Record<SortOrder, string> = {
  desc: "Descending",
  asc: "Ascending",
};

export function getLeadScoreMeta(score: string): LeadBadgeMeta {
  if (score in LEAD_SCORE_META) {
    return LEAD_SCORE_META[score as LeadScore];
  }
  return { label: score || "Unknown", variant: "default", srHint: `Priority: ${score}` };
}

export function getLeadStatusMeta(status: string): LeadBadgeMeta {
  if (status in LEAD_STATUS_META) {
    return LEAD_STATUS_META[status as LeadStatus];
  }
  return { label: status || "Unknown", variant: "outline", srHint: `Status: ${status}` };
}

/**
 * Formats an ISO timestamp consistently with the rest of the dashboard.
 */
export function formatLeadDate(dateStr: string | null | undefined): string {
  if (!dateStr) {
    return "—";
  }
  const parsed = new Date(dateStr);
  if (Number.isNaN(parsed.getTime())) {
    return dateStr;
  }
  return parsed.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/**
 * Converts a YYYY-MM-DD `<input type="date">` value to an inclusive ISO-8601 UTC boundary.
 */
export function toDateRangeIso(
  dateInput: string | null | undefined,
  boundary: "start" | "end"
): string | null {
  const cleaned = (dateInput || "").trim();
  if (!cleaned) {
    return null;
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(cleaned)) {
    return boundary === "start"
      ? `${cleaned}T00:00:00.000Z`
      : `${cleaned}T23:59:59.999Z`;
  }
  return cleaned;
}

/**
 * Extracts YYYY-MM-DD from an ISO date string for controlled `<input type="date">` rendering.
 */
export function fromIsoToDateInput(isoStr: string | null | undefined): string {
  if (!isoStr) {
    return "";
  }
  const match = isoStr.match(/^(\d{4}-\d{2}-\d{2})/);
  return match ? match[1] : "";
}

/**
 * Formats nullable lead fields safely without rendering "null" or broken cells.
 */
export function formatNullableLeadText(
  value: string | null | undefined,
  fallback = "Not provided"
): string {
  if (value === null || value === undefined) {
    return fallback;
  }
  const cleaned = value.trim();
  return cleaned ? cleaned : fallback;
}

/**
 * Checks whether any non-default filters or sorting options are active.
 */
export function hasActiveLeadFilters(filters: LeadFilters): boolean {
  return Boolean(
    filters.status ||
      filters.score ||
      filters.date_from ||
      filters.date_to ||
      (filters.sort && filters.sort !== "created_at") ||
      (filters.order && filters.order !== "desc")
  );
}

/**
 * Formats export errors with explicit guidance for rate-limit (429) and service-unavailable (503).
 */
export function formatLeadExportError(error: unknown): string {
  if (error instanceof ApiHttpError) {
    if (error.status === 429) {
      return "Export rate limit reached (429). Please wait a moment before exporting again.";
    }
    if (error.status === 503) {
      return "CSV export is temporarily unavailable (503). Please try again shortly.";
    }
  }
  return extractLeadApiErrorMessage(error, "Failed to export leads CSV.");
}

/**
 * Triggers a client-side file download from a CSV Blob and sanitized backend filename.
 */
export function triggerCsvBlobDownload(blob: Blob, filename: string): void {
  if (typeof window === "undefined" || typeof document === "undefined") {
    return;
  }
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = objectUrl;
  anchor.download = filename;
  anchor.rel = "noopener noreferrer";
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  setTimeout(() => {
    URL.revokeObjectURL(objectUrl);
  }, 1000);
}
