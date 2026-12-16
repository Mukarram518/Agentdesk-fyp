/**
 * AgentDesk Typed API Client.
 * Centralized HTTP layer between Next.js frontend and FastAPI backend.
 */

import type { HealthResponse, RequestOptions } from "@/types/api";
import type {
  AuthUser,
  RegisterPayload,
  LoginPayload,
  AuthResponse,
  LogoutResponse,
  GoogleAuthUrlResponse,
  VerifyEmailPayload,
  VerifyEmailResponse,
  ResendVerificationPayload,
  ResendVerificationResponse,
  ForgotPasswordPayload,
  ForgotPasswordResponse,
  ValidateResetTokenPayload,
  ValidateResetTokenResponse,
  ResetPasswordPayload,
  ResetPasswordResponse,
} from "@/types/auth";
import type {
  BusinessCreatePayload,
  BusinessNotificationEmailUpdatePayload,
  BusinessNotificationSettings,
  BusinessNotificationVerificationSendResponse,
  BusinessNotificationVerifyPayload,
  BusinessResponse,
  BusinessUpdatePayload,
  BusinessWidgetOriginsUpdatePayload,
  BusinessWidgetRotateResponse,
  BusinessWidgetSettings,
} from "@/types/business";
import type {
  AgentConfigResponse,
  AgentConfigUpdate,
} from "@/types/agents";
import type {
  FAQCreatePayload,
  FAQUpdatePayload,
  FAQResponse,
  ListFaqsParams,
  KnowledgeSearchRequest,
  KnowledgeSearchResponse,
  KnowledgeFileResponse,
  KnowledgeFileListResponse,
  ListFilesParams,
} from "@/types/knowledge";
import type {
  Lead,
  LeadFilters,
  LeadListResponse,
  LeadStatusUpdate,
  LeadExportParameters,
  LeadExportResult,
} from "@/types/leads";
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
import type {
  GoogleCalendarConnectResponse,
  GoogleCalendarDisconnectResponse,
  GoogleCalendarListResponse,
  GoogleCalendarSelectPayload,
  GoogleCalendarSelectResponse,
  GoogleCalendarStatus,
} from "@/types/google-calendar";
import type {
  WhatsAppConnectPayload,
  WhatsAppConnectResponse,
  WhatsAppDisconnectResponse,
  WhatsAppIntegrationStatus,
} from "@/types/whatsapp";
import type {
  VoiceSessionCreateRequest,
  VoiceSessionCreateResponse,
} from "@/types/voice";
import type {
  ConversationDetail,
  ConversationFilters,
  ConversationListResponse,
  ConversationMessagesResponse,
} from "@/types/conversations";
import type { DashboardSummaryResponse } from "@/types/dashboard";
import type {
  AnalyticsDateRangeParams,
  AnalyticsIntentsResponse,
  AnalyticsSummaryResponse,
  AnalyticsTimeseriesResponse,
} from "@/types/analytics";
import type {
  ListNotificationsParams,
  NotificationItem,
  NotificationListResponse,
  NotificationMarkAllReadResponse,
  NotificationPreferences,
  NotificationPreferencesUpdatePayload,
  NotificationUnreadCountResponse,
} from "@/types/notifications";
import type { GlobalSearchParams, GlobalSearchResponse } from "@/types/search";
import {
  ApiHttpError,
  ApiNetworkError,
  ApiParseError,
  ApiTimeoutError,
} from "./errors";

