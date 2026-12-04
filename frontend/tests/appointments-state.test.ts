import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { ApiClient } from "../lib/api/client";
import {
  AppointmentStore,
  buildAppointmentDetailQueryKey,
  buildAppointmentListQueryKey,
  buildAvailabilityQueryKey,
  DEFAULT_APPOINTMENT_FILTERS,
} from "../lib/appointments/appointment-store";
import type {
  Appointment,
  AppointmentAvailabilityResponse,
  AppointmentListResponse,
  BusinessBookingSettings,
} from "../types/appointments";

describe("Frontend AppointmentStore Tenant Isolation, Caching & Mutations", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  const makeAppointment = (overrides: Partial<Appointment> = {}): Appointment => ({
    id: "appt-1",
    business_id: "biz-alpha",
    conversation_id: null,
    customer_name: "Ali Khan",
    customer_phone: "+923001234567",
    customer_email: null,
    scheduled_at: "2026-12-11T10:00:00Z",
    duration_minutes: 30,
    service: "Consultation",
    google_event_id: null,
    status: "confirmed",
    created_at: "2026-12-04T10:00:00Z",
    updated_at: "2026-12-04T10:00:00Z",
    ...overrides,
  });

  const sampleSettings = (businessId: string): BusinessBookingSettings => ({
    business_id: businessId,
    timezone: "Asia/Karachi",
    default_appointment_duration_minutes: 30,
    operating_hours: {
      monday: { is_open: true, intervals: [{ open: "09:00", close: "17:00" }] },
      tuesday: { is_open: true, intervals: [{ open: "09:00", close: "17:00" }] },
      wednesday: { is_open: true, intervals: [{ open: "09:00", close: "17:00" }] },
      thursday: { is_open: true, intervals: [{ open: "09:00", close: "17:00" }] },
      friday: { is_open: true, intervals: [{ open: "09:00", close: "17:00" }] },
      saturday: { is_open: false, intervals: [] },
      sunday: { is_open: false, intervals: [] },
    },
    updated_at: "2026-12-04T10:00:00Z",
  });

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("wipes caches on business switch/logout and discards stale in-flight responses", async () => {
    let resolveAlpha!: (res: Response) => void;
    let fetchCount = 0;

    globalThis.fetch = () => {
      fetchCount += 1;
      if (fetchCount === 1) {
        return new Promise<Response>((resolve) => {
          resolveAlpha = resolve;
        });
      }
      const betaList: AppointmentListResponse = {
        items: [makeAppointment({ id: "appt-beta", business_id: "biz-beta", customer_name: "Beta Customer" })],
        total: 1,
        limit: 50,
        offset: 0,
      };
      return Promise.resolve(
        new Response(JSON.stringify(betaList), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    };

    const store = new AppointmentStore({ client: mockClient, businessId: "biz-alpha" });
    const alphaPromise = store.fetchAppointments(DEFAULT_APPOINTMENT_FILTERS);

    // Switch tenant while biz-alpha request is still in flight
    store.setBusinessId("biz-beta", false);
    assert.strictEqual(store.getBusinessId(), "biz-beta");
    assert.deepStrictEqual(store.getSnapshot().listQueries, {});

    // Fetch biz-beta
    await store.fetchAppointments(DEFAULT_APPOINTMENT_FILTERS);
    const betaKey = buildAppointmentListQueryKey("biz-beta", DEFAULT_APPOINTMENT_FILTERS);
    assert.strictEqual(store.getSnapshot().listQueries[betaKey]?.data?.items[0].customer_name, "Beta Customer");

    // Resolve stale biz-alpha request: must be discarded cleanly
    const staleAlphaList: AppointmentListResponse = {
      items: [makeAppointment({ id: "appt-alpha", business_id: "biz-alpha", customer_name: "Stale Alpha" })],
      total: 1,
      limit: 50,
      offset: 0,
    };
    resolveAlpha(
      new Response(JSON.stringify(staleAlphaList), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );
    const alphaResult = await alphaPromise;
    assert.strictEqual(alphaResult, null);

    const alphaKey = buildAppointmentListQueryKey("biz-alpha", DEFAULT_APPOINTMENT_FILTERS);
    assert.strictEqual(store.getSnapshot().listQueries[alphaKey], undefined);

    // Logout clears all tenant data
    store.setBusinessId(null);
    assert.deepStrictEqual(store.getSnapshot().listQueries, {});
    assert.strictEqual(store.getSnapshot().bookingSettings.data, null);
  });

  test("deduplicates concurrent fetches and refreshes/invalidates caches after mutations", async () => {
    let listCalls = 0;
    let currentStatus: Appointment["status"] = "pending";

    globalThis.fetch = async (input, init) => {
      const url = String(input);
      if (url.includes("/availability")) {
        const avail: AppointmentAvailabilityResponse = {
          date: "2026-12-11",
          timezone: "Asia/Karachi",
          duration_minutes: 30,
          is_open: true,
          slots: [],
        };
        return new Response(JSON.stringify(avail), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/cancel") && init?.method === "POST") {
        currentStatus = "cancelled";
        return new Response(JSON.stringify(makeAppointment({ status: "cancelled" })), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (init?.method === "PATCH") {
        currentStatus = "confirmed";
        return new Response(JSON.stringify(makeAppointment({ status: "confirmed" })), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      listCalls += 1;
      return new Response(
        JSON.stringify({
          items: [makeAppointment({ status: currentStatus })],
          total: 1,
          limit: 50,
          offset: 0,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    };

    const store = new AppointmentStore({ client: mockClient, businessId: "biz-alpha" });

    // Concurrent identical calls deduplicate to 1 HTTP request
    await Promise.all([
      store.fetchAppointments(DEFAULT_APPOINTMENT_FILTERS),
      store.fetchAppointments(DEFAULT_APPOINTMENT_FILTERS),
    ]);
    assert.strictEqual(listCalls, 1);

    await store.fetchAvailability("2026-12-11");
    const availKey = buildAvailabilityQueryKey("biz-alpha", "2026-12-11");
    assert.strictEqual(store.getSnapshot().availabilityQueries[availKey]?.isStale, false);

    // Update status -> invalidates availability and refreshes list
    const updated = await store.updateAppointment("appt-1", { status: "confirmed" });
    assert.strictEqual(updated.status, "confirmed");
    assert.strictEqual(listCalls, 2);
    assert.strictEqual(store.getSnapshot().availabilityQueries[availKey]?.isStale, true);

    const detailKey = buildAppointmentDetailQueryKey("biz-alpha", "appt-1");
    assert.strictEqual(store.getSnapshot().detailQueries[detailKey]?.data?.status, "confirmed");

    // Cancel -> transitions cleanly and refreshes list
    const cancelled = await store.cancelAppointment("appt-1");
    assert.strictEqual(cancelled.status, "cancelled");
    assert.strictEqual(listCalls, 3);
  });

  test("preserves existing list cache when mutation returns 409 or 422", async () => {
    globalThis.fetch = async (input, init) => {
      if (init?.method === "POST" || init?.method === "PATCH") {
        return new Response(
          JSON.stringify({ detail: "Requested time slot conflicts with an active booking." }),
          { status: 409, headers: { "Content-Type": "application/json" } }
        );
      }
      if (String(input).includes("/booking-settings")) {
        return new Response(JSON.stringify(sampleSettings("biz-alpha")), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({
          items: [makeAppointment()],
          total: 1,
          limit: 50,
          offset: 0,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    };

    const store = new AppointmentStore({ client: mockClient, businessId: "biz-alpha" });
    await store.fetchAppointments(DEFAULT_APPOINTMENT_FILTERS);
    await store.fetchBookingSettings();

    await assert.rejects(() =>
      store.createAppointment({
        customer_name: "Conflict User",
        customer_phone: "+923001112233",
        scheduled_at: "2026-12-11T15:00:00+05:00",
      })
    );

    const snap = store.getSnapshot();
    const listKey = buildAppointmentListQueryKey("biz-alpha", DEFAULT_APPOINTMENT_FILTERS);
    assert.strictEqual(snap.listQueries[listKey]?.data?.items.length, 1);
    assert.strictEqual(snap.mutationErrorStatus, 409);
    assert.ok(snap.mutationError?.includes("conflicts"));
  });

  test("updateBookingSettings stores updated config and marks availability caches stale", async () => {
    const initial = sampleSettings("biz-alpha");
    const nextCfg: BusinessBookingSettings = {
      ...initial,
      timezone: "Asia/Dubai",
      default_appointment_duration_minutes: 45,
    };

    globalThis.fetch = async (input, init) => {
      const url = String(input);
      if (url.includes("/availability")) {
        return new Response(
          JSON.stringify({
            date: "2026-12-11",
            timezone: "Asia/Karachi",
            duration_minutes: 30,
            is_open: true,
            slots: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      if (init?.method === "PATCH") {
        return new Response(JSON.stringify(nextCfg), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify(initial), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    const store = new AppointmentStore({ client: mockClient, businessId: "biz-alpha" });
    await store.fetchBookingSettings();
    await store.fetchAvailability("2026-12-11");

    const saved = await store.updateBookingSettings({
      timezone: "Asia/Dubai",
      default_appointment_duration_minutes: 45,
    });
    assert.strictEqual(saved.timezone, "Asia/Dubai");
    assert.strictEqual(store.getSnapshot().bookingSettings.data?.default_appointment_duration_minutes, 45);

    const availKey = buildAvailabilityQueryKey("biz-alpha", "2026-12-11");
    assert.strictEqual(store.getSnapshot().availabilityQueries[availKey]?.isStale, true);
  });

  test("cancelAppointment updates cached UI immediately on success and preserves status on API error", async () => {
    const initialConfirmed = makeAppointment({
      id: "appt-cancel-1",
      business_id: "biz-alpha",
      status: "confirmed",
    });
    const cancelledRecord: Appointment = {
      ...initialConfirmed,
      status: "cancelled",
      updated_at: "2026-12-05T10:00:00Z",
    };

    let mode: "list" | "cancel-fail" | "cancel-ok" = "list";
    globalThis.fetch = async (input, init) => {
      const url = String(input);
      if (url.includes("/cancel") && init?.method === "POST") {
        if (mode === "cancel-fail") {
          return new Response(
            JSON.stringify({ detail: "Unable to cancel appointment right now." }),
            { status: 500, statusText: "Internal Server Error" }
          );
        }
        return new Response(JSON.stringify(cancelledRecord), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({
          items: [mode === "cancel-ok" ? cancelledRecord : initialConfirmed],
          total: 1,
          limit: 50,
          offset: 0,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    };

    const store = new AppointmentStore({ client: mockClient, businessId: "biz-alpha" });
    await store.fetchAppointments(DEFAULT_APPOINTMENT_FILTERS);
    const listKey = buildAppointmentListQueryKey("biz-alpha", DEFAULT_APPOINTMENT_FILTERS);

    // Failure case: rejects, exposes mutationError, and does NOT flip status to cancelled
    mode = "cancel-fail";
    await assert.rejects(() => store.cancelAppointment("appt-cancel-1"));
    const failSnap = store.getSnapshot();
    assert.strictEqual(failSnap.mutationErrorStatus, 500);
    assert.ok(failSnap.mutationError?.includes("Unable to cancel"));
    assert.strictEqual(failSnap.listQueries[listKey]?.data?.items[0]?.status, "confirmed");

    // Success case: clears error and updates appointment status immediately without refetch
    mode = "cancel-ok";
    const res = await store.cancelAppointment("appt-cancel-1", {
      refetchActiveList: false,
    });
    assert.strictEqual(res.status, "cancelled");
    const okSnap = store.getSnapshot();
    assert.strictEqual(okSnap.mutationError, null);
    assert.strictEqual(okSnap.listQueries[listKey]?.data?.items[0]?.status, "cancelled");
  });
});
