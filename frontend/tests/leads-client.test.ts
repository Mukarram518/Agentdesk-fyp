import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import {
  ApiClient,
  ApiHttpError,
  ApiNetworkError,
  ApiTimeoutError,
} from "../lib/api/client";
import {
  DEFAULT_CSV_EXPORT_FILENAME,
  exportLeads,
  getLead,
  getLeads,
  parseContentDispositionFilename,
  updateLeadStatus,
} from "../lib/api/leads";
import {
  isLeadScore,
  isLeadSortField,
  isLeadStatus,
  isSortOrder,
  LEAD_SCORES,
  LEAD_SORT_FIELDS,
  LEAD_STATUSES,
  SORT_ORDERS,
  type Lead,
  type LeadExportParameters,
  type LeadFilters,
  type LeadListResponse,
  type LeadStatusUpdate,
} from "../types/leads";

describe("Frontend Lead Types & API Client", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  const sampleLead: Lead = {
    id: "11111111-1111-1111-1111-111111111111",
    business_id: "22222222-2222-2222-2222-222222222222",
    conversation_id: "33333333-3333-3333-3333-333333333333",
    name: "احمد خان",
    contact: "+923001234567",
    need: "Need clinic appointment pricing",
    score: "hot",
    status: "qualified",
    buying_signals: ["explicit_buy_intent", "valid_contact"],
    source_channel: "web",
    notified_at: "2026-12-01T10:05:00Z",
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:05:00Z",
  };

  const sampleListResponse: LeadListResponse = {
    items: [
      sampleLead,
      {
        ...sampleLead,
        id: "44444444-4444-4444-4444-444444444444",
        conversation_id: null,
        name: null,
        contact: null,
        need: null,
        score: "cold",
        status: "new",
        notified_at: null,
      },
    ],
    total: 2,
    limit: 50,
    offset: 0,
  };

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  describe("Lead Type Constants & Guards", () => {
    test("validates approved enums and rejects deprecated/unknown values", () => {
      assert.deepStrictEqual(LEAD_STATUSES, [
        "new",
        "contacted",
        "qualified",
        "converted",
        "lost",
      ]);
      assert.deepStrictEqual(LEAD_SCORES, ["hot", "warm", "cold"]);
      assert.deepStrictEqual(LEAD_SORT_FIELDS, [
        "created_at",
        "updated_at",
        "score",
        "status",
      ]);
      assert.deepStrictEqual(SORT_ORDERS, ["asc", "desc"]);

      assert.strictEqual(isLeadStatus("qualified"), true);
      assert.strictEqual(isLeadStatus("lost"), true);
      assert.strictEqual(isLeadStatus("closed"), false);
      assert.strictEqual(isLeadStatus("NEW"), false);

      assert.strictEqual(isLeadScore("hot"), true);
      assert.strictEqual(isLeadScore("vip"), false);

      assert.strictEqual(isLeadSortField("updated_at"), true);
      assert.strictEqual(isLeadSortField("name"), false);

      assert.strictEqual(isSortOrder("asc"), true);
      assert.strictEqual(isSortOrder("up"), false);
    });
  });

  describe("Lead List, Detail & Status Update API Functions", () => {
    test("getLeads sends GET /api/v1/leads with filters, sorting, pagination, and credentials", async () => {
      let capturedUrl = "";
      let capturedInit: RequestInit | undefined;

      globalThis.fetch = async (input, init) => {
        capturedUrl = String(input);
        capturedInit = init;
        return new Response(JSON.stringify(sampleListResponse), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      };

      const filters: LeadFilters = {
        status: "qualified",
        score: "hot",
        date_from: "2026-12-01T00:00:00Z",
        date_to: "2026-12-03T00:00:00Z",
        sort: "score",
        order: "asc",
        limit: 25,
        offset: 50,
      };

      const res = await getLeads(filters, { client: mockClient });
      const parsed = new URL(capturedUrl);

      assert.strictEqual(parsed.pathname, "/api/v1/leads");
      assert.strictEqual(parsed.searchParams.get("status"), "qualified");
      assert.strictEqual(parsed.searchParams.get("score"), "hot");
      assert.strictEqual(parsed.searchParams.get("date_from"), "2026-12-01T00:00:00Z");
      assert.strictEqual(parsed.searchParams.get("date_to"), "2026-12-03T00:00:00Z");
      assert.strictEqual(parsed.searchParams.get("sort"), "score");
      assert.strictEqual(parsed.searchParams.get("order"), "asc");
      assert.strictEqual(parsed.searchParams.get("limit"), "25");
      assert.strictEqual(parsed.searchParams.get("offset"), "50");
      assert.strictEqual(capturedInit?.method, "GET");
      assert.strictEqual(capturedInit?.credentials, "include");
      assert.strictEqual(res.total, 2);
      assert.strictEqual(res.items[0].name, "احمد خان");
      assert.strictEqual(res.items[1].conversation_id, null);
    });

    test("getLead sends GET /api/v1/leads/{leadId} and validates non-empty leadId", async () => {
      let capturedUrl = "";
      let capturedInit: RequestInit | undefined;

      globalThis.fetch = async (input, init) => {
        capturedUrl = String(input);
        capturedInit = init;
        return new Response(JSON.stringify(sampleLead), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      };

      const result = await getLead(sampleLead.id, { client: mockClient });
      assert.strictEqual(
        new URL(capturedUrl).pathname,
        `/api/v1/leads/${sampleLead.id}`
      );
      assert.strictEqual(capturedInit?.method, "GET");
      assert.strictEqual(capturedInit?.credentials, "include");
      assert.strictEqual(result.id, sampleLead.id);

      await assert.rejects(() => getLead("   ", { client: mockClient }), /valid leadId/);
    });

    test("updateLeadStatus sends PATCH /api/v1/leads/{leadId} with only status field", async () => {
      let capturedUrl = "";
      let capturedInit: RequestInit | undefined;

      globalThis.fetch = async (input, init) => {
        capturedUrl = String(input);
        capturedInit = init;
        return new Response(
          JSON.stringify({ ...sampleLead, status: "converted" }),
          {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }
        );
      };

      // Intentionally attach unexpected runtime fields to verify client strips them
      const dirtyPayload = {
        status: "converted",
        score: "cold",
        business_id: "99999999-9999-9999-9999-999999999999",
      } as unknown as LeadStatusUpdate;

      const updated = await updateLeadStatus(sampleLead.id, dirtyPayload, {
        client: mockClient,
      });

      assert.strictEqual(
        new URL(capturedUrl).pathname,
        `/api/v1/leads/${sampleLead.id}`
      );
      assert.strictEqual(capturedInit?.method, "PATCH");
      assert.strictEqual(capturedInit?.credentials, "include");
      assert.deepStrictEqual(JSON.parse(String(capturedInit?.body)), {
        status: "converted",
      });
      assert.strictEqual(updated.status, "converted");
    });
  });

  describe("Lead CSV Export Blob & Filename Handling", () => {
    test("exportLeads calls GET /api/v1/leads/export, strips pagination, and returns Blob + header filename", async () => {
      let capturedUrl = "";
      let capturedInit: RequestInit | undefined;
      const csvBytes = new TextEncoder().encode("\ufeffid,name\r\n1,احمد خان\r\n");

      globalThis.fetch = async (input, init) => {
        capturedUrl = String(input);
        capturedInit = init;
        return new Response(csvBytes, {
          status: 200,
          headers: {
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": 'attachment; filename="business-leads-2026.csv"',
          },
        });
      };

      const mixedFilters: LeadFilters & LeadExportParameters = {
        status: "qualified",
        score: "hot",
        date_from: "2026-12-01T00:00:00Z",
        date_to: "2026-12-03T00:00:00Z",
        sort: "created_at",
        order: "asc",
        limit: 10,
        offset: 30,
      };

      const result = await exportLeads(mixedFilters, { client: mockClient });
      const parsed = new URL(capturedUrl);

      assert.strictEqual(parsed.pathname, "/api/v1/leads/export");
      assert.strictEqual(parsed.searchParams.get("status"), "qualified");
      assert.strictEqual(parsed.searchParams.get("score"), "hot");
      assert.strictEqual(parsed.searchParams.get("sort"), "created_at");
      assert.strictEqual(parsed.searchParams.get("order"), "asc");
      assert.strictEqual(parsed.searchParams.has("limit"), false);
      assert.strictEqual(parsed.searchParams.has("offset"), false);
      assert.strictEqual(capturedInit?.method, "GET");
      assert.strictEqual(capturedInit?.credentials, "include");

      assert.ok(result.blob instanceof Blob);
      const rawBytes = new Uint8Array(await result.blob.arrayBuffer());
      assert.deepStrictEqual(Array.from(rawBytes.slice(0, 3)), [0xef, 0xbb, 0xbf]);
      assert.strictEqual(await result.blob.text(), "id,name\r\n1,احمد خان\r\n");
      assert.strictEqual(result.filename, "business-leads-2026.csv");
      assert.ok(result.contentType.includes("text/csv"));
    });

    test("exportLeads falls back safely when Content-Disposition is absent or contains unsafe paths", async () => {
      globalThis.fetch = async () =>
        new Response("id,name\r\n", {
          status: 200,
          headers: { "Content-Type": "text/csv; charset=utf-8" },
        });

      const missingHeaderRes = await exportLeads(undefined, { client: mockClient });
      assert.strictEqual(missingHeaderRes.filename, DEFAULT_CSV_EXPORT_FILENAME);

      assert.strictEqual(
        parseContentDispositionFilename("attachment; filename*=UTF-8''custom%20leads.csv"),
        "custom leads.csv"
      );
      assert.strictEqual(
        parseContentDispositionFilename('attachment; filename="../../etc/leads-clean.csv"'),
        "leads-clean.csv"
      );
      assert.strictEqual(parseContentDispositionFilename("attachment; filename=\"..\""), "leads.csv");
    });

    test("failed JSON/export responses propagate typed ApiClient errors instead of returning Blob", async () => {
      globalThis.fetch = async () =>
        new Response(
          JSON.stringify({ detail: "Too many lead export requests. Please try again later." }),
          {
            status: 429,
            statusText: "Too Many Requests",
            headers: { "Content-Type": "application/json", "Retry-After": "60" },
          }
        );

      await assert.rejects(
        () => exportLeads(undefined, { client: mockClient }),
        (err: unknown) =>
          err instanceof ApiHttpError &&
          err.status === 429 &&
          err.message.includes("Too many lead export requests")
      );

      globalThis.fetch = async () => {
        throw new TypeError("Network down");
      };
      await assert.rejects(
        () => getLeads(undefined, { client: mockClient }),
        (err: unknown) => err instanceof ApiNetworkError
      );

      globalThis.fetch = async () => {
        const abortErr = new Error("Aborted");
        abortErr.name = "AbortError";
        throw abortErr;
      };
      await assert.rejects(
        () => getLead(sampleLead.id, { client: mockClient }),
        (err: unknown) => err instanceof ApiTimeoutError
      );
    });
  });
});
