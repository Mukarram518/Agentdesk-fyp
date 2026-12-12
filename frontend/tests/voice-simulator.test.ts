import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiClient } from "../lib/api/client";
import { buildVoiceWebSocketUrl, createVoiceSession } from "../lib/api/voice";
import {
  VoiceWebSocketClient,
  type WebSocketLike,
} from "../lib/websocket/voice-client";
import {
  createDefaultRecorder,
  VoiceStore,
  type VoicePlaybackController,
  type VoiceRecorderCallbacks,
  type VoiceRecorderController,
} from "../lib/voice/voice-store";
import {
  VoiceControlPanel,
  VoiceSimulatorView,
  VoiceStatusBadge,
  VoiceTranscriptPanel,
} from "../components/voice";
import {
  navItems,
  resolveSidebarActiveItem,
  SidebarNav,
} from "../components/layout/Sidebar";
import type { VoiceAudioClip } from "../types/voice";

class FakeSocket implements WebSocketLike {
  readyState = 1;
  binaryType = "arraybuffer";
  onopen: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onerror: ((ev: unknown) => void) | null = null;
  onclose: ((ev: { code?: number; reason?: string }) => void) | null = null;
  sentTexts: string[] = [];
  sentBinaries: Uint8Array[] = [];
  closed = false;

  send(data: string | ArrayBuffer | ArrayBufferView): void {
    if (typeof data === "string") {
      this.sentTexts.push(data);
    } else if (data instanceof ArrayBuffer) {
      this.sentBinaries.push(new Uint8Array(data));
    } else {
      this.sentBinaries.push(new Uint8Array(data.buffer, data.byteOffset, data.byteLength));
    }
  }

  close(): void {
    this.closed = true;
    this.readyState = 3;
    this.onclose?.({ code: 1000 });
  }

  emitOpen(): void {
    this.onopen?.({});
  }

  emitJson(payload: unknown): void {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }

  emitBytes(bytes: Uint8Array): void {
    this.onmessage?.({ data: bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) });
  }
}

