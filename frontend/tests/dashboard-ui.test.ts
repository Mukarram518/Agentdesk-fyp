import test, { describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  ChannelStatusSection,
  DashboardMetricsGrid,
  OwnerDashboardView,
  RecentConversationsCard,
  RecentLeadsCard,
  SetupReadinessSection,
  UpcomingAppointmentsCard,
} from "../components/dashboard";
import { ApiClient } from "../lib/api/client";
import { DashboardStore } from "../lib/dashboard/dashboard-store";
import type { DashboardSummaryResponse } from "../types/dashboard";

const populatedSummary: DashboardSummaryResponse = {
  business_id: "biz-1",
  business_name: "Apex Books",
  business_timezone: "Asia/Karachi",
  overview: {
    total_conversations: 14,
    active_conversations: 2,
    total_leads: 6,
    new_leads: 3,
    hot_leads: 2,
    upcoming_appointments: 1,
    active_agents: 2,
  },
  recent_conversations: [
    {
      id: "conv-ur-1",
      business_id: "biz-1",
      channel: "whatsapp",
      language: "ur",
      status: "completed",
      started_at: "2026-12-14T08:00:00Z",
      message_count: 4,
      last_message_preview: "گیارہویں کلاس کی ریاضی کی کتاب دستیاب ہے۔",
      last_message_at: "2026-12-14T08:04:00Z",
    },
    {
      id: "conv-en-2",
      business_id: "biz-1",
      channel: "web",
      language: "en",
      status: "active",
      started_at: "2026-12-14T09:00:00Z",
      message_count: 2,
      last_message_preview: "Yes, we deliver across Lahore.",
      last_message_at: "2026-12-14T09:01:00Z",
    },
  ],
  recent_leads: [
    {
      id: "lead-1",
      business_id: "biz-1",
      conversation_id: "conv-ur-1",
      name: "Bilal Ahmed",
      contact: "+923009876543",
      need: "گیارہویں کلاس کی کتابیں درکار ہیں",
      score: "hot",
      status: "new",
      source_channel: "whatsapp",
      created_at: "2026-12-14T08:05:00Z",
    },
  ],
  upcoming_appointments: [
    {
      id: "appt-1",
      business_id: "biz-1",
      conversation_id: "conv-en-2",
      customer_name: "Ayesha Khan",
      customer_phone: "+923001112233",
      customer_email: null,
      scheduled_at: "2026-12-20T10:00:00Z",
      duration_minutes: 30,
      service: "Bookstore Consultation",
      status: "confirmed",
    },
  ],
  knowledge: {
    faq_count: 5,
    document_count: 2,
    ready_document_count: 2,
    processing_document_count: 0,
    failed_document_count: 0,
    chunk_count: 18,
    is_ready: true,
  },
  agents: {
    chat_enabled: true,
    lead_enabled: true,
    voice_enabled: false,
    tone: "friendly",
    language_priority: ["ur", "en"],
    has_custom_greeting: true,
    has_custom_voice: false,
  },
  channels: {
    web_chat: { enabled: true, allowed_origin_count: 2, conversation_count: 8 },
    whatsapp: {
      enabled: true,
      connected: true,
      display_phone_number: "+92 300 1234567",
      provider: "mock",
      conversation_count: 5,
    },
    voice: {
      enabled: false,
      stt_provider: "mock",
      tts_provider: "mock",
      has_custom_voice: false,
      conversation_count: 1,
    },
    google_calendar: {
      connected: true,
      requires_calendar_selection: false,
      provider: "mock",
    },
  },
  setup: {
    knowledge_ready: true,
    channel_ready: true,
    agent_configured: true,
    booking_hours_configured: true,
  },
  generated_at: "2026-12-14T09:05:00Z",
};

