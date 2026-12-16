import {
  isValidWidgetUuid,
  normalizeWidgetOrigin,
  validatePublicOriginPolicy,
} from "@/lib/widget/csp";

export const MAX_ALLOWED_BUSINESS_ORIGINS = 20;

export interface OriginDraftValidationResult {
  valid: boolean;
  origin: string | null;
  error: string | null;
}

/**
 * Builds the public shareable chat link for a business's non-secret `public_widget_id`.
 * Never uses sequential database IDs.
 */
export function buildPublicChatShareUrl(
  frontendOrigin: string | null | undefined,
  publicWidgetId: string | null | undefined
): string {
  if (!isValidWidgetUuid(publicWidgetId)) {
    return "";
  }
  const cleanId = publicWidgetId.trim().toLowerCase();
  const normalizedBase = normalizeWidgetOrigin(frontendOrigin);
  return normalizedBase ? `${normalizedBase}/chat/${cleanId}` : `/chat/${cleanId}`;
}

/**
 * Builds the copy-pasteable `<script>` tag for embedding the chat widget on a website.
 */
export function buildWidgetEmbedSnippet(
  frontendOrigin: string | null | undefined,
  publicWidgetId: string | null | undefined
): string {
  if (!isValidWidgetUuid(publicWidgetId)) {
    return "";
  }
  const cleanId = publicWidgetId.trim().toLowerCase();
  const normalizedBase = normalizeWidgetOrigin(frontendOrigin);
  const scriptSrc = normalizedBase
    ? `${normalizedBase}/widget-loader.js`
    : "/widget-loader.js";
  return `<script src="${scriptSrc}" data-widget-id="${cleanId}" defer></script>`;
}

/**
 * Validates and normalizes an owner-entered website origin before adding it to `allowed_origins`.
 * Returns owner-friendly feedback when malformed, duplicate, over capacity, or violating HTTPS policy.
 */
export function validateOriginDraftInput(
  rawInput: string,
  existingOrigins: readonly string[],
  environment?: string
): OriginDraftValidationResult {
  const trimmed = typeof rawInput === "string" ? rawInput.trim() : "";
  if (!trimmed) {
    return {
      valid: false,
      origin: null,
      error: "Please enter a website address, such as https://yourbusiness.com.",
    };
  }

  const normalizedSyntax = normalizeWidgetOrigin(trimmed);
  if (!normalizedSyntax) {
    return {
      valid: false,
      origin: null,
      error:
        "Enter only the website origin (e.g. https://yourbusiness.com) without page paths, wildcards (*), or spaces.",
    };
  }

  const policyValid = validatePublicOriginPolicy(normalizedSyntax, environment);
  if (!policyValid) {
    return {
      valid: false,
      origin: null,
      error:
        "External websites must use https:// (http:// is allowed only for local testing on localhost).",
    };
  }

  if (existingOrigins.includes(policyValid)) {
    return {
      valid: false,
      origin: null,
      error: "This website address is already in your approved list.",
    };
  }

  if (existingOrigins.length >= MAX_ALLOWED_BUSINESS_ORIGINS) {
    return {
      valid: false,
      origin: null,
      error: `You can add up to ${MAX_ALLOWED_BUSINESS_ORIGINS} approved websites.`,
    };
  }

  return {
    valid: true,
    origin: policyValid,
    error: null,
  };
}
