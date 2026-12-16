"use client";

import React, { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { apiClient, isApiClientError } from "@/lib/api/client";
import { validatePasswordStrength } from "@/lib/validation/validators";
import { Button } from "@/components/ui/Button";

function ResetPasswordContent() {
  const searchParams = useSearchParams();
  const token = (searchParams.get("token") ?? "").trim();

  const [isCheckingToken, setIsCheckingToken] = useState<boolean>(Boolean(token));
  const [tokenError, setTokenError] = useState<string | null>(
    token
      ? null
      : "This password reset link is missing or incomplete. Please request a new reset link."
  );
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  useEffect(() => {
    if (!token) {
      return;
    }
    let active = true;

    apiClient
      .validateResetToken({ token })
      .then((res) => {
        if (!active) {
          return;
        }
        if (!res.valid) {
          setTokenError(
            res.message ||
              "This password reset link is invalid or has expired. Please request a new one."
          );
        } else {
          setTokenError(null);
        }
      })
      .catch(() => {
        if (active) {
          setTokenError("Unable to verify your reset link right now. Please try requesting a new one.");
        }
      })
      .finally(() => {
        if (active) {
          setIsCheckingToken(false);
        }
      });

    return () => {
      active = false;
    };
  }, [token]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);

    const strengthError = validatePasswordStrength(newPassword);
    if (strengthError) {
      setFormError(strengthError);
      return;
    }

    if (newPassword !== confirmPassword) {
      setFormError("Passwords do not match. Please verify both fields.");
      return;
    }

    setIsSubmitting(true);
    try {
      const res = await apiClient.resetPassword({
        token,
        new_password: newPassword,
        confirm_password: confirmPassword,
      });
      setNewPassword("");
      setConfirmPassword("");
      setSuccessMessage(
        res.message ||
          "Your password has been reset successfully. Please sign in with your new password."
      );
    } catch (err: unknown) {
      if (isApiClientError(err)) {
        if (err.statusCode === 400) {
          setTokenError(
            err.message ||
              "This password reset link is invalid or has expired. Please request a new one."
          );
        } else if (err.statusCode === 429) {
          setFormError("Too many attempts. Please wait a minute and try again.");
        } else {
          setFormError(err.message || "Unable to update your password right now.");
        }
      } else {
        setFormError("A network error occurred. Please check your connection and try again.");
      }
    } finally {
      setIsSubmitting(false);
    }
  };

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
          Choose a new password
        </h1>
        <p className="mt-2 text-xs sm:text-sm text-secondary-text">
          Create a strong new password for your AgentDesk account.
        </p>
      </div>

      <div className="mt-8 sm:mx-auto sm:w-full sm:max-w-md px-4 sm:px-0">
        <div className="bg-card-bg py-8 px-6 sm:px-10 rounded-2xl border border-border-main shadow-sm">
          {isCheckingToken ? (
            <div className="py-8 flex flex-col items-center gap-3">
              <div className="w-7 h-7 rounded-full border-2 border-cherry border-t-transparent animate-spin" />
              <p className="text-xs text-secondary-text">Checking your reset link...</p>
            </div>
          ) : successMessage ? (
            <div className="space-y-5">
              <div
                role="status"
                aria-live="polite"
                className="p-4 rounded-xl bg-status-success/10 border border-status-success/20 text-main-text text-xs leading-relaxed space-y-1.5"
              >
                <p className="font-semibold text-status-success">Password updated</p>
                <p>{successMessage}</p>
              </div>
              <Link
                href="/login"
                className="block w-full text-center py-2.5 px-4 rounded-lg bg-cherry text-white text-sm font-semibold hover:bg-cherry-hover transition shadow-sm"
              >
                Sign in with New Password
              </Link>
            </div>
          ) : tokenError ? (
            <div className="space-y-5">
              <div
                role="alert"
                className="p-4 rounded-xl bg-status-error/10 border border-status-error/20 text-status-error text-xs font-medium leading-relaxed"
              >
                {tokenError}
              </div>
              <Link
                href="/forgot-password"
                className="block w-full text-center py-2.5 px-4 rounded-lg bg-cherry text-white text-sm font-semibold hover:bg-cherry-hover transition shadow-sm"
              >
                Request a New Reset Link
              </Link>
              <div className="text-center text-xs text-secondary-text">
                <Link
                  href="/login"
                  className="font-semibold text-cherry hover:text-cherry-hover underline-offset-2 hover:underline"
                >
                  Back to Sign In
                </Link>
              </div>
            </div>
          ) : (
            <form onSubmit={handleSubmit} className="space-y-5" noValidate>
              {formError && (
                <div
                  role="alert"
                  className="p-3.5 rounded-lg bg-status-error/10 border border-status-error/20 text-status-error text-xs font-medium"
                >
                  {formError}
                </div>
              )}

              <div>
                <label
                  htmlFor="new-password"
                  className="block text-xs font-semibold text-main-text uppercase tracking-wider mb-1.5"
                >
                  New Password <span className="text-cherry">*</span>
                </label>
                <div className="relative">
                  <input
                    id="new-password"
                    name="newPassword"
                    type={showPassword ? "text" : "password"}
                    autoComplete="new-password"
                    required
                    maxLength={128}
                    disabled={isSubmitting}
                    value={newPassword}
                    onChange={(e) => {
                      setNewPassword(e.target.value);
                      if (formError) setFormError(null);
                    }}
                    placeholder="Minimum 8 characters"
                    className="w-full pl-3.5 pr-12 py-2 rounded-lg bg-warm-ivory border border-border-main text-sm text-main-text placeholder:text-muted-text focus:outline-none focus:border-cherry focus:ring-2 focus:ring-cherry/25 transition disabled:opacity-50"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword(!showPassword)}
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 px-1.5 py-0.5 rounded text-secondary-text hover:text-main-text text-xs font-medium transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40"
                    aria-label={showPassword ? "Hide password" : "Show password"}
                  >
                    {showPassword ? "Hide" : "Show"}
                  </button>
                </div>
                <p className="mt-1.5 text-[11px] text-secondary-text">
                  Use 8–128 characters with uppercase, lowercase, a number, and a special character.
                </p>
              </div>

              <div>
                <label
                  htmlFor="confirm-new-password"
                  className="block text-xs font-semibold text-main-text uppercase tracking-wider mb-1.5"
                >
                  Confirm New Password <span className="text-cherry">*</span>
                </label>
                <input
                  id="confirm-new-password"
                  name="confirmPassword"
                  type={showPassword ? "text" : "password"}
                  autoComplete="new-password"
                  required
                  maxLength={128}
                  disabled={isSubmitting}
                  value={confirmPassword}
                  onChange={(e) => {
                    setConfirmPassword(e.target.value);
                    if (formError) setFormError(null);
                  }}
                  placeholder="Re-enter your new password"
                  className="w-full px-3.5 py-2 rounded-lg bg-warm-ivory border border-border-main text-sm text-main-text placeholder:text-muted-text focus:outline-none focus:border-cherry focus:ring-2 focus:ring-cherry/25 transition disabled:opacity-50"
                />
              </div>

              <Button
                type="submit"
                variant="primary"
                disabled={isSubmitting}
                className="w-full py-2.5 text-sm font-semibold tracking-wide justify-center shadow-sm"
              >
                {isSubmitting ? "Updating password..." : "Save New Password"}
              </Button>
            </form>
          )}
        </div>
      </div>
    </main>
  );
}

export default function ResetPasswordPage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-screen flex items-center justify-center bg-warm-ivory">
          <div className="w-8 h-8 rounded-full border-2 border-cherry border-t-transparent animate-spin" />
        </div>
      }
    >
      <ResetPasswordContent />
    </Suspense>
  );
}
