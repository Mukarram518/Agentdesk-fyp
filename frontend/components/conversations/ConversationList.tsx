"use client";

import React from "react";
import Link from "next/link";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { ArrowRightIcon } from "@/components/ui/icons";
import { detectTextDirection } from "@/lib/chat/text-direction";
import type { ConversationSummary } from "@/types/conversations";
import {
  CONVERSATION_CHANNEL_META,
  CONVERSATION_STATUS_META,
  formatConversationDateTime,
  formatConversationLanguage,
  formatConversationOutcome,
} from "./conversation-formatters";

export interface ConversationListProps {
  conversations: ConversationSummary[];
}

export function ConversationList({ conversations }: ConversationListProps) {
  return (
    <div className="space-y-3" data-testid="conversation-list">
      {conversations.map((item) => {
        const channelMeta =
          CONVERSATION_CHANNEL_META[item.channel] ?? CONVERSATION_CHANNEL_META.web;
        const statusMeta =
          CONVERSATION_STATUS_META[item.status] ?? CONVERSATION_STATUS_META.active;
        const outcomeLabel = formatConversationOutcome(item.outcome);
        const previewText = item.summary || item.last_message_preview;
        const previewDir = previewText ? detectTextDirection(previewText) : "ltr";

        return (
          <Link
            key={item.id}
            href={`/conversations/${item.id}`}
            data-testid={`conversation-row-${item.id}`}
            className="block group focus:outline-none"
          >
            <Card className="p-4 sm:p-5 border border-border-main group-hover:border-cherry/40 group-focus-visible:ring-2 group-focus-visible:ring-cherry/30 transition-all">
              <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
                <div className="space-y-2 min-w-0 flex-1">
                  <div className="flex items-center gap-2 flex-wrap">
                    <Badge variant={channelMeta.variant}>
                      {channelMeta.label}
                    </Badge>
                    <Badge variant="outline">
                      {formatConversationLanguage(item.language)}
                    </Badge>
                    <Badge variant={statusMeta.variant}>
                      {statusMeta.label}
                    </Badge>
                    <span className="text-[11px] text-secondary-text">
                      {item.message_count}{" "}
                      {item.message_count === 1 ? "message" : "messages"}
                    </span>
                    {item.customer_name && (
                      <span dir="auto" className="text-[11px] text-main-text font-medium">
                        {item.customer_name}
                      </span>
                    )}
                    {item.channel === "whatsapp" && item.external_contact_id && (
                      <span className="text-[11px] text-secondary-text font-medium">
                        Contact: {item.external_contact_id}
                      </span>
                    )}
                    {item.linked_lead && (
                      <Badge variant="outline" className="text-[10px]">
                        Lead: {item.linked_lead.score.toUpperCase()}
                      </Badge>
                    )}
                    {item.linked_appointments && item.linked_appointments.length > 0 && (
                      <Badge variant="outline" className="text-[10px]">
                        {item.linked_appointments.length === 1
                          ? "1 Booking"
                          : `${item.linked_appointments.length} Bookings`}
                      </Badge>
                    )}
                    {outcomeLabel && (
                      <Badge variant="indigo" className="text-[10px]">
                        {outcomeLabel}
                      </Badge>
                    )}
                  </div>

                  {previewText ? (
                    <p
                      dir={previewDir}
                      className="text-xs text-main-text line-clamp-2 leading-relaxed"
                    >
                      {previewText}
                    </p>
                  ) : (
                    <p className="text-xs text-muted-text italic">
                      No messages recorded yet.
                    </p>
                  )}
                </div>

                <div className="flex sm:flex-col sm:items-end justify-between gap-2 shrink-0">
                  <span className="text-[11px] text-secondary-text">
                    {formatConversationDateTime(item.started_at)}
                  </span>
                  <span className="inline-flex items-center gap-1 text-xs font-medium text-cherry group-hover:translate-x-0.5 transition-transform">
                    <span>View transcript</span>
                    <ArrowRightIcon className="w-3.5 h-3.5" />
                  </span>
                </div>
              </div>
            </Card>
          </Link>
        );
      })}
    </div>
  );
}
