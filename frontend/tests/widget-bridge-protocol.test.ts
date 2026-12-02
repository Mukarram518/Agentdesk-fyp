import test, { describe } from "node:test";
import assert from "node:assert/strict";

import {
  WIDGET_BRIDGE_CHALLENGE_TTL_MS,
  WIDGET_BRIDGE_ERROR_CODES,
  WIDGET_BRIDGE_MAX_BYTES,
  WIDGET_BRIDGE_SOURCE,
  WIDGET_BRIDGE_VERSION,
  createBridgeEnvelope,
  createHandshakeChallengeState,
  generateHandshakeChallenge,
  parseIframeToParentMessage,
  parseParentToIframeMessage,
  sanitizePublicErrorPayload,
  validateWidgetMessage,
  verifyAndConsumeHandshakeChallenge,
} from "../lib/widget/bridge-protocol";

const WIDGET_ID = "550e8400-e29b-41d4-a716-446655440000";
const INSTANCE_ID = "660e8400-e29b-41d4-a716-446655440111";
const CLIENT_MSG_ID = "770e8400-e29b-41d4-a716-446655440222";
const CONV_ID = "880e8400-e29b-41d4-a716-446655440333";
const REPLY_MSG_ID = "990e8400-e29b-41d4-a716-446655440444";

