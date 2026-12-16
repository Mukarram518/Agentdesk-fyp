/**
 * AgentDesk Centralized Frontend Validation & Normalization Utilities (Phase 17 Stage 1).
 * Mirrors authoritative backend validation rules in `backend/app/core/validators.py`
 * to give business owners immediate, clear, non-technical feedback.
 */

export const MAX_EMAIL_LENGTH = 254;
export const EMAIL_LOCAL_MAX_LENGTH = 64;
export const EMAIL_DOMAIN_MAX_LENGTH = 253;

export const MIN_PASSWORD_LENGTH = 8;
export const MAX_PASSWORD_LENGTH = 128;

export const MAX_APPOINTMENT_DURATION_MINUTES = 1440;
export const MAX_KNOWLEDGE_TAGS = 20;
export const MAX_KNOWLEDGE_TAG_LENGTH = 50;
export const VOICE_ID_REGEX = /^[A-Za-z0-9_-]{2,100}$/;

const EMAIL_LOCAL_REGEX = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$/;
const EMAIL_DOMAIN_LABEL_REGEX = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/;
const EMAIL_TLD_REGEX = /^[A-Za-z]{2,24}$/;

const PHONE_ALLOWED_CHARS_REGEX = /^[+\d\u0660-\u0669\u06F0-\u06F9\s().-]+$/;
const PAKISTANI_CANONICAL_REGEX = /^\+923\d{9}$/;

export interface EmailValidationResult {
  isValid: boolean;
  normalized?: string;
  error: string | null;
}

export interface PhoneValidationResult {
  isValid: boolean;
  normalized?: string;
  error: string | null;
}

function hasControlCharacters(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code < 32 || code === 127) {
      return true;
    }
  }
  return false;
}

/**
 * Translates Urdu (۰-۹) and Arabic-Indic (٠-٩) digits to ASCII 0-9.
 */
export function translateUnicodeDigits(value: string): string {
  let out = "";
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code >= 0x0660 && code <= 0x0669) {
      out += String(code - 0x0660);
    } else if (code >= 0x06f0 && code <= 0x06f9) {
      out += String(code - 0x06f0);
    } else {
      out += value[i];
    }
  }
  return out;
}

/**
 * Trims whitespace, validates RFC-practical syntax and DB-compatible length (<=254),
 * and lowercases valid emails.
 */
export function validateAndNormalizeEmail(
  raw: string,
  fieldName = "Email"
): EmailValidationResult {
  if (typeof raw !== "string") {
    return { isValid: false, error: `${fieldName} is required.` };
  }
  if (hasControlCharacters(raw)) {
    return {
      isValid: false,
      error: `${fieldName} contains unsupported control characters.`,
    };
  }

  const cleaned = raw.trim();
  if (!cleaned) {
    return { isValid: false, error: `${fieldName} cannot be empty.` };
  }
  if (cleaned.length > MAX_EMAIL_LENGTH || /\s/.test(cleaned)) {
    return {
      isValid: false,
      error: `${fieldName} cannot contain spaces or exceed ${MAX_EMAIL_LENGTH} characters.`,
    };
  }

  const parts = cleaned.split("@");
  if (parts.length !== 2) {
    return {
      isValid: false,
      error: `Please enter a valid ${fieldName.toLowerCase()} (for example name@example.com).`,
    };
  }

  const [localPart, domainPart] = parts;
  if (
    localPart.length < 1 ||
    localPart.length > EMAIL_LOCAL_MAX_LENGTH ||
    domainPart.length < 3 ||
    domainPart.length > EMAIL_DOMAIN_MAX_LENGTH
  ) {
    return {
      isValid: false,
      error: `${fieldName} length is outside valid limits.`,
    };
  }

  if (
    localPart.startsWith(".") ||
    localPart.endsWith(".") ||
    localPart.includes("..") ||
    !EMAIL_LOCAL_REGEX.test(localPart)
  ) {
    return {
      isValid: false,
      error: `Please enter a valid ${fieldName.toLowerCase()}.`,
    };
  }

  if (!domainPart.includes(".") || domainPart.includes("..")) {
    return {
      isValid: false,
      error: `${fieldName} must include a valid domain such as @example.com.`,
    };
  }

  const labels = domainPart.split(".");
  if (labels.some((label) => !EMAIL_DOMAIN_LABEL_REGEX.test(label))) {
    return {
      isValid: false,
      error: `${fieldName} domain format is invalid.`,
    };
  }

  if (!EMAIL_TLD_REGEX.test(labels[labels.length - 1])) {
    return {
      isValid: false,
      error: `${fieldName} top-level domain is invalid.`,
    };
  }

  return {
    isValid: true,
    normalized: cleaned.toLowerCase(),
    error: null,
  };
}

