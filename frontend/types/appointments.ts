/**
 * AgentDesk Appointment Booking & Booking Settings Types.
 * Strictly mirrors backend FastAPI schemas in `backend/app/schemas/appointment.py`,
 * `backend/app/schemas/business.py`, and Option B rules in `backend/app/models/appointment.py`.
 */

import type { SortOrder } from "./leads";

export const APPOINTMENT_STATUSES = [
  "pending",
  "confirmed",
  "rescheduled",
  "cancelled",
  "completed",
] as const;

export type AppointmentStatus = (typeof APPOINTMENT_STATUSES)[number];

export const CREATE_APPOINTMENT_STATUSES = ["confirmed", "pending"] as const;

export type CreateAppointmentStatus = (typeof CREATE_APPOINTMENT_STATUSES)[number];

export const ACTIVE_APPOINTMENT_STATUSES = [
  "pending",
  "confirmed",
  "rescheduled",
] as const;

export const TERMINAL_APPOINTMENT_STATUSES = [
  "cancelled",
  "completed",
] as const;

export const APPOINTMENT_SORT_FIELDS = ["scheduled_at", "created_at"] as const;

export type AppointmentSortField = (typeof APPOINTMENT_SORT_FIELDS)[number];

export const WEEKDAY_KEYS = [
  "monday",
  "tuesday",
  "wednesday",
  "thursday",
  "friday",
  "saturday",
  "sunday",
] as const;

export type WeekdayKey = (typeof WEEKDAY_KEYS)[number];

/**
 * Approved Option B appointment lifecycle transition matrix.
 * Backend remains authoritative; UI uses this to prevent invalid action affordances.
 */
export const PERMITTED_APPOINTMENT_TRANSITIONS: Record<
  AppointmentStatus,
  readonly AppointmentStatus[]
> = {
  pending: ["confirmed", "cancelled"],
  confirmed: ["rescheduled", "cancelled", "completed"],
  rescheduled: ["cancelled", "completed"],
  cancelled: [],
  completed: [],
};

export function isAppointmentStatus(value: unknown): value is AppointmentStatus {
  return (
    typeof value === "string" &&
    (APPOINTMENT_STATUSES as readonly string[]).includes(value)
  );
}

export function isAppointmentSortField(
  value: unknown
): value is AppointmentSortField {
  return (
    typeof value === "string" &&
    (APPOINTMENT_SORT_FIELDS as readonly string[]).includes(value)
  );
}

export function isActiveBlockingStatus(status: AppointmentStatus): boolean {
  return (ACTIVE_APPOINTMENT_STATUSES as readonly string[]).includes(status);
}

export function isTerminalAppointmentStatus(status: AppointmentStatus): boolean {
  return (TERMINAL_APPOINTMENT_STATUSES as readonly string[]).includes(status);
}

export function getPermittedTargetStatuses(
  currentStatus: AppointmentStatus
): readonly AppointmentStatus[] {
  return PERMITTED_APPOINTMENT_TRANSITIONS[currentStatus] ?? [];
}

export function canTransitionAppointmentStatus(
  currentStatus: AppointmentStatus,
  targetStatus: AppointmentStatus
): boolean {
  return getPermittedTargetStatuses(currentStatus).includes(targetStatus);
}

export function canRescheduleAppointment(status: AppointmentStatus): boolean {
  return canTransitionAppointmentStatus(status, "rescheduled");
}

export function canCancelAppointment(status: AppointmentStatus): boolean {
  return canTransitionAppointmentStatus(status, "cancelled");
}

export function canCompleteAppointment(status: AppointmentStatus): boolean {
  return canTransitionAppointmentStatus(status, "completed");
}

export function canConfirmAppointment(status: AppointmentStatus): boolean {
  return canTransitionAppointmentStatus(status, "confirmed");
}

/**
 * Appointment representation returned by `/api/v1/appointments*` endpoints.
 * Matches backend `AppointmentResponse`.
 */
export interface Appointment {
  id: string;
  business_id: string;
  conversation_id: string | null;
  customer_name: string;
  customer_phone: string | null;
  customer_email: string | null;
  scheduled_at: string;
  duration_minutes: number;
  service: string | null;
  google_event_id: string | null;
  status: AppointmentStatus;
  created_at: string;
  updated_at: string;
}

/**
 * Strict payload for `POST /api/v1/appointments`.
 */
export interface AppointmentCreatePayload {
  customer_name: string;
  customer_phone?: string | null;
  customer_email?: string | null;
  scheduled_at: string;
  duration_minutes?: number | null;
  service?: string | null;
  status?: CreateAppointmentStatus;
}

/**
 * Strict payload for `PATCH /api/v1/appointments/{appointment_id}`.
 */
export interface AppointmentUpdatePayload {
  customer_name?: string;
  customer_phone?: string | null;
  customer_email?: string | null;
  scheduled_at?: string;
  duration_minutes?: number;
  service?: string | null;
  status?: AppointmentStatus;
}

/**
 * Query filters for `GET /api/v1/appointments`.
 */
export interface AppointmentFilters {
  status?: AppointmentStatus | null;
  date_from?: string | null;
  date_to?: string | null;
  sort?: AppointmentSortField;
  order?: SortOrder;
  limit?: number;
  offset?: number;
}

/**
 * Paginated response returned by `GET /api/v1/appointments`.
 */
export interface AppointmentListResponse {
  items: Appointment[];
  total: number;
  limit: number;
  offset: number;
}

/**
 * Single available booking slot in business local timezone.
 */
export interface AvailabilitySlot {
  start_at: string;
  end_at: string;
}

/**
 * Response returned by `GET /api/v1/appointments/availability`.
 */
export interface AppointmentAvailabilityResponse {
  date: string;
  timezone: string;
  duration_minutes: number;
  is_open: boolean;
  slots: AvailabilitySlot[];
}

export interface OperatingHoursInterval {
  open: string;
  close: string;
}

export interface WeekdaySchedule {
  is_open: boolean;
  intervals: OperatingHoursInterval[];
}

export type OperatingHours = Record<WeekdayKey, WeekdaySchedule>;

/**
 * Response returned by `GET` / `PATCH /api/v1/businesses/current/booking-settings`.
 */
export interface BusinessBookingSettings {
  business_id: string;
  timezone: string;
  operating_hours: OperatingHours;
  default_appointment_duration_minutes: number;
  updated_at: string;
}

/**
 * Strict payload for `PATCH /api/v1/businesses/current/booking-settings`.
 */
export interface BusinessBookingSettingsUpdatePayload {
  timezone?: string;
  operating_hours?: OperatingHours;
  default_appointment_duration_minutes?: number;
}