describe("Frontend Voice Simulator Client, Store, Audio Controls & UI (Phase 12 Stage 4)", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("buildVoiceWebSocketUrl converts http/https cleanly and calls POST /api/v1/voice/session", async () => {
    assert.strictEqual(
      buildVoiceWebSocketUrl("http://127.0.0.1:8000", "/ws/v1/voice", "tok_abc"),
      "ws://127.0.0.1:8000/ws/v1/voice?token=tok_abc"
    );
    assert.strictEqual(
      buildVoiceWebSocketUrl("https://api.example.com/", "/ws/v1/voice", "tok_xyz"),
      "wss://api.example.com/ws/v1/voice?token=tok_xyz"
    );

    const calls: Array<{ url: string; method: string; body?: string }> = [];
    globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      calls.push({
        url,
        method: init?.method || "GET",
        body: typeof init?.body === "string" ? init.body : undefined,
      });
      return Promise.resolve(
        new Response(
          JSON.stringify({
            session_id: "sess-1",
            conversation_id: "conv-1",
            ws_token: "ws-secret-token-1",
            ws_url: "/ws/v1/voice",
            expires_in_seconds: 120,
            voice_enabled: true,
            voice_id: "mock_voice",
            tone: "helpful",
            greeting: "Hello!",
            language_priority: ["en", "ur"],
            stt_provider: "mock",
            tts_provider: "mock",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } }
        )
      );
    };

    const res = await createVoiceSession({ language: "ur" }, mockClient);
    assert.strictEqual(res.session_id, "sess-1");
    assert.strictEqual(calls.length, 1);
    assert.ok(calls[0].url.endsWith("/api/v1/voice/session"));
    assert.strictEqual(calls[0].method, "POST");
    assert.deepStrictEqual(JSON.parse(calls[0].body || "{}"), { language: "ur" });
  });

  test("VoiceStore manages session lifecycle, mic capture, audio playback, interrupt, Urdu RTL, and tenant switch", async () => {
    const fakeSocket = new FakeSocket();
    let capturedWsUrl = "";
    const wsClient = new VoiceWebSocketClient((url) => {
      capturedWsUrl = url;
      return fakeSocket;
    });

    let recordingActive = false;
    const hooks: {
      onChunk: ((chunk: Uint8Array) => void) | null;
      onEnded: (() => void) | null;
    } = {
      onChunk: null,
      onEnded: null,
    };
    const recorder: VoiceRecorderController = {
      async startRecording(onChunk) {
        recordingActive = true;
        hooks.onChunk = onChunk;
        return { contentType: "audio/webm" };
      },
      async stopRecording() {
        recordingActive = false;
        hooks.onChunk = null;
      },
    };

    const playedClips: VoiceAudioClip[] = [];
    let playbackStoppedCount = 0;
    const playback: VoicePlaybackController = {
      async playClip(clip, onEnded) {
        playedClips.push(clip);
        hooks.onEnded = onEnded;
      },
      stopPlayback() {
        playbackStoppedCount += 1;
      },
    };

    globalThis.fetch = () =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            session_id: "sess-e2e",
            conversation_id: "conv-e2e",
            ws_token: "ephemeral_ws_token_secret",
            ws_url: "/ws/v1/voice",
            expires_in_seconds: 120,
            voice_enabled: true,
            voice_id: "mock_voice",
            tone: "helpful",
            greeting: "Hello!",
            language_priority: ["en", "ur"],
            stt_provider: "mock",
            tts_provider: "mock",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } }
        )
      );

    const store = new VoiceStore({
      client: mockClient,
      wsClient,
      recorder,
      playback,
      businessId: "biz-alpha",
    });

    await store.startSession();
    assert.ok(capturedWsUrl.includes("ws://127.0.0.1:8000/ws/v1/voice?token=ephemeral_ws_token_secret"));
    // ws_token is NOT stored inside reactive store state
    assert.ok(!JSON.stringify(store.getSnapshot()).includes("ephemeral_ws_token_secret"));

    fakeSocket.emitOpen();
    assert.ok(fakeSocket.sentTexts.some((t) => JSON.parse(t).type === "start"));
    fakeSocket.emitJson({
      type: "session_started",
      session_id: "sess-e2e",
      conversation_id: "conv-e2e",
      language: "en",
      voice_id: "mock_voice",
      stt_provider: "mock",
      tts_provider: "mock",
      max_duration_seconds: 600,
      idle_timeout_seconds: 60,
    });
    assert.strictEqual(store.getSnapshot().phase, "ready");

    // Speak + send binary mic chunk + finish speaking
    await store.startSpeaking();
    assert.strictEqual(store.getSnapshot().phase, "listening");
    assert.strictEqual(recordingActive, true);
    hooks.onChunk?.(new Uint8Array([1, 2, 3, 4]));
    assert.strictEqual(fakeSocket.sentBinaries.length, 1);

    await store.stopSpeaking();
    assert.strictEqual(recordingActive, false);
    assert.strictEqual(store.getSnapshot().phase, "processing");
    assert.ok(fakeSocket.sentTexts.some((t) => JSON.parse(t).type === "utterance_end"));

    // Receive Urdu transcript (RTL) + assistant response + binary WAV audio
    fakeSocket.emitJson({
      type: "transcript",
      text: "آپ کب کھلتے ہیں؟",
      is_final: true,
      language: "ur",
    });
    fakeSocket.emitJson({
      type: "assistant_text",
      text: "ہم صبح 9 بجے کھلتے ہیں۔",
      language: "ur",
      agent: "voice",
      intent: "faq",
    });
    fakeSocket.emitJson({
      type: "audio_start",
      content_type: "audio/wav",
      voice_id: "mock_voice",
      duration_ms: 350,
    });
    fakeSocket.emitBytes(new Uint8Array([82, 73, 70, 70]));
    fakeSocket.emitJson({ type: "audio_end" });

    const snapAfterSpeak = store.getSnapshot();
    assert.strictEqual(snapAfterSpeak.phase, "speaking");
    assert.strictEqual(snapAfterSpeak.transcripts.length, 2);
    assert.strictEqual(snapAfterSpeak.transcripts[0].direction, "rtl");
    assert.strictEqual(snapAfterSpeak.transcripts[1].direction, "rtl");
    assert.strictEqual(playedClips.length, 1);
    assert.strictEqual(playedClips[0].contentType, "audio/wav");

    // Interrupt playback cleanly
    await store.interrupt();
    assert.ok(playbackStoppedCount >= 1);
    assert.strictEqual(store.getSnapshot().phase, "interrupted");
    assert.ok(fakeSocket.sentTexts.some((t) => JSON.parse(t).type === "interrupt"));
    hooks.onEnded?.();

    // Switching business tears down socket and wipes transcripts cleanly
    store.setBusinessId("biz-beta");
    assert.strictEqual(fakeSocket.closed, true);
    assert.strictEqual(store.getSnapshot().phase, "idle");
    assert.strictEqual(store.getSnapshot().transcripts.length, 0);
  });

  test("VoiceSimulatorView, controls, RTL/LTR transcript rendering, and Sidebar route", () => {
    const routePath = path.resolve(process.cwd(), "app/(dashboard)/voice/page.tsx");
    assert.ok(fs.existsSync(routePath), "Expected app/(dashboard)/voice/page.tsx to exist");

    const store = new VoiceStore({ client: mockClient, businessId: "biz-1" });
    (store as unknown as { state: unknown }).state = {
      ...store.getSnapshot(),
      phase: "ready",
      micPermission: "denied",
      session: {
        session_id: "s1",
        conversation_id: "c1",
        ws_url: "/ws/v1/voice",
        expires_in_seconds: 120,
        voice_enabled: true,
        voice_id: "voice_01",
        tone: "helpful",
        greeting: "Hello!",
        language_priority: ["en", "ur"],
        stt_provider: "mock",
        tts_provider: "mock",
      },
      transcripts: [
        {
          id: "t1",
          role: "user",
          text: "آپ کی فیس کتنی ہے؟",
          language: "ur",
          direction: "rtl",
          timestamp: "2026-12-12T10:00:00Z",
        },
        {
          id: "t2",
          role: "assistant",
          text: "Our consultation fee starts at 2000 PKR.",
          language: "en",
          direction: "ltr",
          agent: "lead",
          intent: "lead",
          timestamp: "2026-12-12T10:00:01Z",
        },
      ],
    };
    store.getServerSnapshot = store.getSnapshot;

    const html = renderToStaticMarkup(
      React.createElement(VoiceSimulatorView, { businessId: "biz-1", store })
    );
    assert.ok(html.includes("Voice Session Controls"));
    assert.ok(html.includes("Start Speaking"));
    assert.ok(html.includes("Interrupt"));
    assert.ok(html.includes("End Session"));
    assert.ok(html.includes("STT: mock"));
    assert.ok(html.includes("TTS: mock"));
    assert.ok(html.includes('dir="rtl"'));
    assert.ok(html.includes('dir="ltr"'));
    assert.ok(html.includes("Microphone permission was denied"));
    assert.ok(html.includes("voice-mock-utterance-input"));

    // Status badges & transcript empty state render safely
    const badgeHtml = renderToStaticMarkup(
      React.createElement(VoiceStatusBadge, { phase: "interrupted" })
    );
    assert.ok(badgeHtml.includes("Interrupted"));

    const emptyTranscriptHtml = renderToStaticMarkup(
      React.createElement(VoiceTranscriptPanel, { transcripts: [], interimTranscript: null })
    );
    assert.ok(emptyTranscriptHtml.includes("Start a voice session"));

    const idleControlsHtml = renderToStaticMarkup(
      React.createElement(VoiceControlPanel, {
        phase: "idle",
        selectedLanguage: "auto",
        micPermission: "unknown",
        session: null,
        onSelectLanguage: () => {},
        onStartSession: () => {},
        onStartSpeaking: () => {},
        onStopSpeaking: () => {},
        onInterrupt: () => {},
        onEndSession: () => {},
        onSendSimulatedUtterance: () => {},
      })
    );
    assert.ok(idleControlsHtml.includes("Start Voice Session"));

    // Sidebar link & active route check
    const voiceItem = navItems.find((item) => item.id === "voice");
    assert.ok(voiceItem);
    assert.strictEqual(voiceItem.href, "/voice");
    assert.strictEqual(resolveSidebarActiveItem("dashboard", "/voice"), "voice");
    const navHtml = renderToStaticMarkup(
      React.createElement(SidebarNav, { pathname: "/voice" })
    );
    assert.ok(navHtml.includes('href="/voice"'));
    assert.ok(navHtml.includes('aria-current="page"'));
  });

  test("createDefaultRecorder flushes async Blob chunks before stopRecording resolves and cleans up VAD/tracks", async () => {
    const origNav = Object.getOwnPropertyDescriptor(globalThis, "navigator");
    const origMediaRecorder = (globalThis as unknown as { MediaRecorder?: unknown }).MediaRecorder;
    const origAudioCtx = (globalThis as unknown as { AudioContext?: unknown }).AudioContext;

    const stoppedTracks: string[] = [];
    const removedTrackListeners: string[] = [];
    let trackEndedCb: (() => void) | null = null;
    const fakeTrack = {
      id: "track-1",
      stop() {
        stoppedTracks.push(this.id);
      },
      addEventListener(type: string, cb: () => void) {
        if (type === "ended") trackEndedCb = cb;
      },
      removeEventListener(type: string) {
        removedTrackListeners.push(type);
        trackEndedCb = null;
      },
    };
    const fakeStream = {
      getTracks: () => [fakeTrack],
    };

    let getUserMediaCalls = 0;
    Object.defineProperty(globalThis, "navigator", {
      configurable: true,
      value: {
        mediaDevices: {
          async getUserMedia() {
            getUserMediaCalls += 1;
            return fakeStream;
          },
        },
      },
    });

    let recorderStopCalls = 0;
    let recorderConstructed = false;

    class MockMediaRecorder {
      static isTypeSupported(mime: string) {
        return mime === "audio/webm;codecs=opus";
      }
      mimeType = "audio/webm;codecs=opus";
      state = "inactive";
      ondataavailable: ((ev: { data: { size: number; arrayBuffer: () => Promise<ArrayBuffer> } }) => void) | null = null;
      onerror: (() => void) | null = null;
      onStopListeners: Array<() => void> = [];
      constructor() {
        recorderConstructed = true;
      }
      addEventListener(type: string, cb: () => void) {
        if (type === "stop") this.onStopListeners.push(cb);
      }
      start() {
        this.state = "recording";
      }
      stop() {
        recorderStopCalls += 1;
        this.state = "inactive";
        // Emit a final chunk whose arrayBuffer() resolves asynchronously AFTER "stop" fires
        this.ondataavailable?.({
          data: {
            size: 4,
            arrayBuffer: () =>
              new Promise<ArrayBuffer>((resolve) => {
                setTimeout(() => resolve(new Uint8Array([9, 8, 7, 6]).buffer), 25);
              }),
          },
        });
        for (const cb of this.onStopListeners) cb();
      }
    }

    // Mock AudioContext + AnalyserNode for VAD speech -> silence test
    let currentSampleValue = 128; // silence (128 centered)
    let audioCtxClosed = false;
    let sourceDisconnected = false;
    let analyserDisconnected = false;
    class MockAudioContext {
      state = "running";
      async resume() {}
      createMediaStreamSource() {
        return {
          connect() {},
          disconnect() {
            sourceDisconnected = true;
          },
        };
      }
      createAnalyser() {
        return {
          fftSize: 1024,
          disconnect() {
            analyserDisconnected = true;
          },
          getByteTimeDomainData(arr: Uint8Array) {
            arr.fill(currentSampleValue);
          },
        };
      }
      async close() {
        audioCtxClosed = true;
      }
    }

    (globalThis as unknown as { MediaRecorder: unknown }).MediaRecorder = MockMediaRecorder;
    (globalThis as unknown as { AudioContext: unknown }).AudioContext = MockAudioContext;

    try {
      const recorder = createDefaultRecorder({
        silenceDurationMs: 40,
        pollIntervalMs: 15,
        speechThreshold: 0.05,
      });

      const receivedChunks: Uint8Array[] = [];
      let silenceFired = 0;
      const meta = await recorder.startRecording(
        (chunk) => {
          receivedChunks.push(chunk);
          return true;
        },
        {
          onSilenceDetected: () => {
            silenceFired += 1;
          },
        }
      );

      assert.strictEqual(getUserMediaCalls, 1);
      assert.strictEqual(meta.contentType, "audio/webm;codecs=opus");
      assert.strictEqual(recorderConstructed, true);

      // Simulate speech energy then silence -> VAD fires onSilenceDetected
      currentSampleValue = 220;
      await new Promise((r) => setTimeout(r, 35));
      currentSampleValue = 128;
      await new Promise((r) => setTimeout(r, 90));
      assert.strictEqual(silenceFired, 1);

      // Stop recording: MUST await delayed 25ms arrayBuffer() flush BEFORE resolving
      await recorder.stopRecording();
      assert.strictEqual(recorderStopCalls, 1);
      assert.strictEqual(receivedChunks.length, 1);
      assert.deepStrictEqual(Array.from(receivedChunks[0]), [9, 8, 7, 6]);
      assert.strictEqual(stoppedTracks.length, 1);
      assert.ok(removedTrackListeners.includes("ended"));
      assert.strictEqual(sourceDisconnected, true);
      assert.strictEqual(analyserDisconnected, true);
      assert.strictEqual(audioCtxClosed, true);

      // Starting another recording & firing track 'ended' cleans up gracefully
      let disconnectedMsg = "";
      await recorder.startRecording(() => true, {
        onDeviceDisconnected: (msg) => {
          disconnectedMsg = msg;
        },
      });
      assert.ok(trackEndedCb);
      (trackEndedCb as () => void)();
      assert.ok(disconnectedMsg.includes("disconnected"));
    } finally {
      if (origNav) Object.defineProperty(globalThis, "navigator", origNav);
      else delete (globalThis as unknown as { navigator?: unknown }).navigator;
      (globalThis as unknown as { MediaRecorder?: unknown }).MediaRecorder = origMediaRecorder;
      (globalThis as unknown as { AudioContext?: unknown }).AudioContext = origAudioCtx;
    }
  });

  test("Hands-free greeting -> auto-listen -> multi-turn VAD resumption -> flush ordering & MIME forwarding", async () => {
    let fakeSocket!: FakeSocket;
    const wsClient = new VoiceWebSocketClient(() => {
      fakeSocket = new FakeSocket();
      return fakeSocket;
    });

    const timeline: string[] = [];
    let recordingStartCount = 0;
    let recordingStopCount = 0;
    const hooks: {
      onChunk: ((chunk: Uint8Array) => void | boolean | Promise<void | boolean>) | null;
      callbacks: VoiceRecorderCallbacks | undefined;
      onEnded: (() => void) | null;
    } = {
      onChunk: null,
      callbacks: undefined,
      onEnded: null,
    };

    let isRecording = false;
    const recorder: VoiceRecorderController = {
      async startRecording(onChunk, callbacks) {
        isRecording = true;
        recordingStartCount += 1;
        hooks.onChunk = onChunk;
        hooks.callbacks = callbacks;
        timeline.push(`rec_start_${recordingStartCount}`);
        return { contentType: "audio/webm;codecs=opus", sampleRate: 16000 };
      },
      async stopRecording() {
        if (!isRecording) return;
        isRecording = false;
        recordingStopCount += 1;
        // Flush trailing chunk asynchronously during stopRecording before utterance_end is emitted
        await new Promise((r) => setTimeout(r, 10));
        await hooks.onChunk?.(new Uint8Array([10, 20, 30, 40]));
        timeline.push(`chunk_flushed_${recordingStopCount}`);
        hooks.onChunk = null;
        hooks.callbacks = undefined;
      },
    };

    const playback: VoicePlaybackController = {
      async playClip(_clip, onEnded) {
        hooks.onEnded = onEnded;
      },
      stopPlayback() {},
    };

    globalThis.fetch = () =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            session_id: "sess-hf",
            conversation_id: "conv-hf",
            ws_token: "tok-hf",
            ws_url: "/ws/v1/voice",
            expires_in_seconds: 120,
            voice_enabled: true,
            voice_id: "EXAVITQu4vr4xnSDxMaL",
            tone: "helpful",
            greeting: "Welcome!",
            language_priority: ["en", "ur"],
            stt_provider: "deepgram",
            tts_provider: "elevenlabs",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } }
        )
      );

    const store = new VoiceStore({
      client: mockClient,
      wsClient,
      recorder,
      playback,
      businessId: "biz-hf",
    });

    await store.startSession();
    fakeSocket.emitOpen();
    fakeSocket.emitJson({
      type: "session_started",
      session_id: "sess-hf",
      conversation_id: "conv-hf",
      language: "en",
      voice_id: "EXAVITQu4vr4xnSDxMaL",
      stt_provider: "deepgram",
      tts_provider: "elevenlabs",
      max_duration_seconds: 600,
      idle_timeout_seconds: 60,
    });

    // Greeting arrives & plays
    fakeSocket.emitJson({ type: "assistant_text", text: "Welcome!", language: "en", is_greeting: true });
    fakeSocket.emitJson({ type: "audio_start", content_type: "audio/mpeg", voice_id: "v1", duration_ms: 500 });
    fakeSocket.emitBytes(new Uint8Array([1, 2, 3]));
    fakeSocket.emitJson({ type: "audio_end" });
    assert.strictEqual(store.getSnapshot().phase, "speaking");
    assert.strictEqual(recordingStartCount, 0);

    const waitUntil = async (predicate: () => boolean, timeoutMs = 1000) => {
      const deadline = Date.now() + timeoutMs;
      while (!predicate()) {
        if (Date.now() > deadline) {
          throw new Error("Timed out waiting for expected voice store condition");
        }
        await new Promise((r) => setTimeout(r, 10));
      }
    };

    const origSend = fakeSocket.send.bind(fakeSocket);
    fakeSocket.send = (data) => {
      origSend(data);
      if (typeof data === "string") {
        const parsed = JSON.parse(data);
        if (parsed.type === "utterance_end") {
          timeline.push("utterance_end_sent");
        }
      }
    };

    // Greeting ends -> automatic microphone activation (no duplicate stream on repeated startSpeaking call)
    hooks.onEnded?.();
    await waitUntil(() => store.getSnapshot().phase === "listening");
    assert.strictEqual(recordingStartCount, 1);
    assert.strictEqual(store.getSnapshot().phase, "listening");
    await store.startSpeaking(); // guard prevents duplicate stream
    assert.strictEqual(recordingStartCount, 1);

    // Turn 1: VAD detects silence -> flushes chunk BEFORE sending utterance_end with exact MIME type
    hooks.callbacks?.onSilenceDetected?.();
    await waitUntil(() => store.getSnapshot().phase === "processing");

    assert.strictEqual(store.getSnapshot().phase, "processing");
    assert.strictEqual(fakeSocket.sentBinaries.length, 1);
    const utt1 = fakeSocket.sentTexts.map((t) => JSON.parse(t)).find((m) => m.type === "utterance_end");
    assert.ok(utt1);
    assert.strictEqual(utt1.content_type, "audio/webm;codecs=opus");
    assert.strictEqual(utt1.sample_rate, 16000);
    assert.ok(timeline.indexOf("chunk_flushed_1") < timeline.indexOf("utterance_end_sent"));

    // Turn 1 reply plays -> automatic resumption of listening for Turn 2
    fakeSocket.emitJson({ type: "transcript", text: "I need an 11th class math book.", is_final: true, language: "en" });
    fakeSocket.emitJson({ type: "assistant_text", text: "It costs 850 PKR.", language: "en", agent: "voice", intent: "faq" });
    fakeSocket.emitJson({ type: "audio_start", content_type: "audio/mpeg", voice_id: "v1", duration_ms: 400 });
    fakeSocket.emitBytes(new Uint8Array([4, 5, 6]));
    fakeSocket.emitJson({ type: "audio_end" });
    hooks.onEnded?.();
    await waitUntil(() => store.getSnapshot().phase === "listening" && recordingStartCount === 2);
    assert.strictEqual(recordingStartCount, 2);
    assert.strictEqual(store.getSnapshot().phase, "listening");

    // End session cleans up & suppresses any late audio
    await store.endSession();
    assert.strictEqual(recordingStopCount, 2);
    assert.strictEqual(store.getSnapshot().phase, "ended");
    assert.strictEqual(fakeSocket.sentBinaries.length, 1); // no chunk sent during post-end teardown
  });

  test("Handles denied mic, empty recording, send failure, and preserves earlier error over idle timeout", async () => {
    let fakeSocket!: FakeSocket;
    const wsClient = new VoiceWebSocketClient(() => {
      fakeSocket = new FakeSocket();
      return fakeSocket;
    });

    let denyMic = true;
    let simulateSendFail = false;
    const hooks: {
      onChunk: ((chunk: Uint8Array) => void | boolean | Promise<void | boolean>) | null;
      onEnded: (() => void) | null;
    } = { onChunk: null, onEnded: null };

    const recorder: VoiceRecorderController = {
      async startRecording(onChunk) {
        if (denyMic) {
          throw new Error("Permission denied by user");
        }
        hooks.onChunk = onChunk;
        return { contentType: "audio/webm" };
      },
      async stopRecording() {
        if (simulateSendFail) {
          const ok = await hooks.onChunk?.(new Uint8Array([1, 2, 3]));
          if (ok === false) {
            throw new Error("Unable to stream audio over the voice WebSocket connection.");
          }
        }
        hooks.onChunk = null;
      },
    };

    const playback: VoicePlaybackController = {
      async playClip(_clip, onEnded) {
        hooks.onEnded = onEnded;
      },
      stopPlayback() {},
    };

    globalThis.fetch = () =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            session_id: "sess-err",
            conversation_id: "conv-err",
            ws_token: "tok-err",
            ws_url: "/ws/v1/voice",
            expires_in_seconds: 120,
            voice_enabled: true,
            voice_id: null,
            tone: "helpful",
            greeting: "Hi",
            language_priority: ["en"],
            stt_provider: "deepgram",
            tts_provider: "elevenlabs",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } }
        )
      );

    const store = new VoiceStore({
      client: mockClient,
      wsClient,
      recorder,
      playback,
      businessId: "biz-err",
    });

    await store.startSession();
    fakeSocket.emitOpen();
    fakeSocket.emitJson({
      type: "session_started",
      session_id: "sess-err",
      conversation_id: "conv-err",
      language: "en",
      voice_id: null,
      stt_provider: "deepgram",
      tts_provider: "elevenlabs",
      max_duration_seconds: 600,
      idle_timeout_seconds: 60,
    });

    // 1. Greeting ends -> mic permission denied gracefully -> stays 'ready', sets micPermission='denied'
    fakeSocket.emitJson({ type: "audio_start", content_type: "audio/mpeg", voice_id: "v1", duration_ms: 200 });
    fakeSocket.emitBytes(new Uint8Array([1, 2]));
    fakeSocket.emitJson({ type: "audio_end" });
    hooks.onEnded?.();
    await new Promise((r) => setTimeout(r, 15));
    assert.strictEqual(store.getSnapshot().micPermission, "denied");
    assert.strictEqual(store.getSnapshot().phase, "ready");
    assert.ok(store.getSnapshot().error?.includes("Permission denied"));

    // 2. Grant permission manually -> Start Speaking -> empty recording -> does NOT send utterance_end
    denyMic = false;
    await store.startSpeaking();
    assert.strictEqual(store.getSnapshot().phase, "listening");
    const textsBeforeEmpty = fakeSocket.sentTexts.length;
    await store.stopSpeaking();
    assert.strictEqual(fakeSocket.sentTexts.length, textsBeforeEmpty);
    assert.strictEqual(store.getSnapshot().phase, "ready");
    assert.ok(store.getSnapshot().error?.includes("No microphone audio"));

    // 3. WebSocket send failure while flushing chunks -> reports error & does not emit utterance_end
    simulateSendFail = true;
    await store.startSpeaking();
    fakeSocket.send = () => {
      throw new Error("socket send failed");
    };
    const textsBeforeFail = fakeSocket.sentTexts.length;
    await store.stopSpeaking();
    assert.strictEqual(fakeSocket.sentTexts.length, textsBeforeFail);
    assert.strictEqual(store.getSnapshot().phase, "ready");
    assert.ok(store.getSnapshot().error?.includes("Unable to stream audio"));

    // 4. Recoverable server turn error followed by session_idle_timeout preserves earlier meaningful error
    fakeSocket.emitJson({
      type: "error",
      code: "empty_transcript",
      message: "No speech was detected in the submitted audio.",
      recoverable: true,
    });
    assert.strictEqual(store.getSnapshot().error, "No speech was detected in the submitted audio.");

    fakeSocket.emitJson({
      type: "error",
      code: "session_idle_timeout",
      message: "Voice session closed due to inactivity.",
      recoverable: false,
    });
    assert.strictEqual(store.getSnapshot().phase, "error");
    assert.strictEqual(store.getSnapshot().error, "No speech was detected in the submitted audio.");
  });

  test("Plays Urdu audio, preserves Urdu text on TTS/playback errors, and ignores empty transcripts", async () => {
    let fakeSocket!: FakeSocket;
    const wsClient = new VoiceWebSocketClient(() => {
      fakeSocket = new FakeSocket();
      return fakeSocket;
    });

    const playedClips: Array<{ contentType: string; bytesLen: number }> = [];
    let recordingCount = 0;
    let simulatePlaybackError = false;
    const hooks: {
      onEnded: (() => void) | null;
      onError: ((msg: string) => void) | undefined;
    } = { onEnded: null, onError: undefined };

    const recorder: VoiceRecorderController = {
      async startRecording() {
        recordingCount += 1;
        return { contentType: "audio/webm;codecs=opus" };
      },
      async stopRecording() {},
    };

    const playback: VoicePlaybackController = {
      async playClip(clip, onEnded, onError) {
        playedClips.push({ contentType: clip.contentType, bytesLen: clip.bytes.byteLength });
        hooks.onEnded = onEnded;
        hooks.onError = onError;
        if (simulatePlaybackError) {
          onError?.("Unable to play assistant audio. You can read the response above or click Start Speaking.");
          onEnded();
        }
      },
      stopPlayback() {},
    };

    globalThis.fetch = () =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            session_id: "sess-ur-play",
            conversation_id: "conv-ur-play",
            ws_token: "tok-ur-play",
            ws_url: "/ws/v1/voice",
            expires_in_seconds: 120,
            voice_enabled: true,
            voice_id: "EXAVITQu4vr4xnSDxMaL",
            tone: "helpful",
            greeting: "السلام علیکم",
            language_priority: ["ur", "en"],
            stt_provider: "deepgram",
            tts_provider: "elevenlabs",
          }),
          { status: 201, headers: { "Content-Type": "application/json" } }
        )
      );

    const store = new VoiceStore({
      client: mockClient,
      wsClient,
      recorder,
      playback,
      businessId: "biz-ur-play",
    });

    await store.startSession();
    fakeSocket.emitOpen();
    fakeSocket.emitJson({
      type: "session_started",
      session_id: "sess-ur-play",
      conversation_id: "conv-ur-play",
      language: "ur",
      voice_id: "EXAVITQu4vr4xnSDxMaL",
      stt_provider: "deepgram",
      tts_provider: "elevenlabs",
      max_duration_seconds: 600,
      idle_timeout_seconds: 60,
    });

    // Empty final transcript must not add an empty bubble
    fakeSocket.emitJson({ type: "transcript", text: "   ", is_final: true, language: "ur" });
    assert.strictEqual(store.getSnapshot().transcripts.length, 0);

    // 1. Successful Urdu turn plays MP3 audio & resumes listening
    fakeSocket.emitJson({
      type: "transcript",
      text: "مجھے کتاب چاہیے",
      is_final: true,
      language: "ur",
    });
    fakeSocket.emitJson({
      type: "assistant_text",
      text: "گیارہویں کلاس کی کتاب دستیاب ہے۔",
      language: "ur",
      agent: "voice",
      intent: "faq",
    });
    fakeSocket.emitJson({
      type: "audio_start",
      content_type: "audio/mpeg",
      voice_id: "EXAVITQu4vr4xnSDxMaL",
      duration_ms: 900,
    });
    fakeSocket.emitBytes(new Uint8Array([73, 68, 51, 99]));
    fakeSocket.emitJson({ type: "audio_end" });

    assert.strictEqual(store.getSnapshot().phase, "speaking");
    assert.strictEqual(playedClips.length, 1);
    assert.strictEqual(playedClips[0].contentType, "audio/mpeg");
    assert.strictEqual(playedClips[0].bytesLen, 4);
    assert.strictEqual(store.getSnapshot().transcripts[1].direction, "rtl");
    assert.strictEqual(store.getSnapshot().transcripts[1].language, "ur");

    hooks.onEnded?.();
    await new Promise((r) => setTimeout(r, 15));
    assert.strictEqual(store.getSnapshot().phase, "listening");
    assert.strictEqual(recordingCount, 1);

    // 2. Backend TTS failure preserves Urdu text and surfaces recoverable error
    fakeSocket.emitJson({
      type: "assistant_text",
      text: "قیمت آٹھ سو پچاس روپے ہے۔",
      language: "ur",
      agent: "voice",
      intent: "faq",
    });
    fakeSocket.emitJson({
      type: "error",
      code: "tts_unavailable",
      message: "Audio synthesis temporarily unavailable.",
      recoverable: true,
    });
    assert.strictEqual(store.getSnapshot().phase, "ready");
    assert.strictEqual(store.getSnapshot().error, "Audio synthesis temporarily unavailable.");
    assert.strictEqual(store.getSnapshot().transcripts.length, 3);
    assert.strictEqual(store.getSnapshot().transcripts[2].text, "قیمت آٹھ سو پچاس روپے ہے۔");

    // 3. Frontend playback failure preserves Urdu text, shows error, and does not auto-listen over it
    simulatePlaybackError = true;
    fakeSocket.emitJson({
      type: "assistant_text",
      text: "شکریہ، اللہ حافظ۔",
      language: "ur",
      agent: "voice",
      intent: "general",
    });
    fakeSocket.emitJson({
      type: "audio_start",
      content_type: "audio/mpeg",
      voice_id: "EXAVITQu4vr4xnSDxMaL",
      duration_ms: 600,
    });
    fakeSocket.emitBytes(new Uint8Array([1, 2, 3, 4]));
    fakeSocket.emitJson({ type: "audio_end" });
    await new Promise((r) => setTimeout(r, 15));

    assert.strictEqual(store.getSnapshot().phase, "ready");
    assert.strictEqual(recordingCount, 1); // Did NOT auto-listen and wipe playback error
    assert.ok(store.getSnapshot().error?.includes("Unable to play assistant audio"));
    assert.strictEqual(store.getSnapshot().transcripts[3].text, "شکریہ، اللہ حافظ۔");
  });
});
