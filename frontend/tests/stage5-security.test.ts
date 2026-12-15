import test, { describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { apiClient, ApiClient } from "../lib/api/client";
import { clearAllSessionCaches } from "../lib/auth/session-cleanup";
import { getSharedLeadStore } from "../lib/leads/use-leads";
import { getSharedConversationStore } from "../lib/conversations/use-conversations";
import { getSharedAppointmentStore } from "../lib/appointments/use-appointments";
import { getSharedGoogleCalendarStore } from "../lib/appointments/use-google-calendar";
import { getSharedWhatsAppStore } from "../lib/whatsapp/use-whatsapp";
import { getSharedAnalyticsStore } from "../lib/analytics/use-analytics";
import { getSharedDashboardStore } from "../lib/dashboard/use-dashboard";
import "../lib/voice/use-voice-session";
import { defaultVoiceStore } from "../lib/voice/voice-store";
import { buildWidgetEmbedCsp, WIDGET_EMBED_SANDBOX_CSP_DIRECTIVES } from "../lib/widget/csp";
import { PublicWidgetEmbedShell } from "../components/widget/PublicWidgetEmbedShell";
import { ChatMessageItem } from "../components/chat/ChatMessageItem";

const FRONTEND_ROOT = path.resolve(__dirname, "..");

function collectTsFiles(dir: string): string[] {
  const results: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "node_modules" || entry.name === ".next") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...collectTsFiles(full));
    } else if (entry.name.endsWith(".ts") || entry.name.endsWith(".tsx")) {
      results.push(full);
    }
  }
  return results;
}

