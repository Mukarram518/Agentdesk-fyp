import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import {
  ApiClient,
  ApiHttpError,
  ApiNetworkError,
} from "../lib/api/client";
import {
  cancelAppointment,
  createAppointment,
  getAppointment,
  getAppointmentAvailability,
  getAppointments,
  getBookingSettings,
  updateAppointment,
  updateBookingSettings,
} from "../lib/api/appointments";
import { extractAppointmentApiError } from "../lib/appointments/appointment-store";
import {
  APPOINTMENT_STATUSES,
  canCancelAppointment,
  canCompleteAppointment,
  canConfirmAppointment,
  canRescheduleAppointment,
  canTransitionAppointmentStatus,
  getPermittedTargetStatuses,
  isAppointmentSortField,
  isAppointmentStatus,
  isTerminalAppointmentStatus,
  PERMITTED_APPOINTMENT_TRANSITIONS,
  WEEKDAY_KEYS,
  type Appointment,
  type AppointmentAvailabilityResponse,
  type AppointmentListResponse,
  type BusinessBookingSettings,
} from "../types/appointments";

describe("Frontend Appointment Types, Option B Guards & API Client", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  const sampleAppointment: Appointment = {
    id: "11111111-1111-1111-1111-111111111111",
    business_id: "22222222-2222-2222-2222-222222222222",
    conversation_id: "33333333-3333-3333-3333-333333333333",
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
  };

  const sampleList: AppointmentListResponse = {
    items: [sampleAppointment],
    total: 1,
    limit: 50,
    offset: 0,
  };

  const sampleAvailability: AppointmentAvailabilityResponse = {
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

  const sampleBookingSettings: BusinessBookingSettings = {
    business_id: "22222222-2222-2222-2222-222222222222",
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
  };

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("enforces Option B transition matrix and type guards", () => {
    assert.deepStrictEqual(APPOINTMENT_STATUSES, [
      "pending",
      "confirmed",
      "rescheduled",
      "cancelled",
      "completed",
    ]);
    assert.strictEqual(WEEKDAY_KEYS.length, 7);
    assert.ok(isAppointmentStatus("confirmed"));
    assert.ok(!isAppointmentStatus("invalid"));
    assert.ok(isAppointmentSortField("scheduled_at"));
    assert.ok(isAppointmentSortField("created_at"));
    assert.ok(!isAppointmentSortField("status"));

    assert.deepStrictEqual(PERMITTED_APPOINTMENT_TRANSITIONS.pending, [
      "confirmed",
      "cancelled",
    ]);
    assert.deepStrictEqual(PERMITTED_APPOINTMENT_TRANSITIONS.confirmed, [
      "rescheduled",
      "cancelled",
      "completed",
    ]);
    assert.deepStrictEqual(PERMITTED_APPOINTMENT_TRANSITIONS.rescheduled, [
      "cancelled",
      "completed",
    ]);
    assert.deepStrictEqual(getPermittedTargetStatuses("cancelled"), []);
    assert.deepStrictEqual(getPermittedTargetStatuses("completed"), []);

    assert.ok(canConfirmAppointment("pending"));
    assert.ok(!canRescheduleAppointment("pending"));
    assert.ok(canRescheduleAppointment("confirmed"));
    assert.ok(!canRescheduleAppointment("rescheduled"));
    assert.ok(canCompleteAppointment("confirmed"));
    assert.ok(canCompleteAppointment("rescheduled"));
    assert.ok(canCancelAppointment("rescheduled"));
    assert.ok(!canCancelAppointment("completed"));
    assert.ok(isTerminalAppointmentStatus("cancelled"));
    assert.ok(isTerminalAppointmentStatus("completed"));
    assert.ok(!canTransitionAppointmentStatus("completed", "completed"));
  });

  test("listAppointments serializes filters and sends credentials=include", async () => {
    let capturedUrl = "";
    let capturedInit: RequestInit | undefined;

    globalThis.fetch = async (input, init) => {
      capturedUrl = String(input);
      capturedInit = init;
      return new Response(JSON.stringify(sampleList), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    const res = await getAppointments(
      {
        status: "confirmed",
        date_from: "2026-12-10T00:00:00+05:00",
        date_to: "2026-12-12T23:59:59+05:00",
        sort: "scheduled_at",
        order: "asc",
        limit: 25,
        offset: 50,
      },
      { client: mockClient }
    );

    assert.strictEqual(res.total, 1);
    const parsedUrl = new URL(capturedUrl);
    assert.strictEqual(parsedUrl.pathname, "/api/v1/appointments");
    assert.strictEqual(parsedUrl.searchParams.get("status"), "confirmed");
    assert.strictEqual(parsedUrl.searchParams.get("sort"), "scheduled_at");
    assert.strictEqual(parsedUrl.searchParams.get("order"), "asc");
    assert.strictEqual(parsedUrl.searchParams.get("limit"), "25");
    assert.strictEqual(parsedUrl.searchParams.get("offset"), "50");
    assert.strictEqual(capturedInit?.credentials, "include");
  });

  test("getAppointment and getAppointmentAvailability validate arguments and paths", async () => {
    await assert.rejects(
      () => getAppointment("   ", { client: mockClient }),
      /valid appointmentId/
    );
    await assert.rejects(
      () => getAppointmentAvailability("", 30, { client: mockClient }),
      /valid date/
    );

    const urls: string[] = [];
    globalThis.fetch = async (input) => {
      const url = String(input);
      urls.push(url);
      if (url.includes("/availability")) {
        return new Response(JSON.stringify(sampleAvailability), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify(sampleAppointment), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    const detail = await getAppointment(sampleAppointment.id, {
      client: mockClient,
    });
    assert.strictEqual(detail.id, sampleAppointment.id);

    const avail = await getAppointmentAvailability("2026-12-11", 45, {
      client: mockClient,
    });
    assert.strictEqual(avail.is_open, true);
    assert.ok(urls[0].endsWith(`/api/v1/appointments/${sampleAppointment.id}`));
    const availUrl = new URL(urls[1]);
    assert.strictEqual(availUrl.pathname, "/api/v1/appointments/availability");
    assert.strictEqual(availUrl.searchParams.get("date"), "2026-12-11");
    assert.strictEqual(availUrl.searchParams.get("duration_minutes"), "45");
  });

  test("createAppointment, updateAppointment, cancelAppointment, and booking settings call expected endpoints", async () => {
    const calls: Array<{ url: string; method?: string; body?: string }> = [];

    globalThis.fetch = async (input, init) => {
      const url = String(input);
      calls.push({
        url,
        method: init?.method,
        body: typeof init?.body === "string" ? init.body : undefined,
      });
      if (url.includes("/booking-settings")) {
        return new Response(JSON.stringify(sampleBookingSettings), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify(sampleAppointment), {
        status: url.endsWith("/appointments") && init?.method === "POST" ? 201 : 200,
        headers: { "Content-Type": "application/json" },
      });
    };

    await createAppointment(
      {
        customer_name: "Ali Khan",
        customer_phone: "+923001234567",
        scheduled_at: "2026-12-11T15:00:00+05:00",
        duration_minutes: 30,
        status: "confirmed",
      },
      { client: mockClient }
    );
    await updateAppointment(
      sampleAppointment.id,
      { status: "completed" },
      { client: mockClient }
    );
    await cancelAppointment(sampleAppointment.id, { client: mockClient });
    const cfg = await getBookingSettings({ client: mockClient });
    assert.strictEqual(cfg.timezone, "Asia/Karachi");
    await updateBookingSettings(
      { timezone: "Asia/Dubai", default_appointment_duration_minutes: 45 },
      { client: mockClient }
    );

    assert.strictEqual(calls[0].method, "POST");
    assert.ok(calls[0].url.endsWith("/api/v1/appointments"));
    assert.ok(!calls[0].body?.includes("business_id"));

    assert.strictEqual(calls[1].method, "PATCH");
    assert.ok(calls[1].url.endsWith(`/api/v1/appointments/${sampleAppointment.id}`));

    assert.strictEqual(calls[2].method, "POST");
    assert.ok(calls[2].url.endsWith(`/api/v1/appointments/${sampleAppointment.id}/cancel`));
    assert.strictEqual(calls[2].body, "{}");

    assert.strictEqual(calls[3].method, "GET");
    assert.ok(calls[3].url.endsWith("/api/v1/businesses/current/booking-settings"));

    assert.strictEqual(calls[4].method, "PATCH");
    assert.ok(calls[4].url.endsWith("/api/v1/businesses/current/booking-settings"));
  });

  test("maps 401, 403, 404, 409, 422, and network failures to safe actionable messages", async () => {
    const err401 = extractAppointmentApiError(
      new ApiHttpError(401, "Unauthorized", {})
    );
    assert.strictEqual(err401.status, 401);
    assert.ok(err401.message.toLowerCase().includes("session"));

    const err403 = extractAppointmentApiError(
      new ApiHttpError(403, "Forbidden", {})
    );
    assert.strictEqual(err403.status, 403);
    assert.ok(err403.message.toLowerCase().includes("owner"));

    const err404 = extractAppointmentApiError(
      new ApiHttpError(404, "Not Found", { detail: "Appointment not found." })
    );
    assert.strictEqual(err404.status, 404);
    assert.strictEqual(err404.message, "Appointment not found.");

    const err409 = extractAppointmentApiError(
      new ApiHttpError(409, "Conflict", { detail: "Slot overlaps existing active booking." })
    );
    assert.strictEqual(err409.status, 409);
    assert.ok(err409.message.includes("overlaps"));

    const err422 = extractAppointmentApiError(
      new ApiHttpError(422, "Unprocessable Entity", {
        detail: [{ msg: "Open day must include at least one interval." }],
      })
    );
    assert.strictEqual(err422.status, 422);
    assert.strictEqual(
      err422.message,
      "Open day must include at least one interval."
    );

    globalThis.fetch = async () => {
      throw new TypeError("Network unreachable");
    };
    await assert.rejects(
      () => getAppointments(undefined, { client: mockClient }),
      (err: unknown) => err instanceof ApiNetworkError
    );
  });
});
