/**
 * Pure formatting, timezone conversion, Option B action, and validation helpers
 * for Appointment Booking and Booking Settings UI.
 */

import type { BadgeProps } from "@/components/ui/Badge";
import {
  APPOINTMENT_STATUSES,
  WEEKDAY_KEYS,
  type AppointmentFilters,
  type AppointmentSortField,
  type AppointmentStatus,
  type OperatingHours,
  type WeekdayKey,
} from "@/types/appointments";
import type { SortOrder } from "@/types/leads";
import { validateAppointmentDuration } from "@/lib/validation/validators";

export interface AppointmentBadgeMeta {
  label: string;
  variant: BadgeProps["variant"];
  srHint: string;
}

export const APPOINTMENT_STATUS_META: Record<
  AppointmentStatus,
  AppointmentBadgeMeta
> = {
  pending: {
    label: "Pending",
    variant: "warning",
    srHint: "Status: Pending confirmation",
  },
  confirmed: {
    label: "Confirmed",
    variant: "success",
    srHint: "Status: Confirmed",
  },
  rescheduled: {
    label: "Rescheduled",
    variant: "indigo",
    srHint: "Status: Rescheduled",
  },
  completed: {
    label: "Completed",
    variant: "default",
    srHint: "Status: Completed",
  },
  cancelled: {
    label: "Cancelled",
    variant: "outline",
    srHint: "Status: Cancelled",
  },
};

export const APPOINTMENT_SORT_LABELS: Record<AppointmentSortField, string> = {
  scheduled_at: "Scheduled date",
  created_at: "Created date",
};

export const APPOINTMENT_ORDER_LABELS: Record<SortOrder, string> = {
  asc: "Ascending",
  desc: "Descending",
};

export const WEEKDAY_LABELS: Record<WeekdayKey, string> = {
  monday: "Monday",
  tuesday: "Tuesday",
  wednesday: "Wednesday",
  thursday: "Thursday",
  friday: "Friday",
  saturday: "Saturday",
  sunday: "Sunday",
};

export const COMMON_TIMEZONE_PRESETS = [
  "Asia/Karachi",
  "Asia/Dubai",
  "Asia/Riyadh",
  "Europe/London",
  "America/New_York",
  "America/Chicago",
  "America/Los_Angeles",
  "UTC",
] as const;

export function getAppointmentStatusMeta(
  status: string
): AppointmentBadgeMeta {
  if (status in APPOINTMENT_STATUS_META) {
    return APPOINTMENT_STATUS_META[status as AppointmentStatus];
  }
  return {
    label: status || "Unknown",
    variant: "outline",
    srHint: `Status: ${status}`,
  };
}

export function isValidIanaTimezone(tz: string): boolean {
  const cleaned = tz.trim();
  if (!cleaned) {
    return false;
  }
  try {
    new Intl.DateTimeFormat("en-US", { timeZone: cleaned });
    return true;
  } catch {
    return false;
  }
}

export function resolveSafeTimeZone(tz: string | null | undefined): string {
  const candidate = (tz || "").trim();
  if (candidate && isValidIanaTimezone(candidate)) {
    return candidate;
  }
  return "Asia/Karachi";
}

export function getAvailableTimezones(): string[] {
  const presetSet = new Set<string>(COMMON_TIMEZONE_PRESETS);
  try {
    const intlWithSupported = Intl as unknown as {
      supportedValuesOf?: (key: string) => string[];
    };
    if (typeof intlWithSupported.supportedValuesOf === "function") {
      const supported = intlWithSupported.supportedValuesOf("timeZone");
      for (const tz of supported) {
        presetSet.add(tz);
      }
    }
  } catch {
    // Fallback cleanly to presets
  }
  return Array.from(presetSet);
}

/**
 * Formats an ISO timestamp in the business's configured IANA timezone.
 */
