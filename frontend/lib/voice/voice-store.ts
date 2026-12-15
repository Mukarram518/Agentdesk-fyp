/**
 * AgentDesk Voice Simulator Store (Phase 12 Stage 4 & Voice Capture/VAD Fix).
 *
 * Security & Lifecycle Guarantees:
 * - Never persists WebSocket tokens in localStorage/sessionStorage or exposes provider keys.
 * - Derives active tenant strictly on backend during POST /api/v1/voice/session.
 * - Flushes all pending MediaRecorder audio chunks before emitting utterance_end.
 * - Automatically resumes hands-free listening after playback in live STT mode while
 *   keeping manual controls and cleaning up tracks, AudioContexts, and timers on teardown.
 */

import { apiClient, type ApiClient } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import { buildVoiceWebSocketUrl, createVoiceSession } from "@/lib/api/voice";
import { detectTextDirection } from "@/lib/chat/text-direction";
import { VoiceWebSocketClient } from "@/lib/websocket/voice-client";
import type {
  MicPermissionState,
  VoiceAudioClip,
  VoiceLanguage,
  VoiceServerEvent,
  VoiceSessionCreateResponse,
  VoiceSimulatorPhase,
  VoiceTranscriptEntry,
} from "@/types/voice";

export interface VoiceRecorderMetadata {
  contentType: string;
  encoding?: string;
  sampleRate?: number;
}

export interface VoiceRecorderCallbacks {
  onSilenceDetected?: () => void;
  onDeviceDisconnected?: (message: string) => void;
  onRecorderError?: (message: string) => void;
}

export interface VoiceRecorderController {
  startRecording(
    onChunk: (chunk: Uint8Array) => void | boolean | Promise<void | boolean>,
    callbacks?: VoiceRecorderCallbacks
  ): Promise<VoiceRecorderMetadata>;
  stopRecording(): Promise<void>;
}

export interface VoicePlaybackController {
  playClip(
    clip: VoiceAudioClip,
    onEnded: () => void,
    onError?: (message: string) => void
  ): Promise<void>;
  stopPlayback(): void;
}

export interface VoiceActivityOptions {
  silenceDurationMs?: number;
  speechThreshold?: number;
  pollIntervalMs?: number;
}

export interface VoiceSimulatorState {
  phase: VoiceSimulatorPhase;
  selectedLanguage: VoiceLanguage | "auto";
  micPermission: MicPermissionState;
  session: Omit<VoiceSessionCreateResponse, "ws_token"> | null;
  transcripts: VoiceTranscriptEntry[];
  interimTranscript: string | null;
  error: string | null;
  endReason: string | null;
}

export const INITIAL_VOICE_STATE: VoiceSimulatorState = Object.freeze({
  phase: "idle",
  selectedLanguage: "auto",
  micPermission: "unknown",
  session: null,
  transcripts: [],
  interimTranscript: null,
  error: null,
  endReason: null,
});

const DEFAULT_VAD_SILENCE_MS = 1500;
const DEFAULT_VAD_SPEECH_THRESHOLD = 0.02;
const DEFAULT_VAD_POLL_INTERVAL_MS = 100;
const RECORDER_STOP_TIMEOUT_MS = 1000;

function computeByteTimeDomainRms(samples: Uint8Array): number {
  if (samples.length === 0) return 0;
  let sumSquares = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const normalized = (samples[i] - 128) / 128;
    sumSquares += normalized * normalized;
  }
  return Math.sqrt(sumSquares / samples.length);
}

function getAudioContextConstructor(): typeof AudioContext | undefined {
  if (typeof window !== "undefined") {
    const win = window as unknown as {
      AudioContext?: typeof AudioContext;
      webkitAudioContext?: typeof AudioContext;
    };
    if (win.AudioContext) return win.AudioContext;
    if (win.webkitAudioContext) return win.webkitAudioContext;
  }
  if (typeof globalThis !== "undefined") {
    const g = globalThis as unknown as { AudioContext?: typeof AudioContext };
    if (g.AudioContext) return g.AudioContext;
  }
  return undefined;
}

