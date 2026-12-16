"use client";

import React from "react";
import Link from "next/link";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import {
  AlertCircleIcon,
  ArrowRightIcon,
  ConversationsIcon,
  RefreshIcon,
} from "@/components/ui/icons";
import { detectTextDirection } from "@/lib/chat/text-direction";
import type { ConversationStore } from "@/lib/conversations/conversation-store";
import { useConversationDetail } from "@/lib/conversations/use-conversations";
import {
  CONVERSATION_CHANNEL_META,
  CONVERSATION_DELIVERY_STATUS_META,
  CONVERSATION_STATUS_META,
  formatConversationDateTime,
  formatConversationLanguage,
  formatConversationOutcome,
} from "./conversation-formatters";

export interface ConversationDetailViewProps {
  businessId?: string | null;
  conversationId: string;
  store?: ConversationStore;
  autoFetch?: boolean;
}

export function ConversationDetailView({
  businessId,
  conversationId,
  store,
  autoFetch = true,
}: ConversationDetailViewProps) {
  const { conversation, isLoading, error, refetch } = useConversationDetail(
    conversationId,
    {
      businessId,
      store,
      enabled: autoFetch,
    }
  );

  if (isLoading && !conversation) {
    return (
      <div
        className="space-y-4 animate-pulse"
        aria-busy="true"
        data-testid="conversation-detail-loading"
      >
        <div className="h-8 w-44 rounded-lg bg-white border border-border-main" />
        <div className="h-36 rounded-xl bg-white border border-border-main" />
        <div className="h-64 rounded-xl bg-white border border-border-main" />
      </div>
    );
  }

  if (error && !conversation) {
    return (
      <div className="space-y-4" data-testid="conversation-detail-error">
        <Link
          href="/conversations"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-cherry hover:underline"
        >
          <ArrowRightIcon className="w-3.5 h-3.5 rotate-180" />
          <span>Back to Conversations</span>
        </Link>

        <Card className="p-6 space-y-4">
          <div className="flex items-center gap-2 text-status-error text-sm font-semibold">
            <AlertCircleIcon className="w-4 h-4 shrink-0" />
            <span>Unable to load conversation</span>
          </div>
          <p className="text-xs text-secondary-text">{error}</p>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => void refetch()}
            >
              Retry
            </Button>
            <Link href="/conversations">
              <Button type="button" variant="primary" size="sm">
                Back to Conversations
              </Button>
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  if (!conversation) {
    return (
      <div className="space-y-4">
        <Link
          href="/conversations"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-cherry hover:underline"
        >
          <ArrowRightIcon className="w-3.5 h-3.5 rotate-180" />
          <span>Back to Conversations</span>
        </Link>
        <EmptyState
          icon={<ConversationsIcon className="w-6 h-6 text-cherry" />}
          title="Conversation unavailable"
          description="Select a conversation from your business history to inspect its transcript."
        />
      </div>
    );
  }

  const channelMeta =
    CONVERSATION_CHANNEL_META[conversation.channel] ??
    CONVERSATION_CHANNEL_META.web;
  const statusMeta =
    CONVERSATION_STATUS_META[conversation.status] ??
    CONVERSATION_STATUS_META.active;
  const outcomeLabel = formatConversationOutcome(conversation.outcome);

  return (
    <div className="space-y-5" data-testid="conversation-detail-view">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <Link
          href="/conversations"
          data-testid="back-to-conversations-link"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-cherry hover:underline w-fit"
        >
          <ArrowRightIcon className="w-3.5 h-3.5 rotate-180" />
          <span>Back to Conversations</span>
        </Link>

        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={isLoading}
          onClick={() => void refetch()}
        >
          <RefreshIcon
            className={`w-3.5 h-3.5 mr-1.5 ${isLoading ? "animate-spin" : ""}`}
          />
          <span>Refresh</span>
        </Button>
      </div>

      {/* Conversation Metadata Header */}
      <Card className="p-5 sm:p-6 space-y-4" data-testid="conversation-detail-meta">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-border-soft pb-4">
          <div className="flex items-center gap-2 flex-wrap">
            <Badge variant={channelMeta.variant}>{channelMeta.label}</Badge>
            <Badge variant="outline">
              {formatConversationLanguage(conversation.language)}
            </Badge>
            <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
            {outcomeLabel && (
              <Badge variant="indigo">Outcome: {outcomeLabel}</Badge>
            )}
          </div>
          <span className="text-xs text-secondary-text">
            {conversation.message_count}{" "}
            {conversation.message_count === 1 ? "message" : "messages"}
          </span>
        </div>

        <dl className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4 text-xs">
          <div>
            <dt className="text-[11px] font-medium text-secondary-text">
              Started
            </dt>
            <dd className="mt-0.5 text-main-text font-medium">
              {formatConversationDateTime(conversation.started_at)}
            </dd>
          </div>
          <div>
            <dt className="text-[11px] font-medium text-secondary-text">
              Ended
            </dt>
            <dd className="mt-0.5 text-main-text font-medium">
              {conversation.ended_at
                ? formatConversationDateTime(conversation.ended_at)
                : "Ongoing"}
            </dd>
          </div>
          {conversation.channel === "whatsapp" && (
            <div>
              <dt className="text-[11px] font-medium text-secondary-text">
                WhatsApp Contact
              </dt>
              <dd className="mt-0.5 text-main-text font-medium">
                {conversation.external_contact_id || "—"}
              </dd>
            </div>
          )}
          {(conversation.customer_name || conversation.customer_contact) && (
            <div>
              <dt className="text-[11px] font-medium text-secondary-text">
                Customer
              </dt>
              <dd dir="auto" className="mt-0.5 text-main-text font-medium">
                {[conversation.customer_name, conversation.customer_contact]
                  .filter(Boolean)
                  .join(" • ") || "—"}
              </dd>
            </div>
          )}
          <div>
            <dt className="text-[11px] font-medium text-secondary-text">
              Last Updated
            </dt>
            <dd className="mt-0.5 text-main-text font-medium">
              {formatConversationDateTime(conversation.updated_at)}
            </dd>
          </div>
        </dl>

        {conversation.summary && (
          <div className="pt-2 border-t border-border-soft space-y-1">
            <p className="text-[11px] font-medium text-secondary-text">
              Summary
            </p>
            <p
              dir={detectTextDirection(conversation.summary)}
              className="text-xs text-main-text leading-relaxed"
            >
              {conversation.summary}
            </p>
          </div>
        )}
      </Card>

      {/* Linked Customer Lead & Appointments (Phase 17 Stage 3) */}
      {(conversation.linked_lead ||
        (conversation.linked_appointments &&
          conversation.linked_appointments.length > 0)) && (
        <Card
          className="p-5 sm:p-6 space-y-4"
          data-testid="conversation-linked-context"
        >
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 border-b border-border-soft pb-3">
            <div>
              <h2 className="text-sm font-semibold text-main-text">
                Linked Customer Details
              </h2>
              <p className="text-xs text-secondary-text">
                Lead and appointment records connected to this conversation.
              </p>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {conversation.linked_lead && (
              <div className="p-4 rounded-xl border border-border-main bg-warm-ivory/40 space-y-2">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <span className="text-xs font-semibold text-main-text">
                    Captured Lead
                  </span>
                  <div className="flex items-center gap-1.5">
                    <Badge variant="cherry" className="text-[10px]">
                      {conversation.linked_lead.score.toUpperCase()}
                    </Badge>
                    <Badge variant="outline" className="text-[10px]">
                      {conversation.linked_lead.status}
                    </Badge>
                  </div>
                </div>
                <p dir="auto" className="text-xs font-medium text-main-text">
                  {conversation.linked_lead.name || "Unnamed customer"}
                  {conversation.linked_lead.contact
                    ? ` • ${conversation.linked_lead.contact}`
                    : ""}
                </p>
                {conversation.linked_lead.need && (
                  <p dir="auto" className="text-xs text-secondary-text leading-relaxed">
                    {conversation.linked_lead.need}
                  </p>
                )}
                <Link
                  href="/leads"
                  className="inline-flex items-center gap-1 text-[11px] font-medium text-cherry hover:underline pt-1"
                >
                  <span>Open Lead Inbox</span>
                  <ArrowRightIcon className="w-3 h-3" />
                </Link>
              </div>
            )}

            {conversation.linked_appointments &&
              conversation.linked_appointments.length > 0 && (
                <div className="p-4 rounded-xl border border-border-main bg-warm-ivory/40 space-y-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-main-text">
                      Linked Appointments (
                      {conversation.linked_appointments.length})
                    </span>
                    <Link
                      href="/appointments"
                      className="inline-flex items-center gap-1 text-[11px] font-medium text-cherry hover:underline"
                    >
                      <span>View Schedule</span>
                      <ArrowRightIcon className="w-3 h-3" />
                    </Link>
                  </div>
                  <div className="space-y-2">
                    {conversation.linked_appointments.map((appt) => (
                      <div
                        key={appt.id}
                        className="p-2.5 rounded-lg bg-white border border-border-soft flex items-center justify-between gap-2 text-xs"
                      >
                        <div className="min-w-0">
                          <p className="font-medium text-main-text truncate">
                            <span dir="auto">{appt.service || "Appointment"}</span> —{" "}
                            <span dir="auto">{appt.customer_name}</span>
                          </p>
                          <p className="text-[11px] text-secondary-text">
                            {formatConversationDateTime(appt.scheduled_at)} (
                            {appt.duration_minutes}m)
                          </p>
                        </div>
                        <Badge variant="outline" className="text-[10px] shrink-0">
                          {appt.status}
                        </Badge>
                      </div>
                    ))}
                  </div>
                </div>
              )}
          </div>
        </Card>
      )}

      {/* Chronological Messages / Transcript */}
      <Card
        className="p-5 sm:p-6 space-y-4"
        data-testid="conversation-transcript-card"
      >
        <div className="border-b border-border-soft pb-3 flex items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-main-text">
              Conversation Transcript
            </h2>
            <p className="text-xs text-secondary-text">
              Chronological messages recorded for this conversation.
            </p>
          </div>
        </div>

        {conversation.messages.length === 0 ? (
          <div className="py-8 text-center text-xs text-muted-text">
            No messages were recorded in this conversation.
          </div>
        ) : (
          <div className="space-y-3" data-testid="conversation-messages-list">
            {conversation.messages.map((msg) => {
              const isCustomer = msg.role === "user";
              const msgDir = detectTextDirection(msg.content);
              const deliveryMeta =
                !isCustomer &&
                conversation.channel === "whatsapp" &&
                msg.delivery_status
                  ? CONVERSATION_DELIVERY_STATUS_META[msg.delivery_status]
                  : null;

              return (
                <div
                  key={msg.id}
                  className={`flex ${isCustomer ? "justify-end" : "justify-start"}`}
                >
                  <div
                    dir={msgDir}
                    data-testid={`conversation-message-${msg.role}`}
                    className={`max-w-[85%] rounded-2xl px-4 py-3 text-xs leading-relaxed border ${
                      isCustomer
                        ? "bg-cherry-soft/60 border-cherry/30 text-main-text"
                        : "bg-warm-ivory/60 border-border-main text-main-text"
                    }`}
                  >
                    <div
                      dir="ltr"
                      className="flex items-center gap-2 mb-1 text-[10px] text-secondary-text flex-wrap"
                    >
                      <span className="font-semibold uppercase tracking-wide">
                        {isCustomer ? "Customer" : "Assistant"}
                      </span>
                      <span>·</span>
                      <span>{formatConversationDateTime(msg.created_at)}</span>
                      {deliveryMeta && (
                        <Badge
                          variant={deliveryMeta.variant}
                          className="text-[9px] px-1.5 py-0"
                        >
                          {deliveryMeta.label}
                        </Badge>
                      )}
                    </div>
                    <p className="whitespace-pre-wrap">{msg.content}</p>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </Card>
    </div>
  );
}