describe("Phase 7B.3.1: Typed postMessage Bridge Protocol & Handshake Challenge", () => {
  test("Valid envelopes for all approved iframe -> parent and parent -> iframe events parse and serialize deterministically", () => {
    const challenge = generateHandshakeChallenge();

    const iframeEvents = [
      createBridgeEnvelope("AGENTDESK_READY", {
        widgetId: WIDGET_ID.toUpperCase(),
        instanceId: INSTANCE_ID.toUpperCase(),
        challenge,
      }),
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: CLIENT_MSG_ID,
        message: "  Hello, what are your clinic hours?  ",
      }),
      createBridgeEnvelope("AGENTDESK_RETRY_REQUEST", {
        clientMessageId: CLIENT_MSG_ID,
      }),
      createBridgeEnvelope("AGENTDESK_CLEAR_CONVERSATION", {}),
      createBridgeEnvelope("AGENTDESK_CLOSE_REQUEST", {}),
    ];

    for (const evt of iframeEvents) {
      assert.strictEqual(evt.source, WIDGET_BRIDGE_SOURCE);
      assert.strictEqual(evt.version, WIDGET_BRIDGE_VERSION);
      const parsed = parseIframeToParentMessage(evt);
      assert.strictEqual(parsed.ok, true);
      // Cross-direction parser must reject
      const wrongDir = parseParentToIframeMessage(evt);
      assert.strictEqual(wrongDir.ok, false);
    }

    const parentEvents = [
      createBridgeEnvelope("AGENTDESK_CHALLENGE", {
        widgetId: WIDGET_ID,
        instanceId: INSTANCE_ID,
        challenge,
      }),
      createBridgeEnvelope("AGENTDESK_INIT", {
        widgetId: WIDGET_ID,
        instanceId: INSTANCE_ID,
        isOpen: false,
      }),
      createBridgeEnvelope("AGENTDESK_OPEN", { isOpen: true }),
      createBridgeEnvelope("AGENTDESK_CLOSE", { isOpen: false }),
      createBridgeEnvelope("AGENTDESK_CHAT_REPLY", {
        clientMessageId: CLIENT_MSG_ID,
        conversationId: CONV_ID,
        message: {
          id: REPLY_MSG_ID,
          role: "assistant",
          content: "We are open 9 AM to 9 PM.",
          createdAt: "2026-12-01T12:00:00Z",
        },
      }),
      createBridgeEnvelope("AGENTDESK_CHAT_ERROR", {
        clientMessageId: CLIENT_MSG_ID,
        code: "TIMEOUT",
        message: "Request timed out. Please retry.",
        retryable: true,
      }),
    ];

    for (const evt of parentEvents) {
      assert.strictEqual(evt.source, WIDGET_BRIDGE_SOURCE);
      assert.strictEqual(evt.version, WIDGET_BRIDGE_VERSION);
      const parsed = parseParentToIframeMessage(evt);
      assert.strictEqual(parsed.ok, true);
      const wrongDir = parseIframeToParentMessage(evt);
      assert.strictEqual(wrongDir.ok, false);
    }
  });

  test("Rejects wrong source, unsupported version, unknown events, non-objects, arrays, and unexpected keys", () => {
    const validBase = createBridgeEnvelope("AGENTDESK_CLOSE_REQUEST", {});

    // Non-object & array payloads
    for (const bad of [null, undefined, "string", 123, true, [], ["a"]]) {
      assert.strictEqual(parseIframeToParentMessage(bad).ok, false);
      assert.strictEqual(parseParentToIframeMessage(bad).ok, false);
    }

    // Class instance instead of plain object
    class CustomObj {
      source = WIDGET_BRIDGE_SOURCE;
      version = WIDGET_BRIDGE_VERSION;
      type = "AGENTDESK_CLOSE_REQUEST";
      payload = {};
    }
    assert.strictEqual(parseIframeToParentMessage(new CustomObj()).ok, false);

    // Wrong source & version & unknown event
    assert.strictEqual(
      parseIframeToParentMessage({ ...validBase, source: "evil-source" }).ok,
      false
    );
    assert.strictEqual(
      parseIframeToParentMessage({ ...validBase, version: 2 }).ok,
      false
    );
    assert.strictEqual(
      parseIframeToParentMessage({ ...validBase, version: "1" }).ok,
      false
    );
    assert.strictEqual(
      parseIframeToParentMessage({ ...validBase, type: "EXEC_FETCH" }).ok,
      false
    );

    // Unexpected envelope fields
    assert.strictEqual(
      parseIframeToParentMessage({ ...validBase, extraField: "oops" }).ok,
      false
    );

    // Non-object / array payload inside valid envelope
    assert.strictEqual(
      parseIframeToParentMessage({ ...validBase, payload: [] }).ok,
      false
    );
    assert.strictEqual(
      parseIframeToParentMessage({ ...validBase, payload: "str" }).ok,
      false
    );

    // Unexpected payload fields
    assert.strictEqual(
      parseIframeToParentMessage({
        ...validBase,
        payload: { extra: true },
      }).ok,
      false
    );
    assert.strictEqual(
      parseIframeToParentMessage({
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "AGENTDESK_SEND_MESSAGE",
        payload: {
          clientMessageId: CLIENT_MSG_ID,
          message: "Hello",
          extra: 1,
        },
      }).ok,
      false
    );
    assert.strictEqual(
      parseParentToIframeMessage({
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "AGENTDESK_INIT",
        payload: {
          widgetId: WIDGET_ID,
          instanceId: INSTANCE_ID,
          isOpen: true,
          businessName: "Spoofed Client Name",
        },
      }).ok,
      false
    );
  });

  test("Rejects invalid UUIDs, empty messages, messages > 2000 chars, invalid error codes, and > 500 char error messages", () => {
    assert.strictEqual(validateWidgetMessage("").isValid, false);
    assert.strictEqual(validateWidgetMessage("   \n\t  ").isValid, false);
    assert.strictEqual(validateWidgetMessage("a".repeat(2001)).isValid, false);
    assert.strictEqual(validateWidgetMessage("  hi  ").cleanedMessage, "hi");

    assert.strictEqual(
      parseIframeToParentMessage({
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "AGENTDESK_SEND_MESSAGE",
        payload: { clientMessageId: "not-a-uuid", message: "hello" },
      }).ok,
      false
    );

    assert.strictEqual(
      parseIframeToParentMessage({
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "AGENTDESK_SEND_MESSAGE",
        payload: { clientMessageId: CLIENT_MSG_ID, message: "x".repeat(2001) },
      }).ok,
      false
    );

    // Error code & error length checks
    for (const validCode of WIDGET_BRIDGE_ERROR_CODES) {
      assert.strictEqual(
        parseParentToIframeMessage({
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_CHAT_ERROR",
          payload: {
            clientMessageId: null,
            code: validCode,
            message: "Something went wrong",
            retryable: true,
          },
        }).ok,
        true
      );
    }

    assert.strictEqual(
      parseParentToIframeMessage({
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "AGENTDESK_CHAT_ERROR",
        payload: {
          clientMessageId: null,
          code: "UNKNOWN_CODE",
          message: "Bad error code",
          retryable: false,
        },
      }).ok,
      false
    );

    assert.strictEqual(
      parseParentToIframeMessage({
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "AGENTDESK_CHAT_ERROR",
        payload: {
          clientMessageId: null,
          code: "INTERNAL_ERROR",
          message: "e".repeat(501),
          retryable: false,
        },
      }).ok,
      false
    );

    // Invalid reply timestamp rejected
    assert.strictEqual(
      parseParentToIframeMessage({
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "AGENTDESK_CHAT_REPLY",
        payload: {
          clientMessageId: CLIENT_MSG_ID,
          conversationId: CONV_ID,
          message: {
            id: REPLY_MSG_ID,
            role: "assistant",
            content: "Hello",
            createdAt: "not-a-date",
          },
        },
      }).ok,
      false
    );

    // sanitizePublicErrorPayload safely clamps unknown code & long/control messages
    const sanitized = sanitizePublicErrorPayload({
      clientMessageId: "invalid",
      code: "SQL_TRACE",
      message: `Bad\n${"z".repeat(700)}`,
      retryable: 1,
    });
    assert.strictEqual(sanitized.clientMessageId, null);
    assert.strictEqual(sanitized.code, "INTERNAL_ERROR");
    assert.strictEqual(sanitized.message.length, 500);
    assert.strictEqual(sanitized.retryable, true);
  });

  test("Rejects oversized envelopes above 16 KB and secret/transport-bearing payloads", () => {
    // 16 KB check using AGENTDESK_CHAT_REPLY content slightly below/above 16384 bytes
    const hugeReply = "x".repeat(WIDGET_BRIDGE_MAX_BYTES + 100);
    const oversizedEnvelope = {
      source: WIDGET_BRIDGE_SOURCE,
      version: WIDGET_BRIDGE_VERSION,
      type: "AGENTDESK_CHAT_REPLY",
      payload: {
        clientMessageId: CLIENT_MSG_ID,
        conversationId: CONV_ID,
        message: {
          id: REPLY_MSG_ID,
          role: "assistant",
          content: hugeReply,
          createdAt: "2026-12-01T12:00:00Z",
        },
      },
    };
    assert.strictEqual(parseParentToIframeMessage(oversizedEnvelope).ok, false);
    assert.throws(() =>
      createBridgeEnvelope("AGENTDESK_CHAT_REPLY", {
        clientMessageId: CLIENT_MSG_ID,
        conversationId: CONV_ID,
        message: {
          id: REPLY_MSG_ID,
          role: "assistant",
          content: hugeReply,
          createdAt: "2026-12-01T12:00:00Z",
        },
      })
    );

    // Reject secret or transport fields anywhere in envelope/payload
    const forbiddenKeys = [
      "token",
      "jwt",
      "secret",
      "authorization",
      "headers",
      "apiUrl",
      "backendUrl",
      "businessId",
      "widgetToken",
    ];
    for (const key of forbiddenKeys) {
      assert.strictEqual(
        parseParentToIframeMessage({
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_OPEN",
          payload: { isOpen: true, [key]: "forbidden-val" },
        }).ok,
        false,
        `Should reject forbidden property ${key}`
      );
      assert.strictEqual(
        parseIframeToParentMessage({
          source: WIDGET_BRIDGE_SOURCE,
          version: WIDGET_BRIDGE_VERSION,
          type: "AGENTDESK_READY",
          payload: {
            widgetId: WIDGET_ID,
            instanceId: INSTANCE_ID,
            challenge: "c".repeat(32),
            [key]: "forbidden-val",
          },
        }).ok,
        false,
        `Should reject forbidden property ${key} in iframe message`
      );
    }
  });

  test("Handshake challenge schema enforces unpredictability, expiry, mismatch, single-use, and old instance invalidation", () => {
    const c1 = generateHandshakeChallenge();
    const c2 = generateHandshakeChallenge();
    assert.match(c1, /^[A-Za-z0-9_-]{24,}$/);
    assert.notStrictEqual(c1, c2);

    const t0 = 1_700_000_000_000;
    const state = createHandshakeChallengeState({
      widgetId: WIDGET_ID,
      instanceId: INSTANCE_ID,
      challenge: c1,
      nowMs: t0,
      ttlMs: WIDGET_BRIDGE_CHALLENGE_TTL_MS,
    });
    assert.strictEqual(state.expiresAtMs, t0 + 10_000);
    assert.strictEqual(state.used, false);

    const validReady = createBridgeEnvelope("AGENTDESK_READY", {
      widgetId: WIDGET_ID,
      instanceId: INSTANCE_ID,
      challenge: c1,
    });

    // 1. Expired (>10s) fails
    const expiredRes = verifyAndConsumeHandshakeChallenge(
      state,
      validReady,
      t0 + 10_001
    );
    assert.strictEqual(expiredRes.ok, false);

    // 2. Wrong challenge fails
    const mismatchRes = verifyAndConsumeHandshakeChallenge(
      state,
      createBridgeEnvelope("AGENTDESK_READY", {
        widgetId: WIDGET_ID,
        instanceId: INSTANCE_ID,
        challenge: c2,
      }),
      t0 + 1_000
    );
    assert.strictEqual(mismatchRes.ok, false);

    // 3. Wrong / old document instanceId fails
    const wrongInstanceRes = verifyAndConsumeHandshakeChallenge(
      state,
      createBridgeEnvelope("AGENTDESK_READY", {
        widgetId: WIDGET_ID,
        instanceId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        challenge: c1,
      }),
      t0 + 1_000
    );
    assert.strictEqual(wrongInstanceRes.ok, false);

    // 4. Valid challenge succeeds once and transitions used=true
    const okRes = verifyAndConsumeHandshakeChallenge(state, validReady, t0 + 5_000);
    assert.strictEqual(okRes.ok, true);
    if (okRes.ok) {
      assert.strictEqual(okRes.nextState.used, true);

      // 5. Reusing consumed challenge fails (single-use)
      const replayRes = verifyAndConsumeHandshakeChallenge(
        okRes.nextState,
        validReady,
        t0 + 5_100
      );
      assert.strictEqual(replayRes.ok, false);
    }

    // 6. New iframe load creates new instanceId invalidating previous instance's state
    const newInstanceState = createHandshakeChallengeState({
      widgetId: WIDGET_ID,
      instanceId: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
      nowMs: t0 + 6_000,
    });
    assert.strictEqual(
      verifyAndConsumeHandshakeChallenge(newInstanceState, validReady, t0 + 6_100).ok,
      false
    );
  });
});