describe("Phase 16 Stage 5 Frontend Hardening & Regression", () => {
  test("clearAllSessionCaches wipes all 7 shared stores and defaultVoiceStore on logout", () => {
    const customClient = new ApiClient("http://localhost:8000");
    const bizId = "550e8400-e29b-41d4-a716-446655440000";

    const leadStore = getSharedLeadStore(customClient, bizId);
    const convStore = getSharedConversationStore(customClient, bizId);
    const apptStore = getSharedAppointmentStore(customClient, bizId);
    const gcalStore = getSharedGoogleCalendarStore(customClient, bizId);
    const waStore = getSharedWhatsAppStore(customClient, bizId);
    const analyticsStore = getSharedAnalyticsStore(customClient, bizId);
    const dashboardStore = getSharedDashboardStore(customClient, bizId);

    // Seed transient error/transcript state on stores before logout
    gcalStore.clearFeedback();
    waStore.clearFeedback();
    defaultVoiceStore.setSelectedLanguage("ur");
    defaultVoiceStore.setBusinessId(bizId);

    clearAllSessionCaches(customClient);
    // Also exercise default apiClient cleanup cleanly
    clearAllSessionCaches(apiClient);

    // Subsequent calls must return freshly initialized store instances rather than stale cached objects
    assert.notStrictEqual(getSharedLeadStore(customClient, bizId), leadStore);
    assert.notStrictEqual(getSharedConversationStore(customClient, bizId), convStore);
    assert.notStrictEqual(getSharedAppointmentStore(customClient, bizId), apptStore);
    assert.notStrictEqual(getSharedGoogleCalendarStore(customClient, bizId), gcalStore);
    assert.notStrictEqual(getSharedWhatsAppStore(customClient, bizId), waStore);
    assert.notStrictEqual(getSharedAnalyticsStore(customClient, bizId), analyticsStore);
    assert.notStrictEqual(getSharedDashboardStore(customClient, bizId), dashboardStore);

    const resetVoice = defaultVoiceStore.getSnapshot();
    assert.strictEqual(resetVoice.phase, "idle");
    assert.strictEqual(resetVoice.session, null);
    assert.deepStrictEqual(resetVoice.transcripts, []);
    assert.strictEqual(resetVoice.micPermission, "unknown");
    assert.strictEqual(resetVoice.selectedLanguage, "auto");

    // Clean up newly allocated entries for customClient
    clearAllSessionCaches(customClient);
  });

  test("buildWidgetEmbedCsp appends object/base/form/connect-src none directives", () => {
    const csp = buildWidgetEmbedCsp("frame-ancestors https://clinic.example.com");
    assert.ok(csp.startsWith("frame-ancestors https://clinic.example.com; "));
    for (const directive of WIDGET_EMBED_SANDBOX_CSP_DIRECTIVES.split("; ")) {
      assert.ok(csp.includes(directive), `Expected CSP directive: ${directive}`);
    }
    assert.ok(csp.includes("object-src 'none'"));
    assert.ok(csp.includes("base-uri 'none'"));
    assert.ok(csp.includes("form-action 'none'"));
    assert.ok(csp.includes("connect-src 'none'"));
  });

  test("PublicWidgetEmbedShell and ChatMessageItem escape untrusted XSS markup safely", () => {
    const xssPayload = '<script>alert("xss")</script><img src=x onerror="alert(1)">';

    const messageHtml = renderToStaticMarkup(
      React.createElement(ChatMessageItem, {
        message: {
          id: "msg-1",
          role: "assistant",
          content: xssPayload,
          createdAt: "2026-12-15T10:00:00Z",
          direction: "ltr",
          status: "sent",
        },
      })
    );
    assert.ok(!messageHtml.includes("<script>"));
    assert.ok(!messageHtml.includes("<img "));
    assert.ok(messageHtml.includes("&lt;script&gt;"));

    const shellHtml = renderToStaticMarkup(
      React.createElement(PublicWidgetEmbedShell, {
        widgetId: "550e8400-e29b-41d4-a716-446655440000",
        verifiedParentOrigin: "https://merchant.example",
        businessName: xssPayload,
        greeting: xssPayload,
        languagePriority: ["en"],
        chatEnabled: true,
      })
    );
    assert.ok(!shellHtml.includes("<script>"));
    assert.ok(!shellHtml.includes("<img "));
    assert.ok(shellHtml.includes("&lt;script&gt;"));
  });

  test("frontend package.json dependencies are explicitly pinned and match lockfile", () => {
    const pkg = JSON.parse(
      fs.readFileSync(path.join(FRONTEND_ROOT, "package.json"), "utf8")
    ) as {
      dependencies: Record<string, string>;
      devDependencies: Record<string, string>;
    };
    const lock = JSON.parse(
      fs.readFileSync(path.join(FRONTEND_ROOT, "package-lock.json"), "utf8")
    ) as {
      packages: Record<string, { version?: string }>;
    };

    const allDeps = { ...pkg.dependencies, ...pkg.devDependencies };
    for (const [name, versionSpec] of Object.entries(allDeps)) {
      assert.ok(
        !/^[\^~*]|latest|x/i.test(versionSpec),
        `Expected exact pinned version for ${name}, found ${versionSpec}`
      );
      const lockedVersion = lock.packages[`node_modules/${name}`]?.version;
      assert.strictEqual(
        lockedVersion,
        versionSpec,
        `Expected package-lock.json version for ${name} to match ${versionSpec}`
      );
    }
  });

  test("frontend app/components/lib source uses zero unsafe HTML/storage/eval APIs", () => {
    const scanDirs = ["app", "components", "lib"].map((d) => path.join(FRONTEND_ROOT, d));
    const forbiddenPatterns = [
      /\bdangerouslySetInnerHTML\b/,
      /\.innerHTML\b/,
      /\beval\s*\(/,
      /\bnew\s+Function\s*\(/,
      /\blocalStorage\b/,
      /\bsessionStorage\b/,
    ];
    for (const dir of scanDirs) {
      for (const filePath of collectTsFiles(dir)) {
        const rawContent = fs.readFileSync(filePath, "utf8");
        const codeWithoutComments = rawContent
          .replace(/\/\*[\s\S]*?\*\//g, "")
          .replace(/^\s*\/\/.*$/gm, "");
        for (const regex of forbiddenPatterns) {
          assert.ok(
            !regex.test(codeWithoutComments),
            `Disallowed browser API pattern '${regex.source}' found in ${path.relative(FRONTEND_ROOT, filePath)}`
          );
        }
      }
    }
  });
});
