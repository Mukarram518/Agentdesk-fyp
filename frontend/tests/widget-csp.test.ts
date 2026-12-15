import test, { describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { NextRequest } from "next/server";

import {
  FRAME_ANCESTORS_NONE,
  buildFrameAncestorsCsp,
  buildWidgetEmbedCsp,
  normalizeWidgetOrigin,
  parsePublicEmbedConfigResponse,
  resolveServerBackendBaseUrl,
  resolveWidgetEnvironment,
  validatePublicOriginPolicy,
} from "../lib/widget/csp";
import {
  INTERNAL_NONCE_HEADER,
  INTERNAL_SIGNATURE_HEADER,
  INTERNAL_TIMESTAMP_HEADER,
  INTERNAL_WIDGET_EMBED_CONFIG_PATH,
  VERIFIED_WIDGET_CONTEXT_HEADER,
  buildInternalEmbedConfigCanonicalMessage,
  createSignedInternalEmbedConfigHeaders,
  createSignedWidgetPageContextHeader,
  signInternalEmbedConfigRequest,
  verifySignedWidgetPageContextHeader,
} from "../lib/widget/internal-auth";
import { config as proxyConfig, proxy } from "../proxy";
import WidgetLayout from "../app/(widget)/layout";
import { PublicWidgetEmbedShell } from "../components/widget/PublicWidgetEmbedShell";

const VALID_WIDGET_ID = "550e8400-e29b-41d4-a716-446655440000";
const TEST_INTERNAL_SECRET = "0123456789abcdef0123456789abcdef_test_secret";
const TEST_VECTOR_EXPECTED_SIG =
  "04f4badc5a4eb9bd8674682d8d870dc6002ad6d505afe48addc49df8cbcfe28f";
const FRONTEND_ROOT = path.resolve(process.cwd());

function buildEmbedRequest(
  query: Record<string, string | undefined>,
  headers: Record<string, string> = {}
): NextRequest {
  const url = new URL("https://widget.agentdesk.example/widget/embed");
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined) {
      url.searchParams.set(key, value);
    }
  }
  return new NextRequest(url, { headers });
}

interface CapturedFetchCall {
  url: string;
  init?: RequestInit;
}

async function withMockBackendFetch(
  handler: (url: string, init?: RequestInit) => Promise<Response>,
  fn: (calls: CapturedFetchCall[]) => Promise<void>
): Promise<void> {
  const originalFetch = globalThis.fetch;
  const originalApiUrl = process.env.NEXT_PUBLIC_API_URL;
  const originalInternalSecret = process.env.INTERNAL_WIDGET_CONFIG_SECRET;
  const calls: CapturedFetchCall[] = [];

  process.env.NEXT_PUBLIC_API_URL = "https://backend.internal.test";
  process.env.INTERNAL_WIDGET_CONFIG_SECRET = TEST_INTERNAL_SECRET;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    calls.push({ url, init });
    return handler(url, init);
  }) as typeof fetch;

  try {
    await fn(calls);
  } finally {
    globalThis.fetch = originalFetch;
    if (originalApiUrl === undefined) {
      delete process.env.NEXT_PUBLIC_API_URL;
    } else {
      process.env.NEXT_PUBLIC_API_URL = originalApiUrl;
    }
    if (originalInternalSecret === undefined) {
      delete process.env.INTERNAL_WIDGET_CONFIG_SECRET;
    } else {
      process.env.INTERNAL_WIDGET_CONFIG_SECRET = originalInternalSecret;
    }
  }
}

async function withEnvOverrides(
  overrides: Record<string, string | undefined>,
  fn: () => Promise<void>
): Promise<void> {
  const previous = new Map<string, string | undefined>();
  for (const [key, value] of Object.entries(overrides)) {
    previous.set(key, process.env[key]);
    if (value === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = value;
    }
  }

  try {
    await fn();
  } finally {
    for (const [key, oldValue] of previous.entries()) {
      if (oldValue === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = oldValue;
      }
    }
  }
}

