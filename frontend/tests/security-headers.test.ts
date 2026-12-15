import test, { describe, afterEach } from "node:test";
import assert from "node:assert/strict";
import nextConfig from "../next.config";
import { buildNextSecurityHeaders } from "../lib/security/headers";
import { ApiClient } from "../lib/api/client";

function headersToMap(
  entries: Array<{ key: string; value: string }>
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const entry of entries) {
    out[entry.key.toLowerCase()] = entry.value;
  }
  return out;
}

describe("Phase 16 Stage 1 Frontend Security Headers & CSRF Header", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("buildNextSecurityHeaders emits baseline headers and gates HSTS strictly to production", () => {
    const devRules = buildNextSecurityHeaders({ isProduction: false });
    const devGlobal = devRules.find((r) => r.source === "/:path*");
    assert.ok(devGlobal);
    const devMap = headersToMap(devGlobal.headers);
    assert.strictEqual(devMap["x-content-type-options"], "nosniff");
    assert.strictEqual(devMap["referrer-policy"], "strict-origin-when-cross-origin");
    assert.ok(devMap["permissions-policy"].includes("microphone=()"));
    assert.strictEqual(devMap["strict-transport-security"], undefined);

    const prodRules = buildNextSecurityHeaders({ isProduction: true });
    const prodGlobal = prodRules.find((r) => r.source === "/:path*");
    assert.ok(prodGlobal);
    const prodMap = headersToMap(prodGlobal.headers);
    assert.strictEqual(
      prodMap["strict-transport-security"],
      "max-age=31536000; includeSubDomains"
    );

    const voiceRule = prodRules.find((r) => r.source === "/voice");
    assert.ok(voiceRule);
    assert.ok(
      headersToMap(voiceRule.headers)["permissions-policy"].includes("microphone=(self)")
    );
  });

  test("frame protections apply to dashboard routes while excluding /widget/embed", async () => {
    const rules = buildNextSecurityHeaders({ isProduction: true });
    const frameRule = rules.find((r) => r.source.includes("widget/embed"));
    assert.ok(frameRule);
    const frameMap = headersToMap(frameRule.headers);
    assert.strictEqual(frameMap["x-frame-options"], "DENY");
    assert.ok(frameMap["content-security-policy"].includes("frame-ancestors 'none'"));

    // Extract negative lookahead pattern and verify path matching semantics
    assert.strictEqual(frameRule.source, "/((?!widget/embed(?:/|$)).*)");
    const matcher = new RegExp(`^${frameRule.source}$`);
    for (const dashboardPath of ["/", "/login", "/settings", "/analytics", "/voice", "/widget/loader.js"]) {
      assert.ok(matcher.test(dashboardPath), `Expected frame protection on ${dashboardPath}`);
    }
    for (const embedPath of ["/widget/embed", "/widget/embed/"]) {
      assert.strictEqual(
        matcher.test(embedPath),
        false,
        `Expected /widget/embed dynamic CSP to remain unmasked on ${embedPath}`
      );
    }

    assert.ok(typeof nextConfig.headers === "function");
    const configured = await nextConfig.headers();
    assert.ok(Array.isArray(configured) && configured.length >= 4);
  });

  test("ApiClient adds X-Requested-With on cookie-credentialed mutations only", async () => {
    const seen: Array<{ method: string; xrw: string | null; credentials?: RequestCredentials }> = [];
    globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
      const hdrs = new Headers(init?.headers);
      seen.push({
        method: (init?.method || "GET").toUpperCase(),
        xrw: hdrs.get("X-Requested-With"),
        credentials: init?.credentials,
      });
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    const client = new ApiClient("http://localhost:8000");

    // 1. GET with credentials: include -> NO X-Requested-With
    await client.get("/api/v1/auth/me");
    // 2. Empty-body POST (logout) with credentials: include -> sends X-Requested-With
    await client.post("/api/v1/auth/logout");
    // 3. Multipart FormData POST with credentials: include -> sends X-Requested-With
    const form = new FormData();
    form.set("file", new Blob(["%PDF-1.4\n"], { type: "application/pdf" }), "doc.pdf");
    await client.post("/api/v1/knowledge/files", form);
    // 4. PUT / PATCH / DELETE -> sends X-Requested-With
    await client.put("/api/v1/agents/config", { tone: "friendly" });
    await client.patch("/api/v1/leads/123", { status: "contacted" });
    await client.delete("/api/v1/knowledge/123");
    // 5. Public widget POST with credentials: "omit" -> omits X-Requested-With (keeps public CORS strict)
    await client.request("/api/v1/chat/messages", {
      method: "POST",
      credentials: "omit",
      body: { message: "hi", request_id: "550e8400-e29b-41d4-a716-446655440000" },
    });

    assert.strictEqual(seen[0].method, "GET");
    assert.strictEqual(seen[0].xrw, null);

    for (const idx of [1, 2, 3, 4, 5]) {
      assert.strictEqual(seen[idx].xrw, "XMLHttpRequest");
      assert.strictEqual(seen[idx].credentials, "include");
    }

    assert.strictEqual(seen[6].method, "POST");
    assert.strictEqual(seen[6].credentials, "omit");
    assert.strictEqual(seen[6].xrw, null);
  });
});
