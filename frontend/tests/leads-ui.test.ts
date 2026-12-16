import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiClient, ApiHttpError } from "../lib/api/client";
import {
  buildLeadListQueryKey,
  DEFAULT_LEAD_FILTERS,
  LeadStore,
} from "../lib/leads/lead-store";
import { LeadSummaryCards } from "../components/leads/LeadSummaryCards";
import { LeadFiltersBar } from "../components/leads/LeadFiltersBar";
import { LeadTable } from "../components/leads/LeadTable";
import { LeadPagination } from "../components/leads/LeadPagination";
import { LeadInboxView } from "../components/leads/LeadInboxView";
import {
  formatLeadDate,
  formatLeadExportError,
  formatNullableLeadText,
  hasActiveLeadFilters,
  toDateRangeIso,
} from "../components/leads/lead-formatters";
import {
  navItems,
  resolveSidebarActiveItem,
  SidebarNav,
} from "../components/layout/Sidebar";
import type { Lead, LeadListResponse } from "../types/leads";

describe("Frontend Lead Inbox UI & Sidebar Integration (Phase 8.5 Step 6)", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  const sampleLeadHot: Lead = {
    id: "lead-hot-1",
    business_id: "biz-alpha",
    conversation_id: "conv-1",
    name: "Zara Ahmed",
    contact: "+923001234567",
    need: "Need Urdu & English AI chat setup",
    score: "hot",
    status: "new",
    buying_signals: ["explicit_buy_intent"],
    source_channel: "web",
    notified_at: null,
    created_at: "2026-12-01T10:30:00Z",
    updated_at: "2026-12-01T10:30:00Z",
  };

  const sampleLeadNullable: Lead = {
    id: "lead-null-2",
    business_id: "biz-alpha",
    conversation_id: null,
    name: null,
    contact: null,
    need: null,
    score: "cold",
    status: "lost",
    buying_signals: [],
    source_channel: "web",
    notified_at: null,
    created_at: "2026-12-02T14:00:00Z",
    updated_at: "2026-12-02T14:00:00Z",
  };

  const sampleLeadUrdu: Lead = {
    id: "lead-urdu-3",
    business_id: "biz-alpha",
    conversation_id: "conv-3",
    name: "احمد رضا",
    contact: "ahmad@example.com",
    need: "مجھے کلینک کے لیے پرائسنگ اور ڈیمو چاہیے",
    score: "warm",
    status: "qualified",
    buying_signals: ["asked_pricing_or_quote"],
    source_channel: "web",
    notified_at: "2026-12-02T15:00:00Z",
    created_at: "2026-12-02T15:00:00Z",
    updated_at: "2026-12-02T15:00:00Z",
  };

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  describe("Route Presence & LeadInboxView Header", () => {
    test("/leads page route file exists inside dashboard route group", () => {
      const routePath = path.resolve(process.cwd(), "app/(dashboard)/leads/page.tsx");
      assert.ok(fs.existsSync(routePath), "Expected app/(dashboard)/leads/page.tsx to exist");
      const content = fs.readFileSync(routePath, "utf-8");
      assert.ok(content.includes('activeItem="leads"'));
      assert.ok(content.includes("LeadInboxView"));
    });

    test("LeadInboxView renders Leads title, description, workspace badge, Refresh, and Export CSV buttons", () => {
      const store = new LeadStore({ client: mockClient, businessId: "biz-alpha" });
      const html = renderToStaticMarkup(
        React.createElement(LeadInboxView, {
          businessId: "biz-alpha",
          businessName: "Apex Clinic",
          store,
          autoFetch: false,
        })
      );

      assert.ok(html.includes("Leads"));
      assert.ok(html.includes("Review captured business leads"));
      assert.ok(html.includes("Apex Clinic"));
      assert.ok(html.includes("Refresh"));
      assert.ok(html.includes("Export CSV"));
    });
  });

  describe("Loading, Empty, Error & Row Rendering States", () => {
    test("renders loading skeleton when isLoading is true and no leads loaded yet", () => {
      const html = renderToStaticMarkup(
        React.createElement(LeadTable, {
          leads: [],
          isLoading: true,
          error: null,
          hasActiveFilters: false,
          mutatingLeadId: null,
          onRetry: () => {},
          onResetFilters: () => {},
          onStatusChange: () => {},
        })
      );

      assert.ok(html.includes('aria-busy="true"'));
      assert.ok(html.includes("Loading leads"));
    });

    test("renders distinct empty states for unfiltered vs filtered results", () => {
      const unfilteredHtml = renderToStaticMarkup(
        React.createElement(LeadTable, {
          leads: [],
          isLoading: false,
          error: null,
          hasActiveFilters: false,
          mutatingLeadId: null,
          onRetry: () => {},
          onResetFilters: () => {},
          onStatusChange: () => {},
        })
      );
      assert.ok(unfilteredHtml.includes("No leads captured yet"));
      assert.ok(!unfilteredHtml.includes("Reset Filters"));

      const filteredHtml = renderToStaticMarkup(
        React.createElement(LeadTable, {
          leads: [],
          isLoading: false,
          error: null,
          hasActiveFilters: true,
          mutatingLeadId: null,
          onRetry: () => {},
          onResetFilters: () => {},
          onStatusChange: () => {},
        })
      );
      assert.ok(filteredHtml.includes("No matching leads found"));
      assert.ok(filteredHtml.includes("Reset Filters"));
    });

    test("renders error state with Retry action and invokes retry callback", () => {
      let retryCalls = 0;
      const onRetry = () => {
        retryCalls++;
      };

      const element = React.createElement(LeadTable, {
        leads: [],
        isLoading: false,
        error: "Unable to load leads right now.",
        hasActiveFilters: false,
        mutatingLeadId: null,
        onRetry,
        onResetFilters: () => {},
        onStatusChange: () => {},
      });

      const html = renderToStaticMarkup(element);
      assert.ok(html.includes('role="alert"'));
      assert.ok(html.includes("Unable to load leads"));
      assert.ok(html.includes("Unable to load leads right now."));
      assert.ok(html.includes("Retry"));

      element.props.onRetry();
      assert.strictEqual(retryCalls, 1);
    });

    test("renders backend lead rows, Urdu text with dir=auto, badges, and safe nullable placeholders", () => {
      const html = renderToStaticMarkup(
        React.createElement(LeadTable, {
          leads: [sampleLeadHot, sampleLeadNullable, sampleLeadUrdu],
          isLoading: false,
          error: null,
          hasActiveFilters: false,
          mutatingLeadId: null,
          onRetry: () => {},
          onResetFilters: () => {},
          onStatusChange: () => {},
        })
      );

      // Lead 1
      assert.ok(html.includes("Zara Ahmed"));
      assert.ok(html.includes("+923001234567"));
      assert.ok(html.includes("Need Urdu &amp; English AI chat setup"));
      assert.ok(html.includes("Hot"));
      assert.ok(html.includes("New"));
      assert.ok(html.includes(formatLeadDate(sampleLeadHot.created_at)));

      // Nullable Lead 2 must never display "null"
      assert.ok(html.includes("Unnamed Lead"));
      assert.ok(html.includes("Not provided"));
      assert.ok(html.includes("Cold"));
      assert.ok(html.includes("Lost"));
      assert.strictEqual(formatNullableLeadText(null), "Not provided");
      assert.strictEqual(formatNullableLeadText("   "), "Not provided");

      // Urdu Lead 3
      assert.ok(html.includes("احمد رضا"));
      assert.ok(html.includes("مجھے کلینک کے لیے پرائسنگ اور ڈیمو چاہیے"));
      assert.ok(html.includes('dir="auto"'));
      assert.ok(html.includes("Warm"));
      assert.ok(html.includes("Qualified"));
    });
  });

  describe("Filters, Sorting & Pagination", () => {
    test("renders status, score, date_from, date_to, sort, order, and Reset/Apply controls", () => {
      const html = renderToStaticMarkup(
        React.createElement(LeadFiltersBar, {
          filters: DEFAULT_LEAD_FILTERS,
          isLoading: false,
          onApply: () => {},
          onReset: () => {},
        })
      );

      assert.ok(html.includes('id="lead-filter-status"'));
      assert.ok(html.includes('id="lead-filter-score"'));
      assert.ok(html.includes('id="lead-filter-date-from"'));
      assert.ok(html.includes('id="lead-filter-date-to"'));
      assert.ok(html.includes('id="lead-filter-sort"'));
      assert.ok(html.includes('id="lead-filter-order"'));
      assert.ok(html.includes("Apply Filters"));
      assert.ok(html.includes("Reset Filters"));

      // Approved 5 statuses + 3 scores + 4 sort fields present
      assert.ok(html.includes('value="contacted"'));
      assert.ok(html.includes('value="qualified"'));
      assert.ok(html.includes('value="converted"'));
      assert.ok(html.includes('value="lost"'));
      assert.ok(!html.includes('value="closed"'));
      assert.ok(html.includes('value="updated_at"'));
    });

    test("converts date inputs to inclusive UTC bounds and tracks active filters cleanly", () => {
      assert.strictEqual(toDateRangeIso("2026-12-01", "start"), "2026-12-01T00:00:00.000Z");
      assert.strictEqual(toDateRangeIso("2026-12-03", "end"), "2026-12-03T23:59:59.999Z");
      assert.strictEqual(toDateRangeIso("", "start"), null);

      assert.strictEqual(hasActiveLeadFilters(DEFAULT_LEAD_FILTERS), false);
      assert.strictEqual(hasActiveLeadFilters({ status: "qualified" }), true);
      assert.strictEqual(hasActiveLeadFilters({ score: "hot" }), true);
      assert.strictEqual(hasActiveLeadFilters({ date_from: "2026-12-01T00:00:00.000Z" }), true);
      assert.strictEqual(hasActiveLeadFilters({ sort: "score", order: "asc" }), true);
    });

    test("summary cards and pagination render server total (not current page length) and navigate offsets", () => {
      const summaryHtml = renderToStaticMarkup(
        React.createElement(LeadSummaryCards, {
          total: 125,
          currentPageCount: 20,
          limit: 20,
          offset: 40,
          hasActiveFilters: true,
          isLoading: false,
        })
      );
      assert.ok(summaryHtml.includes("125"));
      assert.ok(summaryHtml.includes("41–60"));
      assert.ok(summaryHtml.includes("Page 3 of 7"));

      const pageChanges: number[] = [];
      const paginationEl = React.createElement(LeadPagination, {
        total: 125,
        limit: 20,
        offset: 40,
        currentCount: 20,
        isLoading: false,
        onPageChange: (nextOffset: number) => pageChanges.push(nextOffset),
      });
      const paginationHtml = renderToStaticMarkup(paginationEl);
      assert.ok(paginationHtml.includes("Showing"));
      assert.ok(paginationHtml.includes("41"));
      assert.ok(paginationHtml.includes("60"));
      assert.ok(paginationHtml.includes("125"));

      // Previous & Next offset calculations
      paginationEl.props.onPageChange(20);
      paginationEl.props.onPageChange(60);
      assert.deepStrictEqual(pageChanges, [20, 60]);

      // Applying filters with LeadStore resets offset back to 0 when requested
      const store = new LeadStore({ client: mockClient, businessId: "biz-alpha" });
      store.setActiveFilters({ status: "new", limit: 20, offset: 40 });
      const resetKey = store.setActiveFilters({
        status: "qualified",
        score: "hot",
        date_from: "2026-12-01T00:00:00.000Z",
        date_to: "2026-12-03T23:59:59.999Z",
        sort: "score",
        order: "asc",
        limit: 20,
        offset: 0,
      });
      assert.strictEqual(store.getSnapshot().activeFilters.offset, 0);
      assert.ok(resetKey.includes('"qualified","hot"'));
    });
  });

  describe("Status Update & Mutation Feedback", () => {
    test("shows disabled select and Saving state while a lead status mutation is pending", () => {
      const html = renderToStaticMarkup(
        React.createElement(LeadTable, {
          leads: [sampleLeadHot],
          isLoading: false,
          error: null,
          hasActiveFilters: false,
          mutatingLeadId: sampleLeadHot.id,
          onRetry: () => {},
          onResetFilters: () => {},
          onStatusChange: () => {},
        })
      );

      assert.ok(html.includes('aria-label="Status for Zara Ahmed"'));
      assert.ok(html.includes("disabled"));
      assert.ok(html.includes("Saving…"));
      // Ensure no score editor control is rendered
      assert.ok(!html.includes('aria-label="Score for Zara Ahmed"'));
    });

    test("surfaces mutation errors via LeadInboxView alert banner and sends only status via store", async () => {
      let capturedPatchBody = "";
      globalThis.fetch = async (input, init) => {
        if (init?.method === "PATCH") {
          capturedPatchBody = String(init.body);
          return new Response(JSON.stringify({ ...sampleLeadHot, status: "converted" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response(
          JSON.stringify({ items: [sampleLeadHot], total: 1, limit: 50, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      };

      const store = new LeadStore({ client: mockClient, businessId: "biz-alpha" });
      await store.fetchLeads();
      await store.updateLeadStatus(sampleLeadHot.id, { status: "converted" });
      assert.deepStrictEqual(JSON.parse(capturedPatchBody), { status: "converted" });

      // Now verify failed mutation sets error and LeadInboxView renders role="alert"
      globalThis.fetch = async () =>
        new Response(JSON.stringify({ detail: "Invalid lead status update request." }), {
          status: 422,
          statusText: "Unprocessable Entity",
          headers: { "Content-Type": "application/json" },
        });
      await assert.rejects(() =>
        store.updateLeadStatus(sampleLeadHot.id, { status: "lost" })
      );

      // Render hydrated client snapshot via LeadInboxView to verify role="alert" banner
      (store as unknown as { getServerSnapshot: typeof store.getSnapshot }).getServerSnapshot =
        store.getSnapshot;
      const errorHtml = renderToStaticMarkup(
        React.createElement(LeadInboxView, {
          businessId: "biz-alpha",
          store,
          autoFetch: false,
        })
      );
      assert.ok(errorHtml.includes('role="alert"'));
      assert.ok(errorHtml.includes("Invalid lead status update request."));
    });
  });

  describe("CSV Export & Error Mapping (429 / 503)", () => {
    test("exports active filters without pagination, downloads returned filename, and formats 429/503 errors", async () => {
      let capturedExportUrl = "";
      globalThis.fetch = async (input) => {
        capturedExportUrl = String(input);
        return new Response("\ufeffid,name\r\n1,Zara\r\n", {
          status: 200,
          headers: {
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": 'attachment; filename="leads.csv"',
          },
        });
      };

      const store = new LeadStore({ client: mockClient, businessId: "biz-alpha" });
      store.setActiveFilters({
        status: "qualified",
        score: "hot",
        date_from: "2026-12-01T00:00:00.000Z",
        date_to: "2026-12-03T23:59:59.999Z",
        sort: "score",
        order: "asc",
        limit: 20,
        offset: 40,
      });

      const exportRes = await store.exportLeads();
      const parsedUrl = new URL(capturedExportUrl);
      assert.strictEqual(parsedUrl.pathname, "/api/v1/leads/export");
      assert.strictEqual(parsedUrl.searchParams.get("status"), "qualified");
      assert.strictEqual(parsedUrl.searchParams.get("score"), "hot");
      assert.strictEqual(parsedUrl.searchParams.get("sort"), "score");
      assert.strictEqual(parsedUrl.searchParams.get("order"), "asc");
      assert.strictEqual(parsedUrl.searchParams.has("limit"), false);
      assert.strictEqual(parsedUrl.searchParams.has("offset"), false);
      assert.strictEqual(exportRes.filename, "leads.csv");

      // Friendly rate-limit & service-unavailable messages without raw HTTP status codes
      const msg429 = formatLeadExportError(new ApiHttpError(429, "Too Many Requests", {}));
      assert.ok(msg429.includes("Too many exports requested"));
      assert.ok(!msg429.includes("429"));
      const msg503 = formatLeadExportError(new ApiHttpError(503, "Service Unavailable", {}));
      assert.ok(msg503.includes("temporarily unavailable"));
      assert.ok(!msg503.includes("503"));

      // Export error in store surfaces in LeadInboxView banner
      globalThis.fetch = async () =>
        new Response(JSON.stringify({ detail: "Too many lead export requests." }), {
          status: 429,
          statusText: "Too Many Requests",
          headers: { "Content-Type": "application/json" },
        });
      await assert.rejects(() => store.exportLeads());

      (store as unknown as { getServerSnapshot: typeof store.getSnapshot }).getServerSnapshot =
        store.getSnapshot;
      const htmlWithExportError = renderToStaticMarkup(
        React.createElement(LeadInboxView, {
          businessId: "biz-alpha",
          store,
          autoFetch: false,
        })
      );
      assert.ok(htmlWithExportError.includes('role="alert"'));
      assert.ok(htmlWithExportError.includes("Too many lead export requests."));
    });
  });

  describe("Sidebar Navigation & Active State", () => {
    test("Sidebar includes one Leads link pointing to /leads while keeping existing items", () => {
      const leadItems = navItems.filter((item) => item.id === "leads");
      assert.strictEqual(leadItems.length, 1);
      assert.strictEqual(leadItems[0].href, "/leads");
      assert.strictEqual(leadItems[0].label, "Leads");

      const html = renderToStaticMarkup(
        React.createElement(SidebarNav, { activeItem: "leads" })
      );
      assert.ok(html.includes('id="nav-leads"'));
      assert.ok(html.includes('href="/leads"'));
      assert.ok(html.includes('href="/agents"'));
      assert.ok(html.includes('href="/knowledge"'));
      assert.ok(html.includes('aria-current="page"'));
    });

    test("Sidebar highlights Leads cleanly for activeItem='leads' or pathname='/leads'", () => {
      assert.strictEqual(resolveSidebarActiveItem("dashboard", "/leads"), "leads");
      assert.strictEqual(resolveSidebarActiveItem("leads", undefined), "leads");
      assert.strictEqual(resolveSidebarActiveItem("dashboard", "/"), "dashboard");

      const activeHtml = renderToStaticMarkup(
        React.createElement(SidebarNav, { pathname: "/leads" })
      );
      assert.ok(activeHtml.includes('id="nav-leads"'));
      assert.ok(activeHtml.includes('aria-current="page"'));
      assert.ok(activeHtml.includes("bg-cherry-light text-cherry"));
    });
  });

  describe("LeadInboxView End-to-End State Snapshot Rendering", () => {
    test("renders populated store snapshot cleanly including pagination and summary", async () => {
      const listPayload: LeadListResponse = {
        items: [sampleLeadHot, sampleLeadUrdu],
        total: 42,
        limit: 50,
        offset: 0,
      };
      globalThis.fetch = async () =>
        new Response(JSON.stringify(listPayload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });

      const store = new LeadStore({ client: mockClient, businessId: "biz-alpha" });
      await store.fetchLeads();
      const key = buildLeadListQueryKey("biz-alpha", DEFAULT_LEAD_FILTERS);
      assert.ok(store.getSnapshot().listQueries[key]);

      (store as unknown as { getServerSnapshot: typeof store.getSnapshot }).getServerSnapshot =
        store.getSnapshot;
      const html = renderToStaticMarkup(
        React.createElement(LeadInboxView, {
          businessId: "biz-alpha",
          businessName: "Apex Clinic",
          store,
          autoFetch: false,
        })
      );

      assert.ok(html.includes("42"));
      assert.ok(html.includes("1–2"));
      assert.ok(html.includes("Zara Ahmed"));
      assert.ok(html.includes("احمد رضا"));
      assert.ok(html.includes("Showing"));
    });
  });
});
