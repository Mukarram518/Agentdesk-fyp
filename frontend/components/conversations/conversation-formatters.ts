/**
 * Presentation formatters and helpers for Conversation History UI (Phase 13).
 */

import type {
  ConversationChannel,
  ConversationFilters,
  ConversationMessageDeliveryStatus,
  ConversationSortField,
  ConversationSortOrder,
  ConversationStatus,
} from "@/types/conversations";
import type { BadgeProps } from "@/components/ui/Badge";

export const CONVERSATION_CHANNEL_META: Record<
  ConversationChannel,
  { label: string; shortLabel: string; variant: BadgeProps["variant"] }
> = {
  web: { label: "Web Chat", shortLabel: "Web", variant: "default" },
  whatsapp: { label: "WhatsApp", shortLabel: "WhatsApp", variant: "success" },
  voice: { label: "Voice", shortLabel: "Voice", variant: "cherry" },
};

export const CONVERSATION_STATUS_META: Record<
  ConversationStatus,
  { label: string; variant: BadgeProps["variant"] }
> = {
  active: { label: "Active", variant: "cherry" },
  completed: { label: "Completed", variant: "success" },
  abandoned: { label: "Abandoned", variant: "warning" },
  failed: { label: "Failed", variant: "warning" },
};

export const CONVERSATION_LANGUAGE_LABELS: Record<string, string> = {
  en: "English",
  ur: "Urdu",
  mixed: "Roman Urdu / Mixed",
};

export const CONVERSATION_DELIVERY_STATUS_META: Record<
  ConversationMessageDeliveryStatus,
  { label: string; variant: BadgeProps["variant"] }
> = {
  pending: { label: "Queued", variant: "default" },
  sending: { label: "Sending", variant: "default" },
  sent: { label: "Sent", variant: "outline" },
  delivered: { label: "Delivered", variant: "success" },
  read: { label: "Read", variant: "success" },
  failed: { label: "Delivery Failed", variant: "warning" },
  ambiguous: { label: "Status Pending", variant: "warning" },
};

export const CONVERSATION_SORT_LABELS: Record<ConversationSortField, string> = {
  started_at: "Started time",
  created_at: "Created time",
  updated_at: "Last updated",
};

export const CONVERSATION_ORDER_LABELS: Record<ConversationSortOrder, string> = {
  desc: "Newest first",
  asc: "Oldest first",
};

export function formatConversationLanguage(language: string | null | undefined): string {
  const key = (language || "").trim().toLowerCase();
  if (!key) return "English";
  return CONVERSATION_LANGUAGE_LABELS[key] || key.toUpperCase();
}

export function formatConversationOutcome(outcome: string | null | undefined): string | null {
  if (!outcome || !outcome.trim()) return null;
  const cleaned = outcome.trim().replaceAll("_", " ");
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
}

export function formatConversationDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return "—";
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(parsed);
}

export function fromIsoToDateInput(iso: string | null | undefined): string {
  if (!iso) return "";
  return iso.slice(0, 10);
}

export function toDateRangeIso(
  dateValue: string,
  boundary: "start" | "end"
): string | null {
  const cleaned = dateValue.trim();
  if (!cleaned) return null;
  return boundary === "start"
    ? `${cleaned}T00:00:00Z`
    : `${cleaned}T23:59:59Z`;
}

export function hasActiveConversationFilters(filters: ConversationFilters): boolean {
  return Boolean(
    filters.channel ||
      filters.language ||
      filters.status ||
      (filters.q && filters.q.trim()) ||
      filters.date_from ||
      filters.date_to
  );
}
