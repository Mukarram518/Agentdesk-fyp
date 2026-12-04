import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiClient } from "../lib/api/client";
import {
  AppointmentStore,
  buildAppointmentListQueryKey,
  DEFAULT_APPOINTMENT_FILTERS,
} from "../lib/appointments/appointment-store";
import {
  AppointmentsView,
  AppointmentCalendarView,
  AppointmentCancelDialog,
  AppointmentDetailDrawer,
  AppointmentTable,
  BookingSettingsView,
  buildTimezoneAwareIso,
  createEmptyOperatingHours,
  formatAppointmentDateTime,
  validateBookingSettingsDraft,
} from "../components/appointments";
import {
  navItems,
  resolveSidebarActiveItem,
  SidebarNav,
} from "../components/layout/Sidebar";
import type {
  Appointment,
  AppointmentAvailabilityResponse,
  AppointmentListResponse,
  BusinessBookingSettings,
} from "../types/appointments";

describe("Frontend Appointment UI, Option B Controls, Settings & Sidebar", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  const apptConfirmed: Appointment = {
    id: "appt-conf-1",
    business_id: "biz-alpha",
    conversation_id: "conv-1",
    customer_name: "Ali Khan",
    customer_phone: "+923001234567",
    customer_email: null,
    scheduled_at: "2026-12-11T10:00:00Z", // 03:00 PM Asia/Karachi
    duration_minutes: 30,
    service: "Consultation",
    google_event_id: null,
    status: "confirmed",
    created_at: "2026-12-04T09:00:00Z",
    updated_at: "2026-12-04T09:00:00Z",
  };

  const apptUrduPending: Appointment = {
    id: "appt-ur-2",
    business_id: "biz-alpha",
    conversation_id: null,
    customer_name: "علی خان",
    customer_phone: null,
    customer_email: "ali@example.com",
    scheduled_at: "2026-12-11T11:30:00Z", // 04:30 PM Asia/Karachi
    duration_minutes: 45,
    service: "دانتوں کا معائنہ",
    google_event_id: null,
    status: "pending",
    created_at: "2026-12-04T09:15:00Z",
    updated_at: "2026-12-04T09:15:00Z",
  };

  const apptRescheduled: Appointment = {
    ...apptConfirmed,
    id: "appt-resched-3",
    status: "rescheduled",
  };

  const apptCompleted: Appointment = {
    ...apptConfirmed,
    id: "appt-comp-4",
    status: "completed",
  };

  const apptCancelled: Appointment = {
    ...apptConfirmed,
    id: "appt-canc-5",
    status: "cancelled",
  };

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("formats dates in business timezone and builds offset-aware ISO timestamps", () => {
    const karachi = formatAppointmentDateTime(
      "2026-12-11T10:00:00Z",
      "Asia/Karachi"
    );
    assert.ok(karachi.includes("3:00 PM") || karachi.includes("03:00 PM"));

    const utc = formatAppointmentDateTime("2026-12-11T10:00:00Z", "UTC");
    assert.ok(utc.includes("10:00 AM"));

    const built = buildTimezoneAwareIso("2026-12-11", "15:00", "Asia/Karachi");
    assert.strictEqual(built, "2026-12-11T15:00:00+05:00");
  });

  test("renders loading, error/retry, empty, and populated English + Urdu appointment rows", () => {
    const loadingHtml = renderToStaticMarkup(
      React.createElement(AppointmentTable, {
        appointments: [],
        businessTimezone: "Asia/Karachi",
        isLoading: true,
        error: null,
        hasActiveFilters: false,
        mutatingAppointmentId: null,
        onRetry: () => {},
        onResetFilters: () => {},
        onSelectAppointment: () => {},
        onStatusAction: () => {},
        onCancelAction: () => {},
      })
    );
    assert.ok(loadingHtml.includes('aria-busy="true"'));

    const errorHtml = renderToStaticMarkup(
      React.createElement(AppointmentTable, {
        appointments: [],
        businessTimezone: "Asia/Karachi",
        isLoading: false,
        error: "Owner authorization is required.",
        hasActiveFilters: false,
        mutatingAppointmentId: null,
        onRetry: () => {},
        onResetFilters: () => {},
        onSelectAppointment: () => {},
        onStatusAction: () => {},
        onCancelAction: () => {},
      })
    );
    assert.ok(errorHtml.includes('role="alert"'));
    assert.ok(errorHtml.includes("Owner authorization is required."));
    assert.ok(errorHtml.includes("Retry"));

    const emptyHtml = renderToStaticMarkup(
      React.createElement(AppointmentTable, {
        appointments: [],
        businessTimezone: "Asia/Karachi",
        isLoading: false,
        error: null,
        hasActiveFilters: true,
        mutatingAppointmentId: null,
        onRetry: () => {},
        onResetFilters: () => {},
        onSelectAppointment: () => {},
        onStatusAction: () => {},
        onCancelAction: () => {},
      })
    );
    assert.ok(emptyHtml.includes("No appointments match these filters"));
    assert.ok(emptyHtml.includes("Reset filters"));

    const populatedHtml = renderToStaticMarkup(
      React.createElement(AppointmentTable, {
        appointments: [apptConfirmed, apptUrduPending],
        businessTimezone: "Asia/Karachi",
        isLoading: false,
        error: null,
        hasActiveFilters: false,
        mutatingAppointmentId: null,
        onRetry: () => {},
        onResetFilters: () => {},
        onSelectAppointment: () => {},
        onStatusAction: () => {},
        onCancelAction: () => {},
      })
    );
    assert.ok(populatedHtml.includes("Ali Khan"));
    assert.ok(populatedHtml.includes("علی خان"));
    assert.ok(populatedHtml.includes("دانتوں کا معائنہ"));
    assert.ok(populatedHtml.includes('dir="auto"'));
    assert.ok(populatedHtml.includes("Web Chat"));
    assert.ok(populatedHtml.includes("Manual Entry"));
    assert.ok(!populatedHtml.toLowerCase().includes("google calendar"));
  });

  test("AppointmentDetailDrawer enforces Option B transitions strictly", () => {
    const commonProps = {
      businessTimezone: "Asia/Karachi",
      isOpen: true,
      isMutating: false,
      mutationError: null,
      availability: null,
      isAvailabilityLoading: false,
      availabilityError: null,
      onClose: () => {},
      onFetchAvailability: () => {},
      onUpdateAppointment: async () => {},
      onCancelAppointment: async () => {},
    };

    const pendingHtml = renderToStaticMarkup(
      React.createElement(AppointmentDetailDrawer, {
        ...commonProps,
        appointment: apptUrduPending,
      })
    );
    assert.ok(pendingHtml.includes("Confirm Appointment"));
    assert.ok(pendingHtml.includes("Cancel Appointment"));
    assert.ok(!pendingHtml.includes("Reschedule Slot"));
    assert.ok(!pendingHtml.includes("Mark Completed"));

    const confirmedHtml = renderToStaticMarkup(
      React.createElement(AppointmentDetailDrawer, {
        ...commonProps,
        appointment: apptConfirmed,
      })
    );
    assert.ok(confirmedHtml.includes("Reschedule Slot"));
    assert.ok(confirmedHtml.includes("Mark Completed"));
    assert.ok(confirmedHtml.includes("Cancel Appointment"));
    assert.ok(!confirmedHtml.includes("Confirm Appointment"));

    const rescheduledHtml = renderToStaticMarkup(
      React.createElement(AppointmentDetailDrawer, {
        ...commonProps,
        appointment: apptRescheduled,
      })
    );
    assert.ok(rescheduledHtml.includes("Mark Completed"));
    assert.ok(rescheduledHtml.includes("Cancel Appointment"));
    assert.ok(!rescheduledHtml.includes("Reschedule Slot"));
    assert.ok(rescheduledHtml.includes("appointment-rescheduled-notice"));

    for (const terminalAppt of [apptCompleted, apptCancelled]) {
      const terminalHtml = renderToStaticMarkup(
        React.createElement(AppointmentDetailDrawer, {
          ...commonProps,
          appointment: terminalAppt,
        })
      );
      assert.ok(terminalHtml.includes("appointment-terminal-banner"));
      assert.ok(!terminalHtml.includes("Confirm Appointment"));
      assert.ok(!terminalHtml.includes("Reschedule Slot"));
      assert.ok(!terminalHtml.includes("Mark Completed"));
      assert.ok(!terminalHtml.includes("Cancel Appointment"));
    }
  });

  test("AppointmentCalendarView renders selected date bookings and live availability slots", () => {
    const avail: AppointmentAvailabilityResponse = {
      date: "2026-12-11",
      timezone: "Asia/Karachi",
      duration_minutes: 30,
      is_open: true,
      slots: [
        {
          start_at: "2026-12-11T14:00:00+05:00",
          end_at: "2026-12-11T14:30:00+05:00",
        },
      ],
    };

    const html = renderToStaticMarkup(
      React.createElement(AppointmentCalendarView, {
        appointments: [apptConfirmed],
        selectedDate: "2026-12-11",
        businessTimezone: "Asia/Karachi",
        availability: avail,
        isAvailabilityLoading: false,
        availabilityError: null,
        onSelectDate: () => {},
        onRetryAvailability: () => {},
        onSelectAppointment: () => {},
        onBookSlot: () => {},
      })
    );

    assert.ok(html.includes("Schedule for 2026-12-11"));
    assert.ok(html.includes("Available Slots (2026-12-11)"));
    assert.ok(html.includes("1 open slots"));
    assert.ok(html.includes("Ali Khan"));
  });

  test("BookingSettingsView renders populated settings and validates draft constraints", async () => {
    const settingsPayload: BusinessBookingSettings = {
      business_id: "biz-alpha",
      timezone: "Asia/Karachi",
      default_appointment_duration_minutes: 30,
      operating_hours: {
        ...createEmptyOperatingHours(),
        friday: {
          is_open: true,
          intervals: [
            { open: "09:00", close: "13:00" },
            { open: "14:00", close: "18:00" },
          ],
        },
      },
      updated_at: "2026-12-04T10:00:00Z",
    };

    globalThis.fetch = async () =>
      new Response(JSON.stringify(settingsPayload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });

    const store = new AppointmentStore({ client: mockClient, businessId: "biz-alpha" });
    await store.fetchBookingSettings();
    (store as unknown as { getServerSnapshot: typeof store.getSnapshot }).getServerSnapshot =
      store.getSnapshot;

    const html = renderToStaticMarkup(
      React.createElement(BookingSettingsView, {
        businessId: "biz-alpha",
        businessName: "Apex Clinic",
        store,
        autoFetch: false,
      })
    );
    assert.ok(html.includes("Booking Settings"));
    assert.ok(html.includes("Apex Clinic"));
    assert.ok(html.includes('href="/appointments"'));
    assert.ok(html.includes("Weekly Operating Hours"));
    assert.ok(html.includes("operating-hours-friday"));

    // Validation helper checks
    assert.ok(
      validateBookingSettingsDraft({
        timezone: "Asia/FakeCity",
        defaultDurationMinutes: 30,
        operatingHours: settingsPayload.operating_hours,
      }) !== null
    );
    assert.ok(
      validateBookingSettingsDraft({
        timezone: "Asia/Karachi",
        defaultDurationMinutes: 0,
        operatingHours: settingsPayload.operating_hours,
      }) !== null
    );
    assert.ok(
      validateBookingSettingsDraft({
        timezone: "Asia/Karachi",
        defaultDurationMinutes: 30,
        operatingHours: {
          ...createEmptyOperatingHours(),
          monday: { is_open: true, intervals: [] },
        },
      })?.includes("at least one time interval")
    );
    assert.strictEqual(
      validateBookingSettingsDraft({
        timezone: "Asia/Karachi",
        defaultDurationMinutes: 30,
        operatingHours: settingsPayload.operating_hours,
      }),
      null
    );
  });

  test("AppointmentsView renders hydrated workspace snapshot and navigation to Booking Settings", async () => {
    const listPayload: AppointmentListResponse = {
      items: [apptConfirmed, apptUrduPending],
      total: 12,
      limit: 50,
      offset: 0,
    };
    globalThis.fetch = async (input) => {
      if (String(input).includes("/booking-settings")) {
        return new Response(
          JSON.stringify({
            business_id: "biz-alpha",
            timezone: "Asia/Karachi",
            default_appointment_duration_minutes: 30,
            operating_hours: createEmptyOperatingHours(),
            updated_at: "2026-12-04T10:00:00Z",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      return new Response(JSON.stringify(listPayload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    const store = new AppointmentStore({ client: mockClient, businessId: "biz-alpha" });
    await store.fetchBookingSettings();
    await store.fetchAppointments(DEFAULT_APPOINTMENT_FILTERS);
    const key = buildAppointmentListQueryKey("biz-alpha", DEFAULT_APPOINTMENT_FILTERS);
    assert.ok(store.getSnapshot().listQueries[key]);

    (store as unknown as { getServerSnapshot: typeof store.getSnapshot }).getServerSnapshot =
      store.getSnapshot;

    const html = renderToStaticMarkup(
      React.createElement(AppointmentsView, {
        businessId: "biz-alpha",
        businessName: "Apex Clinic",
        store,
        autoFetch: false,
      })
    );
    assert.ok(html.includes('href="/appointments/settings"'));
    assert.ok(html.includes("Booking Settings"));
    assert.ok(html.includes("12"));
    assert.ok(html.includes("Ali Khan"));
    assert.ok(html.includes("علی خان"));
    assert.ok(html.includes("Timezone: Asia/Karachi"));
  });

  test("Sidebar enables /appointments link and active-route matching while preserving Leads/Agents/Knowledge", () => {
    const apptItems = navItems.filter((item) => item.id === "appointments");
    assert.strictEqual(apptItems.length, 1);
    assert.strictEqual(apptItems[0].href, "/appointments");
    assert.strictEqual(apptItems[0].label, "Appointments");

    assert.strictEqual(
      resolveSidebarActiveItem("dashboard", "/appointments"),
      "appointments"
    );
    assert.strictEqual(
      resolveSidebarActiveItem("dashboard", "/appointments/settings"),
      "appointments"
    );
    assert.strictEqual(resolveSidebarActiveItem("dashboard", "/leads"), "leads");
    assert.strictEqual(resolveSidebarActiveItem("dashboard", "/agents"), "agents");
    assert.strictEqual(
      resolveSidebarActiveItem("dashboard", "/knowledge"),
      "knowledge"
    );

    const html = renderToStaticMarkup(
      React.createElement(SidebarNav, { pathname: "/appointments/settings" })
    );
    assert.ok(html.includes('id="nav-appointments"'));
    assert.ok(html.includes('href="/appointments"'));
    assert.ok(html.includes('aria-current="page"'));
    assert.ok(html.includes('href="/leads"'));
    assert.ok(html.includes('href="/agents"'));
    assert.ok(html.includes('href="/knowledge"'));
  });

  test("AppointmentCancelDialog renders Confirm/Go Back actions, submitting state, and API errors cleanly", () => {
    const closedHtml = renderToStaticMarkup(
      React.createElement(AppointmentCancelDialog, {
        appointment: apptConfirmed,
        businessTimezone: "Asia/Karachi",
        isOpen: false,
        isSubmitting: false,
        error: null,
        onConfirm: async () => {},
        onCancel: () => {},
      })
    );
    assert.strictEqual(closedHtml, "");

    const openHtml = renderToStaticMarkup(
      React.createElement(AppointmentCancelDialog, {
        appointment: apptUrduPending,
        businessTimezone: "Asia/Karachi",
        isOpen: true,
        isSubmitting: false,
        error: null,
        onConfirm: async () => {},
        onCancel: () => {},
      })
    );
    assert.ok(openHtml.includes('data-testid="appointment-cancel-dialog"'));
    assert.ok(openHtml.includes("Confirm Appointment Cancellation"));
    assert.ok(openHtml.includes("علی خان"));
    assert.ok(openHtml.includes('data-testid="cancel-dialog-go-back"'));
    assert.ok(openHtml.includes("Go Back"));
    assert.ok(openHtml.includes('data-testid="cancel-dialog-confirm"'));
    assert.ok(openHtml.includes("Confirm"));

    const submittingAndErrorHtml = renderToStaticMarkup(
      React.createElement(AppointmentCancelDialog, {
        appointment: apptConfirmed,
        businessTimezone: "Asia/Karachi",
        isOpen: true,
        isSubmitting: true,
        error: "Cannot cancel an already completed appointment.",
        onConfirm: async () => {},
        onCancel: () => {},
      })
    );
    assert.ok(submittingAndErrorHtml.includes('data-testid="cancel-dialog-error"'));
    assert.ok(
      submittingAndErrorHtml.includes("Cannot cancel an already completed appointment.")
    );
    assert.ok(submittingAndErrorHtml.includes("Cancelling…"));
    assert.ok(submittingAndErrorHtml.includes("disabled"));
  });
});
