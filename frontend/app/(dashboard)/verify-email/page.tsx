"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth/AuthContext";
import { isApiClientError } from "@/lib/api/client";
import { validateAndNormalizeEmail } from "@/lib/validation/validators";
import { Button } from "@/components/ui/Button";

export default function VerifyEmailPage() {
  const router = useRouter();
  const {
    user,
    isAuthenticated,
    requiresVerification,
    verificationEmailSent,
    verificationCooldownSeconds,
    isLoading: authLoading,
    verifyEmail,
    resendVerification,
    logout,
  } = useAuth();

  const [emailInput, setEmailInput] = useState("");
  const [code, setCode] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isResending, setIsResending] = useState(false);
  const [cooldownLeft, setCooldownLeft] = useState<number>(
    verificationCooldownSeconds > 0 ? verificationCooldownSeconds : 0
  );
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(() =>
    !verificationEmailSent
      ? "Your account was created, but we could not send your email yet. Click Resend Code below to receive your code."
      : null
  );
  const [requiresLoginRedirect, setRequiresLoginRedirect] = useState(false);

  const hasSessionUser = Boolean(user && requiresVerification);

  useEffect(() => {
    if (!authLoading && isAuthenticated && !requiresLoginRedirect) {
      router.replace("/");
    }
  }, [authLoading, isAuthenticated, requiresLoginRedirect, router]);

  useEffect(() => {
    if (cooldownLeft <= 0) {
      return;
    }
    const timer = window.setInterval(() => {
      setCooldownLeft((prev) => (prev <= 1 ? 0 : prev - 1));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [cooldownLeft]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);

    let normalizedEmail: string | undefined;
    if (!hasSessionUser) {
      const emailCheck = validateAndNormalizeEmail(emailInput, "Email address");
      if (!emailCheck.isValid || !emailCheck.normalized) {
        setErrorMessage(emailCheck.error || "Please enter the email address you registered with.");
        return;
      }
      normalizedEmail = emailCheck.normalized;
    }

    const cleanedCode = code.replace(/\s+/g, "");
    if (!/^\d{6}$/.test(cleanedCode)) {
      setErrorMessage("Please enter the 6-digit numeric verification code from your inbox.");
      return;
    }

    setIsSubmitting(true);
    try {
      const res = await verifyEmail({
        code: cleanedCode,
        ...(normalizedEmail ? { email: normalizedEmail } : {}),
      });
      if (res.requires_login) {
        setRequiresLoginRedirect(true);
        setStatusMessage("Your email has been verified. Redirecting to sign in...");
        window.setTimeout(() => router.replace("/login"), 1200);
      } else {
        router.replace("/");
      }
    } catch (err: unknown) {
      if (isApiClientError(err)) {
        if (err.statusCode === 429) {
          setErrorMessage("Too many verification attempts. Please wait a moment before trying again.");
        } else {
          setErrorMessage(err.message || "Invalid or expired verification code.");
        }
      } else {
        setErrorMessage("Unable to verify right now. Please check your connection and try again.");
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleResend = async () => {
    if (cooldownLeft > 0 || isResending) {
      return;
    }
    setErrorMessage(null);
    setStatusMessage(null);

    let normalizedEmail: string | undefined;
    if (!hasSessionUser) {
      const emailCheck = validateAndNormalizeEmail(emailInput, "Email address");
      if (!emailCheck.isValid || !emailCheck.normalized) {
        setErrorMessage(emailCheck.error || "Enter your email address first so we know where to resend the code.");
        return;
      }
      normalizedEmail = emailCheck.normalized;
    }

    setIsResending(true);
    try {
      const res = await resendVerification(
        normalizedEmail ? { email: normalizedEmail } : undefined
      );
      setCooldownLeft(res.cooldown_seconds ?? 60);
      setStatusMessage(res.message || "A new 6-digit verification code has been sent.");
    } catch (err: unknown) {
      if (isApiClientError(err)) {
        if (err.statusCode === 429) {
          setErrorMessage(
            err.message || "Please wait before requesting another verification code."
          );
        } else {
          setErrorMessage(err.message || "Could not resend the verification code right now.");
        }
      } else {
        setErrorMessage("Network error while resending verification code. Please try again.");
      }
    } finally {
      setIsResending(false);
    }
  };

  const handleSwitchAccount = async () => {
    await logout();
    router.replace("/login");
  };

  if (authLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-warm-ivory">
        <div className="w-8 h-8 rounded-full border-2 border-cherry border-t-transparent animate-spin" />
      </div>
    );
  }

  return (
    <main className="min-h-screen flex flex-col justify-center py-12 sm:px-6 lg:px-8 bg-warm-ivory">
      <div className="sm:mx-auto sm:w-full sm:max-w-md text-center px-4">
        <div
          aria-hidden="true"
          className="inline-flex items-center justify-center w-12 h-12 rounded-xl bg-cherry text-white font-bold text-xl shadow-md shadow-cherry/20 mb-4"
        >
          A
        </div>
        <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-main-text">
          Verify your email
        </h1>
        <p className="mt-2 text-xs sm:text-sm text-secondary-text">
          {hasSessionUser
            ? `Enter the 6-digit verification code we sent to ${user?.email}.`
            : "Enter your email address and the 6-digit verification code we sent to your inbox."}
        </p>
      </div>

      <div className="mt-8 sm:mx-auto sm:w-full sm:max-w-md px-4 sm:px-0">
        <div className="bg-card-bg py-8 px-6 sm:px-10 rounded-2xl border border-border-main shadow-sm">
          {errorMessage && (
            <div
              role="alert"
              className="mb-5 p-3.5 rounded-lg bg-status-error/10 border border-status-error/20 text-status-error text-xs flex items-start gap-2.5"
            >
              <span className="font-medium">{errorMessage}</span>
            </div>
          )}

          {statusMessage && (
            <div
              role="status"
              aria-live="polite"
              className="mb-5 p-3.5 rounded-lg bg-status-success/10 border border-status-success/20 text-status-success text-xs font-medium"
            >
              {statusMessage}
            </div>
          )}

          <form onSubmit={handleSubmit} className="space-y-5" noValidate>
            {!hasSessionUser && (
              <div>
                <label
                  htmlFor="verify-email-address"
                  className="block text-xs font-semibold text-main-text uppercase tracking-wider mb-1.5"
                >
                  Email Address <span className="text-cherry">*</span>
                </label>
                <input
                  id="verify-email-address"
                  name="email"
                  type="email"
                  dir="ltr"
                  autoComplete="email"
                  required
                  disabled={isSubmitting}
                  value={emailInput}
                  onChange={(e) => {
                    setEmailInput(e.target.value);
                    if (errorMessage) setErrorMessage(null);
                  }}
                  placeholder="name@business.com"
                  className="w-full px-3.5 py-2 rounded-lg bg-warm-ivory border border-border-main text-sm text-main-text placeholder:text-muted-text focus:outline-none focus:border-cherry focus:ring-2 focus:ring-cherry/25 transition disabled:opacity-50"
                />
              </div>
            )}

            <div>
              <label
                htmlFor="verification-code"
                className="block text-xs font-semibold text-main-text uppercase tracking-wider mb-1.5"
              >
                6-Digit Verification Code <span className="text-cherry">*</span>
              </label>
              <input
                id="verification-code"
                name="code"
                type="text"
                dir="ltr"
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
                required
                disabled={isSubmitting}
                value={code}
                onChange={(e) => {
                  const digitsOnly = e.target.value.replace(/\D/g, "").slice(0, 6);
                  setCode(digitsOnly);
                  if (errorMessage) setErrorMessage(null);
                }}
                placeholder="123456"
                className="w-full px-3.5 py-2.5 rounded-lg bg-warm-ivory border border-border-main text-center text-lg font-mono tracking-[0.4em] text-main-text placeholder:text-muted-text placeholder:tracking-[0.3em] focus:outline-none focus:border-cherry focus:ring-2 focus:ring-cherry/25 transition disabled:opacity-50"
              />
              <p className="mt-1.5 text-[11px] text-secondary-text">
                Codes expire after 10 minutes. Check your spam folder if you do not see the email.
              </p>
            </div>

            <Button
              type="submit"
              variant="primary"
              disabled={isSubmitting}
              className="w-full py-2.5 text-sm font-semibold tracking-wide justify-center shadow-sm"
            >
              {isSubmitting ? "Verifying..." : "Verify Email"}
            </Button>
          </form>

          <div className="mt-6 pt-5 border-t border-border-soft flex flex-col gap-3 text-center">
            <Button
              type="button"
              variant="outline"
              onClick={handleResend}
              disabled={isResending || cooldownLeft > 0}
              className="w-full py-2 text-xs font-semibold justify-center"
            >
              {isResending
                ? "Sending new code..."
                : cooldownLeft > 0
                  ? `Resend code in ${cooldownLeft}s`
                  : "Resend verification code"}
            </Button>

            {hasSessionUser ? (
              <button
                type="button"
                onClick={handleSwitchAccount}
                className="text-xs text-secondary-text hover:text-main-text font-medium transition underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40 rounded py-1"
              >
                Use a different account
              </button>
            ) : (
              <div className="text-xs text-secondary-text">
                Already verified?{" "}
                <Link
                  href="/login"
                  className="font-semibold text-cherry hover:text-cherry-hover underline-offset-2 hover:underline"
                >
                  Sign in
                </Link>
              </div>
            )}
          </div>
        </div>
      </div>
    </main>
  );
}