export function formatAppointmentDateTime(
  dateStr: string | null | undefined,
  timeZone?: string | null
): string {
  if (!dateStr) {
    return "—";
  }
  const parsed = new Date(dateStr);
  if (Number.isNaN(parsed.getTime())) {
    return dateStr;
  }
  const safeTz = resolveSafeTimeZone(timeZone);
  return new Intl.DateTimeFormat("en-US", {
    timeZone: safeTz,
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(parsed);
}

export function formatAppointmentDateOnly(
  dateStr: string | null | undefined,
  timeZone?: string | null
): string {
  if (!dateStr) {
    return "—";
  }
  const parsed = new Date(dateStr);
  if (Number.isNaN(parsed.getTime())) {
    return dateStr;
  }
  const safeTz = resolveSafeTimeZone(timeZone);
  return new Intl.DateTimeFormat("en-US", {
    timeZone: safeTz,
    weekday: "short",
    month: "short",
    day: "numeric",
    year: "numeric",
  }).format(parsed);
}

export function formatAppointmentTime(
  dateStr: string | null | undefined,
  timeZone?: string | null
): string {
  if (!dateStr) {
    return "—";
  }
  const parsed = new Date(dateStr);
  if (Number.isNaN(parsed.getTime())) {
    return dateStr;
  }
  const safeTz = resolveSafeTimeZone(timeZone);
  return new Intl.DateTimeFormat("en-US", {
    timeZone: safeTz,
    hour: "2-digit",
    minute: "2-digit",
  }).format(parsed);
}

/**
 * Maps an ISO date/time into YYYY-MM-DD in the business's IANA timezone.
 */
export function getDateKeyInTimezone(
  dateInput: string | Date,
  timeZone?: string | null
): string {
  const parsed = dateInput instanceof Date ? dateInput : new Date(dateInput);
  if (Number.isNaN(parsed.getTime())) {
    return "";
  }
  const safeTz = resolveSafeTimeZone(timeZone);
  const formatted = new Intl.DateTimeFormat("en-CA", {
    timeZone: safeTz,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(parsed);
  return formatted;
}

export function getTodayDateKeyInTimezone(timeZone?: string | null): string {
  return getDateKeyInTimezone(new Date(), timeZone);
}

function getTimeZoneOffsetMinutes(utcDate: Date, timeZone: string): number {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).formatToParts(utcDate);

  const map: Record<string, number> = {};
  for (const part of parts) {
    if (part.type !== "literal") {
      map[part.type] = Number(part.value);
    }
  }
  const hour = map.hour === 24 ? 0 : map.hour;
  const wallAsUtcMs = Date.UTC(
    map.year,
    map.month - 1,
    map.day,
    hour,
    map.minute,
    map.second
  );
  return Math.round((wallAsUtcMs - utcDate.getTime()) / 60000);
}

/**
 * Converts a local date (`YYYY-MM-DD`) and time (`HH:MM` or `HH:MM:SS`) in the
 * specified IANA timezone into an explicit offset-aware ISO-8601 timestamp.
 */
export function buildTimezoneAwareIso(
  dateYmd: string,
  timeHm: string,
  timeZone?: string | null
): string | null {
  const cleanDate = dateYmd.trim();
  const cleanTime = timeHm.trim();
  const dateMatch = cleanDate.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  const timeMatch = cleanTime.match(/^(\d{2}):(\d{2})(?::(\d{2}))?$/);
  if (!dateMatch || !timeMatch) {
    return null;
  }

  const year = Number(dateMatch[1]);
  const month = Number(dateMatch[2]);
  const day = Number(dateMatch[3]);
  const hour = Number(timeMatch[1]);
  const minute = Number(timeMatch[2]);
  const second = Number(timeMatch[3] ?? "0");
  if (hour > 23 || minute > 59 || second > 59) {
    return null;
  }

  const safeTz = resolveSafeTimeZone(timeZone);
  const utcGuessMs = Date.UTC(year, month - 1, day, hour, minute, second);
  const initialOffsetMin = getTimeZoneOffsetMinutes(new Date(utcGuessMs), safeTz);
  const adjustedMs = utcGuessMs - initialOffsetMin * 60000;
  const finalOffsetMin = getTimeZoneOffsetMinutes(new Date(adjustedMs), safeTz);

  const sign = finalOffsetMin >= 0 ? "+" : "-";
  const absMin = Math.abs(finalOffsetMin);
  const offH = String(Math.floor(absMin / 60)).padStart(2, "0");
  const offM = String(absMin % 60).padStart(2, "0");
  const secStr = String(second).padStart(2, "0");
  return `${cleanDate}T${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}:${secStr}${sign}${offH}:${offM}`;
}

export function toDateRangeIsoInTimezone(
  dateInput: string | null | undefined,
  boundary: "start" | "end",
  timeZone?: string | null
): string | null {
  const cleaned = (dateInput || "").trim();
  if (!cleaned) {
    return null;
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(cleaned)) {
    const iso = buildTimezoneAwareIso(
      cleaned,
      boundary === "start" ? "00:00:00" : "23:59:59",
      timeZone
    );
    if (iso) {
      return iso;
    }
    return boundary === "start"
      ? `${cleaned}T00:00:00.000Z`
      : `${cleaned}T23:59:59.999Z`;
  }
  return cleaned;
}

export function fromIsoToDateInput(
  isoStr: string | null | undefined,
  timeZone?: string | null
): string {
  if (!isoStr) {
    return "";
  }
  if (timeZone) {
    const key = getDateKeyInTimezone(isoStr, timeZone);
    if (key) {
      return key;
    }
  }
  const match = isoStr.match(/^(\d{4}-\d{2}-\d{2})/);
  return match ? match[1] : "";
}

export function formatNullableAppointmentText(
  value: string | null | undefined,
  fallback = "Not provided"
): string {
  if (value === null || value === undefined) {
    return fallback;
  }
  const cleaned = value.trim();
  return cleaned || fallback;
}

export function hasActiveAppointmentFilters(
  filters: AppointmentFilters
): boolean {
  return Boolean(
    filters.status ||
      filters.date_from ||
      filters.date_to ||
      (filters.sort && filters.sort !== "scheduled_at") ||
      (filters.order && filters.order !== "asc")
  );
}

export function countAppointmentsByStatus(
  items: readonly { status: AppointmentStatus }[]
): Record<AppointmentStatus, number> {
  const counts: Record<AppointmentStatus, number> = {
    pending: 0,
    confirmed: 0,
    rescheduled: 0,
    completed: 0,
    cancelled: 0,
  };
  for (const item of items) {
    if (APPOINTMENT_STATUSES.includes(item.status)) {
      counts[item.status] += 1;
    }
  }
  return counts;
}

const HH_MM_REGEX = /^([01]\d|2[0-3]):[0-5]\d$/;

function parseHhMmMinutes(value: string): number {
  const [h, m] = value.split(":").map(Number);
  return h * 60 + m;
}

/**
 * Validates Booking Settings draft inputs before calling PATCH.
 * Mirrors backend validation as a UX aid without replacing server validation.
 */
export function validateBookingSettingsDraft(draft: {
  timezone: string;
  defaultDurationMinutes: number;
  operatingHours: OperatingHours;
}): string | null {
  if (!isValidIanaTimezone(draft.timezone)) {
    return "Please select or enter a valid canonical IANA timezone (e.g. Asia/Karachi).";
  }

  const durationError = validateAppointmentDuration(draft.defaultDurationMinutes);
  if (durationError) {
    return "Default appointment duration must be a whole number between 1 and 1440 minutes.";
  }

  for (const day of WEEKDAY_KEYS) {
    const dayLabel = WEEKDAY_LABELS[day];
    const schedule = draft.operatingHours[day];
    if (!schedule) {
      return `Schedule configuration for ${dayLabel} is missing.`;
    }
    if (schedule.is_open && schedule.intervals.length === 0) {
      return `${dayLabel} is marked Open and must include at least one time interval.`;
    }
    const parsedIntervals: Array<{ openMin: number; closeMin: number }> = [];
    for (const iv of schedule.intervals) {
      if (!HH_MM_REGEX.test(iv.open) || !HH_MM_REGEX.test(iv.close)) {
        return `${dayLabel} intervals must use valid 24-hour HH:MM format.`;
      }
      const openMin = parseHhMmMinutes(iv.open);
      const closeMin = parseHhMmMinutes(iv.close);
      if (openMin >= closeMin) {
        return `${dayLabel} opening time (${iv.open}) must be earlier than closing time (${iv.close}).`;
      }
      parsedIntervals.push({ openMin, closeMin });
    }
    parsedIntervals.sort((a, b) => a.openMin - b.openMin);
    for (let i = 1; i < parsedIntervals.length; i += 1) {
      if (parsedIntervals[i].openMin < parsedIntervals[i - 1].closeMin) {
        return `${dayLabel} contains overlapping operating-hours intervals.`;
      }
    }
  }

  return null;
}

export function createEmptyOperatingHours(): OperatingHours {
  return {
    monday: { is_open: false, intervals: [] },
    tuesday: { is_open: false, intervals: [] },
    wednesday: { is_open: false, intervals: [] },
    thursday: { is_open: false, intervals: [] },
    friday: { is_open: false, intervals: [] },
    saturday: { is_open: false, intervals: [] },
    sunday: { is_open: false, intervals: [] },
  };
}