describe("Phase 7B.1.3: Dynamic CSP & Next.js Proxy Frame Protection", () => {
  describe("CSP Construction & Origin Policy Validation", () => {
    test("1. Valid HTTPS origin normalizes and produces explicit frame-ancestors header", () => {
      assert.strictEqual(
        normalizeWidgetOrigin("HTTPS://Merchant.Example:443/"),
        "https://merchant.example"
      );
      assert.strictEqual(
        buildFrameAncestorsCsp(["HTTPS://Merchant.Example:443/"], { environment: "production" }),
        "frame-ancestors https://merchant.example"
      );
      assert.strictEqual(
        buildFrameAncestorsCsp(["https://app.merchant.example:8443"], { environment: "production" }),
        "frame-ancestors https://app.merchant.example:8443"
      );
    });

    test("2. Multiple valid origins are deduplicated in order", () => {
      const csp = buildFrameAncestorsCsp(
        [
          "https://store.example.com",
          "https://checkout.store.example.com",
          "HTTPS://STORE.EXAMPLE.COM:443/",
        ],
        { environment: "production" }
      );
      assert.strictEqual(
        csp,
        "frame-ancestors https://store.example.com https://checkout.store.example.com"
      );
    });

    test("3. Development localhost HTTP (localhost and 127.0.0.1) is permitted in development", () => {
      const csp = buildFrameAncestorsCsp(
        ["http://localhost:3000", "http://127.0.0.1:8080"],
        { environment: "development" }
      );
      assert.strictEqual(csp, "frame-ancestors http://localhost:3000 http://127.0.0.1:8080");
    });

    test("4. Development IPv6 localhost is normalized and permitted in development", () => {
      const csp = buildFrameAncestorsCsp(["HTTP://[::1]:3000/"], { environment: "development" });
      assert.strictEqual(csp, "frame-ancestors http://[::1]:3000");
    });

    test("5. Production rejects HTTP customer origins and HTTP localhost", () => {
      assert.strictEqual(
        validatePublicOriginPolicy("http://customer.example.com", "production"),
        null
      );
      assert.strictEqual(
        validatePublicOriginPolicy("http://customer.example.com", "development"),
        null
      );
      assert.strictEqual(
        validatePublicOriginPolicy("http://localhost:3000", "production"),
        null
      );
      assert.strictEqual(
        validatePublicOriginPolicy("http://[::1]:3000", "production"),
        null
      );
      assert.strictEqual(
        buildFrameAncestorsCsp(
          ["http://customer.example.com", "http://localhost:3000", "http://[::1]:3000"],
          { environment: "production" }
        ),
        FRAME_ANCESTORS_NONE
      );
    });

    test("6. Empty origins returns frame-ancestors 'none'", () => {
      assert.strictEqual(buildFrameAncestorsCsp([], { environment: "production" }), FRAME_ANCESTORS_NONE);
      assert.strictEqual(
        buildFrameAncestorsCsp(["https://shop.example"], { chatEnabled: false }),
        FRAME_ANCESTORS_NONE
      );
    });

    test("7. Wildcard origins are rejected and never emitted", () => {
      for (const candidate of ["*", " * ", "https://*.example.com", "https://example.com:*"]) {
        assert.strictEqual(normalizeWidgetOrigin(candidate), null);
      }
      assert.strictEqual(buildFrameAncestorsCsp(["*"]), FRAME_ANCESTORS_NONE);
      assert.strictEqual(
        buildFrameAncestorsCsp(["*", "https://shop.example"]),
        "frame-ancestors https://shop.example"
      );
    });

    test("8. Null and empty inputs are rejected", () => {
      for (const candidate of ["null", "NULL", "", "   ", null, undefined, 123, {}]) {
        assert.strictEqual(normalizeWidgetOrigin(candidate), null);
      }
      assert.strictEqual(buildFrameAncestorsCsp(["null"]), FRAME_ANCESTORS_NONE);
    });

    test("9. Paths, queries, fragments, and credentials are rejected", () => {
      const invalidOrigins = [
        "https://merchant.example/embed",
        "https://merchant.example//",
        "https://merchant.example?foo=bar",
        "https://merchant.example?",
        "https://merchant.example#section",
        "https://merchant.example#",
        "https://user:pass@merchant.example",
        "https://user@merchant.example",
      ];
      for (const candidate of invalidOrigins) {
        assert.strictEqual(normalizeWidgetOrigin(candidate), null, `Expected rejection for ${candidate}`);
      }
      assert.strictEqual(buildFrameAncestorsCsp(invalidOrigins), FRAME_ANCESTORS_NONE);
    });

    test("10. Malformed strings and CSP injection attempts are rejected", () => {
      const injections = [
        "https://merchant.example; script-src 'unsafe-inline'",
        "https://merchant.example'unsafe-eval'",
        "'unsafe-inline'",
        "'unsafe-eval'",
        "'self'",
        "https://merchant.example\r\nX-Injected: true",
        "https://merchant.example https://evil.example",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "ftp://merchant.example",
        "https://merchant.example,https://evil.example",
      ];
      for (const candidate of injections) {
        assert.strictEqual(normalizeWidgetOrigin(candidate), null, `Expected injection rejection for ${candidate}`);
      }
      assert.strictEqual(buildFrameAncestorsCsp(injections), FRAME_ANCESTORS_NONE);
    });
  });

  describe("Proxy Behavior & Backend Validation", () => {
    test("11 & 23 & 26 & 28. Valid UUID and matching parentOrigin emits validated CSP without conflicting X-Frame-Options", async () => {
      await withMockBackendFetch(
        async () =>
          Response.json({
            business_name: "Apex Clinic",
            chat_enabled: true,
            greeting: "Salam! How can I help?",
            language_priority: ["en", "ur"],
            allowed_origins: [
              "https://merchant.example",
              "https://checkout.merchant.example",
            ],
          }),
        async (calls) => {
          // Even if a malicious backendUrl query param is supplied, it must be ignored
          const req = buildEmbedRequest({
            widgetId: VALID_WIDGET_ID,
            parentOrigin: "HTTPS://Merchant.Example:443/",
            backendUrl: "https://attacker.example",
          });

          const res = await proxy(req);
          assert.strictEqual(calls.length, 1);
          assert.strictEqual(
            calls[0].url,
            `https://backend.internal.test${INTERNAL_WIDGET_EMBED_CONFIG_PATH}?public_widget_id=${VALID_WIDGET_ID}`
          );
          assert.strictEqual(calls[0].init?.cache, "no-store");
          assert.strictEqual(calls[0].init?.credentials, "omit");

          const outboundHeaders = new Headers(calls[0].init?.headers);
          assert.ok(outboundHeaders.get(INTERNAL_TIMESTAMP_HEADER));
          assert.ok(outboundHeaders.get(INTERNAL_NONCE_HEADER));
          assert.match(outboundHeaders.get(INTERNAL_SIGNATURE_HEADER) ?? "", /^[0-9a-f]{64}$/);

          assert.strictEqual(
            res.headers.get("Content-Security-Policy"),
            buildWidgetEmbedCsp("frame-ancestors https://merchant.example")
          );
          assert.strictEqual(res.headers.get("X-Frame-Options"), null);
          assert.strictEqual(res.headers.get("Cache-Control"), "no-store");
          assert.ok(!res.headers.get("Content-Security-Policy")?.includes("*"));
          assert.ok(!res.headers.get("Content-Security-Policy")?.includes("checkout.merchant.example"));
        }
      );
    });

    test("12. Missing widgetId fails closed without calling backend", async () => {
      await withMockBackendFetch(
        async () => {
          throw new Error("Should not call backend");
        },
        async (calls) => {
          const res = await proxy(buildEmbedRequest({ parentOrigin: "https://merchant.example" }));
          assert.strictEqual(calls.length, 0);
          assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
          assert.strictEqual(res.headers.get("Cache-Control"), "no-store");
        }
      );
    });

    test("13. Invalid widgetId fails closed without calling backend", async () => {
      await withMockBackendFetch(
        async () => {
          throw new Error("Should not call backend");
        },
        async (calls) => {
          const res = await proxy(
            buildEmbedRequest({
              widgetId: "not-a-valid-uuid",
              parentOrigin: "https://merchant.example",
            })
          );
          assert.strictEqual(calls.length, 0);
          assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
          assert.strictEqual(res.headers.get("Cache-Control"), "no-store");
        }
      );
    });

    test("14. Missing parentOrigin fails closed", async () => {
      await withMockBackendFetch(
        async () =>
          Response.json({
            business_name: "Apex Clinic",
            chat_enabled: true,
            greeting: null,
            language_priority: ["en"],
            allowed_origins: ["https://merchant.example"],
          }),
        async () => {
          const res = await proxy(buildEmbedRequest({ widgetId: VALID_WIDGET_ID }));
          assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
          assert.strictEqual(res.headers.get("Cache-Control"), "no-store");
        }
      );
    });

    test("15. Invalid parentOrigin fails closed", async () => {
      await withMockBackendFetch(
        async () =>
          Response.json({
            business_name: "Apex Clinic",
            chat_enabled: true,
            greeting: null,
            language_priority: ["en"],
            allowed_origins: ["https://merchant.example"],
          }),
        async () => {
          for (const badOrigin of [
            "*",
            "null",
            "http://merchant.example",
            "https://merchant.example/path",
            "https://merchant.example; script-src *",
            "javascript:alert(1)",
          ]) {
            const res = await proxy(
              buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: badOrigin })
            );
            assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
            assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
            assert.strictEqual(res.headers.get("Cache-Control"), "no-store");
          }
        }
      );
    });

    test("16. Parent origin not in backend allowlist fails closed (including prefix/suffix spoofs)", async () => {
      await withMockBackendFetch(
        async () =>
          Response.json({
            business_name: "Apex Clinic",
            chat_enabled: true,
            greeting: null,
            language_priority: ["en"],
            allowed_origins: ["https://merchant.example"],
          }),
        async () => {
          for (const spoof of [
            "https://evil-merchant.example",
            "https://merchant.example.evil.com",
            "https://other.example",
          ]) {
            const res = await proxy(
              buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: spoof })
            );
            assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
            assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
          }
        }
      );
    });

    test("17. Unknown or inactive widget (HTTP 404) returns deny policy", async () => {
      await withMockBackendFetch(
        async () => Response.json({ detail: "Widget not found" }, { status: 404 }),
        async () => {
          const res = await proxy(
            buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
          );
          assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
          assert.strictEqual(res.headers.get("Cache-Control"), "no-store");
        }
      );
    });

    test("18. Disabled chat returns deny policy", async () => {
      await withMockBackendFetch(
        async () =>
          Response.json({
            business_name: "Apex Clinic",
            chat_enabled: false,
            greeting: null,
            language_priority: ["en", "ur"],
            allowed_origins: ["https://merchant.example"],
          }),
        async () => {
          const res = await proxy(
            buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
          );
          assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
        }
      );
    });

    test("19. Empty origin list returns deny policy", async () => {
      await withMockBackendFetch(
        async () =>
          Response.json({
            business_name: "Apex Clinic",
            chat_enabled: true,
            greeting: null,
            language_priority: ["en", "ur"],
            allowed_origins: [],
          }),
        async () => {
          const res = await proxy(
            buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
          );
          assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
        }
      );
    });

    test("20. Backend 429, 503, 500, network error, and timeout fail closed", async () => {
      for (const status of [429, 503, 500]) {
        await withMockBackendFetch(
          async () => Response.json({ detail: "error" }, { status }),
          async () => {
            const res = await proxy(
              buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
            );
            assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
            assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
            assert.strictEqual(res.headers.get("Cache-Control"), "no-store");
          }
        );
      }

      await withMockBackendFetch(
        async () => {
          throw new DOMException("The operation was aborted due to timeout", "TimeoutError");
        },
        async () => {
          const res = await proxy(
            buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
          );
          assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
        }
      );

      await withMockBackendFetch(
        async () => {
          throw new TypeError("fetch failed");
        },
        async () => {
          const res = await proxy(
            buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
          );
          assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
        }
      );
    });

    test("21 & 25. Malformed backend JSON and poisoned allowed_origins fail closed without wildcard", async () => {
      const malformedPayloads: unknown[] = [
        null,
        [],
        "not-an-object",
        { business_name: "Apex", chat_enabled: "true", greeting: null, language_priority: [], allowed_origins: ["https://merchant.example"] },
        { business_name: "Apex", chat_enabled: true, greeting: null, language_priority: [], allowed_origins: "https://merchant.example" },
        { business_name: "Apex", chat_enabled: true, greeting: null, language_priority: [], allowed_origins: ["*"] },
        { business_name: "Apex", chat_enabled: true, greeting: null, language_priority: [], allowed_origins: ["https://merchant.example", "*"] },
        { business_name: "Apex", chat_enabled: true, greeting: null, language_priority: [], allowed_origins: ["https://merchant.example; script-src 'unsafe-inline'"] },
      ];

      for (const payload of malformedPayloads) {
        assert.strictEqual(parsePublicEmbedConfigResponse(payload, { environment: "production" }), null);

        await withMockBackendFetch(
          async () => Response.json(payload),
          async () => {
            const res = await proxy(
              buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
            );
            assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
            assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
            assert.ok(!res.headers.get("Content-Security-Policy")?.includes("*"));
          }
        );
      }

      // Invalid non-JSON response body
      await withMockBackendFetch(
        async () => new Response("<html>bad gateway</html>", { status: 200 }),
        async () => {
          const res = await proxy(
            buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
          );
          assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
        }
      );
    });

    test("22. Revoking an origin takes effect on the next request with Cache-Control: no-store", async () => {
      let currentAllowed = ["https://merchant.example"];
      await withMockBackendFetch(
        async () =>
          Response.json({
            business_name: "Apex Clinic",
            chat_enabled: true,
            greeting: null,
            language_priority: ["en"],
            allowed_origins: currentAllowed,
          }),
        async (calls) => {
          const first = await proxy(
            buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
          );
          assert.strictEqual(
            first.headers.get("Content-Security-Policy"),
            buildWidgetEmbedCsp("frame-ancestors https://merchant.example")
          );
          assert.strictEqual(first.headers.get("Cache-Control"), "no-store");

          // Business owner removes origin from allowed_origins
          currentAllowed = [];

          const second = await proxy(
            buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
          );
          assert.strictEqual(calls.length, 2);
          assert.strictEqual(second.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(second.headers.get("X-Frame-Options"), "DENY");
          assert.strictEqual(second.headers.get("Cache-Control"), "no-store");
        }
      );
    });

    test("24. No dashboard cookies, Authorization, Origin, X-Widget-Token, or X-Forwarded-For headers are forwarded", async () => {
      await withMockBackendFetch(
        async () =>
          Response.json({
            business_name: "Apex Clinic",
            chat_enabled: true,
            greeting: null,
            language_priority: ["en"],
            allowed_origins: ["https://merchant.example"],
          }),
        async (calls) => {
          const req = buildEmbedRequest(
            { widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" },
            {
              Cookie: "agentdesk_session=secret-session-cookie",
              Authorization: "Bearer super-secret-jwt",
              Origin: "https://merchant.example",
              "X-Widget-Token": "widget-secret-token",
              "X-Forwarded-For": "203.0.113.55",
            }
          );

          await proxy(req);
          assert.strictEqual(calls.length, 1);

          const forwardedHeaders = new Headers(calls[0].init?.headers);
          assert.strictEqual(forwardedHeaders.get("cookie"), null);
          assert.strictEqual(forwardedHeaders.get("authorization"), null);
          assert.strictEqual(forwardedHeaders.get("origin"), null);
          assert.strictEqual(forwardedHeaders.get("x-widget-token"), null);
          assert.strictEqual(forwardedHeaders.get("x-forwarded-for"), null);
          assert.strictEqual(forwardedHeaders.get("accept"), "application/json");
          assert.strictEqual(calls[0].init?.credentials, "omit");
        }
      );
    });
  });

  describe("Security Integration, Production Policy & Route Isolation", () => {
    test("26, 27, 28, 29. Real local HTTP server integration verifies dynamic CSP and X-Frame-Options", async () => {
      let backendMode: "allowed" | "denied" = "allowed";

      const server = http.createServer((req, res) => {
        // Verify internal route path, HMAC headers, and zero sensitive client header leakage
        assert.ok(req.url?.startsWith(`${INTERNAL_WIDGET_EMBED_CONFIG_PATH}?public_widget_id=`));
        assert.strictEqual(req.headers.cookie, undefined);
        assert.strictEqual(req.headers.authorization, undefined);
        assert.strictEqual(req.headers.origin, undefined);
        assert.strictEqual(req.headers["x-forwarded-for"], undefined);

        const ts = req.headers[INTERNAL_TIMESTAMP_HEADER.toLowerCase()];
        const nonce = req.headers[INTERNAL_NONCE_HEADER.toLowerCase()];
        const sig = req.headers[INTERNAL_SIGNATURE_HEADER.toLowerCase()];
        assert.strictEqual(typeof ts, "string");
        assert.strictEqual(typeof nonce, "string");
        assert.strictEqual(
          sig,
          signInternalEmbedConfigRequest({
            secret: TEST_INTERNAL_SECRET,
            publicWidgetId: VALID_WIDGET_ID,
            timestamp: String(ts),
            nonce: String(nonce),
          })
        );

        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            business_name: "Apex Dental",
            chat_enabled: backendMode === "allowed",
            greeting: "Hello!",
            language_priority: ["en", "ur"],
            allowed_origins: ["https://clinic.example.com"],
          })
        );
      });

      await new Promise<void>((resolve) => {
        server.listen(0, "127.0.0.1", () => resolve());
      });

      try {
        const address = server.address();
        assert.ok(address && typeof address === "object");
        const serverUrl = `http://127.0.0.1:${address.port}`;

        await withEnvOverrides(
          {
            NEXT_PUBLIC_API_URL: serverUrl,
            INTERNAL_WIDGET_CONFIG_SECRET: TEST_INTERNAL_SECRET,
            ENVIRONMENT: "development",
          },
          async () => {
          const allowedRes = await proxy(
            buildEmbedRequest(
              { widgetId: VALID_WIDGET_ID, parentOrigin: "https://clinic.example.com" },
              {
                Cookie: "agentdesk_session=do-not-forward",
                Origin: "https://clinic.example.com",
                "X-Forwarded-For": "198.51.100.77",
              }
            )
          );
          assert.strictEqual(
            allowedRes.headers.get("Content-Security-Policy"),
            buildWidgetEmbedCsp("frame-ancestors https://clinic.example.com")
          );
          assert.strictEqual(allowedRes.headers.get("X-Frame-Options"), null);
          assert.strictEqual(allowedRes.headers.get("Cache-Control"), "no-store");
          assert.strictEqual(allowedRes.headers.get(INTERNAL_SIGNATURE_HEADER), null);

          backendMode = "denied";
          const deniedRes = await proxy(
            buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://clinic.example.com" })
          );
          assert.strictEqual(deniedRes.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(deniedRes.headers.get("X-Frame-Options"), "DENY");
          assert.strictEqual(deniedRes.headers.get("Cache-Control"), "no-store");
        });
      } finally {
        await new Promise<void>((resolve) => server.close(() => resolve()));
      }
    });

    test("Production environment in proxy rejects development HTTP localhost origins", async () => {
      await withEnvOverrides({ ENVIRONMENT: "production" }, async () => {
        await withMockBackendFetch(
          async () =>
            Response.json({
              business_name: "Apex Clinic",
              chat_enabled: true,
              greeting: null,
              language_priority: ["en"],
              allowed_origins: ["http://localhost:3000", "https://clinic.example.com"],
            }),
          async () => {
            const devOriginRes = await proxy(
              buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "http://localhost:3000" })
            );
            assert.strictEqual(devOriginRes.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
            assert.strictEqual(devOriginRes.headers.get("X-Frame-Options"), "DENY");

            const httpsOriginRes = await proxy(
              buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://clinic.example.com" })
            );
            assert.strictEqual(
              httpsOriginRes.headers.get("Content-Security-Policy"),
              buildWidgetEmbedCsp("frame-ancestors https://clinic.example.com")
            );
            assert.strictEqual(httpsOriginRes.headers.get("X-Frame-Options"), null);
          }
        );
      });
    });

    test("resolveWidgetEnvironment treats empty and whitespace ENVIRONMENT as unset", async () => {
      // 1. ENVIRONMENT="" with NODE_ENV="production" resolves as production and blocks local HTTP
      await withEnvOverrides(
        {
          ENVIRONMENT: "",
          NODE_ENV: "production",
          NEXT_PUBLIC_API_URL: "http://localhost:8000",
        },
        async () => {
          assert.strictEqual(resolveWidgetEnvironment(), "production");
          assert.strictEqual(validatePublicOriginPolicy("http://localhost:4100"), null);
          assert.strictEqual(validatePublicOriginPolicy("http://127.0.0.1:4100"), null);
          assert.strictEqual(
            buildFrameAncestorsCsp(["http://127.0.0.1:4100"]),
            FRAME_ANCESTORS_NONE
          );
          assert.strictEqual(resolveServerBackendBaseUrl(), null);

          await withMockBackendFetch(
            async () =>
              Response.json({
                business_name: "Apex Clinic",
                chat_enabled: true,
                greeting: null,
                language_priority: ["en"],
                allowed_origins: ["http://127.0.0.1:4100", "https://clinic.example.com"],
              }),
            async () => {
              const devRes = await proxy(
                buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "http://127.0.0.1:4100" })
              );
              assert.strictEqual(devRes.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
              assert.strictEqual(devRes.headers.get("X-Frame-Options"), "DENY");
            }
          );
        }
      );

      // 2. ENVIRONMENT="   " (whitespace-only) with NODE_ENV="production" resolves as production
      await withEnvOverrides(
        {
          ENVIRONMENT: "   ",
          NODE_ENV: "production",
          NEXT_PUBLIC_API_URL: "http://127.0.0.1:8000",
        },
        async () => {
          assert.strictEqual(resolveWidgetEnvironment(), "production");
          assert.strictEqual(validatePublicOriginPolicy("http://localhost:3000"), null);
          assert.strictEqual(
            buildFrameAncestorsCsp(["http://localhost:3000"]),
            FRAME_ANCESTORS_NONE
          );
          assert.strictEqual(resolveServerBackendBaseUrl(), null);
        }
      );

      // 3. Explicit ENVIRONMENT="development" preserves development localhost HTTP behavior
      await withEnvOverrides({ ENVIRONMENT: "development", NODE_ENV: "production" }, async () => {
        assert.strictEqual(resolveWidgetEnvironment(), "development");
        assert.strictEqual(
          validatePublicOriginPolicy("http://127.0.0.1:4100"),
          "http://127.0.0.1:4100"
        );
      });

      // 4. Explicit ENVIRONMENT="production" resolves as production
      await withEnvOverrides({ ENVIRONMENT: "production", NODE_ENV: "development" }, async () => {
        assert.strictEqual(resolveWidgetEnvironment(), "production");
        assert.strictEqual(validatePublicOriginPolicy("http://127.0.0.1:4100"), null);
      });

      // 5. Explicit environment override precedence and empty override fallback
      await withEnvOverrides({ ENVIRONMENT: "production", NODE_ENV: "production" }, async () => {
        assert.strictEqual(resolveWidgetEnvironment("development"), "development");
        assert.strictEqual(resolveWidgetEnvironment("  "), "production");
        assert.strictEqual(resolveWidgetEnvironment(""), "production");
      });
      await withEnvOverrides({ ENVIRONMENT: "development", NODE_ENV: "development" }, async () => {
        assert.strictEqual(resolveWidgetEnvironment("production"), "production");
      });
    });

    test("resolveServerBackendBaseUrl enforces HTTPS in production and local HTTP only in dev", async () => {
      await withEnvOverrides({ NEXT_PUBLIC_API_URL: "https://api.agentdesk.example/" }, async () => {
        assert.strictEqual(resolveServerBackendBaseUrl("production"), "https://api.agentdesk.example");
        assert.strictEqual(resolveServerBackendBaseUrl("development"), "https://api.agentdesk.example");
      });
      await withEnvOverrides({ NEXT_PUBLIC_API_URL: "http://localhost:8000" }, async () => {
        assert.strictEqual(resolveServerBackendBaseUrl("development"), "http://localhost:8000");
        assert.strictEqual(resolveServerBackendBaseUrl("production"), null);
      });
      await withEnvOverrides({ NEXT_PUBLIC_API_URL: "http://[::1]:8000/" }, async () => {
        assert.strictEqual(resolveServerBackendBaseUrl("development"), "http://[::1]:8000");
        assert.strictEqual(resolveServerBackendBaseUrl("production"), null);
      });
      await withEnvOverrides({ NEXT_PUBLIC_API_URL: "http://remote.backend.example:8000" }, async () => {
        assert.strictEqual(resolveServerBackendBaseUrl("development"), null);
        assert.strictEqual(resolveServerBackendBaseUrl("production"), null);
      });
      await withEnvOverrides({ NEXT_PUBLIC_API_URL: "ftp://api.agentdesk.example" }, async () => {
        assert.strictEqual(resolveServerBackendBaseUrl("development"), null);
      });
    });

    test("Internal HMAC canonicalization, cross-runtime test vector, unique nonces, missing secret, and 401 fail closed", async () => {
      // 1. Canonical message & fixed cross-runtime Node/Python test vector
      const canonical = buildInternalEmbedConfigCanonicalMessage({
        publicWidgetId: VALID_WIDGET_ID.toUpperCase(),
        timestamp: 1700000000,
        nonce: "fixed_test_nonce_1234567890abcdef",
      });
      assert.strictEqual(
        canonical,
        `v1\nGET\n${INTERNAL_WIDGET_EMBED_CONFIG_PATH}\n${VALID_WIDGET_ID}\n1700000000\nfixed_test_nonce_1234567890abcdef`
      );
      const digest = signInternalEmbedConfigRequest({
        secret: TEST_INTERNAL_SECRET,
        publicWidgetId: VALID_WIDGET_ID,
        timestamp: 1700000000,
        nonce: "fixed_test_nonce_1234567890abcdef",
      });
      assert.strictEqual(digest, TEST_VECTOR_EXPECTED_SIG);

      // 2. Fresh unique nonces on every request
      const h1 = createSignedInternalEmbedConfigHeaders(VALID_WIDGET_ID, {
        secretOverride: TEST_INTERNAL_SECRET,
      });
      const h2 = createSignedInternalEmbedConfigHeaders(VALID_WIDGET_ID, {
        secretOverride: TEST_INTERNAL_SECRET,
      });
      assert.ok(h1 && h2);
      assert.notStrictEqual(h1[INTERNAL_NONCE_HEADER], h2[INTERNAL_NONCE_HEADER]);
      assert.match(h1[INTERNAL_NONCE_HEADER], /^[A-Za-z0-9_-]{24,}$/);

      // 3. Missing or weak frontend secret fails closed without outbound backend request
      for (const badSecret of [undefined, "", "too-short-secret"]) {
        await withMockBackendFetch(
          async () => {
            throw new Error("Must not call backend without valid INTERNAL_WIDGET_CONFIG_SECRET");
          },
          async (calls) => {
            await withEnvOverrides({ INTERNAL_WIDGET_CONFIG_SECRET: badSecret }, async () => {
              const res = await proxy(
                buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
              );
              assert.strictEqual(calls.length, 0);
              assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
              assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
              assert.strictEqual(res.headers.get("Cache-Control"), "no-store");
            });
          }
        );
      }

      // 4. Backend 401 fails closed
      await withMockBackendFetch(
        async () => Response.json({ detail: "Unauthorized" }, { status: 401 }),
        async () => {
          const res = await proxy(
            buildEmbedRequest({ widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" })
          );
          assert.strictEqual(res.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
          assert.strictEqual(res.headers.get("X-Frame-Options"), "DENY");
          assert.strictEqual(res.headers.get("Cache-Control"), "no-store");
        }
      );
    });

    test("30. Dashboard routes remain untouched by proxy matcher and handler, and no middleware.ts exists", async () => {
      assert.deepStrictEqual(proxyConfig.matcher, ["/widget/embed"]);
      assert.strictEqual(fs.existsSync(path.join(FRONTEND_ROOT, "middleware.ts")), false);

      await withMockBackendFetch(
        async () => {
          throw new Error("Dashboard routes must never trigger embed-config fetch");
        },
        async (calls) => {
          for (const routePath of ["/", "/agents", "/knowledge", "/login", "/register"]) {
            const req = new NextRequest(`https://app.agentdesk.example${routePath}`);
            const res = await proxy(req);
            assert.strictEqual(res.headers.get("Content-Security-Policy"), null);
            assert.strictEqual(res.headers.get("X-Frame-Options"), null);
            assert.strictEqual(res.headers.get("Cache-Control"), null);
          }
          assert.strictEqual(calls.length, 0);
        }
      );
    });

    test("31. Public widget layout and embed shell remain authentication-free", () => {
      const fetchCalls: string[] = [];
      const originalFetch = globalThis.fetch;
      globalThis.fetch = ((input: RequestInfo | URL) => {
        fetchCalls.push(String(input));
        throw new Error("Widget render must not call fetch or /api/v1/auth/me");
      }) as typeof fetch;

      try {
        const html = renderToStaticMarkup(
          React.createElement(
            WidgetLayout,
            null,
            React.createElement(PublicWidgetEmbedShell, {
              widgetId: VALID_WIDGET_ID,
              verifiedParentOrigin: "https://merchant.example",
              businessName: "Apex Clinic",
              greeting: "Welcome!",
              languagePriority: ["en", "ur"],
              chatEnabled: true,
            })
          )
        );
        assert.strictEqual(fetchCalls.length, 0);
        assert.ok(html.includes('data-testid="widget-layout"'));
        assert.ok(html.includes('data-testid="widget-embed-shell"'));
        assert.ok(html.includes('data-verified-origin="true"'));
        assert.ok(!html.includes("bg-warm-ivory"));
        assert.ok(!html.includes("AuthProvider"));
      } finally {
        globalThis.fetch = originalFetch;
      }
    });

    test("Verified parent-origin page context handoff signs, verifies, rejects tampering/expiry, and isolates client props", async () => {
      const nowSec = 1_700_000_000;
      const validToken = createSignedWidgetPageContextHeader({
        widgetId: VALID_WIDGET_ID,
        verifiedParentOrigin: "https://merchant.example",
        businessName: "Apex <Clinic>",
        greeting: "Hello from <script>Apex</script>",
        languagePriority: ["en", "ur"],
        chatEnabled: true,
        issuedAtSeconds: nowSec,
        ttlSeconds: 30,
        secretOverride: TEST_INTERNAL_SECRET,
      });
      assert.ok(validToken);

      // 1. Valid signed internal context succeeds
      const verified = verifySignedWidgetPageContextHeader(validToken, {
        expectedWidgetId: VALID_WIDGET_ID.toUpperCase(),
        expectedParentOrigin: "HTTPS://Merchant.Example/",
        nowSeconds: nowSec + 10,
        secretOverride: TEST_INTERNAL_SECRET,
      });
      assert.ok(verified);
      assert.strictEqual(verified.widgetId, VALID_WIDGET_ID);
      assert.strictEqual(verified.verifiedParentOrigin, "https://merchant.example");
      assert.strictEqual(verified.businessName, "Apex <Clinic>");
      assert.strictEqual((verified as unknown as Record<string, unknown>).allowed_origins, undefined);

      // 2. Invalid signature rejected
      const tamperedSig = `${validToken.slice(0, -1)}${validToken.endsWith("a") ? "b" : "a"}`;
      assert.strictEqual(
        verifySignedWidgetPageContextHeader(tamperedSig, {
          expectedWidgetId: VALID_WIDGET_ID,
          expectedParentOrigin: "https://merchant.example",
          nowSeconds: nowSec + 5,
          secretOverride: TEST_INTERNAL_SECRET,
        }),
        null
      );

      // 3. Expired & future issued-at rejected
      assert.strictEqual(
        verifySignedWidgetPageContextHeader(validToken, {
          expectedWidgetId: VALID_WIDGET_ID,
          expectedParentOrigin: "https://merchant.example",
          nowSeconds: nowSec + 31,
          secretOverride: TEST_INTERNAL_SECRET,
        }),
        null
      );
      assert.strictEqual(
        verifySignedWidgetPageContextHeader(validToken, {
          expectedWidgetId: VALID_WIDGET_ID,
          expectedParentOrigin: "https://merchant.example",
          nowSeconds: nowSec - 1,
          secretOverride: TEST_INTERNAL_SECRET,
        }),
        null
      );

      // 4. Wrong widgetId or wrong parentOrigin rejected
      assert.strictEqual(
        verifySignedWidgetPageContextHeader(validToken, {
          expectedWidgetId: "999e8400-e29b-41d4-a716-446655440999",
          expectedParentOrigin: "https://merchant.example",
          nowSeconds: nowSec + 5,
          secretOverride: TEST_INTERNAL_SECRET,
        }),
        null
      );
      assert.strictEqual(
        verifySignedWidgetPageContextHeader(validToken, {
          expectedWidgetId: VALID_WIDGET_ID,
          expectedParentOrigin: "https://other.example",
          nowSeconds: nowSec + 5,
          secretOverride: TEST_INTERNAL_SECRET,
        }),
        null
      );

      // 5. Missing, malformed base64url, malformed JSON, and oversized context rejected
      for (const badHeader of [
        null,
        undefined,
        "",
        "not-two-parts",
        "invalid!base64.bbbb",
        `${Buffer.from("not-json", "utf8").toString("base64url")}.${"0".repeat(64)}`,
        `${"a".repeat(9000)}.${"0".repeat(64)}`,
      ]) {
        assert.strictEqual(
          verifySignedWidgetPageContextHeader(badHeader, {
            expectedWidgetId: VALID_WIDGET_ID,
            expectedParentOrigin: "https://merchant.example",
            nowSeconds: nowSec + 5,
            secretOverride: TEST_INTERNAL_SECRET,
          }),
          null
        );
      }

      // 6. Client-supplied forged context header is stripped on deny and overwritten on allow,
      //    and never exposed on outgoing browser response headers
      await withMockBackendFetch(
        async () =>
          Response.json({
            business_name: "Apex Clinic",
            chat_enabled: true,
            greeting: "Salam!",
            language_priority: ["en", "ur"],
            allowed_origins: ["https://merchant.example"],
          }),
        async () => {
          const forgedHeaderValue = "forged-payload." + "f".repeat(64);
          const allowedReq = buildEmbedRequest(
            { widgetId: VALID_WIDGET_ID, parentOrigin: "https://merchant.example" },
            { [VERIFIED_WIDGET_CONTEXT_HEADER]: forgedHeaderValue }
          );
          const allowedRes = await proxy(allowedReq);

          assert.strictEqual(allowedRes.headers.get(VERIFIED_WIDGET_CONTEXT_HEADER), null);
          assert.strictEqual(
            allowedRes.headers.get("Content-Security-Policy"),
            buildWidgetEmbedCsp("frame-ancestors https://merchant.example")
          );

          const forwardedHeader = allowedRes.headers.get(
            `x-middleware-request-${VERIFIED_WIDGET_CONTEXT_HEADER}`
          );
          assert.ok(forwardedHeader);
          assert.notStrictEqual(forwardedHeader, forgedHeaderValue);

          const verifiedForwarded = verifySignedWidgetPageContextHeader(forwardedHeader, {
            expectedWidgetId: VALID_WIDGET_ID,
            expectedParentOrigin: "https://merchant.example",
            secretOverride: TEST_INTERNAL_SECRET,
          });
          assert.ok(verifiedForwarded);
          assert.strictEqual(verifiedForwarded.verifiedParentOrigin, "https://merchant.example");

          // Denied path must strip forged header cleanly too
          const deniedReq = buildEmbedRequest(
            { widgetId: VALID_WIDGET_ID, parentOrigin: "https://evil.example" },
            { [VERIFIED_WIDGET_CONTEXT_HEADER]: forgedHeaderValue }
          );
          const deniedRes = await proxy(deniedReq);
          assert.strictEqual(deniedRes.headers.get(VERIFIED_WIDGET_CONTEXT_HEADER), null);
          assert.strictEqual(
            deniedRes.headers.get(`x-middleware-request-${VERIFIED_WIDGET_CONTEXT_HEADER}`),
            null
          );
          assert.strictEqual(deniedRes.headers.get("Content-Security-Policy"), buildWidgetEmbedCsp(FRAME_ANCESTORS_NONE));
        }
      );

      // 7. PublicWidgetEmbedShell escapes text safely and renders unavailable when unverified
      const escapedHtml = renderToStaticMarkup(
        React.createElement(PublicWidgetEmbedShell, {
          widgetId: verified.widgetId,
          verifiedParentOrigin: verified.verifiedParentOrigin,
          businessName: verified.businessName,
          greeting: verified.greeting,
          languagePriority: verified.languagePriority,
          chatEnabled: verified.chatEnabled,
        })
      );
      assert.ok(escapedHtml.includes("&lt;Clinic&gt;"));
      assert.ok(!escapedHtml.includes("<script>Apex</script>"));

      const unverifiedHtml = renderToStaticMarkup(
        React.createElement(PublicWidgetEmbedShell, {
          widgetId: VALID_WIDGET_ID,
          verifiedParentOrigin: null,
        })
      );
      assert.ok(unverifiedHtml.includes('data-testid="widget-embed-unavailable"'));
      assert.ok(unverifiedHtml.includes('data-verified-origin="false"'));
    });
  });
});
