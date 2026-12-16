"use client";

import React from "react";
import { AlertCircleIcon, CloseIcon } from "@/components/ui/icons";
import { useVoiceSession, VoiceStore } from "@/lib/voice";
import { VoiceControlPanel } from "./VoiceControlPanel";
import { VoiceTranscriptPanel } from "./VoiceTranscriptPanel";

export interface VoiceSimulatorViewProps {
  businessId: string;
  store?: VoiceStore;
}

export function VoiceSimulatorView({ businessId, store }: VoiceSimulatorViewProps) {
  const {
    state,
    startSession,
    startSpeaking,
    stopSpeaking,
    interrupt,
    endSession,
    setSelectedLanguage,
    sendSimulatedUtterance,
    clearError,
  } = useVoiceSession(businessId, store);

  return (
    <div className="space-y-5" data-testid="voice-simulator-view">
      {state.error && (
        <div
          role="alert"
          data-testid="voice-error-banner"
          className="flex items-center justify-between gap-3 p-3.5 rounded-xl bg-status-error/10 border border-status-error/20 text-xs text-status-error"
        >
          <div className="flex items-center gap-2">
            <AlertCircleIcon className="w-4 h-4 shrink-0" />
            <span>{state.error}</span>
          </div>
          <button
            type="button"
            onClick={clearError}
            className="p-0.5 rounded hover:bg-status-error/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40"
            aria-label="Dismiss voice error notice"
          >
            <CloseIcon className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      <VoiceControlPanel
        phase={state.phase}
        selectedLanguage={state.selectedLanguage}
        micPermission={state.micPermission}
        session={state.session}
        onSelectLanguage={setSelectedLanguage}
        onStartSession={() => void startSession()}
        onStartSpeaking={() => void startSpeaking()}
        onStopSpeaking={() => void stopSpeaking()}
        onInterrupt={() => void interrupt()}
        onEndSession={() => void endSession()}
        onSendSimulatedUtterance={sendSimulatedUtterance}
      />

      <VoiceTranscriptPanel
        transcripts={state.transcripts}
        interimTranscript={state.interimTranscript}
      />
    </div>
  );
}
