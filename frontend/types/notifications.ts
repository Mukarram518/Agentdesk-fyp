export type NotificationEventType =
  | "hot_lead"
  | "booking_created"
  | "booking_cancelled"
  | "booking_rescheduled"
  | "integration_disconnected"
  | "knowledge_file_failed";

export type NotificationSeverity = "info" | "success" | "warning" | "error";

export interface NotificationItem {
  id: string;
  business_id: string;
  event_type: NotificationEventType;
  severity: NotificationSeverity;
  title: string;
  message: string;
  link_url: string | null;
  resource_type: string | null;
  resource_id: string | null;
  is_read: boolean;
  read_at: string | null;
  created_at: string;
}

export interface NotificationListResponse {
  items: NotificationItem[];
  total: number;
  unread_count: number;
  limit: number;
  offset: number;
}

export interface NotificationUnreadCountResponse {
  unread_count: number;
}

export interface NotificationMarkAllReadResponse {
  updated_count: number;
  unread_count: number;
}

export interface ListNotificationsParams {
  unread_only?: boolean;
  event_type?: NotificationEventType;
  limit?: number;
  offset?: number;
}

export type NotificationEventPreferencesMap = Record<NotificationEventType, boolean>;

export interface NotificationPreferences {
  business_id: string;
  in_app_enabled: boolean;
  email_enabled: boolean;
  sms_enabled: boolean;
  sms_phone_number: string | null;
  events: NotificationEventPreferencesMap;
  notification_email: string | null;
  notification_email_verified: boolean;
  suggested_login_email: string | null;
  effective_email_recipient: string | null;
  email_delivery_ready: boolean;
  google_calendar_account_email: string | null;
  sms_provider: string;
  sms_delivery_ready: boolean;
  updated_at: string;
}

export interface NotificationPreferencesUpdatePayload {
  in_app_enabled?: boolean;
  email_enabled?: boolean;
  sms_enabled?: boolean;
  sms_phone_number?: string | null;
  events?: Partial<Record<NotificationEventType, boolean>>;
}
