"use client";

import React, { useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { MicIcon, StopCircleIcon, VolumeIcon } from "@/components/ui/icons";
import type {
  MicPermissionState,
  VoiceLanguage,
  VoiceSessionCreateResponse,
  VoiceSimulatorPhase,
} from "@/types/voice";
import { VoiceStatusBadge } from "./VoiceStatusBadge";

export interface VoiceControlPanelProps {
  phase: VoiceSimulatorPhase;
  selectedLanguage: VoiceLanguage | "auto";
  micPermission: MicPermissionState;
  session: Omit<VoiceSessionCreateResponse, "ws_token"> | null;
  onSelectLanguage: (lang: VoiceLanguage | "auto") => void;
  onStartSession: () => void;
  onStartSpeaking: () => void;
  onStopSpeaking: () => void;
  onInterrupt: () => void;
  onEndSession: () => void;
  onSendSimulatedUtterance: (text: string) => void;
}

export function VoiceControlPanel({
  phase,
  selectedLanguage,
  micPermission,
  session,
  onSelectLanguage,
  onStartSession,
  onStartSpeaking,
  onStopSpeaking,
  onInterrupt,
  onEndSession,
  onSendSimulatedUtterance,
}: VoiceControlPanelProps) {
  const [simInput, setSimInput] = useState("");

  const isSessionActive =
    phase === "ready" ||
    phase === "listening" ||
    phase === "processing" ||
    phase === "speaking" ||
    phase === "interrupted";

  const isListening = phase === "listening";
  const isBusy = phase === "connecting" || phase === "processing";
  const canInterrupt = phase === "processing" || phase === "speaking" || phase === "listening";
  const isMockStt = session?.stt_provider === "mock" && isSessionActive;

  const handleSimulatedSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = simInput.trim();
    if (!cleaned || !isMockStt || isBusy) return;
    onSendSimulatedUtterance(cleaned);
    setSimInput("");
  };

  return (
    <Card className="p-5 sm:p-6 space-y-5" data-testid="voice-control-panel">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-border-soft pb-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2.5 flex-wrap">
            <h2 className="text-sm font-semibold text-main-text flex items-center gap-2">
              <MicIcon className="w-4 h-4 text-cherry" />
              <span>Voice Session Controls</span>
            </h2>
            <VoiceStatusBadge phase={phase} />
          </div>
          <p className="text-xs text-secondary-text">
            Test live browser voice interaction across English, Urdu, and Roman Urdu.
          </p>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          {session && (
            <>
              <Badge variant="outline" className="text-[10px] uppercase">
                STT: {session.stt_provider}
              </Badge>
              <Badge variant="outline" className="text-[10px] uppercase">
                TTS: {session.tts_provider}
              </Badge>
            </>
          )}
        </div>
      </div>

      {/* Language & Session Action Row */}
      <div className="flex flex-col md:flex-row md:items-end justify-between gap-4">
        <div className="space-y-1.5 w-full md:w-64">
          <label
            htmlFor="voice-language-select"
            className="block text-xs font-medium text-main-text"
          >
            Spoken Language Preference
          </label>
          <select
            id="voice-language-select"
            value={selectedLanguage}
            onChange={(e) => onSelectLanguage(e.target.value as VoiceLanguage | "auto")}
            disabled={isListening || phase === "connecting"}
            className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry"
          >
            <option value="auto">Auto / Business Priority</option>
            <option value="en">English (en)</option>
            <option value="ur">Urdu (ur)</option>
            <option value="mixed">Roman Urdu / Mixed (mixed)</option>
          </select>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          {!isSessionActive ? (
            <Button
              type="button"
              variant="primary"
              size="sm"
              disabled={phase === "connecting"}
              onClick={onStartSession}
              data-testid="voice-start-session-btn"
            >
              {phase === "connecting" ? "Connecting..." : "Start Voice Session"}
            </Button>
          ) : (
            <>
              {!isListening ? (
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  disabled={isBusy}
                  onClick={onStartSpeaking}
                  data-testid="voice-start-speaking-btn"
                >
                  <MicIcon className="w-3.5 h-3.5 mr-1.5" />
                  <span>Start Speaking</span>
                </Button>
              ) : (
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  onClick={onStopSpeaking}
                  data-testid="voice-stop-speaking-btn"
                  className="bg-status-error hover:bg-status-error/90"
                >
                  <StopCircleIcon className="w-3.5 h-3.5 mr-1.5" />
                  <span>Finish Speaking</span>
                </Button>
              )}

              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={!canInterrupt}
                onClick={onInterrupt}
                data-testid="voice-interrupt-btn"
              >
                <VolumeIcon className="w-3.5 h-3.5 mr-1.5" />
                <span>Interrupt</span>
              </Button>

              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={onEndSession}
                data-testid="voice-end-session-btn"
                className="text-status-error border-status-error/30 hover:bg-status-error/10"
              >
                End Session
              </Button>
            </>
          )}
        </div>
      </div>

      {/* Microphone status indicator */}
      {micPermission === "denied" && (
        <p className="text-[11px] text-status-error" role="status">
          Microphone permission was denied. Allow microphone access in your browser settings to capture speech.
        </p>
      )}
      {micPermission === "unsupported" && (
        <p className="text-[11px] text-status-warning" role="status">
          Microphone recording is unavailable in this browser.
        </p>
      )}

      {/* Mock-mode optional text-to-voice simulation helper */}
      {isMockStt && (
        <form
          onSubmit={handleSimulatedSubmit}
          className="pt-3 border-t border-border-soft flex flex-col sm:flex-row gap-2"
          aria-label="Simulate spoken utterance in mock mode"
        >
          <input
            type="text"
            dir="auto"
            value={simInput}
            onChange={(e) => setSimInput(e.target.value)}
            disabled={isBusy || isListening}
            placeholder="Mock STT phrase (e.g. 'What are your hours?' or 'آپ کب کھلتے ہیں؟')"
            data-testid="voice-mock-utterance-input"
            className="flex-1 px-3 py-2 text-xs rounded-lg border border-border-main bg-warm-ivory/30 text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry"
          />
          <Button
            type="submit"
            variant="outline"
            size="sm"
            disabled={isBusy || isListening || !simInput.trim()}
            data-testid="voice-mock-utterance-submit"
          >
            Simulate Turn
          </Button>
        </form>
      )}
    </Card>
  );
}
