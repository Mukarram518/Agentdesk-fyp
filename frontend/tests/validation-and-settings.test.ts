import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiClient } from "../lib/api/client";
import { BusinessNotificationSettingsCard } from "../components/settings/BusinessNotificationSettingsCard";
import {
  normalizePakistaniPhone,
  validateAndNormalizeEmail,
  validateAppointmentDuration,
  validateKnowledgeTags,
  validatePasswordStrength,
  validateVoiceId,
} from "../lib/validation/validators";
import { validateWhatsAppConnectDraft } from "../types/whatsapp";
import type { BusinessNotificationSettings } from "../types/business";

describe("Phase 17 Stage 1 Frontend Validators", () => {
  test("email validator trims, lowercases, checks length <= 254 and rejects bad inputs", () => {
    const valid = validateAndNormalizeEmail("  Owner.Name+Alerts@Clinic.PK  ");
    assert.strictEqual(valid.isValid, true);
    assert.strictEqual(valid.normalized, "owner.name+alerts@clinic.pk");
    assert.strictEqual(valid.error, null);

    // 254 char boundary valid
    const local64 = "a".repeat(64);
    const domain = `${"b".repeat(63)}.${"c".repeat(63)}.${"d".repeat(57)}.com`;
    const maxEmail = `${local64}@${domain}`;
    assert.strictEqual(maxEmail.length, 254);
    assert.strictEqual(validateAndNormalizeEmail(maxEmail).isValid, true);

    const tooLong = `x${maxEmail}`;
    assert.strictEqual(tooLong.length, 255);
    assert.strictEqual(validateAndNormalizeEmail(tooLong).isValid, false);

    for (const bad of [
      "",
      "   ",
      "missing-at.com",
      "user name@example.com",
      "user@domain",
      "user@domain..com",
      ".user@example.com",
      "user.@example.com",
      "bad\n@example.com",
    ]) {
      const res = validateAndNormalizeEmail(bad);
      assert.strictEqual(res.isValid, false, `Expected '${bad}' to be rejected`);
    }
  });

  test("password validator enforces 8-128 chars, 4 character classes, and whitespace safety", () => {
    assert.strictEqual(validatePasswordStrength("Aa1!aaaa"), null);
    assert.strictEqual(validatePasswordStrength("Aa1!" + "x".repeat(124)), null);

    assert.ok(validatePasswordStrength("Aa1!aaa")); // 7 chars
    assert.ok(validatePasswordStrength("Aa1!" + "x".repeat(125))); // 129 chars
    assert.ok(validatePasswordStrength("aa1!aaaa")); // missing uppercase
    assert.ok(validatePasswordStrength("AA1!AAAA")); // missing lowercase
    assert.ok(validatePasswordStrength("Aa!aaaaa")); // missing number
    assert.ok(validatePasswordStrength("Aa1aaaaa")); // missing special char
    assert.ok(validatePasswordStrength(" Aa1!aaaa")); // leading space
    assert.ok(validatePasswordStrength("Aa1!aaaa ")); // trailing space
    assert.ok(validatePasswordStrength("        ")); // whitespace only
  });

  test("Pakistani mobile phone validator accepts recognized mobile formats & Unicode digits and rejects landlines/invalid prefixes/lengths", () => {
    const validCases = [
      "+923001234567",
      "+92 300 1234567",
      "+92 (321) 987-6543",
      "03001234567",
      "0300-1234567",
      "(0333) 123-4567",
      "923451234567",
      "0092 312 1234567",
      "۰۳۰۰-۱۲۳۴۵۶۷", // Urdu digits
      "٠٣٠٠١٢٣٤٥٦٧", // Arabic-Indic digits
    ];
    for (const input of validCases) {
      const res = normalizePakistaniPhone(input);
      assert.strictEqual(res.isValid, true, `Expected '${input}' to be valid: ${res.error}`);
      assert.ok(res.normalized?.startsWith("+923"));
      assert.strictEqual(res.normalized?.length, 13);
    }
    assert.strictEqual(normalizePakistaniPhone("۰۳۰۰-۱۲۳۴۵۶۷").normalized, "+923001234567");
    assert.strictEqual(normalizePakistaniPhone("0092 321 7654321").normalized, "+923217654321");

    for (const bad of [
      "",
      "   ",
      "02112345678", // Karachi landline (10 national digits)
      "021-12345678",
      "+922112345678",
      "042-35761234", // Lahore landline
      "051-1234567", // Islamabad landline
      "+92511234567",
      "04001234567", // invalid non-3 prefix
      "+924001234567",
      "01001234567",
      "00921001234567",
      "0300123456", // 9 national digits
      "+92300123456",
      "030012345678", // 11 national digits
      "+9230012345678",
      "+9203001234567", // extra leading 0
      "+14155552671", // non-PK
      "00000000000",
      "3001234567", // ambiguous bare 10 digits without prefix
      "+92-300-123+45",
      "0300(1234567",
    ]) {
      const res = normalizePakistaniPhone(bad);
      assert.strictEqual(res.isValid, false, `Expected '${bad}' to fail`);
    }

    // International WhatsApp E.164 display numbers remain supported separately
    const intlWa = validateWhatsAppConnectDraft({
      phoneNumberId: "109876543210987",
      wabaId: "",
      displayPhoneNumber: "+1 650 555 0000",
      accessToken: "EAAG_valid_token_12345",
    });
    assert.strictEqual(intlWa.error, null);
    assert.strictEqual(intlWa.payload?.display_phone_number, "+1 650 555 0000");

    // Local Pakistani landline entered into WhatsApp display field is rejected
    const landlineWa = validateWhatsAppConnectDraft({
      phoneNumberId: "109876543210987",
      wabaId: "",
      displayPhoneNumber: "021-12345678",
      accessToken: "EAAG_valid_token_12345",
    });
    assert.ok(landlineWa.error);
  });

  test("voice_id, FAQ tags, and duration validators match backend bounds", () => {
    assert.strictEqual(validateVoiceId("").isValid, true);
    assert.strictEqual(validateVoiceId("21m00Tcm4TlvDq8ikWAM").isValid, true);
    assert.strictEqual(validateVoiceId("a").isValid, false);
    assert.strictEqual(validateVoiceId("bad/voice!").isValid, false);

    const parsedTags = validateKnowledgeTags("Hours, hours, Pricing , اردو ");
    assert.strictEqual(parsedTags.isValid, true);
    assert.deepStrictEqual(parsedTags.tags, ["Hours", "Pricing", "اردو"]);

    const tooManyTags = Array.from({ length: 21 }, (_, idx) => `tag${idx}`).join(", ");
    assert.strictEqual(validateKnowledgeTags(tooManyTags).isValid, false);
    assert.strictEqual(validateKnowledgeTags("x".repeat(51)).isValid, false);

    assert.strictEqual(validateAppointmentDuration(1), null);
    assert.strictEqual(validateAppointmentDuration(1440), null);
    assert.ok(validateAppointmentDuration(0));
    assert.ok(validateAppointmentDuration(1441));
  });
});