function makeHydratedStore(
  businessId: string,
  stateOverride: Partial<ReturnType<DashboardStore["getSnapshot"]>>
): DashboardStore {
  const store = new DashboardStore({
    client: new ApiClient("http://127.0.0.1:8000"),
    businessId,
  });
  (
    store as unknown as {
      state: ReturnType<DashboardStore["getSnapshot"]>;
      getServerSnapshot: typeof store.getSnapshot;
    }
  ).state = {
    ...store.getSnapshot(),
    ...stateOverride,
  };
  (
    store as unknown as {
      getServerSnapshot: typeof store.getSnapshot;
    }
  ).getServerSnapshot = store.getSnapshot;
  return store;
}

describe("Frontend Owner Dashboard UI (Phase 14)", () => {
  test("OwnerDashboardView renders real DB counts, Urdu RTL + English LTR items, links, and live channel statuses", () => {
    const store = makeHydratedStore("biz-1", {
      summary: populatedSummary,
      isLoading: false,
      error: null,
      isForbidden: false,
    });

    const html = renderToStaticMarkup(
      React.createElement(OwnerDashboardView, {
        businessId: "biz-1",
        businessName: "Apex Books",
        businessRole: "owner",
        isLoadingBusiness: false,
        businessError: null,
        store,
        autoFetch: false,
        onOpenPreviewChat: () => {},
      })
    );

    // Metrics
    assert.ok(html.includes('data-testid="metric-total-conversations">14<'));
    assert.ok(html.includes('data-testid="metric-total-leads">6<'));
    assert.ok(html.includes('data-testid="metric-upcoming-appointments">1<'));
    assert.ok(html.includes('data-testid="metric-active-agents">2<'));
    assert.ok(html.includes("2 active right now"));
    assert.ok(html.includes("3 new · 2 hot"));

    // Recent conversations (RTL + LTR + detail links)
    assert.ok(html.includes('href="/conversations/conv-ur-1"'));
    assert.ok(html.includes('href="/conversations/conv-en-2"'));
    assert.ok(html.includes('href="/conversations"'));
    assert.ok(html.includes('dir="rtl"'));
    assert.ok(html.includes('dir="ltr"'));
    assert.ok(html.includes("گیارہویں کلاس کی ریاضی کی کتاب دستیاب ہے۔"));
    assert.ok(html.includes("Yes, we deliver across Lahore."));

    // Recent leads
    assert.ok(html.includes("Bilal Ahmed"));
    assert.ok(html.includes("Hot"));
    assert.ok(html.includes("New"));
    assert.ok(html.includes('href="/leads"'));

    // Upcoming appointments
    assert.ok(html.includes("Ayesha Khan"));
    assert.ok(html.includes("Bookstore Consultation"));
    assert.ok(html.includes('href="/appointments"'));
    assert.ok(html.includes('href="/appointments/settings"'));

    // Live channel statuses & setup readiness links
    assert.ok(html.includes("+92 300 1234567"));
    assert.ok(html.includes("Google Calendar Synced"));
    assert.ok(html.includes("5 FAQs · 2/2 docs indexed"));
    assert.ok(html.includes("Tone: Friendly · UR → EN"));
    assert.ok(html.includes('href="/knowledge"'));
    assert.ok(html.includes('href="/settings"'));
    assert.ok(html.includes('href="/agents"'));
    assert.ok(html.includes('href="/voice"'));
  });

  test("OwnerDashboardView renders onboarding, empty states, loading state, error banner, and non-owner notice", () => {
    // 1. No active business -> onboarding CTA
    const noBizHtml = renderToStaticMarkup(
      React.createElement(OwnerDashboardView, {
        businessId: null,
        businessName: null,
        isLoadingBusiness: false,
        businessError: null,
        onOpenOnboarding: () => {},
        autoFetch: false,
      })
    );
    assert.ok(noBizHtml.includes("Start Configuration"));
    assert.ok(noBizHtml.includes("No conversations yet"));
    assert.ok(noBizHtml.includes("No leads captured yet"));
    assert.ok(noBizHtml.includes("No upcoming bookings"));

    // 2. Non-owner restriction
    const staffHtml = renderToStaticMarkup(
      React.createElement(OwnerDashboardView, {
        businessId: "biz-1",
        businessName: "Apex Books",
        businessRole: "member",
        isLoadingBusiness: false,
        businessError: null,
        autoFetch: false,
      })
    );
    assert.ok(staffHtml.includes('data-testid="dashboard-owner-only-notice"'));
    assert.ok(staffHtml.includes("Owner Authorization Required"));
    assert.ok(!staffHtml.includes('data-testid="metric-total-conversations"'));

    // 3. Error banner + Retry
    const errStore = makeHydratedStore("biz-1", {
      summary: null,
      isLoading: false,
      error: "Unable to load your workspace overview right now.",
      isForbidden: false,
    });
    const errHtml = renderToStaticMarkup(
      React.createElement(OwnerDashboardView, {
        businessId: "biz-1",
        businessName: "Apex Books",
        businessRole: "owner",
        isLoadingBusiness: false,
        businessError: null,
        store: errStore,
        autoFetch: false,
      })
    );
    assert.ok(errHtml.includes('data-testid="dashboard-error-banner"'));
    assert.ok(errHtml.includes("Unable to load your workspace overview right now."));
    assert.ok(errHtml.includes("Retry"));
  });

  test("Standalone dashboard cards and page wiring preserve Preview Chat and clean defaults", () => {
    const metricsHtml = renderToStaticMarkup(
      React.createElement(DashboardMetricsGrid, {
        overview: null,
        activeTab: "all",
        isLoading: true,
        onSelectTab: () => {},
      })
    );
    assert.ok(metricsHtml.includes("…"));

    const convEmpty = renderToStaticMarkup(
      React.createElement(RecentConversationsCard, {
        conversations: [],
        totalCount: 0,
        isLoading: false,
        canPreviewChat: true,
        onPreviewChat: () => {},
      })
    );
    assert.ok(convEmpty.includes("Preview chat interface"));

    const leadsEmpty = renderToStaticMarkup(
      React.createElement(RecentLeadsCard, {
        leads: [],
        totalCount: 0,
        isLoading: false,
      })
    );
    assert.ok(leadsEmpty.includes("Open Leads Inbox"));

    const apptEmpty = renderToStaticMarkup(
      React.createElement(UpcomingAppointmentsCard, {
        appointments: [],
        upcomingCount: 0,
        timezone: "Asia/Karachi",
        isLoading: false,
      })
    );
    assert.ok(apptEmpty.includes("Configure booking hours"));

    const channelHtml = renderToStaticMarkup(
      React.createElement(ChannelStatusSection, {
        channels: populatedSummary.channels,
        isLoading: false,
      })
    );
    assert.ok(channelHtml.includes("Paused"));
    assert.ok(channelHtml.includes("Connected"));

    const readinessHtml = renderToStaticMarkup(
      React.createElement(SetupReadinessSection, {
        knowledge: populatedSummary.knowledge,
        agents: populatedSummary.agents,
        setup: populatedSummary.setup,
      })
    );
    assert.ok(readinessHtml.includes("Booking hours configured"));

    // Verify dashboard page integrates OwnerDashboardView, Preview Chat, Modal, and activeItem="dashboard"
    const pagePath = path.join(process.cwd(), "app", "(dashboard)", "page.tsx");
    const pageSource = fs.readFileSync(pagePath, "utf-8");
    assert.ok(pageSource.includes('activeItem="dashboard"'));
    assert.ok(pageSource.includes("OwnerDashboardView"));
    assert.ok(pageSource.includes("Preview Chat"));
    assert.ok(pageSource.includes("ChatPreviewDrawer"));
    assert.ok(pageSource.includes("BusinessOnboardingModal"));
    assert.ok(pageSource.includes("Workspace Settings"));
  });
});