export function createDefaultRecorder(
  vadOptions: VoiceActivityOptions = {}
): VoiceRecorderController {
  const silenceDurationMs = vadOptions.silenceDurationMs ?? DEFAULT_VAD_SILENCE_MS;
  const speechThreshold = vadOptions.speechThreshold ?? DEFAULT_VAD_SPEECH_THRESHOLD;
  const pollIntervalMs = vadOptions.pollIntervalMs ?? DEFAULT_VAD_POLL_INTERVAL_MS;

  let recorder: MediaRecorder | null = null;
  let stream: MediaStream | null = null;
  let audioCtx: AudioContext | null = null;
  let sourceNode: MediaStreamAudioSourceNode | null = null;
  let analyserNode: AnalyserNode | null = null;
  let vadTimer: ReturnType<typeof setInterval> | null = null;
  let trackListeners: Array<{ track: MediaStreamTrack; handler: () => void }> = [];
  let pendingChunkTasks = new Set<Promise<void>>();
  let chunkSendError: Error | null = null;
  let activeEpoch = 0;
  let stopping = false;
  let activeStopPromise: Promise<void> | null = null;

  const stopVad = () => {
    if (vadTimer !== null) {
      clearInterval(vadTimer);
      vadTimer = null;
    }
    if (sourceNode) {
      try {
        sourceNode.disconnect();
      } catch {
        // Ignore disconnect errors
      }
      sourceNode = null;
    }
    if (analyserNode) {
      try {
        analyserNode.disconnect();
      } catch {
        // Ignore disconnect errors
      }
      analyserNode = null;
    }
    if (audioCtx) {
      const ctx = audioCtx;
      audioCtx = null;
      if (typeof ctx.close === "function") {
        void ctx.close().catch(() => {});
      }
    }
  };

  const detachTrackListeners = () => {
    for (const { track, handler } of trackListeners) {
      try {
        track.removeEventListener("ended", handler);
      } catch {
        // Ignore listener removal errors
      }
    }
    trackListeners = [];
  };

  const stopTracks = () => {
    detachTrackListeners();
    if (stream) {
      for (const track of stream.getTracks()) {
        try {
          track.stop();
        } catch {
          // Ignore track stop errors
        }
      }
      stream = null;
    }
  };

  const resetAllMedia = () => {
    stopVad();
    if (recorder) {
      recorder.ondataavailable = null;
      recorder.onerror = null;
      if (recorder.state !== "inactive") {
        try {
          recorder.stop();
        } catch {
          // Ignore stop errors during hard cleanup
        }
      }
      recorder = null;
    }
    stopTracks();
    pendingChunkTasks.clear();
    chunkSendError = null;
  };

  return {
    async startRecording(onChunk, callbacks) {
      if (activeStopPromise) {
        await activeStopPromise.catch(() => {});
      }
      // Ensure any prior stream/context/timer is cleanly closed before creating a new one
      resetAllMedia();
      stopping = false;
      const myEpoch = ++activeEpoch;

      if (
        typeof navigator === "undefined" ||
        !navigator.mediaDevices ||
        typeof navigator.mediaDevices.getUserMedia !== "function" ||
        typeof MediaRecorder === "undefined"
      ) {
        throw new Error("Microphone recording is not supported in this browser.");
      }

      const acquiredStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (myEpoch !== activeEpoch) {
        for (const track of acquiredStream.getTracks()) {
          try {
            track.stop();
          } catch {
            // Ignore
          }
        }
        throw new Error("Microphone capture cancelled before recording started.");
      }
      stream = acquiredStream;

      const preferredMime =
        typeof MediaRecorder.isTypeSupported === "function" &&
        MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
          ? "audio/webm;codecs=opus"
          : typeof MediaRecorder.isTypeSupported === "function" &&
              MediaRecorder.isTypeSupported("audio/webm")
            ? "audio/webm"
            : "";

      const activeRecorder = preferredMime
        ? new MediaRecorder(acquiredStream, { mimeType: preferredMime })
        : new MediaRecorder(acquiredStream);
      recorder = activeRecorder;
      pendingChunkTasks = new Set<Promise<void>>();
      chunkSendError = null;

      for (const track of acquiredStream.getTracks()) {
        const handler = () => {
          if (stopping || myEpoch !== activeEpoch) return;
          activeEpoch += 1;
          resetAllMedia();
          callbacks?.onDeviceDisconnected?.(
            "Microphone was disconnected. Reconnect your microphone or click Start Speaking."
          );
        };
        if (typeof track.addEventListener === "function") {
          track.addEventListener("ended", handler, { once: true });
          trackListeners.push({ track, handler });
        }
      }

      activeRecorder.onerror = () => {
        if (stopping || myEpoch !== activeEpoch) return;
        activeEpoch += 1;
        resetAllMedia();
        callbacks?.onRecorderError?.("Microphone recording failed. Please try speaking again.");
      };

      activeRecorder.ondataavailable = (ev: BlobEvent) => {
        if (!ev.data || ev.data.size === 0 || myEpoch !== activeEpoch) return;
        const task = ev.data
          .arrayBuffer()
          .then(async (buf) => {
            if (buf.byteLength === 0) return;
            const sent = await onChunk(new Uint8Array(buf));
            if (sent === false && !chunkSendError) {
              chunkSendError = new Error("Unable to stream audio over the voice connection.");
            }
          })
          .catch((err: unknown) => {
            if (!chunkSendError) {
              chunkSendError =
                err instanceof Error ? err : new Error("Failed converting recorded audio chunk.");
            }
          })
          .finally(() => {
            pendingChunkTasks.delete(task);
          });
        pendingChunkTasks.add(task);
      };

      // Start client-side VAD using AudioContext + AnalyserNode when available
      const AudioCtx = getAudioContextConstructor();
      if (AudioCtx) {
        try {
          const ctx = new AudioCtx();
          audioCtx = ctx;
          if (ctx.state === "suspended" && typeof ctx.resume === "function") {
            void ctx.resume().catch(() => {});
          }
          sourceNode = ctx.createMediaStreamSource(acquiredStream);
          analyserNode = ctx.createAnalyser();
          analyserNode.fftSize = 1024;
          sourceNode.connect(analyserNode);

          const samples = new Uint8Array(analyserNode.fftSize);
          let speechDetected = false;
          let lastSpeechAt: number | null = null;
          let silenceTriggered = false;

          vadTimer = setInterval(() => {
            if (stopping || myEpoch !== activeEpoch || !analyserNode) return;
            analyserNode.getByteTimeDomainData(samples);
            const rms = computeByteTimeDomainRms(samples);
            const now = Date.now();
            if (rms >= speechThreshold) {
              speechDetected = true;
              lastSpeechAt = now;
            } else if (
              speechDetected &&
              lastSpeechAt !== null &&
              !silenceTriggered &&
              now - lastSpeechAt >= silenceDurationMs
            ) {
              silenceTriggered = true;
              stopVad();
              callbacks?.onSilenceDetected?.();
            }
          }, pollIntervalMs);
        } catch {
          stopVad();
        }
      }

      activeRecorder.start(250);
      return {
        contentType: activeRecorder.mimeType || preferredMime || "audio/webm",
      };
    },

    async stopRecording() {
      if (activeStopPromise) {
        await activeStopPromise;
        return;
      }
      if (!recorder && !stream && !vadTimer && !audioCtx && pendingChunkTasks.size === 0) {
        return;
      }

      const runStop = async () => {
        stopping = true;
        stopVad();
        detachTrackListeners();

        const active = recorder;
        recorder = null;

        try {
          if (active && active.state !== "inactive") {
            await new Promise<void>((resolve) => {
              let settled = false;
              const finish = () => {
                if (settled) return;
                settled = true;
                clearTimeout(safetyTimer);
                resolve();
              };
              const safetyTimer = setTimeout(finish, RECORDER_STOP_TIMEOUT_MS);
              active.addEventListener("stop", finish, { once: true });
              try {
                active.stop();
              } catch {
                finish();
              }
            });
          }

          // Await all queued dataavailable Blob.arrayBuffer() + sendAudioChunk() promises
          while (pendingChunkTasks.size > 0) {
            await Promise.allSettled(Array.from(pendingChunkTasks));
          }

          const err = chunkSendError;
          if (err) {
            throw err;
          }
        } finally {
          activeEpoch += 1;
          if (active) {
            active.ondataavailable = null;
            active.onerror = null;
          }
          chunkSendError = null;
          pendingChunkTasks.clear();
          stopTracks();
          stopping = false;
        }
      };

      activeStopPromise = runStop();
      try {
        await activeStopPromise;
      } finally {
        activeStopPromise = null;
      }
    },
  };
}

