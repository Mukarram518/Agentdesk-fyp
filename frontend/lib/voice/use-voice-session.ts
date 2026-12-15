"use client";

import { useEffect, useSyncExternalStore } from "react";
import { registerSessionCacheCleaner } from "@/lib/auth/session-cleanup";
import {
  defaultVoiceStore,
  VoiceStore,
  type VoiceSimulatorState,
} from "@/lib/voice/voice-store";
import type { VoiceLanguage } from "@/types/voice";

registerSessionCacheCleaner(() => {
  defaultVoiceStore.resetSession();
});

export function useVoiceSession(
  businessId: string | null,
  store: VoiceStore = defaultVoiceStore
) {
  useEffect(() => {
    store.setBusinessId(businessId);
  }, [businessId, store]);

  useEffect(() => {
    return () => {
      void store.endSession();
    };
  }, [store]);

  const state: VoiceSimulatorState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  return {
    state,
    startSession: () => store.startSession(),
    startSpeaking: () => store.startSpeaking(),
    stopSpeaking: () => store.stopSpeaking(),
    interrupt: () => store.interrupt(),
    endSession: () => store.endSession(),
    setSelectedLanguage: (lang: VoiceLanguage | "auto") =>
      store.setSelectedLanguage(lang),
    sendSimulatedUtterance: (text: string) => store.sendSimulatedUtterance(text),
    clearError: () => store.clearError(),
  };
}
