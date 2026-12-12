/**
 * Managed WebSocket transport for Phase 12 Voice Simulator (Phase 12 Stage 4).
 */

import type {
  VoiceAudioClip,
  VoiceClientControlPayload,
  VoiceServerEvent,
} from "@/types/voice";

export interface WebSocketLike {
  readonly readyState: number;
  binaryType: string;
  onopen: ((ev: unknown) => void) | null;
  onmessage: ((ev: { data: unknown }) => void) | null;
  onerror: ((ev: unknown) => void) | null;
  onclose: ((ev: { code?: number; reason?: string }) => void) | null;
  send(data: string | ArrayBuffer | ArrayBufferView): void;
  close(code?: number, reason?: string): void;
}

export type WebSocketFactory = (url: string) => WebSocketLike;

export interface VoiceWebSocketHandlers {
  onOpen?: () => void;
  onEvent?: (event: VoiceServerEvent) => void;
  onAudioClip?: (clip: VoiceAudioClip) => void;
  onClose?: (info: { code?: number; reason?: string }) => void;
  onError?: (message: string) => void;
}

const WS_OPEN_STATE = 1;

export class VoiceWebSocketClient {
  private socket: WebSocketLike | null = null;
  private pendingAudioMeta: {
    contentType: string;
    voiceId: string;
    durationMs: number | null;
  } | null = null;
  private audioChunks: Uint8Array[] = [];
  private readonly createSocket: WebSocketFactory;

  constructor(factory?: WebSocketFactory) {
    this.createSocket =
      factory ??
      ((url: string) => {
        if (typeof WebSocket === "undefined") {
          throw new Error("WebSocket is not supported in this environment.");
        }
        return new WebSocket(url) as unknown as WebSocketLike;
      });
  }

  get isOpen(): boolean {
    return this.socket !== null && this.socket.readyState === WS_OPEN_STATE;
  }

  connect(url: string, handlers: VoiceWebSocketHandlers): void {
    this.disconnect();
    const ws = this.createSocket(url);
    ws.binaryType = "arraybuffer";
    this.socket = ws;

    ws.onopen = () => {
      handlers.onOpen?.();
    };

    ws.onmessage = (event) => {
      const data = event.data;
      if (typeof data === "string") {
        let parsed: VoiceServerEvent;
        try {
          parsed = JSON.parse(data) as VoiceServerEvent;
        } catch {
          handlers.onError?.("Received malformed message from voice server.");
          return;
        }
        if (parsed.type === "audio_start") {
          this.pendingAudioMeta = {
            contentType: parsed.content_type || "audio/wav",
            voiceId: parsed.voice_id || "default",
            durationMs: parsed.duration_ms ?? null,
          };
          this.audioChunks = [];
        } else if (parsed.type === "audio_end") {
          if (this.pendingAudioMeta && this.audioChunks.length > 0) {
            const totalLen = this.audioChunks.reduce((acc, c) => acc + c.byteLength, 0);
            const combined = new Uint8Array(totalLen);
            let offset = 0;
            for (const chunk of this.audioChunks) {
              combined.set(chunk, offset);
              offset += chunk.byteLength;
            }
            handlers.onAudioClip?.({
              bytes: combined,
              contentType: this.pendingAudioMeta.contentType,
              voiceId: this.pendingAudioMeta.voiceId,
              durationMs: this.pendingAudioMeta.durationMs,
            });
          }
          this.pendingAudioMeta = null;
          this.audioChunks = [];
        }
        handlers.onEvent?.(parsed);
        return;
      }

      if (data instanceof ArrayBuffer) {
        this.audioChunks.push(new Uint8Array(data));
      } else if (ArrayBuffer.isView(data)) {
        this.audioChunks.push(new Uint8Array(data.buffer, data.byteOffset, data.byteLength));
      }
    };

    ws.onerror = () => {
      handlers.onError?.("Voice WebSocket connection error occurred.");
    };

    ws.onclose = (ev) => {
      if (this.socket === ws) {
        this.socket = null;
      }
      this.pendingAudioMeta = null;
      this.audioChunks = [];
      handlers.onClose?.({ code: ev?.code, reason: ev?.reason });
    };
  }

  sendControl(payload: VoiceClientControlPayload): boolean {
    if (!this.socket || this.socket.readyState !== WS_OPEN_STATE) {
      return false;
    }
    try {
      this.socket.send(JSON.stringify(payload));
      return true;
    } catch {
      return false;
    }
  }

  sendAudioChunk(chunk: ArrayBuffer | Uint8Array): boolean {
    if (!this.socket || this.socket.readyState !== WS_OPEN_STATE) {
      return false;
    }
    try {
      this.socket.send(chunk);
      return true;
    } catch {
      return false;
    }
  }

  clearPendingAudio(): void {
    this.pendingAudioMeta = null;
    this.audioChunks = [];
  }

  disconnect(code = 1000): void {
    const ws = this.socket;
    this.socket = null;
    this.pendingAudioMeta = null;
    this.audioChunks = [];
    if (ws) {
      try {
        ws.close(code, "Client disconnected");
      } catch {
        // Ignore close errors during teardown
      }
    }
  }
}
