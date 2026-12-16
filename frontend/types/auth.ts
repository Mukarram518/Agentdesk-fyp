/**
 * AgentDesk Authentication Types.
 * Matches backend FastAPI authentication schemas.
 */

export interface AuthUser {
  id: string;
  email: string;
  full_name: string | null;
  verified: boolean;
  is_active: boolean;
}

export interface RegisterPayload {
  email: string;
  password: string;
  full_name?: string;
}

export interface LoginPayload {
  email: string;
  password: string;
}

export interface AuthResponse {
  user: AuthUser;
  requires_verification?: boolean;
  verification_email_sent?: boolean;
  cooldown_seconds?: number | null;
  message?: string | null;
}

export interface VerifyEmailPayload {
  code: string;
  email?: string;
}

export interface VerifyEmailResponse {
  verified: boolean;
  message: string;
  user?: AuthUser | null;
  requires_login: boolean;
}

export interface ResendVerificationPayload {
  email?: string;
}

export interface ResendVerificationResponse {
  message: string;
  cooldown_seconds: number;
}

export interface ForgotPasswordPayload {
  email: string;
}

export interface ForgotPasswordResponse {
  message: string;
}

export interface ValidateResetTokenPayload {
  token: string;
}

export interface ValidateResetTokenResponse {
  valid: boolean;
  message?: string | null;
}

export interface ResetPasswordPayload {
  token: string;
  new_password: string;
  confirm_password: string;
}

export interface ResetPasswordResponse {
  message: string;
}

export interface LogoutResponse {
  success: boolean;
}

export interface GoogleAuthUrlResponse {
  authorization_url: string;
}