describe("Phase 17 Stage 1 BusinessNotificationSettingsCard & API Client", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("renders independent login, notification, and calendar emails plus unverified state cleanly", () => {
    const unverifiedSettings: BusinessNotificationSettings = {
      business_id: "biz-1",
      notification_email: "alerts@clinic.pk",
      notification_email_verified: false,
      notification_email_verified_at: null,
      suggested_login_email: "owner@example.com",
      effective_recipient_email: null,
      delivery_enabled: false,
      verification_required: true,
      pending_verification: true,
      google_calendar_account_email: "calendar-ops@gmail.com",
      updated_at: "2026-12-16T10:00:00Z",
    };

    const html = renderToStaticMarkup(
      React.createElement(BusinessNotificationSettingsCard, {
        businessId: "biz-1",
        businessName: "Karachi Smile Clinic",
        client: mockClient,
        autoFetch: false,
        initialSettings: unverifiedSettings,
      })
    );

    assert.ok(html.includes("owner@example.com"));
    assert.ok(html.includes("alerts@clinic.pk"));
    assert.ok(html.includes("calendar-ops@gmail.com"));
    assert.ok(html.includes("Verification Required"));
    assert.ok(html.includes("Send Verification Email"));
  });

  test("ApiClient notification endpoints use expected paths and payloads", async () => {
    const calls: Array<{ url: string; method: string; body?: string }> = [];

    globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method || "GET";
      const body = typeof init?.body === "string" ? init.body : undefined;
      calls.push({ url, method, body });

      if (url.endsWith("/notification-email/send-verification")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              sent: true,
              recipient_email: "alerts@clinic.pk",
              expires_in_minutes: 30,
              message: "Verification email sent.",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }

      return Promise.resolve(
        new Response(
          JSON.stringify({
            business_id: "biz-1",
            notification_email: "alerts@clinic.pk",
            notification_email_verified: true,
            notification_email_verified_at: "2026-12-16T10:05:00Z",
            suggested_login_email: "owner@example.com",
            effective_recipient_email: "alerts@clinic.pk",
            delivery_enabled: true,
            verification_required: false,
            pending_verification: false,
            google_calendar_account_email: null,
            updated_at: "2026-12-16T10:05:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      );
    };

    await mockClient.getNotificationSettings();
    await mockClient.updateNotificationSettings({ notification_email: "alerts@clinic.pk" });
    await mockClient.sendNotificationEmailVerification();
    await mockClient.verifyNotificationEmail({ token: "sample_token_12345678" });

    assert.strictEqual(calls.length, 4);
    assert.strictEqual(calls[0].method, "GET");
    assert.ok(calls[0].url.endsWith("/api/v1/businesses/current/notification-settings"));
    assert.strictEqual(calls[1].method, "PATCH");
    assert.strictEqual(calls[1].body, JSON.stringify({ notification_email: "alerts@clinic.pk" }));
    assert.strictEqual(calls[2].method, "POST");
    assert.ok(calls[2].url.endsWith("/api/v1/businesses/current/notification-email/send-verification"));
    assert.strictEqual(calls[3].method, "POST");
    assert.strictEqual(calls[3].body, JSON.stringify({ token: "sample_token_12345678" }));
  });
});
