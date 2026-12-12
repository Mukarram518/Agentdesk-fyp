"use client";

import React from "react";
import { Badge } from "@/components/ui/Badge";
import type { VoiceSimulatorPhase } from "@/types/voice";

const PHASE_BADGE_MAP: Record<
  VoiceSimulatorPhase,
  { label: string; variant: "default" | "cherry" | "indigo" | "success" | "warning" | "outline" }
> = {
  idle: { label: "Idle", variant: "outline" },
  connecting: { label: "Connecting...", variant: "warning" },
  ready: { label: "Connected · Ready", variant: "success" },
  listening: { label: "Listening...", variant: "cherry" },
  processing: { label: "Processing Turn...", variant: "indigo" },
  speaking: { label: "Assistant Speaking", variant: "success" },
  interrupted: { label: "Interrupted", variant: "warning" },
  ended: { label: "Session Ended", variant: "default" },
  error: { label: "Error", variant: "cherry" },
};

export interface VoiceStatusBadgeProps {
  phase: VoiceSimulatorPhase;
}

export function VoiceStatusBadge({ phase }: VoiceStatusBadgeProps) {
  const meta = PHASE_BADGE_MAP[phase] ?? PHASE_BADGE_MAP.idle;
  return (
    <Badge variant={meta.variant} data-testid="voice-status-badge">
      {meta.label}
    </Badge>
  );
}
