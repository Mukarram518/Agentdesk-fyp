import test, { describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { PublicShareableChatShell } from "../components/widget/PublicShareableChatShell";
import {
  buildPublicChatShareUrl,
  buildWidgetEmbedSnippet,
  MAX_ALLOWED_BUSINESS_ORIGINS,
  validateOriginDraftInput,
} from "../lib/widget/setup-helpers";
import {
  createHostedPublicChatSession,
  PublicChatHttpError,
  sendHostedPublicChatMessage,
} from "../lib/widget/public-chat-client";
import {
  createSignedInternalEmbedConfigHeaders,
  INTERNAL_NONCE_HEADER,
  INTERNAL_SIGNATURE_HEADER,
  INTERNAL_TIMESTAMP_HEADER,
  INTERNAL_WIDGET_HOSTED_SESSION_PATH,
} from "../lib/widget/internal-auth";

const FRONTEND_ROOT = path.resolve(process.cwd());
const SAMPLE_WIDGET_ID = "550e8400-e29b-41d4-a716-446655440000";

describe("Phase 17 Stage 4 — Web Chat Setup Helpers", () => {
  test("builds normalized shareable link and embed script snippet without sequential IDs", () => {
    const shareUrl = buildPublicChatShareUrl(
      "https://app.agentdesk.pk/",
      SAMPLE_WIDGET_ID.toUpperCase()
    );
    assert.equal(shareUrl, `https://app.agentdesk.pk/chat/${SAMPLE_WIDGET_ID}`);

    const snippet = buildWidgetEmbedSnippet(
      "https://app.agentdesk.pk/",
      SAMPLE_WIDGET_ID
    );
    assert.equal(
      snippet,
      `<script src="https://app.agentdesk.pk/widget-loader.js" data-widget-id="${SAMPLE_WIDGET_ID}" defer></script>`
    );

    assert.equal(buildPublicChatShareUrl("https://app.agentdesk.pk", "not-a-uuid"), "");
    assert.equal(buildWidgetEmbedSnippet("https://app.agentdesk.pk", "12345"), "");
  });

  test("validates owner website origins cleanly and enforces policy/limits", () => {
    const validHttps = validateOriginDraftInput("HTTPS://Shop.Example.com/", []);
    assert.deepEqual(validHttps, {
      valid: true,
      origin: "https://shop.example.com",
      error: null,
    });

    const validLocalDev = validateOriginDraftInput(
      "http://localhost:3000",
      [],
      "development"
    );
    assert.equal(validLocalDev.valid, true);
    assert.equal(validLocalDev.origin, "http://localhost:3000");

    const invalidHttpProd = validateOriginDraftInput(
      "http://shop.example.com",
      [],
      "production"
    );
    assert.equal(invalidHttpProd.valid, false);
    assert.ok(invalidHttpProd.error?.includes("https://"));

    const invalidPath = validateOriginDraftInput("https://shop.example.com/chat", []);
    assert.equal(invalidPath.valid, false);

    const invalidWildcard = validateOriginDraftInput("https://*.example.com", []);
    assert.equal(invalidWildcard.valid, false);

    const duplicate = validateOriginDraftInput("https://shop.example.com", [
      "https://shop.example.com",
    ]);
    assert.equal(duplicate.valid, false);
    assert.ok(duplicate.error?.includes("already"));

    const maxList = Array.from(
      { length: MAX_ALLOWED_BUSINESS_ORIGINS },
      (_, idx) => `https://site${idx}.example.com`
    );
    const overLimit = validateOriginDraftInput("https://extra.example.com", maxList);
    assert.equal(overLimit.valid, false);
    assert.ok(overLimit.error?.includes(String(MAX_ALLOWED_BUSINESS_ORIGINS)));
  });
});

describe("Phase 17 Stage 4 — PublicShareableChatShell SSR States & Bilingual RTL", () => {
  test("renders safe unavailable state when chat link is invalid or inactive", () => {
    const html = renderToStaticMarkup(
      React.createElement(PublicShareableChatShell, {
        status: "unavailable",
        widgetId: null,
      })
    );
    assert.ok(html.includes('data-testid="public-chat-unavailable"'));
    assert.ok(html.includes("Chat Link Unavailable"));
    assert.ok(!html.includes("business_id"));
  });

  test("renders friendly paused state with business name when Web Chat Agent is disabled", () => {
    const html = renderToStaticMarkup(
      React.createElement(PublicShareableChatShell, {
        status: "disabled",
        widgetId: SAMPLE_WIDGET_ID,
        businessName: "Lahore Dental Care",
      })
    );
    assert.ok(html.includes('data-testid="public-chat-disabled"'));
    assert.ok(html.includes("Lahore Dental Care"));
    assert.ok(html.includes("paused"));
  });

  test("renders active English and Urdu RTL shareable chat experience", () => {
    const html = renderToStaticMarkup(
      React.createElement(PublicShareableChatShell, {
        status: "active",
        widgetId: SAMPLE_WIDGET_ID,
        businessName: "Noor Electronics",
        greeting: "خوش آمدید! ہم آپ کی کیا مدد کر سکتے ہیں؟",
        languagePriority: ["ur", "en"],
        apiBaseUrl: "https://api.agentdesk.pk",
      })
    );
    assert.ok(html.includes('data-testid="public-chat-shell"'));
    assert.ok(html.includes("Noor Electronics"));
    assert.ok(html.includes('dir="rtl"'));
    assert.ok(html.includes("خوش آمدید"));
    assert.ok(html.includes("UR / EN") || html.includes("ur / en"));
    assert.ok(html.includes('data-testid="public-chat-input"'));
    assert.ok(html.includes('data-testid="public-chat-send"'));
  });
});

describe("Phase 17 Stage 4 — Hosted Session Client & Internal Auth Signing", () => {
  test("signs POST hosted-session headers with method and path parity", () => {
    const headers = createSignedInternalEmbedConfigHeaders(SAMPLE_WIDGET_ID, {
      method: "POST",
      path: INTERNAL_WIDGET_HOSTED_SESSION_PATH,
      secretOverride: "0123456789abcdef0123456789abcdef_secret",
    });
    assert.ok(headers);
    assert.ok(headers[INTERNAL_TIMESTAMP_HEADER]);
    assert.ok(headers[INTERNAL_NONCE_HEADER]);
    assert.match(headers[INTERNAL_SIGNATURE_HEADER], /^[0-9a-f]{64}$/);
  });

  test("createHostedPublicChatSession and sendHostedPublicChatMessage enforce no-store & omit", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const mockFetch: typeof fetch = async (input, init) => {
      calls.push({ url: String(input), init });
      if (String(input).includes("/api/public-chat/session")) {
        return new Response(
          JSON.stringify({ token: "jwt-token-val", expires_at: "2026-12-16T12:00:00Z" }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }
      return new Response(
        JSON.stringify({
          conversation_id: SAMPLE_WIDGET_ID,
          message: {
            id: "11111111-1111-4111-8111-111111111111",
            role: "assistant",
            content: "Here is our price list.",
            created_at: "2026-12-16T11:50:00Z",
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    };

    const sess = await createHostedPublicChatSession({
      publicWidgetId: SAMPLE_WIDGET_ID,
      fetchFn: mockFetch,
    });
    assert.equal(sess.token, "jwt-token-val");
    assert.equal(calls[0].init?.credentials, "omit");
    assert.equal(calls[0].init?.cache, "no-store");

    const reply = await sendHostedPublicChatMessage({
      apiBaseUrl: "https://api.agentdesk.pk/",
      token: sess.token,
      conversationId: null,
      message: "Price please",
      requestId: "22222222-2222-4222-8222-222222222222",
      fetchFn: mockFetch,
    });
    assert.equal(reply.message.content, "Here is our price list.");
    assert.equal(calls[1].url, "https://api.agentdesk.pk/api/v1/chat/messages");
    assert.equal(calls[1].init?.credentials, "omit");

    const errorFetch: typeof fetch = async () =>
      new Response(JSON.stringify({ detail: "Too many messages." }), {
        status: 429,
        headers: { "Content-Type": "application/json" },
      });

    await assert.rejects(
      () =>
        sendHostedPublicChatMessage({
          apiBaseUrl: "https://api.agentdesk.pk",
          token: sess.token,
          conversationId: null,
          message: "Ping",
          requestId: "33333333-3333-4333-8333-333333333333",
          fetchFn: errorFetch,
        }),
      (err: unknown) =>
        err instanceof PublicChatHttpError &&
        err.status === 429 &&
        err.message === "Too many messages."
    );
  });
});

describe("Phase 17 Stage 4 — Source Security & Wiring Checks", () => {
  test("public shareable chat shell stores no tokens in localStorage or sessionStorage", () => {
    const shellSource = fs.readFileSync(
      path.join(FRONTEND_ROOT, "components", "widget", "PublicShareableChatShell.tsx"),
      "utf8"
    );
    const clientSource = fs.readFileSync(
      path.join(FRONTEND_ROOT, "lib", "widget", "public-chat-client.ts"),
      "utf8"
    );
    for (const src of [shellSource, clientSource]) {
      assert.equal(src.includes("localStorage"), false);
      assert.equal(src.includes("sessionStorage"), false);
      assert.equal(src.includes("document.cookie"), false);
    }
  });

  test("API client exposes widget settings methods and dashboard pages wire setup card", () => {
    const apiClientSrc = fs.readFileSync(
      path.join(FRONTEND_ROOT, "lib", "api", "client.ts"),
      "utf8"
    );
    assert.ok(apiClientSrc.includes("/api/v1/businesses/current/widget"));
    assert.ok(apiClientSrc.includes("/api/v1/businesses/current/widget/rotate"));
    assert.ok(apiClientSrc.includes("getWidgetSettings("));
    assert.ok(apiClientSrc.includes("updateWidgetOrigins("));
    assert.ok(apiClientSrc.includes("rotateWidgetId("));

    const settingsSrc = fs.readFileSync(
      path.join(FRONTEND_ROOT, "app", "(dashboard)", "settings", "page.tsx"),
      "utf8"
    );
    assert.ok(settingsSrc.includes("WebChatWidgetSetupCard"));
    assert.ok(settingsSrc.includes("ChatPreviewDrawer"));

    const agentsSrc = fs.readFileSync(
      path.join(FRONTEND_ROOT, "app", "(dashboard)", "agents", "page.tsx"),
      "utf8"
    );
    assert.ok(agentsSrc.includes("/settings#web-chat-widget"));
    assert.ok(agentsSrc.includes("Preview Web Chat"));
  });
});
