"use client";

import React, { useState, useEffect } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth/AuthContext";
import { isApiClientError, apiClient } from "@/lib/api/client";
import {
  validateAndNormalizeEmail,
  validatePasswordStrength,
} from "@/lib/validation/validators";
import { Button } from "@/components/ui/Button";

export default function RegisterPage() {
  const router = useRouter();
  const {
    register,
    isAuthenticated,
    requiresVerification,
    isLoading: authLoading,
  } = useAuth();

  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  // Redirect to dashboard if authenticated, or verification screen if pending verification
  useEffect(() => {
    if (!authLoading) {
      if (isAuthenticated) {
        router.replace("/");
      } else if (requiresVerification) {
        router.replace("/verify-email");
      }
    }
  }, [authLoading, isAuthenticated, requiresVerification, router]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);

    const trimmedName = fullName.trim();
    const emailCheck = validateAndNormalizeEmail(email, "Email address");

    if (!emailCheck.isValid || !emailCheck.normalized) {
      setErrorMessage(emailCheck.error || "Please enter a valid email address.");
      return;
    }

    const passwordError = validatePasswordStrength(password);
    if (passwordError) {
      setErrorMessage(passwordError);
      return;
    }

    if (password !== confirmPassword) {
      setErrorMessage("Passwords do not match. Please verify both fields.");
      return;
    }

    setIsSubmitting(true);
    try {
      const res = await register({
        email: emailCheck.normalized,
        password,
        full_name: trimmedName || undefined,
      });
      if (res.requires_verification || !res.user.verified) {
        router.replace("/verify-email");
      } else {
        router.replace("/");
      }
    } catch (err: unknown) {
      if (isApiClientError(err)) {
        if (err.statusCode === 409) {
          setErrorMessage("An account with this email address already exists. Please sign in instead.");
        } else if (err.statusCode === 422) {
          setErrorMessage(err.message || "Password must be at least 8 characters and include numbers or symbols.");
        } else if (err.statusCode === 429) {
          setErrorMessage("Too many registration attempts. Please wait a moment.");
        } else {
          setErrorMessage(err.message || "Registration failed. Please check your details.");
        }
      } else {
        setErrorMessage("Unable to reach AgentDesk. Check your internet connection and try again.");
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleGoogleLogin = () => {
    window.location.href = new URL(`${apiClient.baseUrl}/api/v1/auth/google`).toString();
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
      {/* Brand Header */}
      <div className="sm:mx-auto sm:w-full sm:max-w-md text-center">
        <div
          aria-hidden="true"
          className="inline-flex items-center justify-center w-12 h-12 rounded-xl bg-cherry text-white font-bold text-xl shadow-md shadow-cherry/20 mb-4"
        >
          A
        </div>
        <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-main-text">
          Create your AgentDesk account
        </h1>
        <p className="mt-2 text-xs sm:text-sm text-secondary-text max-w">
          Get started with smart AI assistants for your business
        </p>
      </div>

      <div className="mt-8 sm:mx-auto sm:w-full sm:max-w-md px-4 sm:px-0">
        <div className="bg-card-bg py-8 px-6 sm:px-10 rounded-2xl border border-border-main shadow-sm">
          {/* Error Alert */}
          {errorMessage && (
            <div
              role="alert"
              className="mb-6 p-3.5 rounded-lg bg-status-error/10 border border-status-error/20 text-status-error text-xs flex items-start gap-2.5"
            >
              <svg
                aria-hidden="true"
                className="w-4 h-4 shrink-0 mt-0.5"
                fill="none"
                viewBox="0 0 24 24"
                stroke="currentColor"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={2}
                  d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z"
                />
              </svg>
              <span className="font-medium">{errorMessage}</span>
            </div>
          )}

          <form onSubmit={handleSubmit} className="space-y-4" noValidate>
            {/* Full Name */}
            <div>
              <label
                htmlFor="fullName"
                className="block text-xs font-semibold text-main-text uppercase tracking-wider mb-1.5"
              >
                Full Name{" "}
                <span className="text-muted-text font-normal normal-case">
                  (optional)
                </span>
              </label>
              <input
                id="fullName"
                name="fullName"
                type="text"
                autoComplete="name"
                disabled={isSubmitting}
                value={fullName}
                onChange={(e) => {
                  setFullName(e.target.value);
                  if (errorMessage) setErrorMessage(null);
                }}
                placeholder="Mukarram Ali"
                className="w-full px-3.5 py-2 rounded-lg bg-warm-ivory border border-border-main text-sm text-main-text placeholder:text-muted-text focus:outline-none focus:border-cherry focus:ring-2 focus:ring-cherry/25 transition disabled:opacity-50"
              />
            </div>

            {/* Email Address */}
            <div>
              <label
                htmlFor="email"
                className="block text-xs font-semibold text-main-text uppercase tracking-wider mb-1.5"
              >
                Email Address <span className="text-cherry">*</span>
              </label>
              <input
                id="email"
                name="email"
                type="email"
                autoComplete="email"
                required
                disabled={isSubmitting}
                value={email}
                onChange={(e) => {
                  setEmail(e.target.value);
                  if (errorMessage) setErrorMessage(null);
                }}
                placeholder="owner@example.com"
                className="w-full px-3.5 py-2 rounded-lg bg-warm-ivory border border-border-main text-sm text-main-text placeholder:text-muted-text focus:outline-none focus:border-cherry focus:ring-2 focus:ring-cherry/25 transition disabled:opacity-50"
              />
            </div>

            {/* Password */}
            <div>
              <label
                htmlFor="password"
                className="block text-xs font-semibold text-main-text uppercase tracking-wider mb-1.5"
              >
                Password <span className="text-cherry">*</span>
              </label>
              <div className="relative">
                <input
                  id="password"
                  name="password"
                  type={showPassword ? "text" : "password"}
                  autoComplete="new-password"
                  required
                  disabled={isSubmitting}
                  value={password}
                  onChange={(e) => {
                    setPassword(e.target.value);
                    if (errorMessage) setErrorMessage(null);
                  }}
                  placeholder="Minimum 8 characters"
                  maxLength={128}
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

            {/* Confirm Password */}
            <div>
              <label
                htmlFor="confirmPassword"
                className="block text-xs font-semibold text-main-text uppercase tracking-wider mb-1.5"
              >
                Confirm Password <span className="text-cherry">*</span>
              </label>
              <input
                id="confirmPassword"
                name="confirmPassword"
                type={showPassword ? "text" : "password"}
                autoComplete="new-password"
                required
                disabled={isSubmitting}
                value={confirmPassword}
                onChange={(e) => {
                  setConfirmPassword(e.target.value);
                  if (errorMessage) setErrorMessage(null);
                }}
                placeholder="Re-enter password"
                className="w-full px-3.5 py-2 rounded-lg bg-warm-ivory border border-border-main text-sm text-main-text placeholder:text-muted-text focus:outline-none focus:border-cherry focus:ring-2 focus:ring-cherry/25 transition disabled:opacity-50"
              />
            </div>

            {/* Submit Button */}
            <div className="pt-2">
              <Button
                type="submit"
                variant="primary"
                disabled={isSubmitting}
                className="w-full py-2.5 text-sm font-semibold tracking-wide justify-center shadow-sm"
              >
                {isSubmitting ? (
                  <span className="inline-flex items-center gap-2">
                    <span className="w-4 h-4 border-2 border-white border-t-transparent rounded-full animate-spin" />
                    Creating account...
                  </span>
                ) : (
                  "Create Account"
                )}
              </Button>
            </div>
          </form>

          {/* Social Login Divider */}
          <div className="relative my-6">
            <div className="absolute inset-0 flex items-center">
              <div className="w-full border-t border-border-soft" />
            </div>
            <div className="relative flex justify-center text-xs">
              <span className="bg-card-bg px-2.5 text-muted-text">
                Or continue with
              </span>
            </div>
          </div>

          {/* Google Sign In Button */}
          <Button
            type="button"
            variant="outline"
            onClick={handleGoogleLogin}
            disabled={isSubmitting}
            className="w-full gap-2.5 py-2.5 text-sm font-semibold bg-white shadow-2xs"
          >
            <svg aria-hidden="true" className="w-4 h-4" viewBox="0 0 24 24">
              <path
                fill="#4285F4"
                d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z"
              />
              <path
                fill="#34A853"
                d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"
              />
              <path
                fill="#FBBC05"
                d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.06H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.94l2.85-2.22.81-.63z"
              />
              <path
                fill="#EA4335"
                d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.06l3.66 2.84c.87-2.6 3.3-4.52 6.16-4.52z"
              />
            </svg>
            <span>Sign up with Google</span>
          </Button>

          {/* Login Link */}
          <div className="mt-6 text-center text-xs text-secondary-text">
            Already have an account?{" "}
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
