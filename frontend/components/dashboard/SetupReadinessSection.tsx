"use client";

import React from "react";
import Link from "next/link";
import { Badge } from "@/components/ui/Badge";
import type {
  DashboardAgentSummary,
  DashboardKnowledgeStatus,
  DashboardSetupReadiness,
} from "@/types/dashboard";

export interface SetupReadinessSectionProps {
  knowledge: DashboardKnowledgeStatus | null | undefined;
  agents: DashboardAgentSummary | null | undefined;
  setup: DashboardSetupReadiness | null | undefined;
}

export function SetupReadinessSection({
  knowledge,
  agents,
  setup,
}: SetupReadinessSectionProps) {
  const faqCount = knowledge?.faq_count ?? 0;
  const docCount = knowledge?.document_count ?? 0;
  const readyDocCount = knowledge?.ready_document_count ?? 0;
  const processingDocCount = knowledge?.processing_document_count ?? 0;

  const knowledgeReady = Boolean(setup?.knowledge_ready);
  const channelReady = Boolean(setup?.channel_ready);
  const agentConfigured = Boolean(setup?.agent_configured);
  const bookingConfigured = Boolean(setup?.booking_hours_configured);

  const toneLabel = agents?.tone
    ? agents.tone.charAt(0).toUpperCase() + agents.tone.slice(1)
    : "Helpful";
  const langOrder =
    agents?.language_priority && agents.language_priority.length > 0
      ? agents.language_priority.map((code) => code.toUpperCase()).join(" → ")
      : "EN → UR";

  return (
    <div
      className="grid grid-cols-1 sm:grid-cols-3 gap-3 mt-6 pt-6 border-t border-border-soft"
      data-testid="setup-readiness-section"
    >
      {/* 1. Knowledge Base Readiness */}
      <Link
        href="/knowledge"
        className="flex items-start gap-3 p-3 rounded-lg bg-white border border-border-soft hover:border-cherry/40 transition shadow-2xs"
      >
        <div className="w-7 h-7 rounded-md bg-cherry-soft text-cherry flex items-center justify-center shrink-0 text-xs font-semibold border border-border-soft">
          1
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between gap-2">
            <p className="text-xs font-medium text-main-text">Knowledge Base</p>
            <Badge variant={knowledgeReady ? "success" : "warning"}>
              {knowledgeReady
                ? "Ready"
                : processingDocCount > 0
                  ? "Indexing"
                  : "Needs content"}
            </Badge>
          </div>
          <p className="text-[11px] text-secondary-text mt-1">
            {faqCount} {faqCount === 1 ? "FAQ" : "FAQs"} · {readyDocCount}/
            {docCount} {docCount === 1 ? "doc" : "docs"} indexed
          </p>
        </div>
      </Link>

      {/* 2. Channel & Booking Readiness */}
      <Link
        href="/settings"
        className="flex items-start gap-3 p-3 rounded-lg bg-white border border-border-soft hover:border-cherry/40 transition shadow-2xs"
      >
        <div className="w-7 h-7 rounded-md bg-cherry-soft text-cherry flex items-center justify-center shrink-0 text-xs font-semibold border border-border-soft">
          2
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between gap-2">
            <p className="text-xs font-medium text-main-text">
              Channels &amp; Hours
            </p>
            <Badge
              variant={channelReady && bookingConfigured ? "success" : "outline"}
            >
              {channelReady && bookingConfigured
                ? "Ready"
                : channelReady
                  ? "Set hours"
                  : "Configure"}
            </Badge>
          </div>
          <p className="text-[11px] text-secondary-text mt-1">
            {bookingConfigured
              ? "Booking hours configured"
              : "Operating hours not opened yet"}
          </p>
        </div>
      </Link>

      {/* 3. Agent Configuration Readiness */}
      <Link
        href="/agents"
        className="flex items-start gap-3 p-3 rounded-lg bg-white border border-border-soft hover:border-cherry/40 transition shadow-2xs"
      >
        <div className="w-7 h-7 rounded-md bg-cherry-soft text-cherry flex items-center justify-center shrink-0 text-xs font-semibold border border-border-soft">
          3
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between gap-2">
            <p className="text-xs font-medium text-main-text">AI Agents</p>
            <Badge variant={agentConfigured ? "success" : "outline"}>
              {agentConfigured ? "Customized" : "Defaults"}
            </Badge>
          </div>
          <p className="text-[11px] text-secondary-text mt-1">
            Tone: {toneLabel} · {langOrder}
          </p>
        </div>
      </Link>
    </div>
  );
}
