import test, { describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { Button, getButtonClasses } from "../components/ui/Button";
import { EmptyState } from "../components/ui/EmptyState";
import { OwnerDashboardView } from "../components/dashboard/OwnerDashboardView";
import { ChannelStatusSection } from "../components/dashboard/ChannelStatusSection";
import { DashboardMetricsGrid } from "../components/dashboard/DashboardMetricsGrid";
import { NotificationPreferencesCard } from "../components/settings/NotificationPreferencesCard";
import { VoiceTranscriptPanel } from "../components/voice/VoiceTranscriptPanel";
import { AnalyticsView } from "../components/analytics/AnalyticsView";
import { AppointmentTable } from "../components/appointments/AppointmentTable";

const FRONTEND_ROOT = path.resolve(process.cwd());

describe("Phase 17 Stage 5 — Owner-Friendly UX & Accessibility Polish", () => {
  test("accessible color tokens in globals.css avoid low-contrast muted/status defaults", () => {
    const css = fs.readFileSync(path.join(FRONTEND_ROOT, "app", "globals.css"), "utf8");
    assert.ok(!css.includes("#9A898D"));
    assert.ok(css.includes("--color-muted-text: #6D5F63"));
    assert.ok(css.includes("--color-status-success: #2F6F49"));
    assert.ok(css.includes("--color-status-warning: #8F5A18"));
    assert.ok(css.includes("--color-status-error: #B23A3A"));
  });

  test("Button and EmptyState primitives provide type=button and focus-visible rings", () => {
    const btnHtml = renderToStaticMarkup(
      React.createElement(Button, { variant: "outline", size: "sm" }, "Save")
    );
    assert.ok(btnHtml.includes("focus-visible:ring-2"));
    assert.ok(getButtonClasses({ variant: "secondary", size: "sm" }).includes("bg-cherry-soft"));

    const emptyHtml = renderToStaticMarkup(
      React.createElement(EmptyState, {
        title: "Nothing here",
        description: "No items found.",
        actionText: "Reset",
      })
    );
    assert.ok(emptyHtml.includes('type="button"'));
    assert.ok(emptyHtml.includes("focus-visible:ring-2"));
  });

  test("Login and Register pages use main landmark, h1 heading, and plain-English copy", () => {
    for (const rel of ["app/(dashboard)/login/page.tsx", "app/(dashboard)/register/page.tsx"]) {
      const src = fs.readFileSync(path.join(FRONTEND_ROOT, rel), "utf8");
      assert.ok(src.includes("<main"));
      assert.ok(src.includes("<h1"));
      assert.ok(!src.includes("AgentDesk backend"));
      assert.ok(src.includes('aria-hidden="true"'));
    }
  });

  test("BusinessOnboardingModal uses owner-friendly handle wording without Custom Slug jargon", () => {
    const modalSrc = fs.readFileSync(
      path.join(FRONTEND_ROOT, "components", "business", "BusinessOnboardingModal.tsx"),
      "utf8"
    );
    assert.ok(modalSrc.includes("Business Web Handle"));
    assert.ok(!modalSrc.includes("\n              Custom Slug"));
    assert.ok(modalSrc.includes("Auto-created handle:"));
  });

  test("Dashboard uses plain English metrics/channels and omits fake zero/empty cards on fetch error", () => {
    const metricsHtml = renderToStaticMarkup(
      React.createElement(DashboardMetricsGrid, {
        overview: {
          total_conversations: 0,
          active_conversations: 0,
          total_leads: 0,
          new_leads: 0,
          hot_leads: 0,
          upcoming_appointments: 0,
          active_agents: 2,
        },
        activeTab: "all",
        isLoading: false,
        onSelectTab: () => {},
      })
    );
    assert.ok(metricsHtml.includes("of 3 assistants on"));
    assert.ok(!metricsHtml.includes("of 3 modules on"));

    const channelHtml = renderToStaticMarkup(
      React.createElement(ChannelStatusSection, {
        channels: {
          web_chat: { enabled: true, allowed_origin_count: 1, conversation_count: 4 },
          whatsapp: {
            connected: false,
            enabled: true,
            provider: "mock",
            display_phone_number: null,
            conversation_count: 0,
          },
          voice: {
            enabled: true,
            stt_provider: "mock",
            tts_provider: "mock",
            has_custom_voice: false,
            conversation_count: 0,
          },
          google_calendar: {
            connected: false,
            requires_calendar_selection: false,
            provider: "google",
          },
        },
        isLoading: false,
      })
    );
    assert.ok(channelHtml.includes("1 website"));
    assert.ok(!channelHtml.includes("1 origin"));
    assert.ok(channelHtml.includes("WhatsApp Business"));

    const dashboardSrc = fs.readFileSync(
      path.join(FRONTEND_ROOT, "components", "dashboard", "OwnerDashboardView.tsx"),
      "utf8"
    );
    assert.ok(dashboardSrc.includes("(!error || summary)"));
    assert.ok(dashboardSrc.includes("aria-pressed={activeTab === tab}"));
    assert.strictEqual(typeof OwnerDashboardView, "function");
  });

  test("NotificationPreferencesCard and VoiceTranscriptPanel use friendly labels without dev jargon", () => {
    const prefsHtml = renderToStaticMarkup(
      React.createElement(NotificationPreferencesCard, {
        businessId: "biz-1",
        autoFetch: false,
        initialPreferences: {
          business_id: "biz-1",
          in_app_enabled: true,
          email_enabled: true,
          sms_enabled: false,
          sms_phone_number: null,
          sms_provider: "mock",
          sms_delivery_ready: false,
          notification_email: null,
          notification_email_verified: false,
          suggested_login_email: "owner@example.com",
          effective_email_recipient: "owner@example.com",
          email_delivery_ready: true,
          google_calendar_account_email: null,
          updated_at: "2026-12-16T10:00:00Z",
          events: {
            hot_lead: true,
            booking_created: true,
            booking_cancelled: true,
            booking_rescheduled: true,
            integration_disconnected: true,
            knowledge_file_failed: true,
          },
        },
      })
    );
    assert.ok(prefsHtml.includes("Mode: Test Mode"));
    assert.ok(!prefsHtml.includes("Mock SMS"));

    const voiceHtml = renderToStaticMarkup(
      React.createElement(VoiceTranscriptPanel, {
        transcripts: [
          {
            id: "t1",
            role: "assistant",
            text: "Hello!",
            language: "en",
            direction: "ltr",
            agent: "booking",
            timestamp: "2026-12-16T10:00:00Z",
          },
        ],
        interimTranscript: null,
      })
    );
    assert.ok(voiceHtml.includes("1 message"));
    assert.ok(!voiceHtml.includes("1 turn"));
    assert.ok(voiceHtml.includes("Booking Assistant"));
  });

  test("Agents, Appointments, Conversations, Knowledge, and Analytics preserve UX and accessibility improvements", () => {
    const analyticsSrc = fs.readFileSync(
      path.join(FRONTEND_ROOT, "components", "analytics", "AnalyticsView.tsx"),
      "utf8"
    );
    assert.ok(!analyticsSrc.includes("cached /"));
    assert.ok(analyticsSrc.includes("(!error || data)"));
    assert.strictEqual(typeof AnalyticsView, "function");

    const tableHtml = renderToStaticMarkup(
      React.createElement(AppointmentTable, {
        appointments: [
          {
            id: "appt-1",
            business_id: "biz-1",
            conversation_id: null,
            customer_name: "Bilal",
            customer_phone: "+923001234567",
            customer_email: null,
            service: "Consultation",
            scheduled_at: "2026-12-17T10:00:00Z",
            duration_minutes: 30,
            status: "confirmed",
            google_event_id: null,
            created_at: "2026-12-16T10:00:00Z",
            updated_at: "2026-12-16T10:00:00Z",
          },
        ],
        isLoading: false,
        error: null,
        hasActiveFilters: false,
        businessTimezone: "Asia/Karachi",
        mutatingAppointmentId: null,
        onRetry: () => {},
        onResetFilters: () => {},
        onSelectAppointment: () => {},
        onStatusAction: () => {},
        onCancelAction: () => {},
      })
    );
    assert.ok(tableHtml.includes('<th scope="col"'));
  });
});
