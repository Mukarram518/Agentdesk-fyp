import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiClient, ApiHttpError } from "../lib/api/client";
import { BusinessContext, type BusinessContextType } from "../lib/business/BusinessContext";
import {
  buildLeadDetailQueryKey,
  buildLeadListQueryKey,
  INITIAL_LEAD_STATE,
  LeadStore,
} from "../lib/leads/lead-store";
import {
  LeadProvider,
  useExportLeads,
  useLead,
  useLeads,
  useUpdateLeadStatus,
  type UseExportLeadsReturn,
  type UseLeadReturn,
  type UseLeadsReturn,
  type UseUpdateLeadStatusReturn,
} from "../lib/leads/use-leads";
import type { BusinessResponse } from "../types/business";
import type { Lead, LeadListResponse } from "../types/leads";

describe("Frontend Lead State Store & Hooks", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  const sampleLeadA: Lead = {
    id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    business_id: "biz-alpha",
    conversation_id: "conv-1",
    name: "Ali Raza",
    contact: "+923001112233",
    need: "Enterprise plan",
    score: "hot",
    status: "new",
    buying_signals: ["explicit_buy_intent"],
    source_channel: "web",
    notified_at: null,
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
  };

  const sampleBusiness: BusinessResponse = {
    id: "biz-alpha",
    name: "Alpha Clinic",
    slug: "alpha-clinic",
    is_active: true,
    role: "owner",
    created_at: "2026-10-13T10:00:00Z",
    updated_at: "2026-10-13T10:00:00Z",
  };

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  describe("Query Keys & Store Lifecycle", () => {
    test("query keys distinguish filters, sort, order, pagination, and tenant businessId", () => {
      const kDefaultA = buildLeadListQueryKey("biz-a");
      const kDefaultB = buildLeadListQueryKey("biz-b");
      const kStatus = buildLeadListQueryKey("biz-a", { status: "qualified" });
      const kScore = buildLeadListQueryKey("biz-a", { status: "qualified", score: "hot" });
      const kDates = buildLeadListQueryKey("biz-a", {
        status: "qualified",
        score: "hot",
        date_from: "2026-12-01T00:00:00Z",
        date_to: "2026-12-02T00:00:00Z",
      });
      const kSort = buildLeadListQueryKey("biz-a", { sort: "score", order: "asc" });
      const kPage2 = buildLeadListQueryKey("biz-a", { limit: 25, offset: 25 });

      const uniqueKeys = new Set([
        kDefaultA,
        kDefaultB,
        kStatus,
        kScore,
        kDates,
        kSort,
        kPage2,
      ]);
      assert.strictEqual(uniqueKeys.size, 7);

      // Equivalent defaults match canonically
      assert.strictEqual(
        buildLeadListQueryKey("biz-a", {}),
        buildLeadListQueryKey("biz-a", { sort: "created_at", order: "desc", limit: 50, offset: 0 })
      );

      assert.notStrictEqual(
        buildLeadDetailQueryKey("biz-a", sampleLeadA.id),
        buildLeadDetailQueryKey("biz-b", sampleLeadA.id)
      );
    });

    test("getServerSnapshot returns frozen SSR initial state and fetchLeads deduplicates concurrent calls", async () => {
      let fetchCalls = 0;
      const listRes: LeadListResponse = {
        items: [sampleLeadA],
        total: 1,
        limit: 50,
        offset: 0,
      };

      globalThis.fetch = async () => {
        fetchCalls++;
        await new Promise((r) => setTimeout(r, 15));
        return new Response(JSON.stringify(listRes), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      };

      const store = new LeadStore({ client: mockClient, businessId: "biz-alpha" });
      assert.ok(Object.isFrozen(store.getServerSnapshot()));
      assert.strictEqual(store.getServerSnapshot(), INITIAL_LEAD_STATE);

      // Concurrent calls with the exact same key coalesce into 1 HTTP request
      const [first, second] = await Promise.all([
        store.fetchLeads({ status: "new" }),
        store.fetchLeads({ status: "new" }),
      ]);
      assert.strictEqual(fetchCalls, 1);
      assert.strictEqual(first?.total, 1);
      assert.strictEqual(second?.items[0].id, sampleLeadA.id);

      // Cached non-stale result avoids redundant refetch
      await store.fetchLeads({ status: "new" });
      assert.strictEqual(fetchCalls, 1);
    });

    test("switching business wipes cached lead data and discards stale in-flight responses", async () => {
      let resolveAlpha!: (value: Response) => void;
      globalThis.fetch = () =>
        new Promise((resolve) => {
          resolveAlpha = resolve;
        });

      const store = new LeadStore({ client: mockClient, businessId: "biz-alpha" });
      const pendingAlpha = store.fetchLeads();
      store.setBusinessId("biz-beta");

      resolveAlpha(
        new Response(
          JSON.stringify({ items: [sampleLeadA], total: 1, limit: 50, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      );
      const staleResult = await pendingAlpha;
      assert.strictEqual(staleResult, null);
      assert.deepStrictEqual(store.getSnapshot().listQueries, {});
      assert.strictEqual(store.getBusinessId(), "biz-beta");
    });
  });

  describe("Mutation Cache Synchronization & Export State", () => {
    test("successful updateLeadStatus patches cached items, marks queries stale, and refreshes active list", async () => {
      let listFetchCount = 0;
      let patchCount = 0;

      globalThis.fetch = async (input, init) => {
        const url = new URL(String(input));
        if (init?.method === "PATCH") {
          patchCount++;
          return new Response(
            JSON.stringify({ ...sampleLeadA, status: "contacted" }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          );
        }
        if (url.pathname === `/api/v1/leads/${sampleLeadA.id}`) {
          return new Response(JSON.stringify(sampleLeadA), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        listFetchCount++;
        const items =
          listFetchCount === 1
            ? [sampleLeadA]
            : [{ ...sampleLeadA, status: "contacted" }];
        return new Response(
          JSON.stringify({ items, total: 1, limit: 50, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      };

      const store = new LeadStore({ client: mockClient, businessId: "biz-alpha" });
      await store.fetchLeads({ sort: "created_at", order: "desc" });
      await store.fetchLead(sampleLeadA.id);
      const backgroundKey = buildLeadListQueryKey("biz-alpha", { status: "qualified" });

      assert.strictEqual(listFetchCount, 1);

      // Update status -> refreshes active list & updates detail cache
      const updated = await store.updateLeadStatus(sampleLeadA.id, { status: "contacted" });
      assert.strictEqual(patchCount, 1);
      assert.strictEqual(listFetchCount, 2);
      assert.strictEqual(updated.status, "contacted");

      const detailKey = buildLeadDetailQueryKey("biz-alpha", sampleLeadA.id);
      assert.strictEqual(store.getSnapshot().detailQueries[detailKey]?.data?.status, "contacted");
      const activeKey = store.getSnapshot().activeListQueryKey!;
      assert.strictEqual(store.getSnapshot().listQueries[activeKey]?.data?.items[0].status, "contacted");
      assert.strictEqual(store.getSnapshot().listQueries[activeKey]?.isStale, false);

      // Invalidate manually marks all cached queries stale
      await store.invalidateLeadQueries({ leadId: sampleLeadA.id, refetchActive: false });
      assert.strictEqual(store.getSnapshot().listQueries[activeKey]?.isStale, true);
      assert.strictEqual(store.getSnapshot().detailQueries[detailKey]?.isStale, true);
      assert.notStrictEqual(activeKey, backgroundKey);
    });

    test("exportLeads updates loading/error state cleanly and throws typed ApiHttpError on failure", async () => {
      let exportedUrl = "";
      globalThis.fetch = async (input) => {
        exportedUrl = String(input);
        return new Response("\ufeffid,name\r\n1,Ali\r\n", {
          status: 200,
          headers: {
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": 'attachment; filename="leads.csv"',
          },
        });
      };

      const store = new LeadStore({ client: mockClient, businessId: "biz-alpha" });
      store.setActiveFilters({ status: "hot" as never, limit: 10, offset: 20 });

      const result = await store.exportLeads();
      const parsed = new URL(exportedUrl);
      assert.strictEqual(parsed.pathname, "/api/v1/leads/export");
      assert.strictEqual(parsed.searchParams.has("limit"), false);
      assert.strictEqual(parsed.searchParams.has("offset"), false);
      assert.strictEqual(result.filename, "leads.csv");
      assert.strictEqual(store.getSnapshot().isExporting, false);
      assert.strictEqual(store.getSnapshot().exportError, null);

      globalThis.fetch = async () =>
        new Response(JSON.stringify({ detail: "Export rate limit exceeded." }), {
          status: 429,
          statusText: "Too Many Requests",
          headers: { "Content-Type": "application/json" },
        });

      await assert.rejects(
        () => store.exportLeads(),
        (err: unknown) => err instanceof ApiHttpError && err.status === 429
      );
      assert.strictEqual(store.getSnapshot().isExporting, false);
      assert.strictEqual(store.getSnapshot().exportError, "Export rate limit exceeded.");
    });
  });

  describe("React Hooks SSR & Shared Store Integration", () => {
    test("useLeads, useLead, useUpdateLeadStatus, and useExportLeads render safely and share context store", () => {
      let listHook!: UseLeadsReturn;
      let detailHook!: UseLeadReturn;
      let updateHook!: UseUpdateLeadStatusReturn;
      let exportHook!: UseExportLeadsReturn;

      function TestHarness() {
        listHook = useLeads({ status: "qualified", limit: 20, offset: 0 }, { enabled: false });
        detailHook = useLead(sampleLeadA.id, { enabled: false });
        updateHook = useUpdateLeadStatus();
        exportHook = useExportLeads();
        return React.createElement("div", null, listHook.queryKey);
      }

      const businessCtx: BusinessContextType = {
        businesses: [sampleBusiness],
        currentBusiness: sampleBusiness,
        isLoadingBusiness: false,
        businessError: null,
        refreshBusinesses: async () => {},
        createBusiness: async () => sampleBusiness,
      };

      const customStore = new LeadStore({ client: mockClient, businessId: "biz-alpha" });
      const html = renderToStaticMarkup(
        React.createElement(
          BusinessContext.Provider,
          { value: businessCtx },
          React.createElement(
            LeadProvider,
            { store: customStore },
            React.createElement(TestHarness)
          )
        )
      );

      assert.ok(html.includes("biz-alpha"));
      assert.strictEqual(listHook.store, customStore);
      assert.strictEqual(detailHook.store, customStore);
      assert.strictEqual(updateHook.store, customStore);
      assert.strictEqual(exportHook.store, customStore);
      assert.strictEqual(listHook.isLoading, false);
      assert.strictEqual(detailHook.lead, null);
      assert.strictEqual(updateHook.isMutating, false);
      assert.strictEqual(exportHook.isExporting, false);

      // Hooks also work safely outside BusinessProvider & LeadProvider
      let standaloneHook!: UseLeadsReturn;
      function StandaloneComponent() {
        standaloneHook = useLeads(undefined, { client: mockClient, enabled: false });
        return React.createElement("span", null, "ok");
      }
      const standaloneHtml = renderToStaticMarkup(React.createElement(StandaloneComponent));
      assert.ok(standaloneHtml.includes("ok"));
      assert.deepStrictEqual(standaloneHook.leads, []);
    });
  });
});
