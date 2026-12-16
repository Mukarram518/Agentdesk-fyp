/**
 * AgentDesk Business Types.
 * Matches backend FastAPI business schemas defined in app/schemas/business.py.
 */

export type BusinessRole = "owner" | "admin" | "member";

export interface BusinessCreatePayload {
  name: string;
  slug?: string;
}

export interface BusinessResponse {
  id: string;
  name: string;
  slug: string;
  is_active: boolean;
  role?: BusinessRole | null;
  notification_email?: string | null;
  notification_email_verified?: boolean;
  timezone?: string | null;
  default_appointment_duration_minutes?: number | null;
  created_at: string;
  updated_at: string;
}

export type Business = BusinessResponse;

export interface BusinessUpdatePayload {
  name?: string;
  notification_email?: string | null;
  timezone?: string;
  default_appointment_duration_minutes?: number;
}

export interface BusinessNotificationSettings {
  business_id: string;
  notification_email: string | null;
  notification_email_verified: boolean;
  notification_email_verified_at: string | null;
  suggested_login_email: string | null;
  effective_recipient_email: string | null;
  delivery_enabled: boolean;
  verification_required: boolean;
  pending_verification: boolean;
  google_calendar_account_email: string | null;
  updated_at: string;
}

export interface BusinessNotificationEmailUpdatePayload {
  notification_email: string | null;
}

export interface BusinessNotificationVerificationSendResponse {
  sent: boolean;
  recipient_email: string;
  expires_in_minutes: number;
  message: string;
}

export interface BusinessNotificationVerifyPayload {
  token: string;
}

export interface BusinessWidgetSettings {
  business_id: string;
  public_widget_id: string;
  widget_token_version: number;
  allowed_origins: string[];
  updated_at: string;
}

export interface BusinessWidgetOriginsUpdatePayload {
  allowed_origins: string[];
}

export interface BusinessWidgetRotateResponse {
  business_id: string;
  public_widget_id: string;
  widget_token_version: number;
  updated_at: string;
}