/**
 * Validates a new password (8–128 chars, uppercase, lowercase, digit, special character).
 * Not applied on sign-in forms so existing accounts continue logging in cleanly.
 */
export function validatePasswordStrength(password: string): string | null {
  if (typeof password !== "string" || password.trim().length === 0) {
    return "Please enter a password.";
  }
  if (hasControlCharacters(password)) {
    return "Password contains unsupported control characters.";
  }
  if (password !== password.trim()) {
    return "Password cannot start or end with spaces.";
  }
  if (password.length < MIN_PASSWORD_LENGTH) {
    return `Password must be at least ${MIN_PASSWORD_LENGTH} characters long.`;
  }
  if (password.length > MAX_PASSWORD_LENGTH) {
    return `Password must not exceed ${MAX_PASSWORD_LENGTH} characters.`;
  }
  if (!/[A-Z]/.test(password)) {
    return "Password must include at least one uppercase letter.";
  }
  if (!/[a-z]/.test(password)) {
    return "Password must include at least one lowercase letter.";
  }
  if (!/[0-9]/.test(password)) {
    return "Password must include at least one number.";
  }
  if (!/[^A-Za-z0-9\s]/.test(password)) {
    return "Password must include at least one special character (for example ! @ # $ %).";
  }
  return null;
}

/**
 * Validates and normalizes recognized Pakistani mobile phone representations
 * (+923..., 00923..., 923..., 03xx..., Urdu/Arabic numerals, formatting characters)
 * strictly into `+923XXXXXXXXX` (+92 followed by 10 national mobile digits).
 * Landlines (for example 021..., 042...) are rejected.
 */
export function normalizePakistaniPhone(
  raw: string,
  fieldName = "Phone number"
): PhoneValidationResult {
  if (typeof raw !== "string") {
    return { isValid: false, error: `${fieldName} is required.` };
  }
  if (hasControlCharacters(raw)) {
    return {
      isValid: false,
      error: `${fieldName} contains unsupported control characters.`,
    };
  }

  const cleaned = raw.trim();
  if (!cleaned) {
    return { isValid: false, error: `${fieldName} cannot be empty.` };
  }
  if (!PHONE_ALLOWED_CHARS_REGEX.test(cleaned)) {
    return {
      isValid: false,
      error: `${fieldName} contains unsupported characters.`,
    };
  }
  if (cleaned.includes("+") && !cleaned.startsWith("+")) {
    return {
      isValid: false,
      error: "Phone '+' prefix may only appear at the beginning.",
    };
  }
  if ((cleaned.match(/\+/g) || []).length > 1) {
    return {
      isValid: false,
      error: "Phone number may contain at most one '+' prefix.",
    };
  }

  const openParens = (cleaned.match(/\(/g) || []).length;
  const closeParens = (cleaned.match(/\)/g) || []).length;
  if (openParens !== closeParens || openParens > 1) {
    return {
      isValid: false,
      error: "Phone number has unbalanced parentheses.",
    };
  }
  if (openParens === 1 && cleaned.indexOf("(") > cleaned.indexOf(")")) {
    return {
      isValid: false,
      error: "Phone number has malformed parentheses.",
    };
  }

  const translated = translateUnicodeDigits(cleaned);
  const digits = translated.replace(/\D/g, "");
  if (!digits) {
    return { isValid: false, error: `${fieldName} must contain digits.` };
  }
  if (new Set(digits.split("")).size <= 1) {
    return {
      isValid: false,
      error: "Phone number cannot consist of a single repeated digit.",
    };
  }

  let national: string | null = null;
  if (cleaned.startsWith("+")) {
    if (digits.startsWith("92") && digits.length === 12) {
      national = digits.slice(2);
    }
  } else if (digits.startsWith("0092") && digits.length === 14) {
    national = digits.slice(4);
  } else if (digits.startsWith("92") && digits.length === 12) {
    national = digits.slice(2);
  } else if (digits.startsWith("0") && digits.length === 11 && !digits.startsWith("00")) {
    national = digits.slice(1);
  }

  if (!national) {
    return {
      isValid: false,
      error:
        "Enter a valid Pakistani mobile number in +923XXXXXXXXX format (for example +923001234567 or 0300-1234567). Landlines are not accepted.",
    };
  }

  const candidate = `+92${national}`;
  if (!PAKISTANI_CANONICAL_REGEX.test(candidate)) {
    return {
      isValid: false,
      error:
        "Enter a valid Pakistani mobile number in +923XXXXXXXXX format (for example +923001234567 or 0300-1234567). Landlines are not accepted.",
    };
  }

  return {
    isValid: true,
    normalized: candidate,
    error: null,
  };
}

