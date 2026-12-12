import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiClient, ApiHttpError } from "../lib/api/client";
import {
  connectWhatsApp,
  disconnectWhatsApp,
  getWhatsAppStatus,
} from "../lib/api/whatsapp";
import { WhatsAppStore } from "../lib/whatsapp/whatsapp-store";
import {
  WhatsAppDisconnectDialog,
  WhatsAppSettingsCard,
} from "../components/whatsapp";
import {
  navItems,
  resolveSidebarActiveItem,
  SidebarNav,
} from "../components/layout/Sidebar";
import {
  sanitizeWhatsAppUiError,
  validateWhatsAppConnectDraft,
  type WhatsAppIntegrationStatus,
} from "../types/whatsapp";

describe("Frontend WhatsApp Integration Client, Validation, Store & UI (Phase 11 Stage 7)", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  const disconnectedStatus: WhatsAppIntegrationStatus = {
    connected: false,
    is_enabled: false,
    has_access_token: false,
    phone_number_id: null,
    waba_id: null,
    display_phone_number: null,
    connected_at: null,
    whatsapp_provider: "meta",
    webhook_configured: true,
    status_message: "WhatsApp Cloud API is not connected.",
  };

  const connectedStatus: WhatsAppIntegrationStatus = {
    connected: true,
    is_enabled: true,
    has_access_token: true,
    phone_number_id: "109876543210987",
    waba_id: "987654321098765",
    display_phone_number: "+92 300 1234567",
    connected_at: "2026-12-07T10:00:00Z",
    whatsapp_provider: "meta",
    webhook_configured: true,
    status_message: "WhatsApp Cloud API is connected and enabled.",
  };

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("API helpers call exact /api/v1/integrations/whatsapp endpoints without business_id", async () => {
    const calls: Array<{ url: string; method: string; body?: string }> = [];

    globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method || "GET";
      const body = typeof init?.body === "string" ? init.body : undefined;
      calls.push({ url, method, body });

      if (url.endsWith("/whatsapp/status")) {
        return Promise.resolve(
          new Response(JSON.stringify(disconnectedStatus), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          })
        );
      }
      if (url.endsWith("/whatsapp/connect")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              connected: true,
              is_enabled: true,
              has_access_token: true,
              phone_number_id: "109876543210987",
              waba_id: "987654321098765",
              display_phone_number: "+92 300 1234567",
              connected_at: "2026-12-07T10:00:00Z",
              whatsapp_provider: "meta",
              message: "WhatsApp integration connected successfully.",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.endsWith("/whatsapp/disconnect")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              connected: false,
              is_enabled: false,
              disconnected: true,
              has_access_token: false,
              message: "WhatsApp integration disconnected.",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      throw new Error(`Unexpected URL: ${url}`);
    };

    const st = await getWhatsAppStatus({ client: mockClient });
    assert.strictEqual(st.connected, false);
    assert.strictEqual(st.webhook_configured, true);

    const conn = await connectWhatsApp(
      {
        phone_number_id: " 109876543210987 ",
        waba_id: " 987654321098765 ",
        display_phone_number: " +92 300 1234567 ",
        access_token: "EAAG_test_access_token_12345",
      },
      { client: mockClient }
    );
    assert.strictEqual(conn.connected, true);

    const disc = await disconnectWhatsApp({ client: mockClient });
    assert.strictEqual(disc.disconnected, true);

    assert.strictEqual(calls.length, 3);
    assert.strictEqual(calls[0].method, "GET");
    assert.ok(calls[0].url.endsWith("/api/v1/integrations/whatsapp/status"));
    assert.strictEqual(calls[1].method, "POST");
    assert.ok(calls[1].url.endsWith("/api/v1/integrations/whatsapp/connect"));
    const connectJson = JSON.parse(calls[1].body || "{}");
    assert.strictEqual("business_id" in connectJson, false);
    assert.strictEqual(connectJson.phone_number_id, "109876543210987");
    assert.strictEqual(connectJson.waba_id, "987654321098765");
    assert.strictEqual(calls[2].method, "POST");
    assert.ok(calls[2].url.endsWith("/api/v1/integrations/whatsapp/disconnect"));
  });

  test("validateWhatsAppConnectDraft enforces format checks and allows optional display phone / WABA ID", () => {
    assert.ok(
      validateWhatsAppConnectDraft({
        phoneNumberId: "",
        wabaId: "",
        displayPhoneNumber: "",
        accessToken: "EAAG_valid_token_12345",
      }).error
    );
    assert.ok(
      validateWhatsAppConnectDraft({
        phoneNumberId: "../bad/id",
        wabaId: "",
        displayPhoneNumber: "",
        accessToken: "EAAG_valid_token_12345",
      }).error
    );
    assert.ok(
      validateWhatsAppConnectDraft({
        phoneNumberId: "109876543210987",
        wabaId: "bad/waba",
        displayPhoneNumber: "",
        accessToken: "EAAG_valid_token_12345",
      }).error
    );
    assert.ok(
      validateWhatsAppConnectDraft({
        phoneNumberId: "109876543210987",
        wabaId: "",
        displayPhoneNumber: "not-a-phone",
        accessToken: "EAAG_valid_token_12345",
      }).error
    );
    assert.ok(
      validateWhatsAppConnectDraft({
        phoneNumberId: "109876543210987",
        wabaId: "",
        displayPhoneNumber: "",
        accessToken: "short",
      }).error
    );
    assert.ok(
      validateWhatsAppConnectDraft({
        phoneNumberId: "109876543210987",
        wabaId: "",
        displayPhoneNumber: "",
        accessToken: "EAAG token with space",
      }).error
    );

    const valid = validateWhatsAppConnectDraft({
      phoneNumberId: "109876543210987",
      wabaId: "  ",
      displayPhoneNumber: "",
      accessToken: "EAAG_valid_token_12345",
    });
    assert.strictEqual(valid.error, null);
    assert.deepStrictEqual(valid.payload, {
      phone_number_id: "109876543210987",
      waba_id: null,
      display_phone_number: null,
      access_token: "EAAG_valid_token_12345",
    });
  });

  test("WhatsAppStore connects, sanitizes API error secrecy, isolates tenants, and disconnects", async () => {
    const store = new WhatsAppStore({ client: mockClient, businessId: "biz-a" });
    const secretToken = "EAAG_secret_store_token_must_never_remain";
    let isConnected = false;

    globalThis.fetch = (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/whatsapp/status")) {
        return Promise.resolve(
          new Response(
            JSON.stringify(isConnected ? connectedStatus : disconnectedStatus),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.endsWith("/whatsapp/connect")) {
        if (!isConnected) {
          isConnected = true;
          return Promise.resolve(
            new Response(
              JSON.stringify({
                connected: true,
                is_enabled: true,
                has_access_token: true,
                phone_number_id: connectedStatus.phone_number_id,
                waba_id: connectedStatus.waba_id,
                display_phone_number: connectedStatus.display_phone_number,
                connected_at: connectedStatus.connected_at,
                whatsapp_provider: "meta",
                message: "WhatsApp integration connected successfully.",
              }),
              { status: 200, headers: { "Content-Type": "application/json" } }
            )
          );
        }
        return Promise.resolve(
          new Response(
            JSON.stringify({
              detail: `WhatsApp token rejected for Bearer ${secretToken}`,
            }),
            { status: 401, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      if (url.endsWith("/whatsapp/disconnect")) {
        isConnected = false;
        return Promise.resolve(
          new Response(
            JSON.stringify({
              connected: false,
              is_enabled: false,
              disconnected: true,
              has_access_token: false,
              message: "WhatsApp integration disconnected.",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } }
          )
        );
      }
      throw new Error(`Unexpected URL: ${url}`);
    };

    await store.fetchStatus();
    assert.strictEqual(store.getSnapshot().status?.connected, false);

    // Connect succeeds; snapshot NEVER contains token string
    await store.connect({
      phoneNumberId: "109876543210987",
      wabaId: "987654321098765",
      displayPhoneNumber: "+92 300 1234567",
      accessToken: secretToken,
    });
    const afterConnect = store.getSnapshot();
    assert.strictEqual(afterConnect.status?.connected, true);
    assert.strictEqual(
      JSON.stringify(afterConnect).includes(secretToken),
      false
    );

    // Failed connect redacts any echoed secret token in UI error message
    await assert.rejects(
      () =>
        store.connect({
          phoneNumberId: "109876543210987",
          wabaId: "",
          displayPhoneNumber: "",
          accessToken: secretToken,
        }),
      ApiHttpError
    );
    const errSnapshot = store.getSnapshot();
    assert.ok(errSnapshot.actionError);
    assert.strictEqual(errSnapshot.actionError?.includes(secretToken), false);
    assert.strictEqual(
      sanitizeWhatsAppUiError(`Failed Bearer ${secretToken}`, secretToken).includes(
        secretToken
      ),
      false
    );

    // Disconnect clears connected status
    await store.disconnect();
    assert.strictEqual(store.getSnapshot().status?.connected, false);
    assert.strictEqual(store.getSnapshot().status?.has_access_token, false);

    // Switching workspace wipes state cleanly
    store.setBusinessId("biz-b");
    assert.strictEqual(store.getSnapshot().status, null);
    assert.strictEqual(store.getSnapshot().actionSuccess, null);
  });

  test("WhatsAppSettingsCard and WhatsAppDisconnectDialog render accessible UI without exposing secrets", () => {
    // 1. Disconnected state renders masked token form cleanly
    const disconnectedStore = new WhatsAppStore({
      client: mockClient,
      businessId: "biz-1",
    });
    (disconnectedStore as unknown as { state: unknown }).state = {
      ...disconnectedStore.getSnapshot(),
      status: disconnectedStatus,
      actionError: "WhatsApp access token was rejected or has expired.",
    };
    const disconnectedHtml = renderToStaticMarkup(
      React.createElement(WhatsAppSettingsCard, {
        businessId: "biz-1",
        store: disconnectedStore,
        autoFetch: false,
      })
    );
    assert.ok(disconnectedHtml.includes("WhatsApp Cloud API Integration"));
    assert.ok(disconnectedHtml.includes("Not Connected"));
    assert.ok(disconnectedHtml.includes("Phone Number ID"));
    assert.ok(disconnectedHtml.includes("WhatsApp Business Account ID (WABA ID)"));
    assert.ok(disconnectedHtml.includes("Display Phone Number"));
    assert.ok(disconnectedHtml.includes("Permanent Access Token"));
    assert.ok(disconnectedHtml.includes('type="password"'));
    assert.ok(disconnectedHtml.toLowerCase().includes('autocomplete="off"'));
    assert.ok(disconnectedHtml.includes("Verify &amp; Connect WhatsApp"));
    assert.ok(
      disconnectedHtml.includes("WhatsApp access token was rejected or has expired.")
    );

    // 2. Connected state shows phone metadata, Update/Disconnect actions, and zero tokens
    const connectedStore = new WhatsAppStore({
      client: mockClient,
      businessId: "biz-1",
    });
    (connectedStore as unknown as { state: unknown }).state = {
      ...connectedStore.getSnapshot(),
      status: connectedStatus,
      actionSuccess: "WhatsApp integration connected successfully.",
    };
    const connectedHtml = renderToStaticMarkup(
      React.createElement(WhatsAppSettingsCard, {
        businessId: "biz-1",
        store: connectedStore,
        autoFetch: false,
      })
    );
    assert.ok(connectedHtml.includes("Connected"));
    assert.ok(connectedHtml.includes("+92 300 1234567"));
    assert.ok(connectedHtml.includes("109876543210987"));
    assert.ok(connectedHtml.includes("987654321098765"));
    assert.ok(connectedHtml.includes("Webhook Ready"));
    assert.ok(connectedHtml.includes("Update Credentials"));
    assert.ok(connectedHtml.includes("Disconnect"));
    assert.ok(!connectedHtml.includes("encrypted_access_token"));
    assert.ok(!connectedHtml.includes("EAAG_"));

    // 3. Disconnect confirmation dialog warns clearly about credential wipe & data preservation
    const dialogHtml = renderToStaticMarkup(
      React.createElement(WhatsAppDisconnectDialog, {
        phoneNumberId: "109876543210987",
        displayPhoneNumber: "+92 300 1234567",
        isOpen: true,
        isDisconnecting: false,
        error: null,
        onConfirm: () => {},
        onCancel: () => {},
      })
    );
    assert.ok(dialogHtml.includes("Disconnect WhatsApp Integration"));
    assert.ok(dialogHtml.includes("+92 300 1234567"));
    assert.ok(dialogHtml.includes("109876543210987"));
    assert.ok(dialogHtml.includes("clears the encrypted access token"));
    assert.ok(dialogHtml.includes("Confirm Disconnect"));
  });

  test("Sidebar links Settings nav item to /settings and matches active route", () => {
    const settingsItem = navItems.find((item) => item.id === "settings");
    assert.ok(settingsItem);
    assert.strictEqual(settingsItem.href, "/settings");
    assert.strictEqual(resolveSidebarActiveItem("dashboard", "/settings"), "settings");
    assert.strictEqual(
      resolveSidebarActiveItem("dashboard", "/settings/whatsapp"),
      "settings"
    );
    const navHtml = renderToStaticMarkup(
      React.createElement(SidebarNav, { pathname: "/settings" })
    );
    assert.ok(navHtml.includes('href="/settings"'));
    assert.ok(navHtml.includes('aria-current="page"'));
  });

  test("WhatsAppSettingsCard renders mock provider status cleanly without token leakage", () => {
    const mockConnectedStore = new WhatsAppStore({
      client: mockClient,
      businessId: "biz-mock",
    });
    (mockConnectedStore as unknown as { state: unknown }).state = {
      ...mockConnectedStore.getSnapshot(),
      status: {
        connected: true,
        is_enabled: true,
        has_access_token: true,
        phone_number_id: "mock_pn_12345",
        waba_id: "mock_waba_123",
        display_phone_number: null,
        connected_at: "2026-12-12T10:00:00Z",
        whatsapp_provider: "mock",
        webhook_configured: false,
        status_message: "WhatsApp Cloud API is connected and enabled.",
      },
    };
    const html = renderToStaticMarkup(
      React.createElement(WhatsAppSettingsCard, {
        businessId: "biz-mock",
        store: mockConnectedStore,
        autoFetch: false,
      })
    );
    assert.ok(html.includes("Connected"));
    assert.ok(html.includes("mock_pn_12345"));
    assert.ok(html.includes("mock"));
    assert.ok(html.includes("Webhook Secrets Unset"));
    assert.ok(!html.includes("mock_local_whatsapp_token"));
  });
});
