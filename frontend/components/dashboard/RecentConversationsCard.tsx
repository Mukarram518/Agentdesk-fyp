"use client";

import React from "react";
import Link from "next/link";
import { Card, CardHeader, CardTitle } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { Button, getButtonClasses } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { ConversationsIcon } from "@/components/ui/icons";
import {
  CONVERSATION_CHANNEL_META,
  CONVERSATION_STATUS_META,
  formatConversationDateTime,
  formatConversationLanguage,
} from "@/components/conversations/conversation-formatters";
import { detectTextDirection } from "@/lib/chat/text-direction";
import type { DashboardConversationItem } from "@/types/dashboard";

export interface RecentConversationsCardProps {
  conversations: DashboardConversationItem[];
  totalCount: number;
  isLoading: boolean;
  canPreviewChat: boolean;
  onPreviewChat?: () => void;
}

export function RecentConversationsCard({
  conversations,
  totalCount,
  isLoading,
  canPreviewChat,
  onPreviewChat,
}: RecentConversationsCardProps) {
  return (
    <Card className="flex flex-col" data-testid="recent-conversations-card">
      <CardHeader>
        <div className="flex items-center gap-2">
          <ConversationsIcon className="w-4 h-4 text-cherry" />
          <CardTitle>Recent conversations</CardTitle>
        </div>
        <Badge variant="outline">{totalCount} Total</Badge>
      </CardHeader>

      {isLoading && conversations.length === 0 ? (
        <div className="space-y-2.5 animate-pulse flex-1" aria-busy="true">
          <div className="h-16 rounded-lg bg-warm-ivory border border-border-soft" />
          <div className="h-16 rounded-lg bg-warm-ivory border border-border-soft" />
          <div className="h-16 rounded-lg bg-warm-ivory border border-border-soft" />
        </div>
      ) : conversations.length > 0 ? (
        <div className="flex-1 flex flex-col justify-between gap-3">
          <div className="space-y-2.5">
            {conversations.slice(0, 4).map((conv) => {
              const channelMeta =
                CONVERSATION_CHANNEL_META[conv.channel] ??
                CONVERSATION_CHANNEL_META.web;
              const statusMeta =
                CONVERSATION_STATUS_META[conv.status] ??
                CONVERSATION_STATUS_META.active;
              const previewText =
                conv.last_message_preview || "No messages recorded yet.";
              const previewDir = detectTextDirection(previewText);

              return (
                <Link
                  key={conv.id}
                  href={`/conversations/${conv.id}`}
                  className="block p-3 rounded-lg border border-border-soft bg-warm-ivory/60 hover:border-cherry/40 hover:bg-white transition"
                >
                  <div className="flex items-center justify-between gap-2 mb-1">
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <Badge variant={channelMeta.variant}>
                        {channelMeta.shortLabel}
                      </Badge>
                      <Badge variant="outline">
                        {formatConversationLanguage(conv.language)}
                      </Badge>
                      <Badge variant={statusMeta.variant}>
                        {statusMeta.label}
                      </Badge>
                    </div>
                    <span className="text-[11px] text-muted-text shrink-0">
                      {conv.message_count}{" "}
                      {conv.message_count === 1 ? "msg" : "msgs"}
                    </span>
                  </div>
                  <p
                    dir={previewDir}
                    className={`text-xs text-main-text line-clamp-1 ${
                      previewDir === "rtl" ? "text-right" : "text-left"
                    }`}
                  >
                    {previewText}
                  </p>
                  <p className="text-[11px] text-secondary-text mt-1">
                    {formatConversationDateTime(
                      conv.last_message_at || conv.started_at
                    )}
                  </p>
                </Link>
              );
            })}
          </div>

          <div className="flex items-center justify-between gap-2 pt-2 border-t border-border-soft">
            {canPreviewChat && onPreviewChat ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={onPreviewChat}
              >
                Preview Chat
              </Button>
            ) : (
              <span />
            )}
            <Link
              href="/conversations"
              className={getButtonClasses({ variant: "primary", size: "sm" })}
            >
              View All
            </Link>
          </div>
        </div>
      ) : (
        <div className="flex-1 flex flex-col justify-center">
          <EmptyState
            icon={<ConversationsIcon className="w-6 h-6" />}
            title="No conversations yet"
            description="Incoming customer messages across your Web Chat, WhatsApp, and Voice channels will appear here automatically."
            actionText={canPreviewChat ? "Preview chat interface" : undefined}
            onAction={canPreviewChat ? onPreviewChat : undefined}
          />
        </div>
      )}
    </Card>
  );
}