/**
 * Validates optional Voice ID matching backend `^[A-Za-z0-9_-]{2,100}$`.
 */
export function validateVoiceId(raw: string): {
  isValid: boolean;
  cleaned: string | null;
  error: string | null;
} {
  const cleaned = raw.trim();
  if (!cleaned) {
    return { isValid: true, cleaned: null, error: null };
  }
  if (cleaned.length > 100) {
    return {
      isValid: false,
      cleaned: null,
      error: "Voice ID cannot exceed 100 characters.",
    };
  }
  if (!VOICE_ID_REGEX.test(cleaned)) {
    return {
      isValid: false,
      cleaned: null,
      error:
        "Voice ID must be 2 to 100 characters and contain only letters, numbers, hyphens, or underscores.",
    };
  }
  return { isValid: true, cleaned, error: null };
}

/**
 * Parses, deduplicates, and validates comma-separated FAQ tags matching backend rules.
 */
export function validateKnowledgeTags(rawTags: string): {
  isValid: boolean;
  tags: string[];
  error: string | null;
} {
  const rawList = rawTags
    .split(",")
    .map((t) => t.trim())
    .filter((t) => t.length > 0);

  const uniqueTags: string[] = [];
  const seen = new Set<string>();

  for (const tag of rawList) {
    if (hasControlCharacters(tag)) {
      return {
        isValid: false,
        tags: [],
        error: "Tags cannot contain unsupported control characters.",
      };
    }
    if (tag.length > MAX_KNOWLEDGE_TAG_LENGTH) {
      return {
        isValid: false,
        tags: [],
        error: `Each tag must not exceed ${MAX_KNOWLEDGE_TAG_LENGTH} characters.`,
      };
    }
    const key = tag.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      uniqueTags.push(tag);
    }
  }

  if (uniqueTags.length > MAX_KNOWLEDGE_TAGS) {
    return {
      isValid: false,
      tags: [],
      error: `You can add up to ${MAX_KNOWLEDGE_TAGS} tags per FAQ.`,
    };
  }

  return { isValid: true, tags: uniqueTags, error: null };
}

/**
 * Validates appointment duration minutes (1 to 1440 inclusive).
 */
export function validateAppointmentDuration(minutes: number): string | null {
  if (
    !Number.isInteger(minutes) ||
    minutes < 1 ||
    minutes > MAX_APPOINTMENT_DURATION_MINUTES
  ) {
    return `Duration must be a whole number between 1 and ${MAX_APPOINTMENT_DURATION_MINUTES} minutes.`;
  }
  return null;
}
