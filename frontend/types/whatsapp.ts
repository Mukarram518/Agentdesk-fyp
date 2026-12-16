/**
 * AgentDesk WhatsApp Cloud API Integration Types.
 * Strictly mirrors backend schemas in `backend/app/schemas/whatsapp_integration.py`.
 * Never stores access tokens in response types or exposes client-supplied business IDs.
 */

import {
  normalizePakistaniPhone,
  translateUnicodeDigits,
} from "@/lib/validation/validators";

export interface WhatsAppConnectPayload {
  phone_number_id: string;
  waba_id?: string | null;
  display_phone_number?: string | null;
  access_token: string;
}

export interface WhatsAppIntegrationStatus {
  connected: boolean;
  is_enabled: boolean;
  has_access_token: boolean;
  phone_number_id: string | null;
  waba_id: string | null;
  display_phone_number: string | null;
  connected_at: string | null;
  whatsapp_provider: string;
  webhook_configured: boolean;
  status_message: string | null;
}

export interface WhatsAppConnectResponse {
  connected: boolean;
  is_enabled: boolean;
  has_access_token: boolean;
  phone_number_id: string;
  waba_id: string | null;
  display_phone_number: string | null;
  connected_at: string | null;
  whatsapp_provider: string;
  message: string;
}

export interface WhatsAppDisconnectResponse {
  connected: boolean;
  is_enabled: boolean;
  disconnected: boolean;
  has_access_token: boolean;
  message: string;
}

export interface WhatsAppConnectDraft {
  phoneNumberId: string;
  wabaId: string;
  displayPhoneNumber: string;
  accessToken: string;
}

const META_ID_REGEX = /^[A-Za-z0-9_-]{3,64}$/;
const PHONE_STRIP_REGEX = /[\s().-]+/g;
const PHONE_DIGITS_REGEX = /^\d{7,15}$/;

export function validateWhatsAppConnectDraft(
  draft: WhatsAppConnectDraft
): { error: string | null; payload?: WhatsAppConnectPayload } {
  const phoneNumberId = draft.phoneNumberId.trim();
  if (!phoneNumberId) {
    return { error: "Phone Number ID is required." };
  }
  if (!META_ID_REGEX.test(phoneNumberId)) {
    return {
      error:
        "Phone Number ID must be 3–64 characters using only letters, digits, hyphens, or underscores.",
    };
  }

  const wabaId = draft.wabaId.trim();
  if (wabaId && !META_ID_REGEX.test(wabaId)) {
    return {
      error:
        "WABA ID must be 3–64 characters using only letters, digits, hyphens, or underscores.",
    };
  }

  const displayPhone = draft.displayPhoneNumber.trim();
  let normalizedDisplayPhone: string | null = null;
  if (displayPhone) {
    if (displayPhone.length > 32) {
      return { error: "Display phone number must not exceed 32 characters." };
    }
    const translated = translateUnicodeDigits(displayPhone);
    const digitsOnly = translated.replace(PHONE_STRIP_REGEX, "").replace(/^\+/, "");
    const isLocalPk =
      !displayPhone.startsWith("+") &&
      (digitsOnly.startsWith("0") || digitsOnly.startsWith("92") || digitsOnly.startsWith("0092"));
    if (isLocalPk) {
      const pkCheck = normalizePakistaniPhone(displayPhone, "Display phone number");
      if (!pkCheck.isValid || !pkCheck.normalized) {
        return { error: pkCheck.error };
      }
      normalizedDisplayPhone = pkCheck.normalized;
    } else {
      if (!PHONE_DIGITS_REGEX.test(digitsOnly)) {
        return {
          error: "Display phone number must contain 7 to 15 digits (for example +92 300 1234567).",
        };
      }
      normalizedDisplayPhone = translated;
    }
  }

  const accessToken = draft.accessToken.trim();
  if (!accessToken) {
    return { error: "Access Token is required." };
  }
  if (accessToken.length < 10 || accessToken.length > 4096) {
    return { error: "Access Token must be between 10 and 4096 characters." };
  }
  if (/\s/.test(accessToken)) {
    return { error: "Access Token cannot contain spaces or newline characters." };
  }

  return {
    error: null,
    payload: {
      phone_number_id: phoneNumberId,
      waba_id: wabaId || null,
      display_phone_number: normalizedDisplayPhone,
      access_token: accessToken,
    },
  };
}

export function sanitizeWhatsAppUiError(
  message: string,
  submittedToken?: string
): string {
  if (!message) {
    return "An unexpected WhatsApp integration error occurred.";
  }
  let sanitized = message
    .replace(/(Bearer\s+)[A-Za-z0-9._~+/=-]+/gi, "$1[REDACTED]")
    .replace(/EAA[A-Za-z0-9]{10,}/g, "[REDACTED_TOKEN]")
    .replace(/v1:[A-Za-z0-9_-]{20,}={0,2}/g, "[REDACTED_SECRET]");

  const trimmedToken = submittedToken?.trim();
  if (trimmedToken && trimmedToken.length >= 6) {
    sanitized = sanitized.split(trimmedToken).join("[REDACTED_TOKEN]");
  }
  return sanitized;
}
