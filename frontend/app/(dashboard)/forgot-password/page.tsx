"use client";

import React, { useState } from "react";
import Link from "next/link";
import { apiClient, isApiClientError } from "@/lib/api/client";
import { validateAndNormalizeEmail } from "@/lib/validation/validators";
import { Button } from "@/components/ui/Button";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [submittedMessage, setSubmittedMessage] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);

    const emailCheck = validateAndNormalizeEmail(email, "Email address");
    if (!emailCheck.isValid || !emailCheck.normalized) {
      setErrorMessage(emailCheck.error || "Please enter a valid email address.");
      return;
    }

    setIsSubmitting(true);
    try {
      const res = await apiClient.forgotPassword({ email: emailCheck.normalized });
      setSubmittedMessage(
        res.message ||
          "If an account with that email address exists, we have sent password reset instructions."
      );
    } catch (err: unknown) {
      if (isApiClientError(err) && err.statusCode === 429) {
        setErrorMessage("Too many reset requests. Please wait a minute and try again.");
      } else if (isApiClientError(err)) {
        setErrorMessage(err.message || "Unable to process your request right now.");
      } else {
        setErrorMessage("A network error occurred. Please check your connection and try again.");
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
          Reset your password
        </h1>
        <p className="mt-2 text-xs sm:text-sm text-secondary-text">
          Enter the email associated with your AgentDesk account to receive a reset link.
        </p>
      </div>

      <div className="mt-8 sm:mx-auto sm:w-full sm:max-w-md px-4 sm:px-0">
        <div className="bg-card-bg py-8 px-6 sm:px-10 rounded-2xl border border-border-main shadow-sm">
          {errorMessage && (
            <div
              role="alert"
              className="mb-5 p-3.5 rounded-lg bg-status-error/10 border border-status-error/20 text-status-error text-xs font-medium"
            >
              {errorMessage}
            </div>
          )}

          {submittedMessage ? (
            <div className="space-y-5">
              <div
                role="status"
                aria-live="polite"
                className="p-4 rounded-xl bg-status-success/10 border border-status-success/20 text-main-text text-xs leading-relaxed space-y-2"
              >
                <p className="font-semibold text-status-success">Check your inbox</p>
                <p>{submittedMessage}</p>
                <p className="text-secondary-text">
                  If you signed up using Google, choose{" "}
                  <span className="font-semibold text-main-text">Sign in with Google</span> on the
                  login page instead.
                </p>
              </div>

              <Link
                href="/login"
                className="block w-full text-center py-2.5 px-4 rounded-lg bg-cherry text-white text-sm font-semibold hover:bg-cherry-hover transition shadow-sm"
              >
                Back to Sign In
              </Link>
            </div>
          ) : (
            <form onSubmit={handleSubmit} className="space-y-5" noValidate>
              <div>
                <label
                  htmlFor="forgot-email"
                  className="block text-xs font-semibold text-main-text uppercase tracking-wider mb-1.5"
                >
                  Email Address <span className="text-cherry">*</span>
                </label>
                <input
                  id="forgot-email"
                  name="email"
                  type="email"
                  dir="ltr"
                  autoComplete="email"
                  required
                  disabled={isSubmitting}
                  value={email}
                  onChange={(e) => {
                    setEmail(e.target.value);
                    if (errorMessage) setErrorMessage(null);
                  }}
                  placeholder="name@business.com"
                  className="w-full px-3.5 py-2 rounded-lg bg-warm-ivory border border-border-main text-sm text-main-text placeholder:text-muted-text focus:outline-none focus:border-cherry focus:ring-2 focus:ring-cherry/25 transition disabled:opacity-50"
                />
              </div>

              <Button
                type="submit"
                variant="primary"
                disabled={isSubmitting}
                className="w-full py-2.5 text-sm font-semibold tracking-wide justify-center shadow-sm"
              >
                {isSubmitting ? "Sending instructions..." : "Send Reset Link"}
              </Button>
            </form>
          )}

          <div className="mt-6 text-center text-xs text-secondary-text">
            Remember your password?{" "}
            <Link
              href="/login"
              className="font-semibold text-cherry hover:text-cherry-hover transition underline-offset-2 hover:underline rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40"
            >
              Sign in
            </Link>
          </div>
        </div>
      </div>
    </main>
  );
}
