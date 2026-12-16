import test, { describe, afterEach } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { ApiClient, ApiHttpError } from "../lib/api/client";

describe("Auth Verification & Password Reset Frontend Client & Pages", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("verifyEmail posts 6-digit code with credentials and X-Requested-With header", async () => {
    let capturedUrl = "";
    let capturedInit: RequestInit | undefined;

    globalThis.fetch = async (input, init) => {
      capturedUrl = String(input);
      capturedInit = init;
      return new Response(
        JSON.stringify({
          verified: true,
          message: "Your email has been verified.",
          requires_login: false,
          user: {
            id: "u-1",
            email: "owner@example.com",
            full_name: "Owner",
            verified: true,
            is_active: true,
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    };

    const client = new ApiClient("http://127.0.0.1:8000");
    const res = await client.verifyEmail({ code: "123456" });
    assert.ok(capturedUrl.endsWith("/api/v1/auth/verify-email"));
    assert.strictEqual(capturedInit?.method, "POST");
    assert.strictEqual(capturedInit?.credentials, "include");
    assert.strictEqual(
      new Headers(capturedInit?.headers).get("X-Requested-With"),
      "XMLHttpRequest"
    );
    assert.strictEqual(res.verified, true);
    assert.strictEqual(res.user?.verified, true);
  });

  test("resendVerification surfaces 429 cooldown errors safely", async () => {
    globalThis.fetch = async () => {
      return new Response(
        JSON.stringify({ detail: "Please wait 45 seconds before requesting another verification code." }),
        { status: 429, headers: { "Content-Type": "application/json", "Retry-After": "45" } }
      );
    };

    const client = new ApiClient("http://127.0.0.1:8000");
    await assert.rejects(
      async () => client.resendVerification(),
      (err: unknown) => {
        assert.ok(err instanceof ApiHttpError);
        assert.strictEqual(err.statusCode, 429);
        assert.ok(err.message.includes("45 seconds"));
        return true;
      }
    );
  });

  test("forgotPassword, validateResetToken, and resetPassword call expected endpoints", async () => {
    const calledPaths: string[] = [];

    globalThis.fetch = async (input) => {
      const url = String(input);
      calledPaths.push(url);
      if (url.endsWith("/api/v1/auth/forgot-password")) {
        return new Response(
          JSON.stringify({ message: "If an account with that email address exists, we have sent instructions." }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      if (url.endsWith("/api/v1/auth/reset-password/validate")) {
        return new Response(JSON.stringify({ valid: true, message: null }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({ message: "Your password has been reset successfully." }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    };

    const client = new ApiClient("http://127.0.0.1:8000");
    const fp = await client.forgotPassword({ email: "owner@example.com" });
    assert.ok(fp.message.includes("If an account"));

    const val = await client.validateResetToken({ token: "sample-reset-token-12345" });
    assert.strictEqual(val.valid, true);

    const rp = await client.resetPassword({
      token: "sample-reset-token-12345",
      new_password: "NewPassword123!",
      confirm_password: "NewPassword123!",
    });
    assert.ok(rp.message.includes("reset successfully"));
    assert.strictEqual(calledPaths.length, 3);
  });

  test("AuthContext treats unverified users as requiresVerification and not authenticated", () => {
    const authCtxSource = fs.readFileSync(
      path.join(process.cwd(), "lib", "auth", "AuthContext.tsx"),
      "utf-8"
    );
    assert.ok(authCtxSource.includes("isAuthenticated: Boolean(user && user.verified)"));
    assert.ok(authCtxSource.includes("requiresVerification: Boolean(user && !user.verified)"));
    assert.ok(!authCtxSource.includes("localStorage"));
    assert.ok(!authCtxSource.includes("sessionStorage"));
  });

  test("login, register, verify-email, forgot-password, and reset-password screens implement required flows", () => {
    const loginSource = fs.readFileSync(
      path.join(process.cwd(), "app", "(dashboard)", "login", "page.tsx"),
      "utf-8"
    );
    assert.ok(loginSource.includes('href="/forgot-password"'));
    assert.ok(loginSource.includes('router.replace("/verify-email")'));

    const registerSource = fs.readFileSync(
      path.join(process.cwd(), "app", "(dashboard)", "register", "page.tsx"),
      "utf-8"
    );
    assert.ok(registerSource.includes('router.replace("/verify-email")'));

    const verifySource = fs.readFileSync(
      path.join(process.cwd(), "app", "(dashboard)", "verify-email", "page.tsx"),
      "utf-8"
    );
    assert.ok(verifySource.includes('maxLength={6}'));
    assert.ok(verifySource.includes("Resend code in"));
    assert.ok(verifySource.includes("Use a different account"));

    const forgotSource = fs.readFileSync(
      path.join(process.cwd(), "app", "(dashboard)", "forgot-password", "page.tsx"),
      "utf-8"
    );
    assert.ok(forgotSource.includes("If you signed up using Google"));
    assert.ok(forgotSource.includes("apiClient.forgotPassword"));

    const resetSource = fs.readFileSync(
      path.join(process.cwd(), "app", "(dashboard)", "reset-password", "page.tsx"),
      "utf-8"
    );
    assert.ok(resetSource.includes("Suspense"));
    assert.ok(resetSource.includes("validatePasswordStrength"));
    assert.ok(resetSource.includes("apiClient.resetPassword"));
  });
});