export * from "./errors";
export type { HealthResponse } from "@/types/api";
export type {
  AuthUser,
  RegisterPayload,
  LoginPayload,
  AuthResponse,
  LogoutResponse,
  GoogleAuthUrlResponse,
  VerifyEmailPayload,
  VerifyEmailResponse,
  ResendVerificationPayload,
  ResendVerificationResponse,
  ForgotPasswordPayload,
  ForgotPasswordResponse,
  ValidateResetTokenPayload,
  ValidateResetTokenResponse,
  ResetPasswordPayload,
  ResetPasswordResponse,
} from "@/types/auth";
export type {
  BusinessCreatePayload,
  BusinessResponse,
  Business,
  BusinessWidgetOriginsUpdatePayload,
  BusinessWidgetRotateResponse,
  BusinessWidgetSettings,
} from "@/types/business";
export type {
  AgentConfigResponse,
  AgentConfigUpdate,
} from "@/types/agents";
export type {
  FAQCreatePayload,
  FAQUpdatePayload,
  FAQResponse,
  ListFaqsParams,
  KnowledgeSearchRequest,
  KnowledgeSearchResponse,
  KnowledgeFileResponse,
  KnowledgeFileListResponse,
  ListFilesParams,
} from "@/types/knowledge";
export type {
  Lead,
  LeadStatus,
  LeadScore,
  LeadSortField,
  SortOrder,
  LeadFilters,
  LeadListResponse,
  LeadStatusUpdate,
  LeadExportParameters,
  LeadExportResult,
} from "@/types/leads";
export type {
  Appointment,
  AppointmentStatus,
  CreateAppointmentStatus,
  AppointmentSortField,
  AppointmentCreatePayload,
  AppointmentUpdatePayload,
  AppointmentFilters,
  AppointmentListResponse,
  AvailabilitySlot,
  AppointmentAvailabilityResponse,
  WeekdayKey,
  OperatingHoursInterval,
  WeekdaySchedule,
  OperatingHours,
  BusinessBookingSettings,
  BusinessBookingSettingsUpdatePayload,
} from "@/types/appointments";
export type {
  GoogleCalendarConnectResponse,
  GoogleCalendarStatus,
  GoogleCalendarItem,
  GoogleCalendarListResponse,
  GoogleCalendarSelectPayload,
  GoogleCalendarSelectResponse,
  GoogleCalendarDisconnectResponse,
} from "@/types/google-calendar";
export type {
  WhatsAppConnectPayload,
  WhatsAppConnectResponse,
  WhatsAppDisconnectResponse,
  WhatsAppIntegrationStatus,
} from "@/types/whatsapp";
export type {
  ConversationChannel,
  ConversationDetail,
  ConversationFilters,
  ConversationLanguage,
  ConversationListResponse,
  ConversationMessage,
  ConversationMessagesResponse,
  ConversationStatus,
  ConversationSummary,
} from "@/types/conversations";
export type {
  DashboardAgentSummary,
  DashboardAppointmentItem,
  DashboardCalendarStatus,
  DashboardChannelsStatus,
  DashboardConversationItem,
  DashboardKnowledgeStatus,
  DashboardLeadItem,
  DashboardOverviewCounts,
  DashboardSetupReadiness,
  DashboardSummaryResponse,
  DashboardVoiceStatus,
  DashboardWebChatStatus,
  DashboardWhatsAppStatus,
} from "@/types/dashboard";
export type {
  AnalyticsBundle,
  AnalyticsChannelBreakdownItem,
  AnalyticsDatePreset,
  AnalyticsDateRangeParams,
  AnalyticsIntentItem,
  AnalyticsIntentsResponse,
  AnalyticsIntentType,
  AnalyticsSnapshotCoverage,
  AnalyticsSummaryResponse,
  AnalyticsTimeseriesPoint,
  AnalyticsTimeseriesResponse,
  AnalyticsTotals,
} from "@/types/analytics";

export const DEFAULT_CSV_EXPORT_FILENAME = "leads.csv";

/**
 * Parses a safe download filename from a Content-Disposition header.
 * Falls back to `leads.csv` when missing or unsafe.
 */
