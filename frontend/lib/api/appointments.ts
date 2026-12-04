/**
 * AgentDesk Appointment & Booking Settings API Client.
 * Typed HTTP functions mirroring backend `/api/v1/appointments` and
 * `/api/v1/businesses/current/booking-settings` routes.
 */

import { apiClient, type ApiClient } from "./client";
import type {
  Appointment,
  AppointmentAvailabilityResponse,
  AppointmentCreatePayload,
  AppointmentFilters,
  AppointmentListResponse,
  AppointmentUpdatePayload,
  BusinessBookingSettings,
  BusinessBookingSettingsUpdatePayload,
} from "@/types/appointments";

export async function getAppointments(
  filters?: AppointmentFilters,
  options: { client?: ApiClient } = {}
): Promise<AppointmentListResponse> {
  const client = options.client || apiClient;
  return client.listAppointments(filters);
}

export async function getAppointment(
  appointmentId: string,
  options: { client?: ApiClient } = {}
): Promise<Appointment> {
  const client = options.client || apiClient;
  return client.getAppointment(appointmentId);
}

export async function getAppointmentAvailability(
  targetDate: string,
  durationMinutes?: number | null,
  options: { client?: ApiClient } = {}
): Promise<AppointmentAvailabilityResponse> {
  const client = options.client || apiClient;
  return client.getAppointmentAvailability(targetDate, durationMinutes);
}

export async function createAppointment(
  payload: AppointmentCreatePayload,
  options: { client?: ApiClient } = {}
): Promise<Appointment> {
  const client = options.client || apiClient;
  return client.createAppointment(payload);
}

export async function updateAppointment(
  appointmentId: string,
  payload: AppointmentUpdatePayload,
  options: { client?: ApiClient } = {}
): Promise<Appointment> {
  const client = options.client || apiClient;
  return client.updateAppointment(appointmentId, payload);
}

export async function cancelAppointment(
  appointmentId: string,
  options: { client?: ApiClient } = {}
): Promise<Appointment> {
  const client = options.client || apiClient;
  return client.cancelAppointment(appointmentId);
}

export async function getBookingSettings(
  options: { client?: ApiClient } = {}
): Promise<BusinessBookingSettings> {
  const client = options.client || apiClient;
  return client.getBookingSettings();
}

export async function updateBookingSettings(
  payload: BusinessBookingSettingsUpdatePayload,
  options: { client?: ApiClient } = {}
): Promise<BusinessBookingSettings> {
  const client = options.client || apiClient;
  return client.updateBookingSettings(payload);
}