function createDefaultPlayback(): VoicePlaybackController {
  let activeAudio: HTMLAudioElement | null = null;
  let activeUrl: string | null = null;

  const cleanup = () => {
    if (activeAudio) {
      activeAudio.pause();
      activeAudio.src = "";
      activeAudio = null;
    }
    if (activeUrl && typeof URL !== "undefined") {
      URL.revokeObjectURL(activeUrl);
      activeUrl = null;
    }
  };

  return {
    async playClip(
      clip: VoiceAudioClip,
      onEnded: () => void,
      onError?: (message: string) => void
    ) {
      cleanup();
      if (typeof Audio === "undefined" || typeof Blob === "undefined" || typeof URL === "undefined") {
        onEnded();
        return;
      }
      const copy = new Uint8Array(clip.bytes.byteLength);
      copy.set(clip.bytes);
      const blob = new Blob([copy.buffer], { type: clip.contentType || "audio/wav" });
      activeUrl = URL.createObjectURL(blob);
      const audio = new Audio(activeUrl);
      activeAudio = audio;
      let settled = false;
      const finish = (errMsg?: string) => {
        if (settled) return;
        settled = true;
        cleanup();
        if (errMsg) {
          onError?.(errMsg);
        }
        onEnded();
      };
      audio.onended = () => {
        finish();
      };
      audio.onerror = () => {
        finish("Unable to play assistant audio. You can read the response above or click Start Speaking.");
      };
      try {
        await audio.play();
      } catch {
        finish("Audio playback was blocked or unsupported. Read the response above or click Start Speaking.");
      }
    },
    stopPlayback() {
      cleanup();
    },
  };
}