export function parseContentDispositionFilename(
  headerValue: string | null | undefined,
  fallback = DEFAULT_CSV_EXPORT_FILENAME
): string {
  if (!headerValue || typeof headerValue !== "string") {
    return fallback;
  }

  let rawFilename: string | null = null;

  // Prefer RFC 5987 filename*=UTF-8''... if present
  const extMatch = headerValue.match(/filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;\r\n]+)/i);
  if (extMatch && extMatch[1]) {
    const candidate = extMatch[1].trim().replace(/^["']|["']$/g, "");
    try {
      rawFilename = decodeURIComponent(candidate);
    } catch {
      rawFilename = candidate;
    }
  }

  if (!rawFilename) {
    const plainMatch = headerValue.match(/filename\s*=\s*"([^"\r\n]+)"|filename\s*=\s*([^;\r\n]+)/i);
    rawFilename = (plainMatch?.[1] || plainMatch?.[2] || "").trim();
  }

  if (!rawFilename) {
    return fallback;
  }

  // Strip directory traversal and control characters while keeping valid filename
  const basename = rawFilename
    .replace(/[\x00-\x1f\x7f"']/g, "")
    .replace(/.*[\\/]/, "")
    .trim();

  if (!basename || basename === "." || basename === "..") {
    return fallback;
  }

  return basename;
}

/**
 * Extracts only supported Lead export filter and sort fields, removing pagination.
 */
export function buildLeadExportQueryParams(
  filters?: LeadExportParameters | LeadFilters
): Record<string, string | undefined> | undefined {
  if (!filters) {
    return undefined;
  }
  return {
    status: filters.status ?? undefined,
    score: filters.score ?? undefined,
    date_from: filters.date_from ?? undefined,
    date_to: filters.date_to ?? undefined,
    sort: filters.sort ?? undefined,
    order: filters.order ?? undefined,
  };
}

export const DEFAULT_BASE_URL = "http://localhost:8000";
const DEFAULT_TIMEOUT_MS = 15000;

/**
 * Resolves the default backend base URL for API requests.
 * In a browser environment, aligns the API host with the current frontend hostname
 * (e.g. http://localhost:8000 when accessed via localhost:3000) so that session cookies
 * are treated as same-site and not blocked by browser SameSite=Lax rules.
 */
export function resolveDefaultBaseUrl(): string {
  if (typeof window !== "undefined" && window.location?.hostname) {
    const protocol = window.location.protocol || "http:";
    return `${protocol}//${window.location.hostname}:8000`;
  }
  return DEFAULT_BASE_URL;
}

export class ApiClient {
  readonly baseUrl: string;
  private readonly defaultTimeoutMs: number;

  constructor(baseUrl?: string, defaultTimeoutMs: number = DEFAULT_TIMEOUT_MS) {
    const rawUrl =
      baseUrl ||
      (process.env.NEXT_PUBLIC_API_URL && process.env.NEXT_PUBLIC_API_URL.trim()) ||
      resolveDefaultBaseUrl();
    // Normalize by stripping trailing slash
    this.baseUrl = rawUrl.replace(/\/+$/, "");
    this.defaultTimeoutMs = defaultTimeoutMs;
  }

  /**
   * Executes a fetch request with URL params, credentials, timeout, and HTTP error mapping.
   */
  private async executeFetch(path: string, options: RequestOptions = {}): Promise<Response> {
    const {
      method = "GET",
      params,
      headers: customHeaders,
      body,
      timeoutMs = this.defaultTimeoutMs,
      credentials = "include",
      ...fetchInit
    } = options;

    // Build URL with query parameters
    const cleanPath = path.startsWith("/") ? path : `/${path}`;
    const url = new URL(`${this.baseUrl}${cleanPath}`);

    if (params) {
      Object.entries(params).forEach(([key, value]) => {
        if (value !== undefined && value !== null) {
          url.searchParams.set(key, String(value));
        }
      });
    }

    // Setup headers
    const headers = new Headers(customHeaders);
    if (!headers.has("Accept")) {
      headers.set("Accept", "application/json");
    }

    const upperMethod = method.toUpperCase();
    if (
      credentials === "include" &&
      (upperMethod === "POST" ||
        upperMethod === "PUT" ||
        upperMethod === "PATCH" ||
        upperMethod === "DELETE") &&
      !headers.has("X-Requested-With")
    ) {
      headers.set("X-Requested-With", "XMLHttpRequest");
    }

    let serializedBody: BodyInit | undefined;
    if (body !== undefined && body !== null) {
      if (typeof body === "string" || body instanceof FormData || body instanceof Blob) {
        serializedBody = body as BodyInit;
      } else {
        headers.set("Content-Type", "application/json");
        serializedBody = JSON.stringify(body);
      }
    }

    // Setup timeout controller
    const controller = new AbortController();
    let timeoutId: ReturnType<typeof setTimeout> | undefined;

    if (timeoutMs > 0) {
      timeoutId = setTimeout(() => {
        controller.abort();
      }, timeoutMs);
    }

    let response: Response;
    try {
      response = await fetch(url.toString(), {
        ...fetchInit,
        method,
        headers,
        body: serializedBody,
        signal: controller.signal,
        credentials,
      });
    } catch (err: unknown) {
      if (err instanceof Error && err.name === "AbortError") {
        throw new ApiTimeoutError(timeoutMs);
      }
      throw new ApiNetworkError(
        "Unable to reach the AgentDesk backend server. Please verify network connectivity.",
        err
      );
    } finally {
      if (timeoutId) {
        clearTimeout(timeoutId);
      }
    }

    // Handle non-2xx HTTP responses
    if (!response.ok) {
      let errorData: unknown;
      try {
        errorData = await response.json();
      } catch {
        try {
          errorData = await response.text();
        } catch {
          errorData = undefined;
        }
      }
      throw new ApiHttpError(response.status, response.statusText, errorData);
    }

    return response;
  }

  /**
   * Executes a typed JSON HTTP request against the backend.
   */
  async request<T>(path: string, options: RequestOptions = {}): Promise<T> {
    const response = await this.executeFetch(path, options);

    // Return empty result for 204 No Content
    if (response.status === 204) {
      return {} as T;
    }

    // Parse JSON response
    try {
      return (await response.json()) as T;
    } catch (err: unknown) {
      throw new ApiParseError(
        "Response could not be parsed as valid JSON.",
        err instanceof Error ? err.message : String(err)
      );
    }
  }

  /**
   * Executes a binary/Blob GET request while preserving shared error, auth, and timeout handling.
   */
  async getBlob(
    path: string,
    options: Omit<RequestOptions, "method" | "body"> = {}
  ): Promise<{ blob: Blob; headers: Headers; status: number }> {
    const response = await this.executeFetch(path, {
      ...options,
      method: "GET",
      headers: {
        Accept: "text/csv, application/json",
        ...(options.headers || {}),
      },
    });
    const blob = await response.blob();
    return {
      blob,
      headers: response.headers,
      status: response.status,
    };
  }

  // Convenience HTTP methods
  get<T>(path: string, options?: Omit<RequestOptions, "method" | "body">): Promise<T> {
    return this.request<T>(path, { ...options, method: "GET" });
  }

  post<T>(path: string, body?: unknown, options?: Omit<RequestOptions, "method" | "body">): Promise<T> {
    return this.request<T>(path, { ...options, method: "POST", body });
  }

  put<T>(path: string, body?: unknown, options?: Omit<RequestOptions, "method" | "body">): Promise<T> {
    return this.request<T>(path, { ...options, method: "PUT", body });
  }

  patch<T>(path: string, body?: unknown, options?: Omit<RequestOptions, "method" | "body">): Promise<T> {
    return this.request<T>(path, { ...options, method: "PATCH", body });
  }

  delete<T>(path: string, options?: Omit<RequestOptions, "method" | "body">): Promise<T> {
    return this.request<T>(path, { ...options, method: "DELETE" });
  }

  // Domain-level helper methods for Foundation Health
  async getHealth(options: { full?: boolean } = { full: true }): Promise<HealthResponse> {
    return this.get<HealthResponse>("/health", {
      params: { full: options.full ?? true },
      cache: "no-store",
    });
  }

  async getV1Health(options: { full?: boolean } = { full: true }): Promise<HealthResponse> {
    return this.get<HealthResponse>("/api/v1/health", {
      params: { full: options.full ?? true },
      cache: "no-store",
    });
  }

  async checkOperationalStatus(): Promise<boolean> {
    try {
      const res = await this.get<{ status: string }>("/health", {
        params: { full: false },
        cache: "no-store",
        timeoutMs: 5000,
      });
      return res.status === "healthy";
    } catch {
      return false;
    }
  }

  // Authentication API methods
  async register(payload: RegisterPayload): Promise<AuthResponse> {
    return this.post<AuthResponse>("/api/v1/auth/register", payload);
  }

  async login(payload: LoginPayload): Promise<AuthResponse> {
    return this.post<AuthResponse>("/api/v1/auth/login", payload);
  }

  async verifyEmail(payload: VerifyEmailPayload): Promise<VerifyEmailResponse> {
    return this.post<VerifyEmailResponse>("/api/v1/auth/verify-email", payload);
  }

  async resendVerification(
    payload?: ResendVerificationPayload
  ): Promise<ResendVerificationResponse> {
    return this.post<ResendVerificationResponse>(
      "/api/v1/auth/resend-verification",
      payload ?? {}
    );
  }

  async forgotPassword(payload: ForgotPasswordPayload): Promise<ForgotPasswordResponse> {
    return this.post<ForgotPasswordResponse>("/api/v1/auth/forgot-password", payload);
  }

  async validateResetToken(
    payload: ValidateResetTokenPayload
  ): Promise<ValidateResetTokenResponse> {
    return this.post<ValidateResetTokenResponse>(
      "/api/v1/auth/reset-password/validate",
      payload
    );
  }

  async resetPassword(payload: ResetPasswordPayload): Promise<ResetPasswordResponse> {
    return this.post<ResetPasswordResponse>("/api/v1/auth/reset-password", payload);
  }

  async logout(): Promise<LogoutResponse> {
    return this.post<LogoutResponse>("/api/v1/auth/logout");
  }

  async getCurrentUser(): Promise<AuthUser> {
    return this.get<AuthUser>("/api/v1/auth/me", { cache: "no-store" });
  }

  async getGoogleAuthUrl(): Promise<string> {
    const res = await this.get<GoogleAuthUrlResponse>("/api/v1/auth/google", {
      params: { redirect: false },
    });
    return res.authorization_url;
  }

  // Business API methods
  async createBusiness(payload: BusinessCreatePayload): Promise<BusinessResponse> {
    return this.post<BusinessResponse>("/api/v1/businesses", payload);
  }

  async listBusinesses(): Promise<BusinessResponse[]> {
    return this.get<BusinessResponse[]>("/api/v1/businesses", { cache: "no-store" });
  }

  async getCurrentBusiness(): Promise<BusinessResponse> {
    return this.get<BusinessResponse>("/api/v1/businesses/current", { cache: "no-store" });
  }

  async updateCurrentBusiness(payload: BusinessUpdatePayload): Promise<BusinessResponse> {
    return this.patch<BusinessResponse>("/api/v1/businesses/current", payload);
  }

  async getNotificationSettings(): Promise<BusinessNotificationSettings> {
    return this.get<BusinessNotificationSettings>(
      "/api/v1/businesses/current/notification-settings",
      { cache: "no-store" }
    );
  }

  async updateNotificationSettings(
    payload: BusinessNotificationEmailUpdatePayload
  ): Promise<BusinessNotificationSettings> {
    return this.patch<BusinessNotificationSettings>(
      "/api/v1/businesses/current/notification-settings",
      payload
    );
  }

  async sendNotificationEmailVerification(): Promise<BusinessNotificationVerificationSendResponse> {
    return this.post<BusinessNotificationVerificationSendResponse>(
      "/api/v1/businesses/current/notification-email/send-verification"
    );
  }

  async verifyNotificationEmail(
    payload: BusinessNotificationVerifyPayload
  ): Promise<BusinessNotificationSettings> {
    return this.post<BusinessNotificationSettings>(
      "/api/v1/businesses/current/notification-email/verify",
      payload
    );
  }

  async getBusinessById(businessId: string): Promise<BusinessResponse> {
    return this.get<BusinessResponse>(`/api/v1/businesses/${businessId}`, { cache: "no-store" });
  }

  async getWidgetSettings(): Promise<BusinessWidgetSettings> {
    return this.get<BusinessWidgetSettings>("/api/v1/businesses/current/widget", {
      cache: "no-store",
    });
  }

  async updateWidgetOrigins(
    payload: BusinessWidgetOriginsUpdatePayload
  ): Promise<BusinessWidgetSettings> {
    return this.put<BusinessWidgetSettings>("/api/v1/businesses/current/widget", payload);
  }

  async rotateWidgetId(): Promise<BusinessWidgetRotateResponse> {
    return this.post<BusinessWidgetRotateResponse>(
      "/api/v1/businesses/current/widget/rotate"
    );
  }

  // Agent Configuration API methods
  async getAgentConfig(): Promise<AgentConfigResponse> {
    return this.get<AgentConfigResponse>("/api/v1/agents/config", { cache: "no-store" });
  }

  async updateAgentConfig(payload: AgentConfigUpdate): Promise<AgentConfigResponse> {
    return this.put<AgentConfigResponse>("/api/v1/agents/config", payload);
  }

  async patchAgentConfig(payload: AgentConfigUpdate): Promise<AgentConfigResponse> {
    return this.patch<AgentConfigResponse>("/api/v1/agents/config", payload);
  }

  // Knowledge Base API methods (Phase 5C)
  async listFaqs(params?: ListFaqsParams): Promise<FAQResponse[]> {
    return this.get<FAQResponse[]>("/api/v1/knowledge", {
      params: params as Record<string, string | number | boolean | undefined>,
      cache: "no-store",
    });
  }

  async createFaq(payload: FAQCreatePayload): Promise<FAQResponse> {
    return this.post<FAQResponse>("/api/v1/knowledge", payload);
  }

  async getFaq(knowledgeId: string): Promise<FAQResponse> {
    return this.get<FAQResponse>(`/api/v1/knowledge/${knowledgeId}`, { cache: "no-store" });
  }

  async updateFaq(knowledgeId: string, payload: FAQUpdatePayload): Promise<FAQResponse> {
    return this.patch<FAQResponse>(`/api/v1/knowledge/${knowledgeId}`, payload);
  }

  async deleteFaq(knowledgeId: string): Promise<void> {
    return this.delete<void>(`/api/v1/knowledge/${knowledgeId}`);
  }

  async searchKnowledge(payload: KnowledgeSearchRequest): Promise<KnowledgeSearchResponse> {
    return this.post<KnowledgeSearchResponse>("/api/v1/knowledge/search", payload);
  }

  async uploadKnowledgeFile(file: File | Blob, filename?: string): Promise<KnowledgeFileResponse> {
    const formData = new FormData();
    if (filename) {
      formData.append("file", file, filename);
    } else {
      formData.append("file", file);
    }
    return this.post<KnowledgeFileResponse>("/api/v1/knowledge/files", formData);
  }

  async listKnowledgeFiles(params?: ListFilesParams): Promise<KnowledgeFileListResponse> {
    return this.get<KnowledgeFileListResponse>("/api/v1/knowledge/files", {
      params: params as Record<string, string | number | boolean | undefined>,
      cache: "no-store",
    });
  }

  async getKnowledgeFileStatus(fileId: string): Promise<KnowledgeFileResponse> {
    return this.get<KnowledgeFileResponse>(`/api/v1/knowledge/files/${fileId}`, { cache: "no-store" });
  }

  async deleteKnowledgeFile(fileId: string): Promise<void> {
    return this.delete<void>(`/api/v1/knowledge/files/${fileId}`);
  }

  // Lead Inbox & CSV Export API methods (Phase 8.5)
  async listLeads(filters?: LeadFilters): Promise<LeadListResponse> {
    const queryParams = filters
      ? {
          status: filters.status ?? undefined,
          score: filters.score ?? undefined,
          date_from: filters.date_from ?? undefined,
          date_to: filters.date_to ?? undefined,
          sort: filters.sort ?? undefined,
          order: filters.order ?? undefined,
          limit: filters.limit ?? undefined,
          offset: filters.offset ?? undefined,
        }
      : undefined;
    return this.get<LeadListResponse>("/api/v1/leads", {
      params: queryParams,
      cache: "no-store",
    });
  }

  async getLead(leadId: string): Promise<Lead> {
    const cleanId = leadId.trim();
    if (!cleanId) {
      throw new Error("A valid leadId is required.");
    }
    return this.get<Lead>(`/api/v1/leads/${encodeURIComponent(cleanId)}`, {
      cache: "no-store",
    });
  }

  async updateLeadStatus(leadId: string, payload: LeadStatusUpdate): Promise<Lead> {
    const cleanId = leadId.trim();
    if (!cleanId) {
      throw new Error("A valid leadId is required.");
    }
    return this.patch<Lead>(
      `/api/v1/leads/${encodeURIComponent(cleanId)}`,
      { status: payload.status }
    );
  }

  async exportLeads(
    filters?: LeadExportParameters | LeadFilters
  ): Promise<LeadExportResult> {
    const { blob, headers } = await this.getBlob("/api/v1/leads/export", {
      params: buildLeadExportQueryParams(filters),
      cache: "no-store",
    });
    const filename = parseContentDispositionFilename(
      headers.get("content-disposition"),
      DEFAULT_CSV_EXPORT_FILENAME
    );
    const contentType = headers.get("content-type") || "text/csv; charset=utf-8";
    return {
      blob,
      filename,
      contentType,
    };
  }

  // Appointment Booking & Booking Settings API methods (Phase 9)
  async listAppointments(
    filters?: AppointmentFilters
  ): Promise<AppointmentListResponse> {
    const queryParams = filters
      ? {
          status: filters.status ?? undefined,
          date_from: filters.date_from ?? undefined,
          date_to: filters.date_to ?? undefined,
          sort: filters.sort ?? undefined,
          order: filters.order ?? undefined,
          limit: filters.limit ?? undefined,
          offset: filters.offset ?? undefined,
        }
      : undefined;
    return this.get<AppointmentListResponse>("/api/v1/appointments", {
      params: queryParams,
      cache: "no-store",
    });
  }

  async getAppointment(appointmentId: string): Promise<Appointment> {
    const cleanId = appointmentId.trim();
    if (!cleanId) {
      throw new Error("A valid appointmentId is required.");
    }
    return this.get<Appointment>(
      `/api/v1/appointments/${encodeURIComponent(cleanId)}`,
      { cache: "no-store" }
    );
  }

  async getAppointmentAvailability(
    targetDate: string,
    durationMinutes?: number | null
  ): Promise<AppointmentAvailabilityResponse> {
    const cleanDate = targetDate.trim();
    if (!cleanDate) {
      throw new Error("A valid date (YYYY-MM-DD) is required.");
    }
    const queryParams: Record<string, string | number | undefined> = {
      date: cleanDate,
    };
    if (
      typeof durationMinutes === "number" &&
      Number.isInteger(durationMinutes) &&
      durationMinutes > 0
    ) {
      queryParams.duration_minutes = durationMinutes;
    }
    return this.get<AppointmentAvailabilityResponse>(
      "/api/v1/appointments/availability",
      {
        params: queryParams,
        cache: "no-store",
      }
    );
  }

  async createAppointment(
    payload: AppointmentCreatePayload
  ): Promise<Appointment> {
    return this.post<Appointment>("/api/v1/appointments", payload);
  }

  async updateAppointment(
    appointmentId: string,
    payload: AppointmentUpdatePayload
  ): Promise<Appointment> {
    const cleanId = appointmentId.trim();
    if (!cleanId) {
      throw new Error("A valid appointmentId is required.");
    }
    return this.patch<Appointment>(
      `/api/v1/appointments/${encodeURIComponent(cleanId)}`,
      payload
    );
  }

  async cancelAppointment(appointmentId: string): Promise<Appointment> {
    const cleanId = appointmentId.trim();
    if (!cleanId) {
      throw new Error("A valid appointmentId is required.");
    }
    return this.post<Appointment>(
      `/api/v1/appointments/${encodeURIComponent(cleanId)}/cancel`,
      {}
    );
  }

  async getBookingSettings(): Promise<BusinessBookingSettings> {
    return this.get<BusinessBookingSettings>(
      "/api/v1/businesses/current/booking-settings",
      { cache: "no-store" }
    );
  }

  async updateBookingSettings(
    payload: BusinessBookingSettingsUpdatePayload
  ): Promise<BusinessBookingSettings> {
    return this.patch<BusinessBookingSettings>(
      "/api/v1/businesses/current/booking-settings",
      payload
    );
  }

  // --- Google Calendar Integration (Phase 10) ---

  async getGoogleCalendarConnectUrl(options?: {
    callbackMode?: "json" | "redirect";
  }): Promise<GoogleCalendarConnectResponse> {
    const params =
      options?.callbackMode !== undefined
        ? { callback_mode: options.callbackMode }
        : undefined;
    return this.get<GoogleCalendarConnectResponse>(
      "/api/v1/integrations/google-calendar/connect",
      {
        params,
        cache: "no-store",
      }
    );
  }

  async getGoogleCalendarStatus(): Promise<GoogleCalendarStatus> {
    return this.get<GoogleCalendarStatus>(
      "/api/v1/integrations/google-calendar/status",
      { cache: "no-store" }
    );
  }

  async listGoogleCalendars(): Promise<GoogleCalendarListResponse> {
    return this.get<GoogleCalendarListResponse>(
      "/api/v1/integrations/google-calendar/calendars",
      { cache: "no-store" }
    );
  }

  async selectGoogleCalendar(
    payload: GoogleCalendarSelectPayload
  ): Promise<GoogleCalendarSelectResponse> {
    return this.post<GoogleCalendarSelectResponse>(
      "/api/v1/integrations/google-calendar/select",
      { calendar_id: payload.calendar_id.trim() }
    );
  }

  async disconnectGoogleCalendar(): Promise<GoogleCalendarDisconnectResponse> {
    return this.post<GoogleCalendarDisconnectResponse>(
      "/api/v1/integrations/google-calendar/disconnect",
      {}
    );
  }

  // =====================================================================
  // WhatsApp Cloud API Integration Endpoints (Phase 11 Stage 6-7)
  // =====================================================================

  async getWhatsAppStatus(): Promise<WhatsAppIntegrationStatus> {
    return this.get<WhatsAppIntegrationStatus>(
      "/api/v1/integrations/whatsapp/status",
      { cache: "no-store" }
    );
  }

  async connectWhatsApp(
    payload: WhatsAppConnectPayload
  ): Promise<WhatsAppConnectResponse> {
    return this.post<WhatsAppConnectResponse>(
      "/api/v1/integrations/whatsapp/connect",
      {
        phone_number_id: payload.phone_number_id.trim(),
        waba_id: payload.waba_id?.trim() || null,
        display_phone_number: payload.display_phone_number?.trim() || null,
        access_token: payload.access_token.trim(),
      }
    );
  }

  async disconnectWhatsApp(): Promise<WhatsAppDisconnectResponse> {
    return this.post<WhatsAppDisconnectResponse>(
      "/api/v1/integrations/whatsapp/disconnect",
      {}
    );
  }

  // =====================================================================
  // Voice Simulator Session Endpoints (Phase 12 Stage 4)
  // =====================================================================

  async createVoiceSession(
    payload?: VoiceSessionCreateRequest
  ): Promise<VoiceSessionCreateResponse> {
    return this.post<VoiceSessionCreateResponse>(
      "/api/v1/voice/session",
      payload?.language ? { language: payload.language } : {}
    );
  }

  // =====================================================================
  // Conversation History Endpoints (Phase 13)
  // =====================================================================

  async listConversations(
    filters?: ConversationFilters
  ): Promise<ConversationListResponse> {
    const queryParams = filters
      ? {
          channel: filters.channel ?? undefined,
          language: filters.language ?? undefined,
          status: filters.status ?? undefined,
          q: filters.q ?? undefined,
          date_from: filters.date_from ?? undefined,
          date_to: filters.date_to ?? undefined,
          sort: filters.sort ?? undefined,
          order: filters.order ?? undefined,
          limit: filters.limit ?? undefined,
          offset: filters.offset ?? undefined,
        }
      : undefined;
    return this.get<ConversationListResponse>("/api/v1/conversations", {
      params: queryParams,
      cache: "no-store",
    });
  }

  async getConversation(conversationId: string): Promise<ConversationDetail> {
    const cleanId = conversationId.trim();
    if (!cleanId) {
      throw new Error("A valid conversationId is required.");
    }
    return this.get<ConversationDetail>(
      `/api/v1/conversations/${encodeURIComponent(cleanId)}`,
      { cache: "no-store" }
    );
  }

  async getConversationMessages(
    conversationId: string,
    params?: { limit?: number; offset?: number }
  ): Promise<ConversationMessagesResponse> {
    const cleanId = conversationId.trim();
    if (!cleanId) {
      throw new Error("A valid conversationId is required.");
    }
    return this.get<ConversationMessagesResponse>(
      `/api/v1/conversations/${encodeURIComponent(cleanId)}/messages`,
      {
        params: params
          ? {
              limit: params.limit ?? undefined,
              offset: params.offset ?? undefined,
            }
          : undefined,
        cache: "no-store",
      }
    );
  }

  // =====================================================================
  // Owner Dashboard Summary Endpoint (Phase 14)
  // =====================================================================

  async getDashboardSummary(): Promise<DashboardSummaryResponse> {
    return this.get<DashboardSummaryResponse>("/api/v1/dashboard/summary", {
      cache: "no-store",
    });
  }

  // =====================================================================
  // Owner Analytics Endpoints (Phase 15)
  // =====================================================================

  async getAnalyticsSummary(
    params?: AnalyticsDateRangeParams
  ): Promise<AnalyticsSummaryResponse> {
    return this.get<AnalyticsSummaryResponse>("/api/v1/analytics/summary", {
      params: params
        ? {
            date_from: params.date_from ?? undefined,
            date_to: params.date_to ?? undefined,
          }
        : undefined,
      cache: "no-store",
    });
  }

  async getAnalyticsTimeseries(
    params?: AnalyticsDateRangeParams
  ): Promise<AnalyticsTimeseriesResponse> {
    return this.get<AnalyticsTimeseriesResponse>(
      "/api/v1/analytics/timeseries",
      {
        params: params
          ? {
              date_from: params.date_from ?? undefined,
              date_to: params.date_to ?? undefined,
            }
          : undefined,
        cache: "no-store",
      }
    );
  }

  async getAnalyticsIntents(
    params?: AnalyticsDateRangeParams & { limit?: number }
  ): Promise<AnalyticsIntentsResponse> {
    return this.get<AnalyticsIntentsResponse>("/api/v1/analytics/intents", {
      params: params
        ? {
            date_from: params.date_from ?? undefined,
            date_to: params.date_to ?? undefined,
            limit: params.limit ?? undefined,
          }
        : undefined,
      cache: "no-store",
    });
  }

  // =====================================================================
  // Owner Notifications & Preferences Endpoints (Phase 17 Stage 2)
  // =====================================================================

  async listNotifications(
    params?: ListNotificationsParams
  ): Promise<NotificationListResponse> {
    return this.get<NotificationListResponse>("/api/v1/notifications", {
      params: params
        ? {
            unread_only: params.unread_only ?? undefined,
            event_type: params.event_type ?? undefined,
            limit: params.limit ?? undefined,
            offset: params.offset ?? undefined,
          }
        : undefined,
      cache: "no-store",
    });
  }

  async getUnreadNotificationCount(): Promise<NotificationUnreadCountResponse> {
    return this.get<NotificationUnreadCountResponse>(
      "/api/v1/notifications/unread-count",
      { cache: "no-store" }
    );
  }

  async markNotificationRead(notificationId: string): Promise<NotificationItem> {
    return this.post<NotificationItem>(
      `/api/v1/notifications/${notificationId}/read`
    );
  }

  async markAllNotificationsRead(): Promise<NotificationMarkAllReadResponse> {
    return this.post<NotificationMarkAllReadResponse>(
      "/api/v1/notifications/read-all"
    );
  }

  async getNotificationPreferences(): Promise<NotificationPreferences> {
    return this.get<NotificationPreferences>(
      "/api/v1/notifications/preferences",
      { cache: "no-store" }
    );
  }

  async updateNotificationPreferences(
    payload: NotificationPreferencesUpdatePayload
  ): Promise<NotificationPreferences> {
    return this.patch<NotificationPreferences>(
      "/api/v1/notifications/preferences",
      payload
    );
  }

  // =====================================================================
  // Owner Global Search Endpoint (Phase 17 Stage 3)
  // =====================================================================

  async globalSearch(
    params: GlobalSearchParams
  ): Promise<GlobalSearchResponse> {
    return this.get<GlobalSearchResponse>("/api/v1/search", {
      params: {
        q: params.q,
        limit: params.limit ?? undefined,
      },
      cache: "no-store",
    });
  }
}

// Global default singleton instance configured from environment
export const apiClient = new ApiClient();

// Backward-compatible helper used across frontend
export async function fetchBackendHealth(): Promise<HealthResponse> {
  return apiClient.getHealth({ full: true });
}
