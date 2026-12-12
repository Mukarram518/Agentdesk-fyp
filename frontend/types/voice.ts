/**
 * TypeScript definitions for Phase 12 Voice Agent & Browser Simulator.
 */

export type VoiceLanguage = "en" | "ur" | "mixed";

export type VoiceSimulatorPhase =
  | "idle"
  | "connecting"
  | "ready"
  | "listening"
  | "processing"
  | "speaking"
  | "interrupted"
  | "ended"
  | "error";

export type MicPermissionState = "unknown" | "granted" | "denied" | "unsupported";

export interface VoiceSessionCreateRequest {
  language?: VoiceLanguage | null;
}

export interface VoiceSessionCreateResponse {
  session_id: string;
  conversation_id: string;
  ws_token: string;
  ws_url: string;
  expires_in_seconds: number;
  voice_enabled: boolean;
  voice_id: string | null;
  tone: string;
  greeting: string | null;
  language_priority: string[];
  stt_provider: string;
  tts_provider: string;
}

export interface VoiceTranscriptEntry {
  id: string;
  role: "user" | "assistant";
  text: string;
  language: string;
  direction: "ltr" | "rtl";
  agent?: string;
  intent?: string;
  isGreeting?: boolean;
  timestamp: string;
}

export interface VoiceAudioClip {
  bytes: Uint8Array;
  contentType: string;
  voiceId: string;
  durationMs: number | null;
}

export type VoiceClientControlPayload =
  | {
      type: "start";
      language?: VoiceLanguage | "auto";
      encoding?: string;
      content_type?: string;
      sample_rate?: number;
      simulated_transcript?: string;
    }
  | {
      type: "utterance_end";
      language?: VoiceLanguage | "auto";
      encoding?: string;
      content_type?: string;
      sample_rate?: number;
      simulated_transcript?: string;
    }
  | { type: "interrupt" }
  | { type: "stop" }
  | { type: "ping" };

export type VoiceServerEvent =
  | {
      type: "session_started";
      session_id: string;
      conversation_id: string;
      language: string;
      voice_id: string | null;
      stt_provider: string;
      tts_provider: string;
      max_duration_seconds: number;
      idle_timeout_seconds: number;
    }
  | {
      type: "transcript";
      text: string;
      is_final: boolean;
      language: string;
    }
  | {
      type: "assistant_text";
      text: string;
      language: string;
      agent?: string;
      intent?: string;
      is_greeting?: boolean;
    }
  | {
      type: "audio_start";
      content_type: string;
      voice_id: string;
      duration_ms: number | null;
    }
  | { type: "audio_end" }
  | { type: "interrupted" }
  | { type: "pong" }
  | {
      type: "error";
      code: string;
      message: string;
      recoverable?: boolean;
    }
  | {
      type: "session_ended";
      session_id: string;
      conversation_id: string;
      reason: string;
    };
