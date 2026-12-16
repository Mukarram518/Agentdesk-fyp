"use client";

import React from "react";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import type { VoiceTranscriptEntry } from "@/types/voice";

export interface VoiceTranscriptPanelProps {
  transcripts: VoiceTranscriptEntry[];
  interimTranscript: string | null;
}

function formatVoiceAgentLabel(agent: string): string {
  switch (agent.toLowerCase()) {
    case "chat":
    case "chat_agent":
      return "Web Chat";
    case "lead":
    case "lead_agent":
      return "Lead Assistant";
    case "booking":
    case "booking_agent":
      return "Booking Assistant";
    case "voice":
    case "voice_agent":
      return "Voice Assistant";
    default:
      return agent;
  }
}

export function VoiceTranscriptPanel({
  transcripts,
  interimTranscript,
}: VoiceTranscriptPanelProps) {
  return (
    <Card className="p-5 sm:p-6 space-y-4" data-testid="voice-transcript-panel">
      <div className="flex items-center justify-between border-b border-border-soft pb-3">
        <div>
          <h2 className="text-sm font-semibold text-main-text">
            Live Voice Conversation Transcript
          </h2>
          <p className="text-xs text-secondary-text">
            Saved automatically to conversation history with Urdu RTL and English LTR support.
          </p>
        </div>
        <Badge variant="outline" className="text-[10px]">
          {transcripts.length} {transcripts.length === 1 ? "message" : "messages"}
        </Badge>
      </div>

      {transcripts.length === 0 && !interimTranscript ? (
        <div className="py-10 text-center text-xs text-muted-text">
          Start a voice session to hear the business greeting and begin speaking.
        </div>
      ) : (
        <div className="space-y-3 max-h-[420px] overflow-y-auto pr-1">
          {transcripts.map((item) => {
            const isUser = item.role === "user";
            return (
              <div
                key={item.id}
                className={`flex ${isUser ? "justify-end" : "justify-start"}`}
              >
                <div
                  dir={item.direction}
                  data-testid={`voice-transcript-${item.role}`}
                  className={`max-w-[85%] rounded-2xl px-4 py-3 text-xs leading-relaxed border ${
                    isUser
                      ? "bg-cherry-soft/60 border-cherry/30 text-main-text"
                      : "bg-warm-ivory/60 border-border-main text-main-text"
                  }`}
                >
                  <div
                    dir="ltr"
                    className="flex items-center gap-1.5 mb-1 text-[10px] text-secondary-text flex-wrap"
                  >
                    <span className="font-semibold uppercase tracking-wide">
                      {isUser ? "Customer" : "Assistant"}
                    </span>
                    <span>·</span>
                    <span className="uppercase">{item.language}</span>
                    {item.agent && (
                      <Badge variant="outline" className="text-[9px] px-1.5 py-0">
                        {formatVoiceAgentLabel(item.agent)}
                      </Badge>
                    )}
                    {item.isGreeting && (
                      <Badge variant="indigo" className="text-[9px] px-1.5 py-0">
                        Greeting
                      </Badge>
                    )}
                  </div>
                  <p className="whitespace-pre-wrap">{item.text}</p>
                </div>
              </div>
            );
          })}

          {interimTranscript && (
            <div className="flex justify-end">
              <div
                dir="auto"
                className="max-w-[85%] rounded-2xl px-4 py-2.5 text-xs italic bg-white border border-dashed border-cherry/40 text-secondary-text"
              >
                {interimTranscript}
              </div>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}
