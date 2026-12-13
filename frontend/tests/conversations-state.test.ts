import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { ApiClient } from "../lib/api/client";
import {
  getConversation,
  getConversationMessages,
  listConversations,
} from "../lib/api/conversations";
import {
  buildConversationDetailQueryKey,
  buildConversationListQueryKey,
  ConversationStore,
  extractConversationApiErrorMessage,
  normalizeConversationFilters,
} from "../lib/conversations/conversation-store";
import type {
  ConversationDetail,
  ConversationListResponse,
} from "../types/conversations";

describe("Frontend Conversation History API & Store (Phase 13)", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("API helpers call expected /api/v1/conversations routes with filters and credentials", async () => {
    const requestedUrls: string[] = [];
    const sampleList: ConversationListResponse = {
      items: [],
      total: 0,
      limit: 20,
      offset: 0,
    };
    const sampleDetail: ConversationDetail = {
      id: "conv-1",
      business_id: "biz-1",
      channel: "whatsapp",
      language: "ur",
      status: "completed",
      started_at: "2026-10-01T10:00:00Z",
      ended_at: "2026-10-01T10:05:00Z",
      outcome: "faq_answered",
      summary: "Customer asked book prices.",
      external_contact_id: "923001234567",
      message_count: 1,
      messages: [
        {
          id: "msg-1",
          conversation_id: "conv-1",
          business_id: "biz-1",
          role: "user",
          content: "کتاب کی قیمت کیا ہے؟",
          reply_to_id: null,
          delivery_status: null,
          delivery_status_updated_at: null,
          created_at: "2026-10-01T10:01:00Z",
        },
      ],
      created_at: "2026-10-01T10:00:00Z",
      updated_at: "2026-10-01T10:05:00Z",
    };

    globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      assert.strictEqual(init?.credentials, "include");
      requestedUrls.push(url);
      if (url.includes("/messages")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              conversation_id: "conv-1",
              items: sampleDetail.messages,
              total: 1,
              limit: 50,
              offset: 0,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.includes("/conversations/conv-1")) {
        return Promise.resolve(
          new Response(JSON.stringify(sampleDetail), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      return Promise.resolve(
        new Response(JSON.stringify(sampleList), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    };

    await listConversations(
      {
        channel: "whatsapp",
        language: "ur",
        status: "completed",
        date_from: "2026-10-01T00:00:00Z",
        date_to: "2026-10-02T23:59:59Z",
        limit: 20,
        offset: 0,
      },
      { client: mockClient }
    );
    const detail = await getConversation("conv-1", { client: mockClient });
    const msgs = await getConversationMessages(
      "conv-1",
      { limit: 50, offset: 0 },
      { client: mockClient }
    );

    assert.ok(requestedUrls[0].includes("/api/v1/conversations?"));
    assert.ok(requestedUrls[0].includes("channel=whatsapp"));
    assert.ok(requestedUrls[0].includes("language=ur"));
    assert.ok(requestedUrls[0].includes("status=completed"));
    assert.ok(requestedUrls[1].endsWith("/api/v1/conversations/conv-1"));
    assert.ok(
      requestedUrls[2].includes("/api/v1/conversations/conv-1/messages")
    );
    assert.strictEqual(detail.id, "conv-1");
    assert.strictEqual(msgs.total, 1);
  });

  test("ConversationStore enforces tenantEpoch isolation, wipes cache on switch, and discards stale responses", async () => {
    let resolveDelayedList!: (res: Response) => void;
    let resolveDelayedDetail!: (res: Response) => void;
    let callNum = 0;

    globalThis.fetch = (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      callNum += 1;
      if (callNum === 1 && !url.includes("/conv-")) {
        return new Promise<Response>((resolve) => {
          resolveDelayedList = resolve;
        });
      }
      if (url.includes("/conv-old")) {
        return new Promise<Response>((resolve) => {
          resolveDelayedDetail = resolve;
        });
      }
      return Promise.resolve(
        new Response(
          JSON.stringify({
            items: [
              {
                id: "conv-b",
                business_id: "biz-b",
                channel: "web",
                language: "en",
                status: "active",
                started_at: "2026-10-05T09:00:00Z",
                ended_at: null,
                outcome: null,
                summary: null,
                external_contact_id: null,
                message_count: 2,
                last_message_preview: "Hello Tenant B",
                last_message_at: "2026-10-05T09:01:00Z",
                created_at: "2026-10-05T09:00:00Z",
                updated_at: "2026-10-05T09:01:00Z",
              },
            ],
            total: 1,
            limit: 20,
            offset: 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      );
    };

    const store = new ConversationStore({
      client: mockClient,
      businessId: "biz-a",
    });
    const epochA = store.getTenantEpoch();

    // Start in-flight list + detail requests for Tenant A
    const pendingListA = store.fetchConversations({ limit: 20, offset: 0 });
    const pendingDetailA = store.fetchConversationDetail("conv-old");

    // Switch immediately to Tenant B -> tenantEpoch increments and Tenant A cache resets
    store.setBusinessId("biz-b");
    assert.strictEqual(store.getTenantEpoch(), epochA + 1);
    assert.deepStrictEqual(store.getSnapshot().listQueries, {});
    assert.deepStrictEqual(store.getSnapshot().detailQueries, {});

    // Resolve stale Tenant A responses AFTER switch -> MUST be discarded cleanly
    resolveDelayedList(
      new Response(
        JSON.stringify({
          items: [
            {
              id: "conv-a-stale",
              business_id: "biz-a",
              channel: "voice",
              language: "ur",
              status: "completed",
              started_at: "2026-10-01T09:00:00Z",
              ended_at: "2026-10-01T09:02:00Z",
              outcome: "stopped_by_client",
              summary: null,
              external_contact_id: null,
              message_count: 1,
              last_message_preview: "Stale A",
              last_message_at: "2026-10-01T09:01:00Z",
              created_at: "2026-10-01T09:00:00Z",
              updated_at: "2026-10-01T09:02:00Z",
            },
          ],
          total: 1,
          limit: 20,
          offset: 0,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      )
    );
    resolveDelayedDetail(
      new Response(
        JSON.stringify({
          id: "conv-old",
          business_id: "biz-a",
          channel: "voice",
          language: "ur",
          status: "completed",
          started_at: "2026-10-01T09:00:00Z",
          ended_at: null,
          outcome: null,
          summary: null,
          external_contact_id: null,
          message_count: 0,
          messages: [],
          created_at: "2026-10-01T09:00:00Z",
          updated_at: "2026-10-01T09:00:00Z",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      )
    );

    assert.strictEqual(await pendingListA, null);
    assert.strictEqual(await pendingDetailA, null);
    assert.deepStrictEqual(store.getSnapshot().listQueries, {});
    assert.deepStrictEqual(store.getSnapshot().detailQueries, {});

    // Fetch Tenant B list cleanly
    const listB = await store.fetchConversations({ limit: 20, offset: 0 });
    assert.ok(listB);
    assert.strictEqual(listB.items[0].id, "conv-b");

    // Reset wipes state cleanly on logout
    store.reset();
    assert.strictEqual(store.getBusinessId(), null);
    assert.deepStrictEqual(store.getSnapshot().listQueries, {});
  });

  test("Query key determinism, filter normalization, 404 safe message, and in-flight deduplication", async () => {
    const norm = normalizeConversationFilters();
    assert.strictEqual(norm.limit, 20);
    assert.strictEqual(norm.offset, 0);
    assert.strictEqual(norm.sort, "started_at");

    const k1 = buildConversationListQueryKey("biz-1", { channel: "voice" });
    const k2 = buildConversationListQueryKey("biz-2", { channel: "voice" });
    assert.notStrictEqual(k1, k2);
    assert.notStrictEqual(
      buildConversationDetailQueryKey("biz-1", "c1"),
      buildConversationDetailQueryKey("biz-2", "c1")
    );

    let fetchCount = 0;
    globalThis.fetch = () => {
      fetchCount += 1;
      return Promise.resolve(
        new Response(
          JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      );
    };

    const store = new ConversationStore({
      client: mockClient,
      businessId: "biz-1",
    });
    const [r1, r2] = await Promise.all([
      store.fetchConversations({ channel: "voice" }),
      store.fetchConversations({ channel: "voice" }),
    ]);
    assert.strictEqual(fetchCount, 1);
    assert.ok(r1 && r2);

    // 404 error returns friendly non-technical message
    globalThis.fetch = () =>
      Promise.resolve(
        new Response(JSON.stringify({ detail: "Conversation not found." }), {
          status: 404,
          headers: { "Content-Type": "application/json" },
        })
      );
    const missing = await store.fetchConversationDetail("missing-id");
    assert.strictEqual(missing, null);
    const errKey = buildConversationDetailQueryKey("biz-1", "missing-id");
    assert.strictEqual(
      store.getSnapshot().detailQueries[errKey]?.error,
      "Conversation not found or no longer accessible."
    );
    assert.strictEqual(
      extractConversationApiErrorMessage(new Error("Network error")),
      "Network error"
    );
  });

  test("Roman Urdu / Mixed language filter serializes as ?language=mixed with isolated query keys", async () => {
    const requestedUrls: string[] = [];
    globalThis.fetch = (input: RequestInfo | URL) => {
      requestedUrls.push(typeof input === "string" ? input : input.toString());
      return Promise.resolve(
        new Response(
          JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      );
    };

    const store = new ConversationStore({
      client: mockClient,
      businessId: "biz-1",
    });
    await store.fetchConversations({ language: "mixed" });

    assert.strictEqual(requestedUrls.length, 1);
    assert.ok(requestedUrls[0].includes("language=mixed"));
    assert.strictEqual(
      normalizeConversationFilters({ language: "mixed" }).language,
      "mixed"
    );
    assert.notStrictEqual(
      buildConversationListQueryKey("biz-1", { language: "mixed" }),
      buildConversationListQueryKey("biz-1", { language: "ur" })
    );
    assert.notStrictEqual(
      buildConversationListQueryKey("biz-1", { language: "mixed" }),
      buildConversationListQueryKey("biz-1", {})
    );
  });
});