function extractSafeError(error: unknown, fallback: string): string {
  if (error instanceof ApiClientError && error.message) {
    return error.message;
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}

export class VoiceStore {
  private readonly apiClient: ApiClient;
  private readonly wsClient: VoiceWebSocketClient;
  private readonly recorder: VoiceRecorderController;
  private readonly playback: VoicePlaybackController;
  private readonly autoListenOverride: boolean | undefined;
  private businessId: string | null;
  private tenantEpoch = 0;
  private state: VoiceSimulatorState = INITIAL_VOICE_STATE;
  private listeners = new Set<() => void>();
  private entryCounter = 0;

  private isStartingSpeaking = false;
  private isStoppingSpeaking = false;
  private suppressAudioSend = false;
  private autoListenBlocked = false;
  private hasRecoverableTurnError = false;
  private capturedAudioBytes = 0;
  private sendFailureMessage: string | null = null;
  private activeRecorderMeta: VoiceRecorderMetadata | null = null;

  constructor(
    options: {
      client?: ApiClient;
      wsClient?: VoiceWebSocketClient;
      recorder?: VoiceRecorderController;
      playback?: VoicePlaybackController;
      businessId?: string | null;
      autoListen?: boolean;
    } = {}
  ) {
    this.apiClient = options.client || apiClient;
    this.wsClient = options.wsClient || new VoiceWebSocketClient();
    this.recorder = options.recorder || createDefaultRecorder();
    this.playback = options.playback || createDefaultPlayback();
    this.businessId = options.businessId ?? null;
    this.autoListenOverride = options.autoListen;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): VoiceSimulatorState => this.state;

  getServerSnapshot = (): VoiceSimulatorState => INITIAL_VOICE_STATE;

  private updateState(partial: Partial<VoiceSimulatorState>): void {
    this.state = { ...this.state, ...partial };
    for (const listener of this.listeners) {
      listener();
    }
  }

  private isSessionClosed(): boolean {
    const p = this.state.phase;
    return p === "idle" || p === "ended" || p === "error";
  }

  private resetTurnCaptureTracking(): void {
    this.capturedAudioBytes = 0;
    this.sendFailureMessage = null;
    this.activeRecorderMeta = null;
  }

  private shouldAutoListen(): boolean {
    if (this.autoListenBlocked || this.suppressAudioSend || !this.wsClient.isOpen) {
      return false;
    }
    if (this.autoListenOverride !== undefined) {
      return this.autoListenOverride;
    }
    return this.state.session?.stt_provider !== "mock";
  }

  setBusinessId(businessId: string | null): void {
    if (this.businessId === businessId) {
      return;
    }
    this.tenantEpoch += 1;
    this.suppressAudioSend = true;
    this.isStartingSpeaking = false;
    this.isStoppingSpeaking = false;
    this.autoListenBlocked = false;
    this.hasRecoverableTurnError = false;
    this.resetTurnCaptureTracking();
    this.teardownMediaAndSocket();
    this.businessId = businessId;
    this.state = {
      ...INITIAL_VOICE_STATE,
      micPermission: this.state.micPermission,
    };
    for (const listener of this.listeners) {
      listener();
    }
  }

  /**
   * Fully resets the voice session store and wipes transcript/session state (used on logout).
   */
  resetSession(): void {
    this.tenantEpoch += 1;
    this.suppressAudioSend = true;
    this.isStartingSpeaking = false;
    this.isStoppingSpeaking = false;
    this.autoListenBlocked = false;
    this.hasRecoverableTurnError = false;
    this.resetTurnCaptureTracking();
    this.teardownMediaAndSocket();
    this.businessId = null;
    this.state = { ...INITIAL_VOICE_STATE };
    for (const listener of this.listeners) {
      listener();
    }
  }

  setSelectedLanguage(language: VoiceLanguage | "auto"): void {
    this.updateState({ selectedLanguage: language });
  }

  clearError(): void {
    this.hasRecoverableTurnError = false;
    this.updateState({ error: null });
  }

  private isRecordingActive = false;

  private teardownMediaAndSocket(): void {
    this.suppressAudioSend = true;
    if (this.isRecordingActive) {
      this.isRecordingActive = false;
      void this.recorder.stopRecording().catch(() => {});
    }
    this.playback.stopPlayback();
    this.wsClient.disconnect();
  }

  async startSession(): Promise<void> {
    if (!this.businessId) {
      this.updateState({
        phase: "error",
        error: "Select an active business workspace before starting voice simulation.",
      });
      return;
    }

    const requestEpoch = this.tenantEpoch;
    this.teardownMediaAndSocket();
    this.suppressAudioSend = false;
    this.autoListenBlocked = false;
    this.hasRecoverableTurnError = false;
    this.isStartingSpeaking = false;
    this.isStoppingSpeaking = false;
    this.resetTurnCaptureTracking();

    this.updateState({
      phase: "connecting",
      error: null,
      endReason: null,
      transcripts: [],
      interimTranscript: null,
    });

    const languageArg =
      this.state.selectedLanguage === "auto" ? undefined : this.state.selectedLanguage;

    let created: VoiceSessionCreateResponse;
    try {
      created = await createVoiceSession(
        languageArg ? { language: languageArg } : undefined,
        this.apiClient
      );
    } catch (err) {
      if (this.tenantEpoch !== requestEpoch) return;
      this.updateState({
        phase: "error",
        error: extractSafeError(err, "Unable to initialize voice session."),
      });
      return;
    }

    if (this.tenantEpoch !== requestEpoch) {
      return;
    }

    // Never store raw ws_token in persistent store state after building WS URL
    const { ws_token: wsToken, ...safeSession } = created;
    this.updateState({ session: safeSession });

    const wsUrl = buildVoiceWebSocketUrl(
      this.apiClient.baseUrl,
      created.ws_url,
      wsToken
    );

    this.wsClient.connect(wsUrl, {
      onOpen: () => {
        if (this.tenantEpoch !== requestEpoch) return;
        this.wsClient.sendControl({
          type: "start",
          language: this.state.selectedLanguage,
        });
      },
      onEvent: (event) => {
        if (this.tenantEpoch !== requestEpoch) return;
        this.handleServerEvent(event);
      },
      onAudioClip: (clip) => {
        if (this.tenantEpoch !== requestEpoch) return;
        this.updateState({ phase: "speaking" });
        let playbackFailed = false;
        void this.playback.playClip(
          clip,
          () => {
            if (this.tenantEpoch !== requestEpoch) return;
            if (this.state.phase === "speaking") {
              this.updateState({ phase: "ready" });
              if (!playbackFailed && this.shouldAutoListen()) {
                void this.startSpeaking({ autoTriggered: true });
              }
            }
          },
          (errMsg) => {
            if (this.tenantEpoch !== requestEpoch) return;
            playbackFailed = true;
            this.hasRecoverableTurnError = true;
            this.updateState({ error: errMsg });
          }
        );
      },
      onError: (msg) => {
        if (this.tenantEpoch !== requestEpoch) return;
        this.suppressAudioSend = true;
        void this.recorder.stopRecording().catch(() => {});
        this.updateState({ phase: "error", error: msg });
      },
      onClose: () => {
        if (this.tenantEpoch !== requestEpoch) return;
        this.suppressAudioSend = true;
        void this.recorder.stopRecording().catch(() => {});
        if (
          this.state.phase !== "ended" &&
          this.state.phase !== "error" &&
          this.state.phase !== "idle"
        ) {
          this.updateState({ phase: "ended" });
        }
      },
    });
  }

  private handleServerEvent(event: VoiceServerEvent): void {
    switch (event.type) {
      case "session_started":
        this.updateState({ phase: "ready", error: null });
        break;

      case "transcript": {
        if (!event.is_final) {
          this.updateState({ interimTranscript: event.text });
          break;
        }
        if (!event.text || !event.text.trim()) {
          this.updateState({ interimTranscript: null });
          break;
        }
        this.hasRecoverableTurnError = false;
        const entry: VoiceTranscriptEntry = {
          id: `voice_msg_${++this.entryCounter}`,
          role: "user",
          text: event.text,
          language: event.language || "en",
          direction: detectTextDirection(event.text),
          timestamp: new Date().toISOString(),
        };
        this.updateState({
          interimTranscript: null,
          error: null,
          transcripts: [...this.state.transcripts, entry],
        });
        break;
      }

      case "assistant_text": {
        if (!event.is_greeting) {
          this.hasRecoverableTurnError = false;
        }
        const entry: VoiceTranscriptEntry = {
          id: `voice_msg_${++this.entryCounter}`,
          role: "assistant",
          text: event.text,
          language: event.language || "en",
          direction: detectTextDirection(event.text),
          agent: event.agent,
          intent: event.intent,
          isGreeting: event.is_greeting,
          timestamp: new Date().toISOString(),
        };
        this.updateState({
          transcripts: [...this.state.transcripts, entry],
        });
        break;
      }

      case "interrupted":
        this.suppressAudioSend = true;
        this.playback.stopPlayback();
        void this.recorder.stopRecording().catch(() => {});
        this.wsClient.clearPendingAudio();
        this.updateState({ phase: "interrupted", interimTranscript: null });
        break;

      case "error":
        if (!event.recoverable) {
          this.suppressAudioSend = true;
          this.playback.stopPlayback();
          void this.recorder.stopRecording().catch(() => {});
          const preservedError =
            event.code === "session_idle_timeout" &&
            this.hasRecoverableTurnError &&
            this.state.error
              ? this.state.error
              : event.message;
          this.updateState({
            phase: "error",
            error: preservedError,
          });
        } else {
          this.hasRecoverableTurnError = true;
          this.updateState({
            phase: "ready",
            error: event.message,
          });
        }
        break;

      case "session_ended":
        this.suppressAudioSend = true;
        this.playback.stopPlayback();
        void this.recorder.stopRecording().catch(() => {});
        this.updateState({
          phase: "ended",
          endReason: event.reason,
        });
        break;

      default:
        break;
    }
  }

  async startSpeaking(options?: { autoTriggered?: boolean }): Promise<void> {
    if (
      !this.wsClient.isOpen ||
      this.state.phase === "idle" ||
      this.state.phase === "ended" ||
      this.state.phase === "error"
    ) {
      if (!options?.autoTriggered) {
        this.updateState({ error: "Start a voice session before recording." });
      }
      return;
    }

    if (
      this.state.phase === "listening" ||
      this.state.phase === "processing" ||
      this.isStartingSpeaking ||
      this.isStoppingSpeaking
    ) {
      return;
    }

    if (!options?.autoTriggered) {
      this.autoListenBlocked = false;
    }

    const startEpoch = this.tenantEpoch;
    this.isStartingSpeaking = true;
    this.suppressAudioSend = false;
    this.resetTurnCaptureTracking();
    this.playback.stopPlayback();
    this.wsClient.clearPendingAudio();
    this.updateState({ error: null, interimTranscript: null });

    try {
      const meta = await this.recorder.startRecording(
        (chunk) => {
          if (
            this.tenantEpoch !== startEpoch ||
            this.suppressAudioSend ||
            this.state.phase === "ended" ||
            this.state.phase === "idle"
          ) {
            return true;
          }
          if (!this.wsClient.isOpen || this.state.phase === "error") {
            this.sendFailureMessage = "Unable to stream audio over the voice WebSocket connection.";
            return false;
          }
          if (!chunk || chunk.byteLength === 0) {
            return true;
          }
          const ok = this.wsClient.sendAudioChunk(chunk);
          if (!ok) {
            this.sendFailureMessage = "Unable to stream audio over the voice WebSocket connection.";
            return false;
          }
          this.capturedAudioBytes += chunk.byteLength;
          return true;
        },
        {
          onSilenceDetected: () => {
            if (this.tenantEpoch !== startEpoch) return;
            if (this.state.phase === "listening" && !this.suppressAudioSend) {
              void this.stopSpeaking();
            }
          },
          onDeviceDisconnected: (msg) => {
            if (this.tenantEpoch !== startEpoch) return;
            this.isRecordingActive = false;
            this.resetTurnCaptureTracking();
            this.hasRecoverableTurnError = true;
            this.autoListenBlocked = true;
            this.updateState({
              phase: "ready",
              error: msg,
            });
          },
          onRecorderError: (msg) => {
            if (this.tenantEpoch !== startEpoch) return;
            this.isRecordingActive = false;
            this.resetTurnCaptureTracking();
            this.hasRecoverableTurnError = true;
            this.updateState({
              phase: "ready",
              error: msg,
            });
          },
        }
      );

      if (
        this.tenantEpoch !== startEpoch ||
        this.suppressAudioSend ||
        !this.wsClient.isOpen ||
        this.isSessionClosed()
      ) {
        await this.recorder.stopRecording().catch(() => {});
        return;
      }

      this.activeRecorderMeta = meta;
      this.isRecordingActive = true;
      this.hasRecoverableTurnError = false;
      this.updateState({ micPermission: "granted", phase: "listening" });
    } catch (err) {
      if (this.tenantEpoch !== startEpoch) return;
      const msg = extractSafeError(err, "Microphone permission denied or unavailable.");
      const lower = msg.toLowerCase();
      const denied =
        lower.includes("denied") ||
        lower.includes("permission") ||
        lower.includes("notallowed");
      const unsupported = lower.includes("not supported");
      if (denied || unsupported) {
        this.autoListenBlocked = true;
      }
      this.hasRecoverableTurnError = true;
      this.updateState({
        micPermission: unsupported ? "unsupported" : denied ? "denied" : "unknown",
        phase: "ready",
        error: msg,
      });
    } finally {
      this.isStartingSpeaking = false;
    }
  }

  async stopSpeaking(): Promise<void> {
    if (this.isStoppingSpeaking) {
      return;
    }
    this.isStoppingSpeaking = true;
    const stopEpoch = this.tenantEpoch;

    try {
      let stopError: unknown = null;
      try {
        this.isRecordingActive = false;
        await this.recorder.stopRecording();
      } catch (err) {
        stopError = err;
      }

      if (
        this.tenantEpoch !== stopEpoch ||
        this.suppressAudioSend ||
        this.state.phase === "ended" ||
        this.state.phase === "error" ||
        !this.wsClient.isOpen
      ) {
        return;
      }

      if (stopError || this.sendFailureMessage) {
        const errMsg =
          this.sendFailureMessage ||
          extractSafeError(stopError, "Unable to send recorded audio over WebSocket.");
        this.hasRecoverableTurnError = true;
        this.updateState({ phase: "ready", error: errMsg });
        return;
      }

      if (this.capturedAudioBytes === 0) {
        this.hasRecoverableTurnError = true;
        this.updateState({
          phase: "ready",
          error: "No microphone audio was captured. Please speak and try again.",
        });
        return;
      }

      const sent = this.wsClient.sendControl({
        type: "utterance_end",
        language: this.state.selectedLanguage,
        ...(this.activeRecorderMeta?.contentType
          ? { content_type: this.activeRecorderMeta.contentType }
          : {}),
        ...(this.activeRecorderMeta?.encoding
          ? { encoding: this.activeRecorderMeta.encoding }
          : {}),
        ...(this.activeRecorderMeta?.sampleRate
          ? { sample_rate: this.activeRecorderMeta.sampleRate }
          : {}),
      });
      if (!sent) {
        this.hasRecoverableTurnError = true;
        this.updateState({
          phase: "ready",
          error: "Unable to submit voice turn over the WebSocket connection.",
        });
        return;
      }

      this.updateState({ phase: "processing" });
    } finally {
      this.resetTurnCaptureTracking();
      this.isStoppingSpeaking = false;
    }
  }

  sendSimulatedUtterance(text: string): void {
    const cleaned = text.trim();
    if (!cleaned || !this.wsClient.isOpen) {
      return;
    }
    if (this.state.session?.stt_provider !== "mock") {
      this.updateState({
        error: "Text utterance simulation is only available in mock STT mode.",
      });
      return;
    }
    this.playback.stopPlayback();
    this.wsClient.clearPendingAudio();
    this.hasRecoverableTurnError = false;
    this.updateState({ phase: "processing", error: null });
    this.wsClient.sendControl({
      type: "utterance_end",
      language: this.state.selectedLanguage,
      simulated_transcript: cleaned,
    });
  }

  async interrupt(): Promise<void> {
    this.suppressAudioSend = true;
    this.isRecordingActive = false;
    this.playback.stopPlayback();
    await this.recorder.stopRecording().catch(() => {});
    this.resetTurnCaptureTracking();
    this.wsClient.clearPendingAudio();
    if (this.wsClient.isOpen) {
      this.wsClient.sendControl({ type: "interrupt" });
    }
    this.updateState({ phase: "interrupted", interimTranscript: null });
  }

  async endSession(): Promise<void> {
    this.suppressAudioSend = true;
    this.isStartingSpeaking = false;
    this.isRecordingActive = false;
    this.playback.stopPlayback();
    await this.recorder.stopRecording().catch(() => {});
    this.resetTurnCaptureTracking();
    this.wsClient.clearPendingAudio();
    if (this.wsClient.isOpen) {
      this.wsClient.sendControl({ type: "stop" });
      this.wsClient.disconnect();
    }
    this.updateState({ phase: "ended", interimTranscript: null });
  }
}

export const defaultVoiceStore = new VoiceStore();
