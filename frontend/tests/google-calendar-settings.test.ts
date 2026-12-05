import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiClient, ApiHttpError } from "../lib/api/client";
import {
  disconnectGoogleCalendar,
  getGoogleCalendarConnectUrl,
  getGoogleCalendarStatus,
  listGoogleCalendars,
  selectGoogleCalendar,
} from "../lib/api/google-calendar";
import { AppointmentStore } from "../lib/appointments/appointment-store";
import { GoogleCalendarStore } from "../lib/appointments/google-calendar-store";
import {
  BookingSettingsView,
  GoogleCalendarDisconnectDialog,
  GoogleCalendarSettingsCard,
} from "../components/appointments";
import {
  formatCalendarAccessRole,
  isWritableCalendarRole,
  mapGoogleCalendarCallbackReason,
  type GoogleCalendarListResponse,
  type GoogleCalendarStatus,
} from "../types/google-calendar";
import type { BusinessBookingSettings } from "../types/appointments";

describe("Frontend Google Calendar Integration Client, Store & UI", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  const disconnectedStatus: GoogleCalendarStatus = {
    connected: false,
    account_email: null,
    selected_calendar_id: null,
    selected_calendar_name: null,
    calendar_provider: "mock",
    requires_calendar_selection: false,
    status_message: "Not connected. Appointments operate in local-only mode.",
  };

  const connectedNeedsSelectStatus: GoogleCalendarStatus = {
    connected: true,
    account_email: "clinic.owner@gmail.com",
    selected_calendar_id: null,
    selected_calendar_name: null,
    calendar_provider: "google",
    requires_calendar_selection: true,
    status_message: "Connected to Google account. Select a target calendar.",
  };

  const connectedSelectedStatus: GoogleCalendarStatus = {
    connected: true,
    account_email: "clinic.owner@gmail.com",
    selected_calendar_id: "dental@group.calendar.google.com",
    selected_calendar_name: "dental@group.calendar.google.com",
    calendar_provider: "google",
    requires_calendar_selection: false,
    status_message: "Connected and calendar selected.",
  };

  const sampleCalendars: GoogleCalendarListResponse = {
    calendars: [
      {
        id: "primary",
        summary: "Personal Primary",
        primary: true,
        time_zone: "Asia/Karachi",
        access_role: "owner",
      },
      {
        id: "dental@group.calendar.google.com",
        summary: "Dental Bookings",
        primary: false,
        time_zone: "Asia/Karachi",
        access_role: "writer",
      },
      {
        id: "holidays@group.v.calendar.google.com",
        summary: "Holidays",
        primary: false,
        time_zone: "Asia/Karachi",
        access_role: "reader",
      },
    ],
    selected_calendar_id: "dental@group.calendar.google.com",
  };

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("API helpers call exact Google Calendar endpoints without client business_id injection", async () => {
    const calls: Array<{ url: string; method: string; body?: string }> = [];

    globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method || "GET";
      const body = typeof init?.body === "string" ? init.body : undefined;
      calls.push({ url, method, body });

      if (url.includes("/google-calendar/connect")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              authorization_url:
                "https://accounts.google.com/o/oauth2/v2/auth?state=abc",
              expires_in_seconds: 600,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.endsWith("/google-calendar/status")) {
        return Promise.resolve(
          new Response(JSON.stringify(disconnectedStatus), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      if (url.endsWith("/google-calendar/calendars")) {
        return Promise.resolve(
          new Response(JSON.stringify(sampleCalendars), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      if (url.endsWith("/google-calendar/select")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              connected: true,
              account_email: "clinic.owner@gmail.com",
              selected_calendar_id: "dental@group.calendar.google.com",
              selected_calendar_name: "Dental Bookings",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.endsWith("/google-calendar/disconnect")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              connected: false,
              disconnected: true,
              message:
                "Google Calendar disconnected. Existing local appointments are preserved.",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      return Promise.resolve(new Response("{}", { status: 404 }));
    };

    const connectRes = await getGoogleCalendarConnectUrl({
      client: mockClient,
      callbackMode: "redirect",
    });
    assert.ok(connectRes.authorization_url.startsWith("https://accounts.google.com/"));

    const statusRes = await getGoogleCalendarStatus({ client: mockClient });
    assert.strictEqual(statusRes.connected, false);

    const calList = await listGoogleCalendars({ client: mockClient });
    assert.strictEqual(calList.calendars.length, 3);

    const selected = await selectGoogleCalendar(
      { calendar_id: " dental@group.calendar.google.com " },
      { client: mockClient }
    );
    assert.strictEqual(selected.selected_calendar_id, "dental@group.calendar.google.com");
    assert.strictEqual(calls[3].body, JSON.stringify({ calendar_id: "dental@group.calendar.google.com" }));
    assert.ok(!calls[3].body!.includes("business_id"));

    const disconnected = await disconnectGoogleCalendar({ client: mockClient });
    assert.strictEqual(disconnected.disconnected, true);

    assert.ok(calls[0].url.includes("/api/v1/integrations/google-calendar/connect"));
    assert.ok(calls[0].url.includes("callback_mode=redirect"));
  });

  test("store connects, redirects safely, rejects untrusted redirect URLs, and blocks duplicate connect", async () => {
    let resolveConnect!: (res: Response) => void;
    let fetchCount = 0;

    globalThis.fetch = () => {
      fetchCount += 1;
      return new Promise<Response>((resolve) => {
        resolveConnect = resolve;
      });
    };

    const store = new GoogleCalendarStore({
      client: mockClient,
      businessId: "biz-1",
    });
    let redirectedTo: string | null = null;

    const p1 = store.startConnect((url) => {
      redirectedTo = url;
    });
    assert.strictEqual(store.getSnapshot().isConnecting, true);

    // Duplicate click while connecting is ignored
    const p2 = await store.startConnect(() => {});
    assert.strictEqual(p2, null);
    assert.strictEqual(fetchCount, 1);

    resolveConnect(
      new Response(
        JSON.stringify({
          authorization_url:
            "https://accounts.google.com/o/oauth2/v2/auth?client_id=cid&state=st1",
          expires_in_seconds: 600,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      )
    );
    const urlResult = await p1;
    assert.strictEqual(
      redirectedTo,
      "https://accounts.google.com/o/oauth2/v2/auth?client_id=cid&state=st1"
    );
    assert.strictEqual(urlResult, redirectedTo);
    assert.strictEqual(store.getSnapshot().isConnecting, false);

    // Untrusted non-Google authorization_url must fail safely without redirecting
    globalThis.fetch = () =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            authorization_url: "https://evil.example.com/phish",
            expires_in_seconds: 600,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      );
    let evilRedirect = false;
    const blocked = await store.startConnect(() => {
      evilRedirect = true;
    });
    assert.strictEqual(blocked, null);
    assert.strictEqual(evilRedirect, false);
    assert.ok(store.getSnapshot().actionError?.includes("untrusted"));
  });

  test("store handles selection refresh, disconnect clearing, tenant switch cache wipe, and API errors", async () => {
    let currentStatus: GoogleCalendarStatus = connectedNeedsSelectStatus;

    globalThis.fetch = (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/google-calendar/status")) {
        return Promise.resolve(
          new Response(JSON.stringify(currentStatus), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      if (url.endsWith("/google-calendar/calendars")) {
        return Promise.resolve(
          new Response(JSON.stringify(sampleCalendars), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      if (url.endsWith("/google-calendar/select")) {
        currentStatus = connectedSelectedStatus;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              connected: true,
              account_email: "clinic.owner@gmail.com",
              selected_calendar_id: "dental@group.calendar.google.com",
              selected_calendar_name: "Dental Bookings",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.endsWith("/google-calendar/disconnect")) {
        currentStatus = disconnectedStatus;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              connected: false,
              disconnected: true,
              message:
                "Google Calendar disconnected. Existing local appointments are preserved.",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      return Promise.resolve(new Response("{}", { status: 404 }));
    };

    const store = new GoogleCalendarStore({
      client: mockClient,
      businessId: "biz-alpha",
    });
    await store.fetchStatus({ loadCalendarsIfConnected: true });
    await store.fetchCalendars();
    assert.strictEqual(store.getSnapshot().status?.connected, true);
    assert.strictEqual(store.getSnapshot().calendars.length, 3);

    // Select calendar -> refreshes status
    await store.selectCalendar("dental@group.calendar.google.com");
    assert.strictEqual(
      store.getSnapshot().status?.selected_calendar_id,
      "dental@group.calendar.google.com"
    );
    assert.strictEqual(store.getSnapshot().status?.requires_calendar_selection, false);
    assert.ok(store.getSnapshot().actionSuccess?.includes("Dental Bookings"));

    // Disconnect -> clears calendars and refreshes status
    await store.disconnect();
    assert.strictEqual(store.getSnapshot().status?.connected, false);
    assert.strictEqual(store.getSnapshot().calendars.length, 0);

    // Switch tenant wipes state completely
    await store.fetchStatus();
    store.setBusinessId("biz-beta");
    assert.strictEqual(store.getBusinessId(), "biz-beta");
    assert.strictEqual(store.getSnapshot().status, null);
    assert.strictEqual(store.getSnapshot().calendars.length, 0);

    // API failure on disconnect propagates and surfaces error without clearing status
    globalThis.fetch = () =>
      Promise.resolve(
        new Response(
          JSON.stringify({ detail: "Temporary calendar backend error." }),
          { status: 503, headers: { "Content-Type": "application/json" } }
        )
      );
    await assert.rejects(
      () => store.disconnect(),
      (err: unknown) => err instanceof ApiHttpError && err.status === 503
    );
    assert.strictEqual(
      store.getSnapshot().actionError,
      "Temporary calendar backend error."
    );
  });

  test("renders disconnected, loading, error, connected, calendar select, and disconnect confirmation states without token leakage", async () => {
    // Helper coverage
    assert.strictEqual(isWritableCalendarRole("owner"), true);
    assert.strictEqual(isWritableCalendarRole("writer"), true);
    assert.strictEqual(isWritableCalendarRole("reader"), false);
    assert.strictEqual(isWritableCalendarRole("freeBusyReader"), false);
    assert.strictEqual(formatCalendarAccessRole("writer"), "Read & Write");
    assert.ok(mapGoogleCalendarCallbackReason("consent_denied").includes("cancelled"));
    assert.ok(
      mapGoogleCalendarCallbackReason("missing_refresh_token").includes("offline")
    );

    // 1. Disconnected UI
    const disconnectedStore = new GoogleCalendarStore({
      client: mockClient,
      businessId: "biz-1",
    });
    (disconnectedStore as unknown as { state: unknown }).state = {
      ...disconnectedStore.getSnapshot(),
      status: disconnectedStatus,
    };
    const disconnectedHtml = renderToStaticMarkup(
      React.createElement(GoogleCalendarSettingsCard, {
        businessId: "biz-1",
        store: disconnectedStore,
        autoFetch: false,
      })
    );
    assert.ok(disconnectedHtml.includes("Not Connected"));
    assert.ok(disconnectedHtml.includes("Connect Google Calendar"));
    assert.ok(!disconnectedHtml.includes("refresh_token"));

    // 2. Loading skeleton & status error UI
    const loadingStore = new GoogleCalendarStore({
      client: mockClient,
      businessId: "biz-1",
    });
    (loadingStore as unknown as { state: unknown }).state = {
      ...loadingStore.getSnapshot(),
      isLoadingStatus: true,
    };
    const loadingHtml = renderToStaticMarkup(
      React.createElement(GoogleCalendarSettingsCard, {
        businessId: "biz-1",
        store: loadingStore,
        autoFetch: false,
      })
    );
    assert.ok(loadingHtml.includes('aria-busy="true"'));

    const errorStore = new GoogleCalendarStore({
      client: mockClient,
      businessId: "biz-1",
    });
    (errorStore as unknown as { state: unknown }).state = {
      ...errorStore.getSnapshot(),
      statusError: "Service temporarily unavailable",
    };
    const errorHtml = renderToStaticMarkup(
      React.createElement(GoogleCalendarSettingsCard, {
        businessId: "biz-1",
        store: errorStore,
        autoFetch: false,
        callbackNotice: { status: "error", reason: "missing_refresh_token" },
      })
    );
    assert.ok(errorHtml.includes("Unable to load Google Calendar status"));
    assert.ok(errorHtml.includes("Service temporarily unavailable"));
    assert.ok(errorHtml.includes("Google did not grant offline calendar access"));

    // 3. Connected + calendars list (writable vs disabled read-only) + callback success
    const connectedStore = new GoogleCalendarStore({
      client: mockClient,
      businessId: "biz-1",
    });
    (connectedStore as unknown as { state: unknown }).state = {
      ...connectedStore.getSnapshot(),
      status: connectedSelectedStatus,
      calendars: sampleCalendars.calendars,
    };
    const connectedHtml = renderToStaticMarkup(
      React.createElement(GoogleCalendarSettingsCard, {
        businessId: "biz-1",
        store: connectedStore,
        autoFetch: false,
        callbackNotice: { status: "connected" },
      })
    );
    assert.ok(connectedHtml.includes("Connected"));
    assert.ok(connectedHtml.includes("clinic.owner@gmail.com"));
    assert.ok(connectedHtml.includes("Dental Bookings (Read &amp; Write)"));
    assert.ok(connectedHtml.includes("Holidays (Read-Only)"));
    assert.ok(connectedHtml.includes("Save Calendar"));
    assert.ok(connectedHtml.includes("Disconnect"));
    assert.ok(connectedHtml.includes("Google Calendar account authorized"));
    assert.ok(!connectedHtml.includes("refresh_token"));
    assert.ok(!connectedHtml.includes("access_token"));

    // 4. Disconnect confirmation dialog + error display
    const dialogHtml = renderToStaticMarkup(
      React.createElement(GoogleCalendarDisconnectDialog, {
        accountEmail: "clinic.owner@gmail.com",
        selectedCalendarName: "Dental Bookings",
        isOpen: true,
        isDisconnecting: false,
        error: "Unable to reach server.",
        onConfirm: () => {},
        onCancel: () => {},
      })
    );
    assert.ok(dialogHtml.includes("Disconnect Google Calendar"));
    assert.ok(dialogHtml.includes("existing local appointments"));
    assert.ok(dialogHtml.includes("historical Google Calendar events"));
    assert.ok(dialogHtml.includes("Confirm Disconnect"));
    assert.ok(dialogHtml.includes("Go Back"));
    assert.ok(dialogHtml.includes("Unable to reach server."));

    // 5. Existing BookingSettingsView still renders all Phase 9 settings alongside Google Calendar section
    const apptStore = new AppointmentStore({
      client: mockClient,
      businessId: "biz-1",
    });
    const sampleBookingSettings: BusinessBookingSettings = {
      business_id: "biz-1",
      timezone: "Asia/Karachi",
      default_appointment_duration_minutes: 30,
      operating_hours: {
        monday: { is_open: true, intervals: [{ open: "09:00", close: "17:00" }] },
        tuesday: { is_open: true, intervals: [{ open: "09:00", close: "17:00" }] },
        wednesday: { is_open: false, intervals: [] },
        thursday: { is_open: false, intervals: [] },
        friday: { is_open: false, intervals: [] },
        saturday: { is_open: false, intervals: [] },
        sunday: { is_open: false, intervals: [] },
      },
      updated_at: "2026-12-04T10:00:00Z",
    };
    (apptStore as unknown as { state: { bookingSettings: unknown } }).state = {
      ...apptStore.getSnapshot(),
      bookingSettings: {
        data: sampleBookingSettings,
        isLoading: false,
        error: null,
        errorStatus: null,
        isStale: false,
        updatedAt: Date.now(),
      },
    };
    const fullSettingsHtml = renderToStaticMarkup(
      React.createElement(BookingSettingsView, {
        businessId: "biz-1",
        businessName: "Smile Dental",
        store: apptStore,
        calendarStore: connectedStore,
        autoFetch: false,
      })
    );
    assert.ok(fullSettingsHtml.includes("Booking Settings"));
    assert.ok(fullSettingsHtml.includes("Business Timezone (IANA)"));
    assert.ok(fullSettingsHtml.includes("Save Booking Settings"));
    assert.ok(fullSettingsHtml.includes("Google Calendar Integration"));
    assert.ok(fullSettingsHtml.includes("clinic.owner@gmail.com"));
  });
});
