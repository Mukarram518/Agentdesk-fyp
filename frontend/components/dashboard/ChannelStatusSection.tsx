"use client";

import React from "react";
import Link from "next/link";
import { Badge } from "@/components/ui/Badge";
import type { DashboardChannelsStatus } from "@/types/dashboard";

export interface ChannelStatusSectionProps {
  channels: DashboardChannelsStatus | null | undefined;
  isLoading: boolean;
}

export function ChannelStatusSection({
  channels,
  isLoading,
}: ChannelStatusSectionProps) {
  const webEnabled = channels?.web_chat.enabled ?? false;
  const webOrigins = channels?.web_chat.allowed_origin_count ?? 0;
  const webCount = channels?.web_chat.conversation_count ?? 0;

  const waConnected = channels?.whatsapp.connected ?? false;
  const waEnabled = channels?.whatsapp.enabled ?? false;
  const waPhone = channels?.whatsapp.display_phone_number;
  const waCount = channels?.whatsapp.conversation_count ?? 0;

  const voiceEnabled = channels?.voice.enabled ?? false;
  const voiceCount = channels?.voice.conversation_count ?? 0;

  const gcalConnected = channels?.google_calendar.connected ?? false;
  const gcalNeedsSelection =
    channels?.google_calendar.requires_calendar_selection ?? false;

  return (
    <section
      aria-label="Channel integration status"
      className="p-6 rounded-xl border border-border-main bg-white shadow-xs"
      data-testid="channel-status-section"
    >
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 mb-4 pb-4 border-b border-border-soft">
        <div>
          <h4 className="text-sm font-semibold text-main-text">
            Channel &amp; Integration Status
          </h4>
          <p className="text-xs text-secondary-text mt-0.5">
            Live availability across customer channels and scheduling sync
          </p>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <Link href="/appointments/settings">
            <Badge
              variant={
                gcalConnected && !gcalNeedsSelection
                  ? "success"
                  : gcalConnected
                    ? "warning"
                    : "default"
              }
              className="text-[11px]"
            >
              {isLoading && !channels
                ? "Checking Calendar…"
                : gcalConnected && !gcalNeedsSelection
                  ? "Google Calendar Synced"
                  : gcalConnected
                    ? "Calendar Selection Needed"
                    : "Local Booking Mode"}
            </Badge>
          </Link>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        {/* Web Chat */}
        <Link
          href="/agents"
          className="p-4 rounded-lg bg-warm-ivory border border-border-main hover:border-cherry/40 transition flex items-center justify-between gap-3"
        >
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-8 h-8 rounded-lg bg-cherry-soft text-cherry border border-border-soft flex items-center justify-center text-xs font-semibold shrink-0">
              WEB
            </div>
            <div className="min-w-0">
              <p className="text-xs font-medium text-main-text truncate">
                Web Chat Widget
              </p>
              <p className="text-[11px] text-secondary-text truncate">
                {isLoading && !channels
                  ? "Checking status..."
                  : webEnabled
                    ? `${webCount} chats · ${webOrigins} ${
                        webOrigins === 1 ? "website" : "websites"
                      }`
                    : "Disabled in AI Agents"}
              </p>
            </div>
          </div>
          <Badge variant={webEnabled ? "success" : "warning"} className="shrink-0">
            {webEnabled ? "Active" : "Paused"}
          </Badge>
        </Link>

        {/* WhatsApp */}
        <Link
          href="/settings"
          className="p-4 rounded-lg bg-warm-ivory border border-border-main hover:border-cherry/40 transition flex items-center justify-between gap-3"
        >
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-8 h-8 rounded-lg bg-status-success/10 text-status-success border border-status-success/20 flex items-center justify-center text-xs font-semibold shrink-0">
              WA
            </div>
            <div className="min-w-0">
              <p className="text-xs font-medium text-main-text truncate">
                WhatsApp Business
              </p>
              <p className="text-[11px] text-secondary-text truncate">
                {waConnected
                  ? `${waPhone || "Connected"} · ${waCount} chats`
                  : "Not connected yet"}
              </p>
            </div>
          </div>
          <Badge
            variant={
              waConnected && waEnabled
                ? "success"
                : waConnected
                  ? "warning"
                  : "outline"
            }
            className="shrink-0"
          >
            {waConnected && waEnabled
              ? "Connected"
              : waConnected
                ? "Disabled"
                : "Setup"}
          </Badge>
        </Link>

        {/* Voice Simulator */}
        <Link
          href="/voice"
          className="p-4 rounded-lg bg-warm-ivory border border-border-main hover:border-cherry/40 transition flex items-center justify-between gap-3"
        >
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-8 h-8 rounded-lg bg-cherry-soft text-cherry border border-border-soft flex items-center justify-center text-xs font-semibold shrink-0">
              VOX
            </div>
            <div className="min-w-0">
              <p className="text-xs font-medium text-main-text truncate">
                Voice Simulator
              </p>
              <p className="text-[11px] text-secondary-text truncate">
                {voiceEnabled
                  ? `${voiceCount} ${
                      voiceCount === 1 ? "session" : "sessions"
                    } recorded`
                  : "Disabled in AI Agents"}
              </p>
            </div>
          </div>
          <Badge variant={voiceEnabled ? "success" : "warning"} className="shrink-0">
            {voiceEnabled ? "Active" : "Paused"}
          </Badge>
        </Link>
      </div>
    </section>
  );
}
